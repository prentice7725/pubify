"""Chapter openers and what stands around a picture (ADR-104): a title in display type
over an ornament stays text, shapes that reach out of a picture are cut with it,
bookmarks that name the left page of a spread, and rules around listings that are no
table."""
from __future__ import annotations

import io

import pytest

from pubify.engines import hybrid, native
from pubify.structure import build_sections

reportlab = pytest.importorskip("reportlab")

BODY = ("The quick brown fox jumps over the lazy dog and keeps running along the river bank until the evening comes. " * 3).strip()


def _picture():
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    img = Image.new("RGB", (120, 90), (120, 120, 120))
    for x in range(0, 120, 7):  # not one flat colour: a picture, not a background
        for y in range(0, 90, 5):
            img.putpixel((x, y), (30 + x, 200 - y, 90))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return ImageReader(buf)


def _body(c, top, lines=14, left=100.0):
    from reportlab.lib.utils import simpleSplit

    c.setFont("Helvetica", 10.5)
    y = top
    for ln in simpleSplit((BODY + " ") * 4, "Helvetica", 10.5, 360)[:lines]:
        c.drawString(left, y, ln)
        y -= 14


def _opener_pdf(path, title_size=24.0):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=(519, 666))
    for _ in range(2):  # a page of plain text first, so the book has a body size
        _body(c, 600, lines=36)
        c.showPage()
    c.drawImage(_picture(), 405, 559, 114, 88)  # the ornament, top right
    c.setFont("Helvetica-Bold", title_size)
    c.drawString(300, 556, "Borrowed Time")  # over the lower edge of the picture
    _body(c, 400, lines=20)
    c.showPage()
    c.save()


def _blocks(res, page):
    return [b for b in res["ir"]["blocks"] if b["source_spans"][0]["page_index"] == page]


def test_a_title_in_display_type_over_an_ornament_stays_text(tmp_path):
    pdf = tmp_path / "opener.pdf"
    _opener_pdf(pdf)
    blocks = _blocks(native.extract(pdf), 2)
    figure = next(b for b in blocks if b["kind"] == "figure")
    assert figure["content"]["alt"] == "" and figure["content"].get("without_text") is True
    title = next(b for b in blocks if b["kind"] == "heading")
    assert title["content"]["text"] == "Borrowed Time"


def test_words_in_body_type_on_a_small_picture_are_still_its_label(tmp_path):
    pdf = tmp_path / "label.pdf"
    _opener_pdf(pdf, title_size=10.5)
    blocks = _blocks(native.extract(pdf), 2)
    figure = next(b for b in blocks if b["kind"] == "figure")
    assert not figure["content"].get("without_text")
    assert "Borrowed" in figure["content"]["alt"] or any("Borrowed" in b["content"].get("text", "") for b in blocks)


def _logo_pdf(path, logo=True):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=(519, 666))
    _body(c, 600, lines=36)
    c.showPage()
    c.drawImage(_picture(), 30, 160, 420, 300)
    if logo:  # a logo drawn as shapes, half on the picture and half beside it
        for k in range(8):
            c.rect(420 + 7 * k, 180 + (k % 2) * 4, 5, 9, stroke=0, fill=1)
    else:  # a rule that crosses the edge of the picture
        c.setLineWidth(0.8)
        c.line(300, 300, 500, 300)
    _body(c, 620, lines=6)
    c.showPage()
    c.save()


def test_shapes_that_reach_out_of_a_picture_are_cut_with_it(tmp_path):
    with_logo, with_rule = tmp_path / "logo.pdf", tmp_path / "rule.pdf"
    _logo_pdf(with_logo)
    _logo_pdf(with_rule, logo=False)
    box = next(b for b in _blocks(native.extract(with_logo), 1) if b["kind"] == "figure")["source_spans"][0]["bbox"]
    assert box[0] == pytest.approx(30, abs=1) and box[2] == pytest.approx(474, abs=2)  # the picture ends at 450, the logo at 474
    box = next(b for b in _blocks(native.extract(with_rule), 1) if b["kind"] == "figure")["source_spans"][0]["bbox"]
    assert box[2] == pytest.approx(450, abs=1)  # a rule is no part of the picture


def _block(i, page, kind, text):
    return {"id": f"p{page}-b{i:04d}", "kind": kind, "content": {"text": text}, "source_spans": [{"page_index": page, "bbox": [0, 0, 1, 1]}]}


def test_a_bookmark_of_the_left_page_starts_where_the_heading_is():
    blocks = [_block(1, 0, "paragraph", "the end of the chapter before"),
              _block(1, 1, "figure", ""), _block(2, 1, "heading", "Classes"), _block(3, 1, "heading", "3.1 Why classes"),
              _block(4, 1, "paragraph", "text"),
              _block(1, 2, "heading", "3.2 Objects"), _block(2, 2, "paragraph", "3.3 Later is named here in passing"),
              _block(1, 3, "heading", "3.3 Later")]
    ir = {"blocks": blocks, "pages": [{"page_index": p} for p in range(4)]}
    items = [{"level": 0, "title": "Chapter 3 Classes", "page_index": 0},   # the left page of the spread
             {"level": 1, "title": "3.1 Why classes", "page_index": 0},
             {"level": 1, "title": "3.2 Objects", "page_index": 2},        # on its own page: stays
             {"level": 1, "title": "3.3 Later", "page_index": 2}]          # its page names it in a paragraph: stays there
    secs = {s["title"]: s["block_ids"] for s in build_sections(ir, items)}
    assert secs[""] == ["p0-b0001"]  # the page before is not taken into the chapter
    assert secs["Chapter 3 Classes"] == ["p1-b0001", "p1-b0002"]  # from the ornament at the top of the page
    assert secs["3.1 Why classes"][0] == "p1-b0003" and secs["3.2 Objects"] == ["p2-b0001"]
    assert secs["3.3 Later"][0] == "p2-b0002"

    # a title that is worded otherwise starts with its first part, when that moved to the next page
    items[0]["title"] = "Part Three"
    secs = {s["title"]: s["block_ids"] for s in build_sections(ir, items)}
    assert secs["Part Three"] == ["p1-b0001", "p1-b0002"]
    # and where nothing says so, an entry starts at the top of its own page, as before
    secs = {s["title"]: s["block_ids"] for s in build_sections(ir, [{"level": 0, "title": "Somewhere Else", "page_index": 0}])}
    assert secs["Somewhere Else"][0] == "p0-b0001"


def _listing_pdf(path, code=True):
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=(519, 666))
    _body(c, 600, lines=36)
    c.showPage()
    _body(c, 620, lines=4)
    y = 540
    for _ in range(2):  # two listings, a rule over and under each
        c.setLineWidth(0.6)
        c.line(100, y + 12, 460, y + 12)
        c.setFont("Courier" if code else "Helvetica", 9)
        for k, text in enumerate(("fun main(args: Array<String>) {", "    val total = args.size + 1", "    println(total)", "}")):
            c.drawString(108, y - 11 * k, text if code else "Plain words set between two rules, line %d" % k)
        c.line(100, y - 40, 460, y - 40)
        y -= 110
    _body(c, 300, lines=10)
    c.showPage()
    c.save()


def test_the_rules_around_listings_do_not_send_the_page_to_the_table_reader(tmp_path):
    listing, prose = tmp_path / "listing.pdf", tmp_path / "prose.pdf"
    _listing_pdf(listing)
    _listing_pdf(prose, code=False)
    ir = native.extract(listing)["ir"]
    assert any(b["kind"] == "code" and b["source_spans"][0]["page_index"] == 1 for b in ir["blocks"])
    assert 1 not in hybrid.candidates(listing, ir)
    assert 1 in hybrid.candidates(prose, native.extract(prose)["ir"])  # four rules and no listing: looked at as before


def test_the_title_under_the_ornament_is_the_heading_of_its_chapter():
    from pubify.structure import heading_levels

    blocks = [_block(1, 0, "figure", ""), _block(2, 0, "page_artifact", "CHAPTER 3"), _block(3, 0, "heading", "Classes"),
              _block(4, 0, "heading", "A note"), _block(1, 1, "figure", ""), _block(2, 1, "heading", "Not the title")]
    ir = {"blocks": blocks, "pages": [{"page_index": 0}, {"page_index": 1}]}
    build_sections(ir, [{"level": 0, "title": "Chapter 3 Classes", "page_index": 0}, {"level": 0, "title": "Appendix", "page_index": 1}])
    levels = heading_levels(ir)
    assert levels["p0-b0003"] == 1 and levels["p0-b0004"] == 2
    assert levels["p1-b0002"] == 2  # a heading under a picture that does not name the section stays below it


def test_a_section_without_blocks_is_not_a_document_of_its_own():
    from pubify.structure import documents

    blocks = [_block(1, 0, "heading", "Preface"), _block(2, 0, "paragraph", "text"), _block(1, 1, "heading", "One"), _block(2, 1, "paragraph", "text")]
    ir = {"blocks": blocks, "pages": [{"page_index": 0}, {"page_index": 1}, {"page_index": 2}]}  # the last page is blank
    build_sections(ir, [{"level": 0, "title": "Cover", "page_index": 0}, {"level": 0, "title": "Preface", "page_index": 0},
                        {"level": 0, "title": "One", "page_index": 1}, {"level": 0, "title": "Colophon", "page_index": 2}])
    docs = documents(ir)
    assert [d["title"] for d in docs] == ["Preface", "One"] and all(d["block_ids"] for d in docs)
    assert [len(d["section_ids"]) for d in docs] == [2, 2]  # every section still belongs to a document


def test_a_paragraph_that_is_the_title_word_for_word_is_its_heading():
    """ADR-105: titles set in body type, and a bookmark that names the page after its heading."""
    blocks = [_block(1, 0, "paragraph", "About the Author"), _block(2, 0, "paragraph", "She writes."),
              _block(1, 1, "paragraph", "Preface"), _block(2, 1, "paragraph", "Preface readers skip this, a long sentence that only starts with the word."),
              _block(1, 2, "paragraph", "text"), _block(2, 2, "heading", "1.2 Earlier"), _block(3, 2, "paragraph", "text"),
              _block(1, 3, "code", "val x = 1")]
    ir = {"blocks": blocks, "pages": [{"page_index": p} for p in range(4)]}
    items = [{"level": 0, "title": "About the Author", "page_index": 0},
             {"level": 0, "title": "Preface", "page_index": 0},        # the left page of the spread
             {"level": 1, "title": "1.2 Earlier", "page_index": 3}]    # the page after its heading
    secs = {s["title"]: s["block_ids"] for s in build_sections(ir, items)}
    assert secs["About the Author"] == ["p0-b0001", "p0-b0002"] and secs["Preface"][0] == "p1-b0001"
    assert secs["1.2 Earlier"] == ["p2-b0002", "p2-b0003", "p3-b0001"]
    kinds = {b["id"]: b["kind"] for b in blocks}
    assert kinds["p0-b0001"] == "heading" and kinds["p1-b0001"] == "heading"
    assert kinds["p0-b0002"] == "paragraph" and kinds["p1-b0002"] == "paragraph"  # only the title line itself
