from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
SYNTHETIC = FIXTURES / "synthetic"
EXAMPLES = FIXTURES / "schema_examples" / "valid"


@pytest.fixture(scope="session")
def synthetic_dir() -> Path:
    from tests.fixtures.synthetic.make_fixtures import ensure_fixtures

    ensure_fixtures(SYNTHETIC)
    return SYNTHETIC


@pytest.fixture(scope="session")
def mixed_book(synthetic_dir, tmp_path_factory) -> tuple[Path, int]:
    """``text_mixed.pdf`` converted once, with EPUBCheck: the output folder and the exit code.
    EPUBCheck starts a JVM (about six seconds), so tests that only read the result share this
    one. A test that changes the folder copies it first."""
    from pubify.convert import convert

    out = tmp_path_factory.mktemp("mixed") / "book"
    code = convert(synthetic_dir / "text_mixed.pdf", out, tables="native", authors=["Writer"])
    return out, code


def load_example(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
