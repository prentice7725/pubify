"""The wheel carries what an installed pubify needs (it was only run from a checkout)."""
from __future__ import annotations

import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not installed")
def test_the_wheel_carries_the_schemas_and_declares_pillow(tmp_path):
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)], check=True, capture_output=True)
    wheel = next(tmp_path.glob("pubify-*.whl"))
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
        meta = z.read(next(n for n in names if n.endswith(".dist-info/METADATA"))).decode("utf-8")
    assert "pubify/_schemas/preflight.schema.json" in names and "pubify/_schemas/book-ir.schema.json" in names
    assert "Requires-Dist: pillow" in meta  # figures are cut through pypdfium2's to_pil()
    assert "License-Expression: Apache-2.0" in meta


@pytest.mark.slow
@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not installed")
def test_the_installed_wheel_converts_a_book_from_the_command_line(tmp_path, synthetic_dir):
    # the wheel was only looked into; nothing ran from an install of it
    import json
    import os

    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)], check=True, capture_output=True)
    wheel = next(tmp_path.glob("pubify-*.whl"))
    env_dir = tmp_path / "env"
    subprocess.run(["uv", "venv", str(env_dir)], check=True, capture_output=True)
    python = env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    got = subprocess.run(["uv", "pip", "install", "--python", str(python), str(wheel)], capture_output=True, text=True)
    if got.returncode and re.search(r"(?i)error sending request|dns|connect|network|offline|timed? ?out", got.stderr):
        pytest.skip("the packages the wheel needs could not be fetched: " + got.stderr.strip()[-200:])
    assert got.returncode == 0, got.stderr[-800:]
    # away from the checkout, with nothing of it on the path: only the install is used
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")}
    exe = python.with_name("pubify.exe" if os.name == "nt" else "pubify")
    run = subprocess.run([str(exe), "convert", str(synthetic_dir / "text_mixed.pdf"), "--out", str(tmp_path / "book"), "--tables", "native", "--no-epubcheck"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=tmp_path, env=env)
    assert run.returncode in (0, 2), run.stderr[-800:]
    where = subprocess.run([str(python), "-c", "import pubify; print(pubify.__file__)"], capture_output=True, text=True, cwd=tmp_path, env=env).stdout
    assert str(env_dir) in where
    assert next((tmp_path / "book").glob("*.epub")).stat().st_size > 1000
    qa = json.loads((tmp_path / "book" / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["input"]["sha256"] and json.loads((tmp_path / "book" / "run-status.json").read_text(encoding="utf-8"))["execution"]["status"] != "FAILED"
