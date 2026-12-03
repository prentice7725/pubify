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
    path = Path(os.environ.get("TECHBOOK_CONFIG", Path.home() / ".techbook" / "config.json"))
    try:
        return json.loads(path.read_text(encoding="utf-8"))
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


def docling_models() -> Path:
    value = os.environ.get("DOCLING_ARTIFACTS_PATH") or config().get("docling_models")
    return Path(value) if value else Path.home() / ".cache" / "docling" / "models"


def is_file(path: Path | None) -> bool:
    return path is not None and path.is_file()
