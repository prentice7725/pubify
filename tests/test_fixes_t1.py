"""Fixes for what the preservation checks found (TR-M3-FIX1, ADR-030)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from pubify import cleanup, figures
from pubify.convert import convert
from pubify.engines.native import extract
from pubify.qa import preservation as P

PROSE = "This paragraph is ordinary body text that fills the line of the page as prose does."


def _para(c, y, tag, n=3):
    c.setFont("Helvetica", 11)
    for k in range(n):
        c.drawString(60, y - 15 * k, f"{tag} {PROSE} ({k})")


def _icon(c, x, y, s=16):
    """Three small shapes close together: one drawn part of a diagram. ``s`` varies by
    page, so the check does not take the icons for an ornament repeated through the book."""
    c.rect(x, y, s, s)
    c.rect(x + s + 4, y, s, s)
    c.circle(x + s + 2, y + s + 10, 7)


# ----------------------------------------------------------------------------- cover


def make_cover_pdf(path: Path) -> None:
    """Page 0: a picture over most of the page and a subtitle line that ends without a
    full stop. Page 1: an author note. Page 2: body text."""
    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    img = Image.new("RGB", (200, 300))
    img.putdata([((x * 7) % 255, (y * 5) % 255, (x * y) % 255) for y in range(300) for x in range(200)])
    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    c.drawImage(ImageReader(img), 60, 250, 480, 520)
    c.setFont("Helvetica", 11)
    c.drawString(60, 200, "Building reliable services in an unreliable world and a subtitle that fills the line")
    c.showPage()
    c.setFont("Helvetica", 11)
    for k in range(4):
        c.drawString(60, 780 - 15 * k, f"AuthorNote the writer of this book has worked on systems for years and line {k} says so")
    c.showPage()
    _para(c, 780, "Body")
    c.showPage()
    c.save()


def test_cover_does_not_take_the_next_page_into_its_alt(tmp_path):
    pdf = tmp_path / "cover.pdf"
    make_cover_pdf(pdf)
    convert(pdf, tmp_path / "b", tables="native", stop_after_ir=True)
    ir = json.loads((tmp_path / "b" / "ir.json").read_text(encoding="utf-8"))
    cover = next(b for b in ir["blocks"] if "cover_page" in b["provenance"]["transforms"])
    assert "AuthorNote" not in cover["content"]["alt"]
    note = [b for b in ir["blocks"] if "AuthorNote" in b["content"].get("text", "")]
    assert note and all(b["source_spans"][0]["page_index"] == 1 for b in note)  # shown as text, starting on its own page
    assert not [f for f in P.check(ir, pdf)["findings"] if f["rule"] == "preserve.text_missing"]


def _drawn_first_page(path: Path, fills: list, words: int = 0) -> None:
    """Page 0: coloured fields (``fills``: grey level, x, y, width, height), a title and a
    byline set as text over them, and ``words`` lines of prose. Pages 1 and 2: body text."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    for grey, x, y, w, h in fills:
        c.setFillGray(grey)
        c.rect(x, y, w, h, stroke=0, fill=1)
    c.setFillGray(0.0)
    c.setFont("Helvetica-Bold", 30)
    c.drawString(60, 600, "Kubernetes in Practice")
    c.setFont("Helvetica", 12)
    c.drawString(60, 760, "A. Writer and B. Writer")
    for k in range(words):
        c.drawString(60, 540 - 15 * k, f"Line {k} {PROSE}")
    c.showPage()
    for tag in ("Second", "Third"):
        _para(c, 780, tag)
        c.showPage()
    c.save()


def test_a_cover_drawn_as_coloured_fields_is_one_picture(tmp_path):
    """ADR-119: a cover with no picture in it, two tinted fields under the whole page and
    the title set as text, was read as headings and paragraphs. The ground tells it."""
    from pubify import frontmatter

    def first_page(name, fills, words=0):
        pdf = tmp_path / f"{name}.pdf"
        _drawn_first_page(pdf, fills, words)
        convert(pdf, tmp_path / name, tables="native", stop_after_ir=True)
        ir = json.loads((tmp_path / name / "ir.json").read_text(encoding="utf-8"))
        return pdf, [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == 0 and b["kind"] != "page_artifact"]

    whole = [(0.3, 0, 300, 596, 542), (0.7, 0, 0, 596, 420)]  # two fields that overlap, as on the book's cover
    pdf, blocks = first_page("drawn", whole)
    assert frontmatter.drawn_ground(pdf, 0) == 1.0 and frontmatter.drawn_ground(pdf, 1) == 0.0
    assert [b["kind"] for b in blocks] == ["figure"] and "cover_page" in blocks[0]["provenance"]["transforms"]
    assert "Kubernetes in Practice" in blocks[0]["content"]["alt"] and "A. Writer" in blocks[0]["content"]["alt"]
    # what is no cover: a title page on paper (white is no ground), a band of colour over
    # a part of the page, a page of text on a tinted ground
    pdf, blocks = first_page("paper", [(1.0, 0, 0, 596, 842)])
    assert frontmatter.drawn_ground(pdf, 0) == 0.0 and all(b["kind"] != "figure" for b in blocks)
    pdf, blocks = first_page("band", [(0.3, 0, 560, 596, 282)])
    assert 0.2 < frontmatter.drawn_ground(pdf, 0) < 0.5 and not any("cover_page" in b["provenance"]["transforms"] for b in blocks)
    pdf, blocks = first_page("tinted-text", [(0.9, 0, 0, 596, 842)], words=12)
    assert frontmatter.drawn_ground(pdf, 0) == 1.0 and not any("cover_page" in b["provenance"]["transforms"] for b in blocks)


def test_text_in_a_tinted_box_is_written_as_an_aside(tmp_path):
    """ADR-122: a warning set on a grey field came out as one more paragraph. The box is
    read off the page; a title bar (one line on a band) and white paper are no boxes."""
    import zipfile

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "boxed.pdf"
    c = canvas.Canvas(str(pdf), pagesize=A4, invariant=1)
    _para(c, 780, "Before")
    c.setFillGray(0.9)
    c.rect(55, 615, 490, 60, stroke=0, fill=1)   # a note of three lines on a grey field
    c.rect(55, 480, 490, 24, stroke=0, fill=1)   # a title on a band: one line
    c.setFillGray(1.0)
    c.rect(55, 380, 490, 60, stroke=0, fill=1)   # white on white: nothing to see
    c.setFillGray(0.0)
    _para(c, 655, "WARNING")
    c.setFont("Helvetica-Bold", 13)
    c.drawString(60, 487, "A title set on a band of colour")
    _para(c, 420, "Plain")
    _para(c, 300, "After")
    c.showPage()
    c.save()
    out = tmp_path / "b"
    convert(pdf, out, tables="native", epubcheck=False)
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    boxed = [b for b in ir["blocks"] if b["content"].get("aside")]
    assert boxed and all(b["content"]["text"].startswith("WARNING") for b in boxed)
    assert {b["content"]["aside"] for b in boxed} == {"p0-a1"}
    with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
        body = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml") and "nav" not in n)
        css = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".css"))
    asides = re.findall(r'<aside class="boxed">(.*?)</aside>', body, re.S)
    assert len(asides) == 1 and "WARNING" in asides[0] and "Before" not in asides[0] and "After" not in asides[0]
    assert "A title set on a band" in body and "A title set on a band" not in asides[0] and "Plain" not in asides[0]
    assert "aside.boxed {" in css


# ----------------------------------------------------------------------------- running headers


def _blk(bid, kind, page, text, y, h=9.0):
    return {"id": bid, "kind": kind, "content": {"text": text}, "provenance": {"transforms": []},
            "source_spans": [{"page_index": page, "bbox": [60.0, y, 200.0, y + h]}]}


def _ir(blocks):
    pages = sorted({b["source_spans"][0]["page_index"] for b in blocks})
    return {"pages": [{"page_index": p, "canonical_width": 500.0, "canonical_height": 700.0} for p in pages], "blocks": blocks}


def test_header_without_a_digit_is_a_page_artifact():
    body = [_blk(f"b{p}", "paragraph", p, "A line of body text in the book.", 300, h=10.0) for p in range(40)]
    blocks = body + [
        _blk("t", "heading", 8, "Preface", 120, h=20.0),         # the real title, lower on its page
        _blk("r1", "heading", 9, "Preface", 58), _blk("r2", "heading", 11, "Preface", 58.3),  # the running header
        _blk("q1", "heading", 5, "Review questions", 58, h=22.0), _blk("q2", "heading", 7, "Review questions", 58, h=22.0),  # display type: chapter parts
        _blk("f1", "paragraph", 3, "Appendix", 58), _blk("f2", "paragraph", 30, "Appendix", 58),  # same text, far apart
        _blk("m", "paragraph", 12, "A note set at the top of one page only", 58),
    ]
    ir = _ir(blocks)
    n = cleanup.running_furniture(ir)
    kinds = {b["id"]: b["kind"] for b in ir["blocks"]}
    assert n == 2 and kinds["r1"] == kinds["r2"] == "page_artifact"
    assert kinds["t"] == "heading" and kinds["q1"] == kinds["q2"] == "heading"
    assert kinds["f1"] == kinds["f2"] == kinds["m"] == "paragraph"
    assert "running_furniture" in next(b for b in ir["blocks"] if b["id"] == "r1")["provenance"]["transforms"]


def test_header_with_a_digit_still_needs_three_pages():
    blocks = [_blk(f"h{p}", "paragraph", p, f"Chapter 2 Basics {p}", 30) for p in (1, 2)]
    ir = _ir(blocks + [_blk("x", "paragraph", 1, "body", 300)])
    assert cleanup.running_furniture(ir) == 0


# ----------------------------------------------------------------------------- diagrams


def make_diagram_pdf(path: Path) -> None:
    """Page 0: a diagram of two separate icons with labels beside them and a caption below.
    Page 1: no caption: an icon with two labels beside it, and one with a single label. Page 2: two icons with running text between them
    and a caption below. Page 3: an opener page, an icon and a title in display type."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4, invariant=1)
    _para(c, 780, "Above0")
    _icon(c, 120, 600)
    _icon(c, 330, 600)
    c.setFont("Helvetica", 8)
    c.drawString(170, 618, "Client app")   # each label on its own baseline: three separate lines
    c.drawString(380, 604, "Server pool")
    c.drawString(250, 640, "requests")
    c.setFont("Helvetica-Bold", 9)
    c.drawString(200, 570, "Figure 1-1 Request flow between the two sides")
    _para(c, 520, "Below0")
    c.showPage()
    _para(c, 780, "Above1")
    _icon(c, 120, 600)
    c.setFont("Helvetica", 8)
    c.drawString(170, 618, "Client app")   # beside the icon
    c.drawString(112, 586, "local cache")  # under it: two labels, two blocks
    _icon(c, 400, 600, s=19)               # a drawing with one label only: left as it is
    c.drawString(455, 610, "Lone label")
    _para(c, 520, "Below1")
    c.showPage()
    _para(c, 780, "Before")
    _icon(c, 70, 600, s=12)                  # two icons with body text set between them
    _icon(c, 470, 600, s=12)
    c.setFont("Helvetica", 11)
    c.drawString(120, 618, "Inside this stretch of running text sits between the two icons")
    c.drawString(120, 603, "Inside and it must stay text whatever is drawn at its sides")
    c.setFont("Helvetica", 8)
    c.drawString(66, 588, "Tip")
    c.setFont("Helvetica-Bold", 9)
    c.drawString(200, 560, "Figure 2-1 Icons beside text are not a diagram")
    _para(c, 500, "After")
    c.showPage()
    _icon(c, 280, 500, s=22)
    c.setFont("Helvetica-Bold", 42)          # display type on both sides of the icon
    c.drawString(60, 462, "Chapter 8")
    c.drawString(300, 556, "Near us")
    c.showPage()
    c.save()


@pytest.fixture(scope="module")
def diagram(tmp_path_factory):
    pdf = tmp_path_factory.mktemp("fix") / "diagram.pdf"
    make_diagram_pdf(pdf)
    ir = extract(pdf)["ir"]
    before = P.check(ir, pdf)
    made = figures.assemble(ir, pdf)
    return pdf, ir, before, made


def _on(ir, page):
    return [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == page]


def test_diagram_with_a_caption_becomes_one_figure(diagram):
    pdf, ir, before, _ = diagram
    assert [f for f in before["findings"] if f["rule"] == "preserve.graphic_uncovered" and f["page_index"] == 0]  # the defect
    page = _on(ir, 0)
    figs = [b for b in page if b["kind"] == "figure"]
    assert len(figs) == 1 and "diagram_assembled" in figs[0]["provenance"]["transforms"]
    box = figs[0]["source_spans"][0]["bbox"]
    assert box[0] < 125 and box[2] > 420  # both icons and both labels
    assert all(w in figs[0]["content"]["alt"] for w in ("Client app", "Server pool", "requests"))
    assert not [b for b in page if b["kind"] != "figure" and "Client app" in b["content"].get("text", "")]  # labels left the body
    cap = next(b for b in page if b["kind"] == "caption")
    assert cap["content"]["target_block_id"] == figs[0]["id"]
    assert [b["kind"] for b in page if b["kind"] != "page_artifact"] == ["paragraph", "figure", "caption", "paragraph"]


def test_diagram_without_a_caption_needs_two_labels(diagram):
    pdf, ir, _, made = diagram
    figs = [b for b in _on(ir, 1) if "diagram_assembled" in b["provenance"]["transforms"]]
    assert len(figs) == 1 and all(w in figs[0]["content"]["alt"] for w in ("Client app", "local cache"))
    assert not [b for b in _on(ir, 1) if b["kind"] != "figure" and "local cache" in b["content"].get("text", "")]
    assert [b for b in _on(ir, 1) if b["kind"] == "paragraph" and "Lone label" in b["content"]["text"]]  # one label is not enough
    assert made == 2
    after = P.check(ir, pdf)
    assert not [f for f in after["findings"] if f["rule"] == "preserve.graphic_uncovered" and f["page_index"] == 0]
    assert not [f for f in after["findings"] if f["rule"] == "preserve.text_missing"]  # the labels are in the pictures


def test_diagram_rule_leaves_text_boxes_and_opener_pages(diagram):
    pdf, ir, _, _ = diagram
    box_page = _on(ir, 2)
    assert any("Inside" in b["content"].get("text", "") for b in box_page if b["kind"] == "paragraph")  # body text stays text
    assert not [b for b in box_page if "diagram_assembled" in b["provenance"]["transforms"]]
    opener = _on(ir, 3)
    assert not [b for b in opener if "diagram_assembled" in b["provenance"]["transforms"]]
    assert any("Chapter 8" in b["content"].get("text", "") for b in opener)  # the title is still text
    assert any("Near us" in b["content"].get("text", "") for b in opener)


def test_diagram_count_is_reported(diagram, tmp_path):
    pdf = diagram[0]
    convert(pdf, tmp_path / "b", tables="native", epubcheck=False)
    qa = json.loads((tmp_path / "b" / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["cleanup"]["diagrams_assembled"] == 2 and "figures" in qa["timings"]
    assert qa["roundtrip"]["status"] == "PASS"


def _b(bid, kind, text, box):
    return {"id": bid, "kind": kind, "content": {"text": text}, "links": {}, "provenance": {"transforms": []},
            "source_spans": [{"page_index": 0, "bbox": list(box), "order": 0}]}


GEOM = {"page_index": 0, "canonical_width": 500.0, "canonical_height": 700.0}


def _assemble(blocks, groups):
    ir = {"blocks": list(blocks)}
    made = figures._page(ir, 0, list(blocks), groups, GEOM, body_h=11.0)
    return made, ir["blocks"]


def test_diagram_labels_are_small_type_only():
    """Two short texts beside a drawing join it; the same two in display type do not."""
    body = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    small = [_b("a", "paragraph", "Client", (150, 300, 190, 310)), _b("c", "paragraph", "Server", (150, 330, 190, 340))]
    made, out = _assemble([body] + small, [[100, 295, 145, 345]])
    assert made == 1 and [b["kind"] for b in out] == ["paragraph", "figure"] and out[1]["content"]["alt"] == "Client Server"
    big = [_b("a", "heading", "Chapter 8", (150, 280, 300, 320)), _b("c", "heading", "Near us", (150, 325, 300, 365))]
    made, out = _assemble([body] + big, [[100, 295, 145, 345]])
    assert made == 0 and [b["id"] for b in out] == ["p", "a", "c"]


def test_spread_labels_and_boxed_text_join_an_uncaptioned_diagram():
    """BK-B 33쪽 (caption above the drawing): labels far apart on one baseline read as one
    wide line ("kubectl  EKS  AWS IAM") and three lines stacked in a narrow box are the
    diagram's labels; a wide line of ordinary text is not (ADR-060)."""
    body = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    step = _b("s", "footnote", "3. 필요한 조작에 관한 인가", (246, 533, 322, 540))
    spread = _b("k", "footnote", "kubectl EKS AWS IAM", (59, 513, 408, 521))
    boxed = _b("r", "footnote", "RBAC (Role-Based Access Control)", (205, 545, 257, 578))
    made, out = _assemble([body, spread, step, boxed], [[194, 525, 269, 581]])
    assert made == 1 and [b["kind"] for b in out] == ["paragraph", "figure"]
    assert all(w in out[1]["content"]["alt"] for w in ("kubectl", "인가", "RBAC"))
    dense = _b("k", "footnote", "가나다라마바사아자차카타파하" * 2 + "가나다라마바사아자차카타파", (59, 513, 408, 521))  # 39 letters: ordinary text
    made, out = _assemble([body, dense, step, boxed], [[194, 525, 269, 581]])
    assert made == 1 and any(b["id"] == "k" for b in out) and "가나다" not in out[-1]["content"]["alt"]


def test_diagram_is_refused_when_body_text_lies_inside_it():
    """Above a caption, two drawings with running text between them are not one figure."""
    above = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    label = _b("l", "paragraph", "Tip", (70, 150, 90, 158))
    text = _b("t", "paragraph", "y" * 120, (120, 110, 400, 140))  # as tall as the drawings, beside them
    cap = {**_b("cap", "caption", "Figure 2-1 Icons beside text", (150, 170, 350, 180))}
    groups = [[60, 105, 100, 145], [410, 105, 450, 145]]
    made, out = _assemble([above, label, text, cap], groups)
    assert made == 0 and [b["id"] for b in out] == ["p", "l", "t", "cap"]
    made, out = _assemble([above, label, cap], groups)  # without the text between them it is a diagram
    assert made == 1 and out[1]["kind"] == "figure" and out[1]["source_spans"][0]["bbox"] == [60, 105, 450, 158]
    assert out[2]["content"]["target_block_id"] == out[1]["id"]


def _code(bid, text, box):
    b = _b(bid, "code", "", box)
    b["content"] = {"logical_text": text}
    return b


def _assemble_hidden(blocks, groups, hidden):
    ir = {"blocks": list(blocks)}
    made = figures._page(ir, 0, list(blocks), groups, GEOM, body_h=11.0, code_hidden=hidden)
    return made, ir["blocks"]


def test_labels_read_as_code_join_a_captioned_diagram():
    """Class boxes whose names were read as code (KO-GO 그림 2-1): with a figure
    caption under the drawing and the code sparse in it, they are the diagram's text."""
    above = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    parts = [_code("c1", "<<interface>>\nTurkeylike\n", (120, 110, 180, 130)), _code("c2", "DuckAdaptor\n", (300, 110, 360, 120)),
             _code("c3", "+fly()\n", (120, 250, 160, 258))]
    label = _b("l", "paragraph", "FlyWithWings", (200, 200, 260, 208))
    cap = _b("cap", "caption", "그림 2-1 시간이 흐르면서", (150, 320, 350, 330))
    made, out = _assemble_hidden([above] + parts + [label, cap], [[100, 100, 400, 300]], {0})
    assert made == 1 and [b["kind"] for b in out] == ["paragraph", "figure", "caption"]
    assert all(w in out[1]["content"]["alt"] for w in ("Turkeylike", "DuckAdaptor", "+fly()", "FlyWithWings"))
    assert out[2]["content"]["target_block_id"] == out[1]["id"]


def test_a_code_listing_stays_code_even_above_a_figure_caption():
    """A listing fills its box: code over most of the drawing is not a diagram's labels."""
    above = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    listing = _code("c", "func main() {\n  ...\n}\n", (100, 100, 400, 290))
    cap = _b("cap", "caption", "Figure 3 A listing in a frame", (150, 320, 350, 330))
    made, out = _assemble_hidden([above, listing, cap], [[100, 100, 400, 300]], {0})
    assert made == 0 and [b["kind"] for b in out] == ["paragraph", "code", "caption"]
    made, out = _assemble_hidden([above, listing], [[100, 100, 400, 300]], {0})  # no caption: left alone
    assert made == 0


def test_labels_read_as_page_furniture_join_a_captioned_diagram_but_not_page_numbers():
    """A diagram at the top of a page had its titles read as a running header (그림 7-1)."""
    tops = [_b("h1", "page_artifact", "수직적 확장", (110, 58, 160, 66)), _b("h2", "page_artifact", "수평적 확장", (220, 58, 270, 66))]
    folio = _b("n", "page_artifact", "261", (420, 690, 440, 698))
    cap = _b("cap", "caption", "그림 7-1 수직적 확장은 효과적인", (100, 160, 400, 170))
    made, out = _assemble_hidden(tops + [cap, folio], [[116, 77, 153, 152], [201, 82, 302, 140]], set())
    fig = next(b for b in out if b["kind"] == "figure")
    assert made == 1 and "수직적 확장" in fig["content"]["alt"] and "수평적 확장" in fig["content"]["alt"]
    assert fig["source_spans"][0]["bbox"][1] == 58 and any(b["id"] == "n" for b in out)


def test_a_captioned_drawing_without_labels_becomes_a_figure():
    """An uncovered drawing above its figure caption was dropped before; now it is kept."""
    above = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    cap = _b("cap", "caption", "Figure 4 Request and response", (150, 220, 350, 230))
    made, out = _assemble_hidden([above, cap], [[100, 100, 400, 200]], set())
    assert made == 1 and [b["kind"] for b in out] == ["paragraph", "figure", "caption"]


def test_a_short_label_stacked_over_lines_still_counts_as_a_label():
    """'다운스트림 / = 의존성' is short text over three lines beside the drawing (그림 없이)."""
    body = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    labels = [_b("a", "heading", "A B C", (165, 300, 260, 308)), _b("b", "paragraph", "업스트림", (165, 312, 200, 321)),
              _b("c", "paragraph", "다운스트림= “의존성”", (230, 312, 309, 344))]
    made, out = _assemble([body] + labels, [[163, 300, 311, 340]])
    assert made == 1 and [b["kind"] for b in out] == ["paragraph", "figure"]


def test_short_text_inside_a_drawn_box_joins_a_captioned_diagram():
    """Three stacked labels in one box were read as a footnote; inside the drawing they
    are its labels, so the whole diagram above the caption becomes one figure."""
    above = _b("p", "paragraph", "x" * 200, (60, 40, 440, 80))
    boxed = _b("f", "footnote", "프롬프트 변환 프롬프트 LLM 애플리케이션", (200, 110, 400, 170))
    labels = [_b("a", "paragraph", "엔지니어", (100, 205, 140, 213)), _b("b", "paragraph", "생성 결과", (300, 245, 340, 253))]
    cap = _b("cap", "caption", "그림 도메인 전문가가 참여하는", (150, 270, 350, 280))
    made, out = _assemble_hidden([above, boxed] + labels + [cap], [[190, 100, 410, 180], [90, 185, 410, 255]], set())
    assert made == 1 and [b["kind"] for b in out] == ["paragraph", "figure", "caption"]
    assert out[1]["source_spans"][0]["bbox"][1] <= 100 and "LLM 애플리케이션" in out[1]["content"]["alt"]


def test_an_address_column_between_drawn_cells_joins_the_diagram():
    """Memory cells drawn at the right, variable boxes at the left, the addresses read as
    code between them (KO-GO 그림 3-2): short code lines inside the drawing's
    extent are the diagram's too, so the figure is whole."""
    above = _b("p", "paragraph", "x" * 200, (60, 20, 440, 50))
    var_box, cells = [137, 90, 206, 111], [247, 71, 310, 231]
    blocks = [above, _b("t", "paragraph", "변수 주소 메모리", (153, 59, 286, 68)),
              _code("c1", "var a int = 10\n", (141, 98, 185, 103)),
              _code("addr", "0x0002\n0x0003\n0x0004\n", (211, 118, 239, 163)),
              _b("cap", "caption", "그림 3-2 구문 p := &a", (94, 241, 328, 249))]
    made, out = _assemble_hidden(blocks, [var_box, cells], set())
    assert made == 1
    assert [b["kind"] for b in out] == ["paragraph", "figure", "caption"]


def test_a_column_of_cells_is_a_drawing(tmp_path):
    """Memory slots stacked in one column are as wide as their group, as code-line bands
    are; each slot is boxy, not flat, so the column is a drawing to show (ADR-038)."""
    import io

    import pypdfium2 as pdfium
    from reportlab.lib.pagesizes import A5
    from reportlab.pdfgen import canvas

    from pubify.geometry import crop_box, user_to_canonical
    from pubify.qa import preservation

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A5, invariant=1)
    for i in range(6):
        c.roundRect(250, 450 - 21 * i, 50, 20, 4)
    c.showPage()
    c.save()
    pdf = tmp_path / "cells.pdf"
    pdf.write_bytes(buf.getvalue())
    doc = pdfium.PdfDocument(str(pdf))
    page = doc[0]
    w, h = page.get_size()
    geom = {"canonical_width": w, "canonical_height": h}
    found = preservation._graphics(page, 0, user_to_canonical(crop_box(page), 0), geom, [])
    doc.close()
    assert len(found) == 1


def test_a_region_takes_in_the_whole_panel_it_mostly_covers():
    """The right panel of KO-AGENTOPS 178쪽 was taken for a frame and left out of the
    drawing; the region, set by its label, cut it 11 pt short. It grows over the panel,
    but not over a shape whose growth would take in body text."""
    panel = [294, 479, 408, 536]
    region = figures._whole_shapes([99, 456, 397, 536], [panel], [], GEOM)
    assert region == [99, 456, 408, 536]
    body = _b("p", "paragraph", "본문", (400, 500, 480, 520))
    assert figures._whole_shapes([99, 456, 397, 536], [panel], [body], GEOM) == [99, 456, 397, 536]
    # coordinates finer than the rounding settle too (a loop that never ended)
    assert figures._whole_shapes([99, 456, 397, 536], [[294.123, 479.0, 408.127, 536.004]], [], GEOM) == [99, 456, 408.13, 536.0]


def test_marks_drawn_beside_a_figure_join_it_with_their_labels():
    """KO-SCENARIO 60쪽: circles "목 대 고 결" 12 pt left of the strips they mark."""
    from pubify import figures

    fig = _b("p0-d01", "figure", "", (127, 179, 398, 281))
    fig["content"] = {"asset_id": "p0-d01-img", "origin": "vector", "alt": "목적 대립"}
    labels = [_b(f"p0-b{k}", "paragraph", t, (102, 189 + 25 * k, 109, 196 + 25 * k)) for k, t in enumerate("목대고결")]
    body = _b("p0-b9", "paragraph", "아이는 용기를 내어 심부름을 마치고 집으로 돌아와 칭찬을 받았습니다.", (69, 324, 423, 355))
    ir = {"blocks": [fig] + labels + [body]}
    assert all(figures._beside(fig, b) for b in labels) and not figures._beside(fig, body)
    circles = [(95, 185 + 25 * k, 115, 200 + 25 * k) for k in range(4)]
    assert figures._side_parts(ir, fig, circles, ir["blocks"], 595 * 842)
    assert _box_of(fig)[0] == 95 and fig["content"]["alt"].endswith("목 대 고 결")
    assert [b["id"] for b in ir["blocks"]] == ["p0-d01", "p0-b9"]


def test_an_icon_in_a_note_beside_a_figure_is_not_a_part_of_the_figure():
    """ADR-150: a note is set in a narrow column beside a screenshot, with a small icon in its
    lines and at its bullet. The icons are the note's: the picture is not cut into its text."""
    from pubify import figures

    def page(note):
        fig = _b("p0-d01", "figure", "", (58, 164, 357, 374))
        fig["content"] = {"asset_id": "p0-d01-img", "origin": "mixed", "alt": ""}
        ir = {"blocks": [fig, _b("p0-b1", "paragraph", "●", (370, 167, 374, 172))] + ([note] if note else [])}
        icons = [(368, 219, 375, 227), (377, 164, 387, 174), (409, 180, 416, 188)]
        return figures._side_parts(ir, fig, icons, ir["blocks"], 537 * 731), _box_of(fig)

    note = _b("p0-b2", "paragraph", "노션은 블록으로 구성되어 있습니다. 각각의 줄 앞에 마우스를 가져다 대면 이 나올 겁니다.", (368, 180, 472, 214))
    assert page(note) == (False, [58, 164, 357, 374])
    grew, box = page(None)  # with no text there they are marks at the figure's side
    assert grew and box[2] == 416


def test_a_part_that_runs_into_another_figure_stays_out():
    from pubify import figures

    a = _b("p0-d01", "figure", "", (100, 100, 200, 200))
    a["content"] = {"asset_id": "a", "origin": "raster", "alt": ""}
    b = _b("p0-d02", "figure", "", (230, 100, 330, 200))
    b["content"] = {"asset_id": "b", "origin": "raster", "alt": ""}
    ir = {"blocks": [a, b]}
    assert not figures._side_parts(ir, a, [(205, 140, 235, 150)], ir["blocks"], 595 * 842)  # the arrow between them


def _box_of(b):
    return b["source_spans"][0]["bbox"]


# ----------------------------------------------------------------------------- ADR-123


def test_a_book_with_captions_over_its_figures_is_told_by_its_figures():
    def pair(n, cap_y, fig_y):
        cap = _b(f"c{n}", "caption", f"Figure 1-{n} A drawing", (60, cap_y, 300, cap_y + 9))
        cap["content"]["target_block_id"] = f"f{n}"
        cap["source_spans"][0]["page_index"] = n
        fig = _b(f"f{n}", "figure", "", (60, fig_y, 400, fig_y + 120))
        fig["source_spans"][0]["page_index"] = n
        return [cap, fig]

    over = [b for n in range(3) for b in pair(n, 100, 115)]
    under = [b for n in range(3) for b in pair(n, 240, 115)]
    assert figures.captions_above({"blocks": over})
    assert not figures.captions_above({"blocks": under})
    assert not figures.captions_above({"blocks": over[:4]})  # two figures say nothing of a book
    assert not figures.captions_above({"blocks": over + pair(3, 240, 115)})  # one in four the other way


def test_the_drawing_under_a_caption_set_over_it_is_one_figure(tmp_path, monkeypatch):
    """ADR-123: bars that never touch, a label in each and notes at their side, under the
    figure's caption. No figure was made and the labels came out as paragraphs."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "bars.pdf"
    c = canvas.Canvas(str(pdf), pagesize=A4, invariant=1)
    _para(c, 780, "Before")
    c.setFont("Helvetica-Bold", 9)
    c.drawString(60, 700, "Figure 1-2 Who looks after which layer")
    for k in range(5):
        c.setFillGray(0.6)
        c.rect(60, 660 - 28 * k, 185, 22, stroke=0, fill=1)
        c.setFillGray(0.0)
        c.setFont("Helvetica", 8)
        c.drawString(125, 667 - 28 * k, f"Layer {k}")
    for y0, y1 in ((660, 682), (548, 654)):               # a brace beside the bars each team keeps
        brace = c.beginPath()
        brace.moveTo(250, y1)
        brace.curveTo(262, y1, 250, (y0 + y1) / 2, 262, (y0 + y1) / 2)
        brace.curveTo(250, (y0 + y1) / 2, 262, y0, 250, y0)
        c.drawPath(brace, stroke=1, fill=0)
    c.drawString(268, 667, "Kept by the app team")       # on the first bar's baseline, far from its label
    c.drawString(268, 598, "Kept by the platform team")
    _para(c, 480, "After")
    c.showPage()
    c.save()

    ir = extract(pdf)["ir"]
    assert figures.under_captions(ir, pdf) == 0  # nothing says this book sets captions over figures
    monkeypatch.setattr(figures, "captions_above", lambda ir: True)
    # the engine shows a label that runs out of the drawing whole by itself (ADR-149), so the
    # notes at the braces may be in the figure already
    assert figures.under_captions(ir, pdf) in (0, 1)
    blocks = [b for b in ir["blocks"] if b["kind"] != "page_artifact"]
    figs = [b for b in blocks if b["kind"] == "figure"]
    assert len(figs) == 1
    x0, y0, x1, y1 = figs[0]["source_spans"][0]["bbox"]
    assert x0 <= 61 and x1 >= 355 and y1 - y0 >= 130            # the bars and the notes at their side
    for word in ("Layer 0", "Layer 4", "app team", "platform team"):
        assert word in figs[0]["content"]["alt"]
    texts = [b["content"].get("text", "") for b in blocks if b["kind"] != "figure"]
    assert not any("Layer" in t or "Kept by" in t for t in texts)
    assert any(t.startswith("Before") for t in texts) and any(t.startswith("After") for t in texts)
    caption = next(b for b in blocks if b["kind"] == "caption")
    assert caption["content"]["target_block_id"] == figs[0]["id"]
    assert blocks.index(caption) < blocks.index(figs[0])
    assert figures.under_captions(ir, pdf) == 0  # the figure is the whole drawing now


def test_a_title_page_that_is_mostly_picture_is_one_picture_of_the_page():
    """ADR-123: the art of a title page cut in two where the words stand, and the words
    after it, took three screens. The leaf is shown as the page."""
    from pubify import frontmatter

    def blk(bid, kind, page, box, text=""):
        key = "alt" if kind == "figure" else "text"
        return {"id": bid, "kind": kind, "content": {key: text}, "links": {},
                "provenance": {"engine": "native", "engine_version": "1", "transforms": []},
                "source_spans": [{"page_index": page, "bbox": list(box), "order": 0}]}

    def book(right_edge):
        blocks = [blk("a1", "paragraph", 0, (60, 300, 300, 312), "Half title"),
                  blk("t1", "figure", 1, (0, 0, 70, 700), ""), blk("t2", "figure", 1, (180, 0, right_edge, 700), "Kubernetes"),
                  blk("t3", "paragraph", 1, (60, 60, 170, 80), "A. Writer"),
                  blk("h1", "heading", 2, (60, 60, 300, 80), "Chapter 1"), blk("p1", "paragraph", 2, (60, 100, 440, 400), "Body " * 80)]
        return {"pages": [{"page_index": p, "canonical_width": 500.0, "canonical_height": 700.0} for p in range(3)], "blocks": blocks,
                "sections": [{"id": "sec-front", "block_ids": ["a1", "t1", "t2", "t3"]}, {"id": "sec-0001", "block_ids": ["h1", "p1"]}]}

    ir = book(500)
    assert frontmatter.picture_leaves(ir) == [1]
    assert [b["id"] for b in ir["blocks"]] == ["a1", "p1-leaf", "h1", "p1"]
    leaf = ir["blocks"][1]
    assert leaf["source_spans"][0]["bbox"] == [0.0, 0.0, 500.0, 700.0] and leaf["provenance"]["transforms"] == ["leaf_page"]
    assert leaf["content"]["alt"] == "Kubernetes A. Writer"
    assert ir["sections"][0]["block_ids"] == ["a1", "p1-leaf"]
    small = book(260)                                   # pictures under a quarter of the page: a leaf of words
    assert frontmatter.picture_leaves(small) == [] and len(small["blocks"]) == 6


# ------------------------------------------------- callout numbers, a listing over two pages (ADR-125)


def test_a_number_in_its_own_face_at_the_end_of_a_code_line_is_a_callout(tmp_path):
    """A digit printed over a disc at the right of the line is a mark of that line; a
    number of the code itself, in the code's face, stays."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "marks.pdf"
    c = canvas.Canvas(str(pdf), pagesize=A4)
    _para(c, 780, "Before")
    code = [("apiVersion: batch/v1beta1", "1"), ("kind: CronJob", "2"), ("metadata:", None), ("  name: batch-app", "3"),
            ("spec:", None), ("  replicas: 2", None), ("  retries:        10", "4")]
    for k, (text, mark) in enumerate(code):
        y = 700 - 14 * k
        c.setFont("Courier", 10)
        c.drawString(60, y, text)
        if mark:
            c.circle(403, y + 3, 5, fill=1)
            c.setFont("Helvetica-Bold", 8)
            c.drawString(401, y, mark)
    _para(c, 560, "After")
    c.save()
    blocks = extract(pdf)["ir"]["blocks"]
    listing = next(b for b in blocks if b["kind"] == "code")["content"]
    assert listing["logical_text"] == "".join(text + "\n" for text, _ in code)
    assert [(a["line"], a["text"]) for a in listing["annotations"] if a["kind"] == "callout"] == [(0, "1"), (1, "2"), (3, "3"), (6, "4")]


def _listing(bid, page, left, text):
    b = _blk(bid, "code", page, "", 100, 200)
    b["source_spans"][0]["bbox"][0] = left
    b["content"] = {"logical_text": text, "observed_text": text, "annotations": [], "leading_whitespace_signature": [],
                    "normalization_log": [{"op": "indent_from_geometry", "detail": f"cell width 5.00pt, left {left:.2f}pt", "line": None}]}
    return b


def test_the_rest_of_a_listing_keeps_its_depth_over_the_page_break():
    """Each part is laid out from its own leftmost glyph; the listings of a bound book
    begin at 70 on one side and at 100 on the other. A second part that begins at 150
    is ten cells deep."""
    others = [_listing(f"o{k}", page, left, "x\n") for k, (page, left) in enumerate([(10, 70.0), (12, 70.0), (14, 70.0), (16, 85.0), (11, 100.0), (13, 100.0), (15, 100.0)])]
    sides = cleanup._code_left({"blocks": others})
    assert sides == {0: 70.0, 1: 100.0}
    a, b = _listing("a", 2, 70.0, "spec:\n  env:\n"), _listing("b", 3, 150.0, "- name: X\n\n  value: 1\n")
    assert cleanup._carry_indent(sides, a, b) == 10
    assert b["content"]["logical_text"] == "          - name: X\n\n            value: 1\n" and a["content"]["logical_text"] == "spec:\n  env:\n"
    # both parts where listings begin, a side of the book that does not say, a part off the grid: as read
    assert cleanup._carry_indent(sides, _listing("a", 2, 70.0, "x\n"), _listing("b", 3, 100.0, "y\n")) == 0
    assert cleanup._carry_indent({0: 70.0}, _listing("a", 2, 70.0, "x\n"), _listing("b", 3, 150.0, "y\n")) == 0
    assert cleanup._carry_indent(sides, _listing("a", 2, 70.0, "x\n"), _listing("b", 3, 152.4, "y\n")) == 0
    # numbered lines set the left by their gutter: nothing to go by
    numbered = _listing("b", 3, 150.0, "y\n")
    numbered["content"]["normalization_log"].append({"op": "line_number_removed", "detail": "1 leading line numbers", "line": None})
    assert cleanup._carry_indent(sides, _listing("a", 2, 70.0, "x\n"), numbered) == 0
    # the first part is the deep one: it moves in
    a, b = _listing("a", 2, 80.0, "  deep\n"), _listing("b", 3, 100.0, "top\n")
    assert cleanup._carry_indent(sides, a, b) == -2 and a["content"]["logical_text"] == "    deep\n" and b["content"]["logical_text"] == "top\n"
    # too few listings on a side to say where they begin
    assert cleanup._code_left({"blocks": others[:2] + others[4:]}) == {1: 100.0}


# ------------------------------------------------- chapters of a book without bookmarks or a TOC (ADR-127)


def _opener(bid, page, text, x=83.0, y=98.0, kind="heading"):
    b = _blk(bid, kind, page, text, y, 11.0)
    b["source_spans"][0]["bbox"][0] = x
    return b


def test_headings_that_open_their_pages_at_the_same_place_are_the_chapters():
    from pubify import frontmatter
    from pubify.structure import build_sections

    blocks = [_blk("pic", "figure", 0, "", 70, 600), _blk("f1", "paragraph", 1, "A note before the story.", 80),
              _opener("c1", 2, "Chapter the first"), _blk("t1", "paragraph", 2, PROSE, 140),
              _blk("n", "page_artifact", 3, "12", 20), _opener("c2", 3, "Chapter the second", x=84.5, y=97.0), _blk("t2", "paragraph", 3, PROSE, 140),
              _opener("h", 4, "A heading lower on its page", y=75.0), _blk("t3", "paragraph", 4, PROSE, 140),
              _blk("t4", "paragraph", 5, PROSE, 80), _opener("mid", 5, "A heading inside the text"),
              _opener("c3", 6, "Afterword"), _blk("t5", "paragraph", 6, PROSE, 140)]
    ir = _ir(blocks)
    items = frontmatter.outline_from_openers(ir)
    assert [(it["title"], it["page_index"], it["level"]) for it in items] == [("Chapter the first", 2, 0), ("Chapter the second", 3, 0), ("Afterword", 6, 0)]
    sections = build_sections(ir, items)
    assert [(s["id"], s["block_ids"][0]) for s in sections] == [("sec-front", "pic"), ("sec-0001", "c1"), ("sec-0002", "c2"), ("sec-0003", "c3")]
    # two such headings say nothing about how the book is made
    assert frontmatter.outline_from_openers(_ir([b for b in blocks if b["id"] != "c3"])) == []
