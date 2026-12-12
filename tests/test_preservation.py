"""Preservation checks (TR-M3-PRESERVE, ADR-029): what the PDF shows must be in the book."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from pubify import schemas
from pubify.convert import convert
from pubify.engines.native import extract
from pubify.qa import preservation as P


def make_pdf(path: Path, ornament_pages: int = 0) -> None:
    """Page 0: two paragraphs. Page 1: a paragraph, a diagram of four boxes joined by
    lines with labels, a paragraph. Page 2: a paragraph over three wide filled bands
    (a code-box background). Then ``ornament_pages`` pages that each carry the same
    small ornament of four shapes."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    prose = "This paragraph is ordinary body text that fills the line of the page as prose does."

    def para(y, tag, n=3):
        c.setFont("Helvetica", 11)
        for k in range(n):
            c.drawString(60, y - 15 * k, f"{tag} {prose} ({k})")

    para(780, "Alpha")
    para(700, "Beta")
    c.showPage()
    para(780, "Gamma")
    c.setFont("Helvetica", 9)
    for k, (x, y) in enumerate([(100, 640), (220, 640), (340, 640), (220, 580)]):
        c.rect(x, y, 70, 30)
        c.drawString(x + 10, y + 11, f"Node{k}")
    c.line(170, 655, 220, 655)
    c.line(290, 655, 340, 655)
    c.line(255, 640, 255, 610)
    para(500, "Delta")
    c.showPage()
    for k in range(3):
        c.setFillGray(0.92)
        c.rect(60, 700 - 16 * k, 460, 14, stroke=0, fill=1)
    c.setFillGray(0)
    para(780, "Epsilon")
    c.showPage()
    for n in range(ornament_pages):
        para(780, f"Orn{n}")
        for k in range(4):  # a 2 x 2 ornament, 34 pt square
            c.rect(60 + 20 * (k % 2), 600 - 20 * (k // 2), 14, 14)
        c.showPage()
    c.save()


@pytest.fixture(scope="module")
def book(tmp_path_factory):
    pdf = tmp_path_factory.mktemp("pres") / "book.pdf"
    make_pdf(pdf)
    return pdf, extract(pdf)["ir"]


def _rules(rec, rule):
    return [f for f in rec["findings"] if f["rule"] == rule]


def test_text_clean_book_has_no_findings(book):
    pdf, ir = book
    rec = P.check(ir, pdf)
    assert _rules(rec, "preserve.text_missing") == [] and _rules(rec, "preserve.graphic_uncovered") == []
    assert rec["checked"] is True and rec["findings_total"] == len(rec["findings"])


def test_text_dropped_paragraph_is_flagged(book):
    pdf, ir = book
    broken = copy.deepcopy(ir)
    gone = next(b for b in broken["blocks"] if b["content"].get("text", "").startswith("Beta"))
    broken["blocks"].remove(gone)
    found = _rules(P.check(broken, pdf), "preserve.text_missing")
    assert [f["page_index"] for f in found] == [0]
    assert found[0]["count"] >= 100 and found[0]["bbox"][1] > 100  # points at the lost lines, not the kept ones


def test_text_kept_only_in_an_alt_is_missing(book):
    """Text moved into the alt of a figure elsewhere (KO-GO's cover flap) is not shown."""
    pdf, ir = book
    broken = copy.deepcopy(ir)
    para = next(b for b in broken["blocks"] if b["content"].get("text", "").startswith("Gamma"))  # on the figure's page
    fig = next(b for b in broken["blocks"] if b["kind"] == "figure")
    fig["content"]["alt"] += " " + para["content"]["text"]
    broken["blocks"].remove(para)
    assert [f["page_index"] for f in _rules(P.check(broken, pdf), "preserve.text_missing")] == [1]


def test_text_in_a_picture_artifact_or_under_the_threshold_is_fine(book):
    pdf, ir = book
    marked = copy.deepcopy(ir)
    next(b for b in marked["blocks"] if b["content"].get("text", "").startswith("Beta"))["kind"] = "page_artifact"
    assert _rules(P.check(marked, pdf), "preserve.text_missing") == []  # dropped on purpose
    short = copy.deepcopy(ir)
    b = next(b for b in short["blocks"] if b["content"].get("text", "").startswith("Beta"))
    b["content"]["text"] = b["content"]["text"][:-4]  # four characters: under the threshold
    assert _rules(P.check(short, pdf), "preserve.text_missing") == []
    fig = next(b for b in ir["blocks"] if b["kind"] == "figure")
    assert "Node0" in fig["content"]["alt"]  # the labels sit in the picture, and that is fine


def test_graphic_uncovered_diagram_is_flagged(book):
    pdf, ir = book
    broken = copy.deepcopy(ir)
    fig = next(b for b in broken["blocks"] if b["kind"] == "figure")
    box = fig["source_spans"][0]["bbox"]
    fig["kind"], fig["content"] = "paragraph", {"text": fig["content"]["alt"]}  # the labels became text, the picture is gone
    found = _rules(P.check(broken, pdf), "preserve.graphic_uncovered")
    assert len(found) == 1 and found[0]["page_index"] == 1
    fb = found[0]["bbox"]
    assert fb[0] < box[0] + 20 and fb[2] > box[2] - 20  # the whole diagram, not a piece
    half = copy.deepcopy(ir)  # a figure that shows only the right third of the diagram
    hb = next(b for b in half["blocks"] if b["kind"] == "figure")["source_spans"][0]["bbox"]
    hb[0] = hb[2] - (hb[2] - hb[0]) / 3
    assert len(_rules(P.check(half, pdf), "preserve.graphic_uncovered")) == 1


def test_graphic_bands_and_repeated_ornaments_are_not_drawings(book, tmp_path):
    pdf, ir = book
    assert not [f for f in _rules(P.check(ir, pdf), "preserve.graphic_uncovered") if f["page_index"] == 2]  # code-box bands
    def ornaments(n):
        f = tmp_path / f"orn{n}.pdf"
        make_pdf(f, ornament_pages=n)
        ir_n = extract(f)["ir"]
        for b in ir_n["blocks"]:  # whatever the engine made of the ornaments, show no figure for them
            if b["kind"] == "figure" and b["source_spans"][0]["page_index"] >= 3:
                b["kind"], b["content"] = "paragraph", {"text": ""}
        return [f["page_index"] for f in _rules(P.check(ir_n, f), "preserve.graphic_uncovered") if f["page_index"] >= 3]

    assert ornaments(2) == [3, 4]  # on two pages it may be content
    assert ornaments(3) == []      # on three it is the book's own ornament


def _blk(bid, kind, page, text, y=300.0, x=60.0):
    return {"id": bid, "kind": kind, "content": {"text": text}, "source_spans": [{"page_index": page, "bbox": [x, y, x + 100, y + 12]}],
            "provenance": {"transforms": []}}


def _ir(blocks, sections=()):
    pages = sorted({b["source_spans"][0]["page_index"] for b in blocks})
    return {"pages": [{"page_index": p, "canonical_width": 500.0, "canonical_height": 700.0} for p in pages],
            "blocks": blocks, "sections": list(sections)}


def test_structure_running_header_kept_in_the_text():
    blocks = [_blk("a", "heading", 0, "Preface", y=58), _blk("a1", "paragraph", 0, "text"),
              _blk("b", "heading", 1, "Preface", y=58.4), _blk("c", "heading", 2, "Preface", y=58),
              _blk("d", "heading", 3, "Other title", y=58), _blk("e", "heading", 4, "Preface", y=300)]
    found = P._running_headers(_ir(blocks))
    assert sorted(f["block_id"] for f in found) == ["a", "b", "c"]  # same text, same height, three pages
    assert "3 pages" in found[0]["message"]


def test_structure_heading_repeating_its_section_title():
    blocks = [_blk("t", "heading", 0, "Getting Started"), _blk("p", "paragraph", 0, "x"), _blk("r", "heading", 1, "Getting  started".title()),
              _blk("o", "heading", 1, "Audience", y=400)]
    secs = [{"id": "s1", "level": 0, "title": "Getting Started", "block_ids": ["t", "p", "r", "o"]}]
    blocks[2]["content"]["text"] = "Getting Started"
    assert [f["block_id"] for f in P._repeated_titles(_ir(blocks, secs))] == ["r"]


def test_structure_link_targets():
    blocks = [_blk("c1a", "heading", 5, "Chapter"), _blk("c1b", "heading", 5, "1", y=320), _blk("c1c", "heading", 5, "Cloud Native Apps", y=340),
              _blk("w", "paragraph", 9, "Something else entirely"),
              {**_blk("f", "figure", 12, ""), "content": {"alt": "", "asset_id": "x", "origin": "raster"}},
              {**_blk("t1", "list", 2, "1장  Cloud Native Apps"), "content": {"text": "1장  Cloud Native Apps", "toc": {"label": "5", "target_page": 5}}},
              {**_blk("t2", "list", 2, "2장  Wrong Place ...... 9", y=320), "content": {"text": "2장  Wrong Place", "toc": {"label": "9", "target_page": 9}}},
              {**_blk("t3", "list", 2, "Part 2  No Page", y=340), "content": {"text": "Part 2  No Page", "toc": {"label": None, "target_page": None}}}]
    secs = [{"id": "s1", "level": 0, "title": "Chapter 1. Cloud  Native  Apps", "block_ids": ["c1a", "c1b", "c1c"]},  # split title: fine
            {"id": "s2", "level": 0, "title": "Chapter 2. Wrong Place", "block_ids": ["w"]},
            {"id": "s3", "level": 0, "title": "Chapter 3. Opener", "block_ids": ["f"]}]
    ir = _ir(blocks, secs)
    by_page = {}
    for b in blocks:
        by_page.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    found = {f["block_id"]: f["message"] for f in P._links(ir, by_page)}
    assert set(found) == {"w", "f", "t2", "t3"}
    assert "does not carry its title" in found["w"] and "picture without text" in found["f"]
    assert "no target" in found["t3"] and "page index 9" in found["t2"]


def test_report_in_the_qa_report_cli_and_review_page(synthetic_dir, tmp_path, capsys):
    from pubify.cli import main
    from pubify.review.server import ReviewApp

    pdf = synthetic_dir / "text_mixed.pdf"
    out = tmp_path / "b"
    assert convert(pdf, out, tables="native", epubcheck=False) == 2  # hints never change the result
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert schemas.errors("qa-report", qa) == [] and qa["preservation"]["checked"] is True
    assert set(qa["preservation"]["counts"]) == set(P.RULES) and "preserve" in qa["timings"]
    assert main(["check", str(out), "--pdf", str(pdf)]) == 0
    assert out.name in capsys.readouterr().err
    assert main(["check", str(out), "--pdf", str(pdf), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"] == qa["preservation"]["counts"]
    assert main(["check", str(out), "--pdf", str(synthetic_dir / "mixed.pdf")]) == 3
    # the review page gets the findings of the last build
    qa["preservation"]["findings"] = [{"rule": "preserve.text_missing", "page_index": 1, "message": "m", "count": 9, "bbox": [1, 2, 3, 4]}]
    (out / "qa-report.json").write_text(json.dumps(qa), encoding="utf-8")
    flags = ReviewApp(out, pdf).book()["flags"]
    assert flags == [{"page": 1, "rule": "preserve.text_missing", "message": "m", "bbox": [1, 2, 3, 4]}]


def test_code_that_lost_a_line_it_was_read_with_is_reported():
    """ADR-117: a rule that takes a line out of the code passes the page check (the block
    still holds the line as observed) and the round trip (the EPUB equals what the rule
    left). The block's own two texts are compared."""
    def code(bid, observed, logical, **content):
        return {"id": bid, "kind": "code", "provenance": {"transforms": []}, "source_spans": [{"page_index": 3, "bbox": [60, 100, 400, 200], "order": 0}],
                "content": {"observed_text": observed, "logical_text": logical, "annotations": [], **content}}

    ir = {"blocks": [
        code("whole", "1: SELECT\n2:   a \u2460\n", "SELECT\n  a\n", annotations=[{"kind": "line_number", "text": "1:", "line": 0}, {"kind": "line_number", "text": "2:", "line": 1},
                                                                           {"kind": "callout", "text": "\u2460", "line": 1}]),
        code("badged", " Kotlin\nval x = 1\n", "val x = 1\n", language="Kotlin"),  # the badge is shown as the label
        code("cut", "SELECT\n    customer_id\nFROM customers;\n", "    customer_id\nFROM customers;\n"),
        code("reviewed", "va1 x = l\n", "val x = 1\n", evidence_grade="logical_reviewed"),
    ]}
    found = P.code_dropped(ir)
    assert [(f["rule"], f["block_id"], f["count"], f["page_index"]) for f in found] == [("preserve.code_dropped", "cut", 6, 3)]
    assert "'SELECT'" in found[0]["message"]
