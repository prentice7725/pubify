"""Regions marked on the source page as figure, table or code (TR-M2-REGION)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from pubify import schemas
from pubify.convert import OverrideError, convert
from pubify.engines import hybrid


def make_pdf(path: Path) -> None:
    """Page 0: a paragraph, then a 'diagram' of scattered labels, then a paragraph.
    Page 1: indented code in Courier between two paragraphs.
    Page 2: a ruled 3 x 3 table between two paragraphs."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    prose = "This paragraph is ordinary body text that sits around the marked region on the page."

    def para(y, n=3):
        c.setFont("Helvetica", 11)
        for k in range(n):
            c.drawString(60, y - 15 * k, f"{prose} ({k})")

    para(780)
    c.setFont("Helvetica", 9)
    for x, y, label in [(90, 680, "Client"), (300, 680, "Server"), (190, 610, "Cache"), (420, 610, "Store")]:
        c.rect(x - 8, y - 6, 80, 22)
        c.drawString(x, y, label)
    c.line(170, 690, 292, 690)
    para(520)
    c.showPage()

    para(780)
    c.setFont("Courier", 10)
    code = ["def greet(name):", "    if name:", "        return 'hi ' + name", "    return 'hi'"]
    for k, ln in enumerate(code):
        c.drawString(72, 700 - 13 * k, ln)
    para(600)
    c.showPage()

    para(780)
    c.setFont("Helvetica", 10)
    rows = [["Name", "Size", "Kind"], ["alpha", "12", "file"], ["beta", "7", "link"]]
    x0, y0, cw, rh = 80, 700, 120, 22
    for r in range(4):
        c.line(x0, y0 - r * rh, x0 + 3 * cw, y0 - r * rh)
    for k in range(4):
        c.line(x0 + k * cw, y0, x0 + k * cw, y0 - 3 * rh)
    for r, row in enumerate(rows):
        for k, cell in enumerate(row):
            c.drawString(x0 + k * cw + 6, y0 - r * rh - 15, cell)
    para(600)
    c.showPage()
    c.save()


FIG = [60, 120, 520, 250]   # canonical points (top-left origin) around the labels on page 0
CODE = [60, 125, 330, 200]  # around the Courier lines on page 1
TABLE = [70, 130, 450, 220]  # around the ruled table on page 2


@pytest.fixture(scope="module")
def pdf(tmp_path_factory):
    p = tmp_path_factory.mktemp("region") / "regions.pdf"
    make_pdf(p)
    return p


def _overrides(pdf, *entries):
    from pubify.preflight import sha256_file

    doc = {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": sha256_file(pdf),
           "overrides": [{"id": f"ov-{k:04d}", "reason": "test", "author": "t", **e} for k, e in enumerate(entries, 1)]}
    assert schemas.errors("overrides", doc) == []
    return doc


def _build(pdf, out, doc, **kw):
    f = out.with_name(out.name + ".overrides.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(doc), encoding="utf-8")
    code = convert(pdf, out, overrides=f, tables="native", epubcheck=False, cache_dir=out.parent / "cache", **kw)
    data = json.loads((out / "content.json").read_text(encoding="utf-8"))
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    return code, data["ir"], qa


def _on(ir, page):
    return [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == page]


def test_figure_region_takes_the_labels_into_one_picture(pdf, tmp_path):
    code, ir, qa = _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "set_region", "page_index": 0, "bbox": FIG, "region_kind": "figure"}))
    page = _on(ir, 0)
    fig = [b for b in page if b["kind"] == "figure"]
    assert len(fig) == 1 and fig[0]["id"] == "p0-ov-0001"
    assert all(w in fig[0]["content"]["alt"] for w in ("Client", "Server", "Cache", "Store"))
    assert not any("Client" in (b["content"].get("text") or "") for b in page if b is not fig[0])  # labels left the body
    assert [b["kind"] for b in page] == ["paragraph", "figure", "paragraph"]  # in reading position
    assert fig[0]["source_spans"][0]["bbox"] == FIG and fig[0]["qa"]["status"] == "PASS"
    row = next(r for r in qa["overrides_applied"] if r["action"] == "set_region")
    assert row["block_id"] == "p0-ov-0001" and row["before"]["blocks"]  # the replaced blocks are kept
    with zipfile.ZipFile(next((tmp_path / "b").glob("*.epub"))) as z:
        assert "EPUB/img/p0-ov-0001-img.png" in z.namelist() or any("p0-ov-0001" in n for n in z.namelist() if n.startswith("EPUB/img/"))


def test_code_region_rebuilds_code_with_its_indentation(pdf, tmp_path):
    _, ir, _ = _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "set_region", "page_index": 1, "bbox": CODE, "region_kind": "code"}))
    code = [b for b in _on(ir, 1) if b["kind"] == "code"]
    assert len(code) == 1 and code[0]["id"] == "p1-ov-0001"
    assert code[0]["content"]["logical_text"] == "def greet(name):\n    if name:\n        return 'hi ' + name\n    return 'hi'\n"
    assert [b["kind"] for b in _on(ir, 1)] == ["paragraph", "code", "paragraph"]


def test_table_region_without_docling_takes_cells_from_text(pdf, tmp_path, monkeypatch):
    monkeypatch.setattr(hybrid, "available", lambda: False)
    _, ir, _ = _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "set_region", "page_index": 2, "bbox": TABLE, "region_kind": "table"}))
    t = [b for b in _on(ir, 2) if b["kind"] == "table"]
    assert len(t) == 1 and t[0]["qa"]["status"] == "REVIEW_REQUIRED"
    c = t[0]["content"]
    grid = {(x["row"], x["col"]): x["text"] for x in c["cells"]}
    assert (c["n_rows"], c["n_cols"]) == (3, 3)
    assert grid[(0, 0)] == "Name" and grid[(1, 1)] == "12" and grid[(2, 2)] == "link"
    assert c["crop_asset_id"] == "p2-ov-0001-crop"


@pytest.mark.slow
@pytest.mark.skipif(not hybrid.available(), reason="Docling not installed")
def test_table_region_takes_cells_from_docling(pdf, tmp_path):
    _, ir, _ = _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "set_region", "page_index": 2, "bbox": TABLE, "region_kind": "table"}))
    t = [b for b in _on(ir, 2) if b["kind"] == "table"]
    assert len(t) == 1 and t[0]["provenance"]["engine"] == "docling"
    texts = {x["text"] for x in t[0]["content"]["cells"]}
    assert {"Name", "alpha", "link"} <= texts


def test_region_that_takes_a_corrected_block_is_refused(pdf, tmp_path):
    first = convert(pdf, tmp_path / "plain", tables="native", epubcheck=False)
    assert first == 2
    ir = json.loads((tmp_path / "plain" / "content.json").read_text(encoding="utf-8"))["ir"]
    inside = next(b for b in _on(ir, 1) if b["kind"] == "code")
    doc = _overrides(pdf, {"action": "replace_code", "block_id": inside["id"], "logical_text": "x = 1\n"},
                     {"action": "set_region", "page_index": 1, "bbox": CODE, "region_kind": "code"})
    with pytest.raises(OverrideError, match="remove one of the two"):
        _build(pdf, tmp_path / "b", doc)


def test_bad_regions_are_refused(pdf, tmp_path):
    from pubify.preflight import sha256_file

    base = {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": sha256_file(pdf)}
    missing = {**base, "overrides": [{"id": "ov-1", "action": "set_region", "page_index": 0, "region_kind": "figure", "reason": "r", "author": "a"}]}
    assert schemas.errors("overrides", missing)
    wrong_kind = {**base, "overrides": [{"id": "ov-1", "action": "set_region", "page_index": 0, "bbox": FIG, "region_kind": "photo", "reason": "r", "author": "a"}]}
    assert schemas.errors("overrides", wrong_kind)
    with pytest.raises(OverrideError, match="not on page"):
        _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "set_region", "page_index": 0, "bbox": [0, 0, 5000, 10], "region_kind": "figure"}))
    with pytest.raises(OverrideError, match="holds no text"):
        _build(pdf, tmp_path / "c", _overrides(pdf, {"action": "set_region", "page_index": 1, "bbox": [400, 300, 500, 350], "region_kind": "code"}))


def test_region_that_takes_no_block_goes_where_it_reads(pdf, tmp_path):
    """An empty area marked as a figure (a picture the engine missed) lands in reading order."""
    _, ir, _ = _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "set_region", "page_index": 1, "bbox": [60, 400, 300, 500], "region_kind": "figure"},
                                                      {"action": "set_region", "page_index": 1, "bbox": [60, 10, 300, 40], "region_kind": "figure"}))
    assert [(b["kind"], b["id"]) for b in _on(ir, 1)] == [("figure", "p1-ov-0002"), ("paragraph", "p1-b0001"), ("code", "p1-b0002"),
                                                          ("paragraph", "p1-b0003"), ("figure", "p1-ov-0001")]


def test_book_without_regions_is_unchanged(pdf, tmp_path):
    convert(pdf, tmp_path / "a", tables="native", epubcheck=False)
    _build(pdf, tmp_path / "b", _overrides(pdf, {"action": "drop", "block_id": "p0-b9999"}) | {"overrides": []})
    a = json.loads((tmp_path / "a" / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]
    b = json.loads((tmp_path / "b" / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"]
    assert a == b
