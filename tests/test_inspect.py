"""`techbook inspect` preflight tests (FR-001, FR-018, review v0.2 R-04/R-06/R-07/R-14)."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys

import pytest

from techbook import schemas
from techbook.preflight import inspect_pdf
from tests.fixtures.synthetic.make_fixtures import expected

EXPECTED = expected()


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_fixture_expectations(synthetic_dir, name):
    exp = EXPECTED[name]
    path = synthetic_dir / name
    before = _sha(path)
    report = inspect_pdf(path)

    assert schemas.errors("preflight", report) == []
    assert report["execution"]["exit_code"] == exp["exit_code"]
    assert report["execution"]["status"] == exp["execution"]
    assert report["classification"]["kind"] == exp["kind"]
    assert report["classification"]["reasons"]
    assert report["input"]["sha256_before"] == before == report["input"]["sha256_after"] == _sha(path)
    assert report["input"]["unchanged"] is True

    if "page_count" in exp:
        assert report["document"]["page_count"] == exp["page_count"]
        assert len(report["pages"]) == exp["page_count"]
    if "page_classes" in exp:
        assert [p["page_class"] for p in report["pages"]] == exp["page_classes"]
    if "languages_include" in exp:
        langs = {x["language"] for x in report["classification"]["languages"]}
        assert set(exp["languages_include"]) <= langs
    if "page_labels" in exp:
        assert [p["geometry"]["printed_page_label"] for p in report["pages"]] == exp["page_labels"]
    if "outline_items" in exp:
        assert report["document"]["outline"]["item_count"] == exp["outline_items"]
        assert report["document"]["outline"]["max_depth"] == exp["outline_depth"]
    if "declared_language" in exp:
        assert report["document"]["declared_language"] == exp["declared_language"]
    if "monospace_include" in exp:
        mono = " ".join(report["summary"]["monospace_font_candidates"])
        for name_part in exp["monospace_include"]:
            assert name_part in mono
    if "encrypted" in exp:
        assert report["document"]["encrypted"] is exp["encrypted"]
    if "rotations" in exp:
        assert [p["geometry"]["rotation"] for p in report["pages"]] == exp["rotations"]
    if "issue_rule" in exp:
        assert exp["issue_rule"] in {i["rule"] for i in report["issues"]}


def test_page_geometry_uses_canonical_convention(synthetic_dir):
    report = inspect_pdf(synthetic_dir / "geometry_rotated.pdf")
    g90 = report["pages"][1]["geometry"]
    assert g90["page_index"] == 1
    assert g90["cropbox"] == pytest.approx([10, 20, 585, 822])
    assert (g90["canonical_width"], g90["canonical_height"]) == pytest.approx((802, 575))


def test_max_pages_limit_gives_partial_and_review(synthetic_dir):
    report = inspect_pdf(synthetic_dir / "text_mixed.pdf", max_pages=1)
    assert report["execution"]["status"] == "PARTIAL"
    assert report["execution"]["limits"]["hit"] == "max_pages"
    assert report["execution"]["exit_code"] == 2
    assert report["execution"]["pages_examined"] == 1
    assert schemas.errors("preflight", report) == []


def test_timeout_gives_partial(synthetic_dir):
    report = inspect_pdf(synthetic_dir / "mixed.pdf", timeout_seconds=1e-9)
    assert report["execution"]["status"] == "PARTIAL"
    assert report["execution"]["limits"]["hit"] == "timeout"
    assert report["execution"]["exit_code"] == 2


def test_report_does_not_leak_absolute_path(synthetic_dir):
    report = inspect_pdf(synthetic_dir / "text_mixed.pdf")
    assert report["input"]["file_name"] == "text_mixed.pdf"
    assert str(synthetic_dir) not in json.dumps(report, ensure_ascii=False)


def test_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        inspect_pdf(tmp_path / "nope.pdf")


def _run_cli(*args):
    return subprocess.run([sys.executable, "-m", "techbook", *map(str, args)], capture_output=True, text=True, encoding="utf-8")


def test_cli_writes_output_atomically_and_returns_exit_code(synthetic_dir, tmp_path):
    out = tmp_path / "out" / "inspect.json"
    proc = _run_cli("inspect", synthetic_dir / "mixed.pdf", "--output", out)
    assert proc.returncode == 2, proc.stderr
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["classification"]["kind"] == "mixed"
    assert not list(out.parent.glob("*.tmp"))


def test_cli_stdout_mode(synthetic_dir):
    proc = _run_cli("inspect", synthetic_dir / "text_mixed.pdf")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["schema"] == "techbook.preflight"


def test_cli_missing_file_exit_3(tmp_path):
    proc = _run_cli("inspect", tmp_path / "missing.pdf")
    assert proc.returncode == 3


def test_cli_does_not_overwrite_input(synthetic_dir):
    src = synthetic_dir / "text_mixed.pdf"
    proc = _run_cli("inspect", src, "--output", src)
    assert proc.returncode == 3
    assert _sha(src) == inspect_pdf(src)["input"]["sha256_before"]
