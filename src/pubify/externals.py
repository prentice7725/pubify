"""Where the external tools are: Docling, EPUBCheck, Pandoc, Java and Playwright.

None of them is required. Each is looked for, in order:

1. its environment variable (``TECHBOOK_DOCLING``, ``TECHBOOK_EPUBCHECK_JAR`` or
   ``TECHBOOK_EPUBCHECK``, ``TECHBOOK_PANDOC``, ``TECHBOOK_JAVA``,
   ``TECHBOOK_PLAYWRIGHT_PY``);
2. the user's config file, ``~/.techbook/config.json`` or the file ``TECHBOOK_CONFIG``
   names, with the same keys in lower case without the prefix (``"docling"``,
   ``"epubcheck_jar"``, ``"epubcheck"``, ``"pandoc"``, ``"java"``,
   ``"playwright_python"``) and ``"engines_dir"``;
3. an engines folder (``TECHBOOK_ENGINES_DIR`` or the config's ``engines_dir``) laid out
   as the development setup has it: ``venv-docling``, ``epubcheck-*/epubcheck.jar``,
   ``pandoc/pandoc-*``, ``venv-playwright``;
4. the PATH (``docling``, ``epubcheck``, ``pandoc``, ``java``).

A tool that is not found makes its stage report NOT_RUN or fall back; the conversion
itself only needs the Python packages.
"""
from __future__ import annotations

import json
import os
import shutil
from functools import lru_cache
from pathlib import Path

_EXE = ".exe" if os.name == "nt" else ""
_BIN = "Scripts" if os.name == "nt" else "bin"


@lru_cache(maxsize=1)
def config() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _setting(env: str, key: str) -> Path | None:
    value = os.environ.get(env) or config().get(key)
    return Path(value) if value else None


def engines_dir() -> Path | None:
    return _setting("TECHBOOK_ENGINES_DIR", "engines_dir")


def _in_engines(*patterns: str) -> Path | None:
    root = engines_dir()
    if root is None or not root.is_dir():
        return None
    for pattern in patterns:
        found = sorted(root.glob(pattern))
        if found:
            return found[-1]  # the newest version folder sorts last
    return None


def _on_path(name: str) -> Path | None:
    found = shutil.which(name)
    return Path(found) if found else None


def docling() -> Path | None:
    """The ``docling`` command line program."""
    return (_setting("TECHBOOK_DOCLING", "docling") or _in_engines(f"venv-docling/{_BIN}/docling{_EXE}")
            or _on_path("docling"))


DOCLING_DEVICES = ("auto", "cpu", "cuda", "mps", "xpu")


def docling_device() -> str:
    """Where Docling runs its models (ADR-108): ``TECHBOOK_DOCLING_DEVICE`` or
    ``docling_device`` in the config, else ``auto``: the graphics card when the Docling
    environment has a PyTorch built for it, the processor otherwise."""
    value = (os.environ.get("TECHBOOK_DOCLING_DEVICE") or config().get("docling_device") or "auto").strip().lower()
    return value if value in DOCLING_DEVICES else "auto"


def epubcheck_jar() -> Path | None:
    return _setting("TECHBOOK_EPUBCHECK_JAR", "epubcheck_jar") or _in_engines("epubcheck-*/epubcheck.jar")


def epubcheck_command() -> Path | None:
    """An ``epubcheck`` launcher (Homebrew, apt) when there is no jar to run with Java."""
    return _setting("TECHBOOK_EPUBCHECK", "epubcheck") or _on_path("epubcheck")


def java() -> str:
    found = _setting("TECHBOOK_JAVA", "java")
    return str(found) if found else "java"


def pandoc() -> Path | None:
    return _setting("TECHBOOK_PANDOC", "pandoc") or _in_engines(f"pandoc/pandoc-*/pandoc{_EXE}") or _on_path("pandoc")


def playwright_python() -> Path | None:
    """A Python with Playwright installed, for the bench and review screenshots."""
    return _setting("TECHBOOK_PLAYWRIGHT_PY", "playwright_python") or _in_engines(f"venv-playwright/{_BIN}/python{_EXE}")


def claude() -> Path | None:
    """The Claude Code command line program, which runs the reviewer model (ADR-084)."""
    return _setting("TECHBOOK_CLAUDE", "claude") or _on_path("claude")


def docling_models() -> Path:
    value = os.environ.get("DOCLING_ARTIFACTS_PATH") or config().get("docling_models")
    return Path(value) if value else Path.home() / ".cache" / "docling" / "models"


def is_file(path: Path | None) -> bool:
    return path is not None and path.is_file()


def _java_path() -> Path | None:
    found = _setting("TECHBOOK_JAVA", "java")
    return found if found and found.is_file() else _on_path(str(found) if found else "java")


def report() -> list[dict]:
    """Each optional tool: found or not, where, and what is missing without it
    (``pubify doctor``)."""
    jar, launcher, java_exe = epubcheck_jar(), epubcheck_command(), _java_path()
    if is_file(jar) and java_exe is not None:
        epub = {"found": True, "path": f"{jar} (Java: {java_exe})"}
    elif launcher is not None and (launcher.is_file() or _on_path(str(launcher))):
        epub = {"found": True, "path": str(launcher)}
    elif is_file(jar):
        epub = {"found": False, "path": str(jar), "problem": "the jar is there but Java is not (set TECHBOOK_JAVA or install a JRE)"}
    else:
        epub = {"found": False}
    epub.update(tool="EPUBCheck", without="the EPUB conformance check is reported as NOT_RUN",
                install="https://github.com/w3c/epubcheck/releases (needs Java), or `brew install epubcheck` / `apt install epubcheck`")
    out = [epub]
    for name, path, without, install in (
        ("Docling", docling(), "tables come from the native engine only (--tables hybrid falls back)",
         "pip install docling, in its own environment; then set TECHBOOK_DOCLING"),
        ("Pandoc", pandoc(), "only `--writer pandoc` needs it; the default writer does not",
         "https://pandoc.org/installing.html"),
        ("Claude Code", claude(), "the converter app cannot start a model review (the plugin still can)",
         "https://claude.com/claude-code; or set TECHBOOK_CLAUDE"),
    ):
        out.append({"tool": name, "found": is_file(path), "path": str(path) if path else None, "without": without, "install": install})
    return out


def config_path() -> Path:
    return Path(os.environ.get("TECHBOOK_CONFIG", Path.home() / ".techbook" / "config.json"))
