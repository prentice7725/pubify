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


def load_example(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))
