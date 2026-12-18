"""The public copy is made from what is committed, and a copy that fails its check
does not touch the public folder. (The tool is not part of the public copy.)"""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / "tools" / "export_public.py"
pytestmark = pytest.mark.skipif(not TOOL.is_file() or shutil.which("git") is None, reason="the export tool or git is not here")


def _tool():
    spec = importlib.util.spec_from_file_location("export_public", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _repo(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["config", "user.email", "writer@example.org"], ["config", "user.name", "w"],
                 ["config", "core.autocrlf", "false"], ["add", "-A"], ["commit", "-q", "-m", "one"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_only_committed_files_are_copied_and_a_failed_check_leaves_the_target(tmp_path, capsys):
    tool = _tool()
    codes = json.dumps({"forbidden_in_public": ["Secret Book"]})
    src, dest = tmp_path / "src", tmp_path / "public"
    _repo(src, {"README.md": "a converter\n", "bench/book-codes.json": codes, "docs/tasks/x.md": "private\n", "src/a.py": "x = 1\n"})
    (src / "notes.md").write_text("about Secret Book\n", encoding="utf-8")  # new, not committed
    (src / "src" / "a.py").write_text("x = 2  # Secret Book\n", encoding="utf-8")  # changed, not committed
    (dest / ".git").mkdir(parents=True)
    (dest / ".venv" / "Scripts").mkdir(parents=True)
    (dest / ".venv" / "Scripts" / "python.exe").write_text("the target's own", encoding="utf-8")
    (dest / "old.txt").write_text("from the last export", encoding="utf-8")

    assert tool.export(dest, src) == 0
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == [".venv/Scripts/python.exe", "README.md", "src/a.py"]
    assert (dest / "src" / "a.py").read_text(encoding="utf-8") == "x = 1\n" and (dest / ".git").is_dir()
    assert "notes.md" in capsys.readouterr().out  # said, not copied

    (src / "README.md").write_text("a converter, tried on Secret Book\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-q", "-am", "two"], cwd=src, check=True, capture_output=True)
    assert tool.export(dest, src) == 1
    assert (dest / "README.md").read_text(encoding="utf-8") == "a converter\n"  # as the last good export left it
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".export-")] == []
