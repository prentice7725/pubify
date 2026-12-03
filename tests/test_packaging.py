"""The wheel carries what an installed techbook needs (it was only run from a checkout)."""
from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv not installed")
def test_the_wheel_carries_the_schemas_and_declares_pillow(tmp_path):
    subprocess.run(["uv", "build", "--wheel", "--out-dir", str(tmp_path), str(ROOT)], check=True, capture_output=True)
    wheel = next(tmp_path.glob("techbook_reflow-*.whl"))
    with zipfile.ZipFile(wheel) as z:
        names = z.namelist()
        meta = z.read(next(n for n in names if n.endswith(".dist-info/METADATA"))).decode("utf-8")
    assert "techbook/_schemas/preflight.schema.json" in names and "techbook/_schemas/book-ir.schema.json" in names
    assert "Requires-Dist: pillow" in meta  # figures are cut through pypdfium2's to_pil()
    assert "License-Expression: Apache-2.0" in meta
