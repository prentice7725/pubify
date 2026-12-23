"""Native baseline engine (M0b REQ-03)."""
from __future__ import annotations

import pytest

from pubify import schemas
from pubify.engines.native import extract
from tests.fixtures.synthetic.make_fixtures import YAML_LINES
from tests.fixtures.synthetic_m0b.make_fixtures import CALLOUT_LINE, HERE as M0B, NUMBERED_SOURCE, PLAIN_SOURCE, ensure_fixtures


@pytest.fixture(scope="module")
def m0b_dir():
    ensure_fixtures(M0B)
    return M0B


def _codes(ir):
    return [b for b in ir["blocks"] if b["kind"] == "code"]


def test_ir_is_schema_valid_and_has_spans(synthetic_dir):
    out = extract(synthetic_dir / "text_mixed.pdf")
    assert schemas.errors("book-ir", out["ir"]) == []
    for b in out["ir"]["blocks"]:
        span = b["source_spans"][0]
        x0, y0, x1, y1 = span["bbox"]
        assert 0 <= x0 <= x1 <= 595.3 and 0 <= y0 <= y1 <= 841.9


def test_yaml_indentation_is_reconstructed(synthetic_dir):
    out = extract(synthetic_dir / "text_mixed.pdf", [0])
    codes = _codes(out["ir"])
    assert len(codes) == 1
    assert codes[0]["content"]["logical_text"] == "\n".join(YAML_LINES) + "\n"
    assert codes[0]["content"]["leading_whitespace_signature"] == [len(l) - len(l.lstrip()) for l in YAML_LINES]
    assert codes[0]["content"]["evidence_grade"] == "logical_unreviewed"


def test_ruled_table_cells(synthetic_dir):
    out = extract(synthetic_dir / "text_mixed.pdf", [1])
    tables = [b for b in out["ir"]["blocks"] if b["kind"] == "table"]
    assert len(tables) == 1
    t = tables[0]["content"]
    assert (t["n_rows"], t["n_cols"]) == (3, 3)
    texts = {(c["row"], c["col"]): c["text"] for c in t["cells"]}
    assert texts[(0, 0)] == "項目" and texts[(1, 0)] == "replicas" and texts[(2, 1)] == "web:1.0"


def test_vector_figure_and_caption_link(synthetic_dir):
    out = extract(synthetic_dir / "text_mixed.pdf", [2])
    figs = [b for b in out["ir"]["blocks"] if b["kind"] == "figure"]
    caps = [b for b in out["ir"]["blocks"] if b["kind"] == "caption"]
    assert len(figs) == 1 and figs[0]["content"]["origin"] == "vector"
    assert "Client" in figs[0]["content"]["alt"]
    assert caps and caps[0]["content"].get("target_block_id") == figs[0]["id"]


def test_line_numbers_and_callouts_are_separated(m0b_dir):
    out = extract(m0b_dir / "code_features.pdf")
    assert schemas.errors("book-ir", out["ir"]) == []
    codes = _codes(out["ir"])
    assert len(codes) == 2
    first = codes[0]["content"]
    assert first["logical_text"] == "\n".join(NUMBERED_SOURCE) + "\n"
    assert [a["text"] for a in first["annotations"] if a["kind"] == "line_number"] == [f"{i + 1}:" for i in range(len(NUMBERED_SOURCE))]
    assert {"kind": "callout", "text": "①", "line": CALLOUT_LINE} in first["annotations"]
    assert {e["op"] for e in first["normalization_log"]} >= {"line_number_removed", "callout_removed"}
    assert "1:" in first["observed_text"]  # the text layer view is kept untouched


def test_blank_lines_and_prose_boundary(m0b_dir):
    out = extract(m0b_dir / "code_features.pdf")
    codes = _codes(out["ir"])
    assert codes[1]["content"]["logical_text"] == "\n".join(PLAIN_SOURCE) + "\n"
    paras = " ".join(b["content"]["text"] for b in out["ir"]["blocks"] if b["kind"] == "paragraph")
    assert "본문입니다" in paras
    caption = next(b for b in out["ir"]["blocks"] if b["kind"] == "caption")
    assert caption["content"]["target_block_id"] == codes[1]["id"]


def test_every_char_is_assigned(synthetic_dir):
    for name in ("text_mixed.pdf", "mixed.pdf"):
        out = extract(synthetic_dir / name)
        assert not [i for i in out["issues"] if i["rule"] == "coverage.unassigned_chars"], name


def test_surrogate_pairs_are_combined(monkeypatch):
    from pubify.engines import native

    units = [0xD83D, 0xDE00, 0x41, 0xDC00]  # U+1F600 as a pair, 'A', a lone low surrogate
    monkeypatch.setattr(native.pdfium_c, "FPDFText_GetUnicode", lambda raw, i: units[i])
    assert native._decode_char(None, 0, 4) == ("\U0001F600", True)
    assert native._decode_char(None, 2, 4) == ("A", False)
    assert native._decode_char(None, 3, 4) == ("�", False)


def test_grid_unit_ignores_missing_space_glyphs():
    from pubify.engines.native import _grid_unit

    # "$i = $i" without space glyphs: advances of 1 and 2 cells (4.5pt / 9pt)
    assert _grid_unit([4.5, 9.0, 9.0, 4.5, 9.0, 9.0, 4.5]) == pytest.approx(4.5)
    assert _grid_unit([9.0]) is None


def test_grid_unit_is_not_the_width_of_narrow_punctuation():
    """A coding face whose "<", "," and ">" step 3.17pt and every other glyph 4.25pt: the
    cell is 4.25pt. Taken as 3.17pt, one space became two ("public  class")."""
    from pubify.engines.native import _grid_unit

    assert _grid_unit([4.25] * 24 + [3.17] * 3) == pytest.approx(4.25)
    assert _grid_unit([4.25] * 6 + [3.17] * 2 + [8.5] * 2) == pytest.approx(4.25)
    # "6 -> 2": steps of 2, 1 and 2 cells; the one-cell step alone does not show the cell,
    # and the two-cell steps are not it
    assert _grid_unit([8.5, 4.25, 8.5]) is None


def test_code_layouts(m0b_dir):
    from tests.fixtures.synthetic_m0b.make_fixtures import DOUBLE_SPACED, OUTPUT_LINES

    out = extract(m0b_dir / "code_layouts.pdf")
    codes = [b["content"]["logical_text"] for b in _codes(out["ir"])]
    assert 'echo "*";\n' in codes  # one short line inside a box drawn with four rules
    assert "\n".join(OUTPUT_LINES) + "\n" in codes  # "2, 2" is output, not a line number
    assert "\n".join(DOUBLE_SPACED) + "\n" in codes  # blank lines survive double spacing
    assert not [b for b in out["ir"]["blocks"] if b["kind"] in ("figure", "table")]  # box rules are not figures


def test_block_ids_do_not_depend_on_page_range(synthetic_dir):
    alone = {b["id"]: b["kind"] for b in extract(synthetic_dir / "text_mixed.pdf", [2])["ir"]["blocks"]}
    full = {b["id"]: b["kind"] for b in extract(synthetic_dir / "text_mixed.pdf")["ir"]["blocks"] if b["id"].startswith("p2-")}
    assert alone == full


def test_background_panel_is_not_a_figure(tmp_path):
    """A filled panel behind most of the page (calibre-style) must not swallow the text."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFillGray(0.97)
    c.rect(72, -200, 450, 1200, stroke=0, fill=1)  # clipped to the page: ~75 % of its area
    for k in range(8):  # thin rules make the panel a multi-path cluster
        c.setStrokeGray(0.8)
        c.line(80, 700 - k * 60, 500, 700 - k * 60)
    c.setFillGray(0)
    c.setFont("Helvetica", 11)
    for i in range(20):
        c.drawString(90, 780 - i * 30, f"Body line {i} of a page drawn on a background panel.")
    c.showPage()
    c.save()
    pdf = tmp_path / "panel.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    assert not [b for b in blocks if b["kind"] == "figure"]
    assert sum(1 for b in blocks if b["kind"] == "paragraph") >= 1


def test_command_box_and_box_label(m0b_dir):
    from tests.fixtures.synthetic_m0b.make_fixtures import COMMANDS, OUTPUT_LINES

    out = extract(m0b_dir / "code_boxes.pdf")
    codes = {b["id"]: b["content"]["logical_text"] for b in _codes(out["ir"])}
    assert "\n".join(COMMANDS) + "\n" in codes.values()  # proportional font between two rules
    assert "\n".join(OUTPUT_LINES) + "\n" in codes.values()  # the label is not a code line
    label = next(b for b in out["ir"]["blocks"] if b["kind"] == "caption" and b["content"]["text"] == "실행 결과")
    assert codes[label["content"]["target_block_id"]] == "\n".join(OUTPUT_LINES) + "\n"


def test_a_long_command_box_keeps_its_output_lines(tmp_path):
    """A command and its output between two rules, in a proportional font, taller than
    eight lines (AWSとTerraformで学ぶKubernetes): one code block, each output line on its
    own line, a line wrapped at the box edge joined again."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    lines = ["$ terraform apply", "An execution plan has been generated and is shown below.",
             "Resource actions are indicated with the following symbols:", "+ create", None,
             "Terraform will perform the following actions:", None, "...", None,
             "Do you want to perform these actions?", "Only 'yes' will be accepted to approve.", None,
             "Enter a value: yes", None,
             "module.eks.aws_iam_policy.cluster_elb_sl_role_creation[0]: Creating resources now and wai",
             "ting...", "Apply complete! Resources: 33 added, 0 changed, 0 destroyed."]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont("Helvetica", 10.5)
    c.drawString(80, 800, "Next, create the cluster with terraform apply and wait for it to finish.")
    right = 72 + stringWidth(lines[14], "Helvetica", 10) + 1  # the long line fills the box
    c.setLineWidth(1)
    c.line(70, 780, right, 780)
    y = 765
    c.setFont("Helvetica", 10)
    for ln in lines:
        if ln:
            c.drawString(72, y, ln)
        y -= 14
    c.line(70, y + 4, right, y + 4)
    c.setFont("Helvetica", 10.5)
    c.drawString(80, y - 20, "The cluster takes about ten minutes to create without any errors.")
    c.showPage()
    c.save()
    pdf = tmp_path / "apply.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    codes = [b for b in blocks if b["kind"] == "code"]
    assert len(codes) == 1 and not [b for b in blocks if b["kind"] == "heading"]
    text = codes[0]["content"]["logical_text"]
    assert text.splitlines()[:4] == lines[:4]
    assert "\nEnter a value: yes\n" in text and "Creating resources now and waiting...\n" in text
    assert "\n\nDo you want to perform these actions?\n" in text  # the blank line stays


def test_a_listing_and_the_prose_after_it_are_no_command_box(tmp_path):
    """Two far rules around a listing in Courier and prose in Helvetica (Pro Git 46쪽):
    the prose is no output of the command."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setLineWidth(1)
    c.line(60, 790, 530, 790)
    c.setFont("Courier", 10)
    c.drawString(64, 774, "$ git rm README.md")
    c.drawString(64, 760, "$ git add README")
    c.setFont("Helvetica", 10.5)
    for k in range(12):
        c.drawString(64, 730 - 15 * k, f"Git figures out that it is a rename implicitly, so line {k} of the prose goes on.")
    c.line(60, 530, 530, 530)
    c.showPage()
    c.save()
    pdf = tmp_path / "listing.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    assert not any("prose goes on" in b["content"].get("logical_text", "") for b in blocks if b["kind"] == "code")
    assert any("line 0 of the prose" in b["content"].get("text", "") for b in blocks)


def test_control_characters_become_replacement_chars(monkeypatch):
    from pubify.engines import native

    # U+0002 is pdfium's end-of-line hyphen mark (F-29); other controls are unmappable
    units = [0x41, 0x02, 0x0A, 0xFFFF, 0x03]
    monkeypatch.setattr(native.pdfium_c, "FPDFText_GetUnicode", lambda raw, i: units[i])
    assert [native._decode_char(None, i, 5)[0] for i in range(5)] == ["A", "-", "\n", "�", "�"]


def test_pixel_art_page_is_not_quadratic(tmp_path):
    """Thousands of small filled squares (pixel art) must not stall the strip search."""
    import io
    import time

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    for i in range(120):
        for j in range(100):
            c.setFillGray((i * j) % 7 / 7)
            c.rect(100 + i * 3, 300 + j * 3, 3, 3, stroke=0, fill=1)
    c.setFillGray(0)
    c.setFont("Helvetica", 11)
    c.drawString(90, 780, "A page with a picture drawn from small squares.")
    c.showPage()
    c.save()
    pdf = tmp_path / "pixels.pdf"
    pdf.write_bytes(buf.getvalue())
    t = time.time()
    extract(pdf)
    assert time.time() - t < 20


def test_font_name_classes():
    from pubify.engines.native import _BOLD_NAME, _MONO_NAME

    assert _MONO_NAME.search("Sarasa-Fixed-K-Regular") and _MONO_NAME.search("D2Coding")
    assert _MONO_NAME.search("NanumGothicCoding") and _MONO_NAME.search("NanumGothicCoding-Bold")  # ADR-060
    assert not _MONO_NAME.search("SpoqaHanSansNeo-Regular") and not _MONO_NAME.search("MaruBuriot-Light")
    assert _BOLD_NAME.search("SpoqaHanSansNeo-Bold") and _BOLD_NAME.search("HelveticaNeueLTPro-HvCn")
    assert not _BOLD_NAME.search("SpoqaHanSansNeo-Medium") and not _BOLD_NAME.search("NotoSansCJKkr-Regular")


def test_text_outside_the_crop_box_is_not_read(tmp_path):
    import io

    import pypdfium2 as pdfium
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(800, 600), invariant=1)
    c.setFont("Helvetica", 11)
    for i in range(10):
        c.drawString(40, 500 - i * 16, f"Visible body line {i} on the left half of the spread.")
        c.drawString(440, 300 - i * 16, f"Hidden line {i} beyond the crop box.")
    c.showPage()
    c.save()
    doc = pdfium.PdfDocument(buf.getvalue())
    doc[0].set_cropbox(0, 0, 400, 600)
    pdf = tmp_path / "spread.pdf"
    doc.save(str(pdf))
    blocks = extract(pdf)["ir"]["blocks"]
    read = " ".join(b["content"].get("text", "") for b in blocks if b["kind"] != "page_artifact")
    assert "Visible body line 3" in read and "Hidden" not in read


def test_margin_thumb_index_and_side_tab_are_not_read(tmp_path):
    """Upright glyphs stacked down the margin and text turned on its side are furniture."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont("Helvetica", 11)
    for i in range(20):
        c.drawString(60, 760 - i * 18, f"Body line {i} of the page set in the main text column.")
    for k, ch in enumerate("INDEX"):
        c.drawString(540, 700 - k * 9, ch)  # vertical writing, one glyph per line
    c.saveState()
    c.translate(20, 300)
    c.rotate(90)
    c.drawString(0, 0, "SIDE TAB 1984-1990")
    c.restoreState()
    c.showPage()
    c.save()
    pdf = tmp_path / "tab.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    read = " ".join(b["content"].get("text", "") for b in blocks if b["kind"] != "page_artifact")
    assert "Body line 7" in read and "SIDE" not in read and "INDEX" not in read.replace(" ", "")
    assert not [b for b in blocks if b["kind"] == "paragraph" and len(b["content"]["text"].strip()) <= 2]


def test_ingredient_columns_and_step_caption_under_a_photo(tmp_path):
    """Lines broken by hand, one item to a line, stay one item to a line, even in columns
    side by side at the top of the page; a step caption that starts inside the frame of
    its photo is text, not a label of the photo."""
    import io

    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    columns = [("Ingredients", ["Squid legs from 1", "Mushrooms 1/4 pack", "Green pepper 1/2", "Egg 1", "Flour 1/4 cup"]),
               ("Sauce", ["Ketchup 3", "Chili sauce 1", "Mustard 1"]),
               ("Swap", ["Beef > Ham", "Pepper > Broccoli"])]
    for k, (head, items) in enumerate(columns):
        x = 60 + 140 * k
        c.setFont("Helvetica-Bold", 8)
        c.drawString(x, 770, head)
        c.setFont("Helvetica", 8)
        for i, item in enumerate(items):
            c.drawString(x, 759 - 11 * i, item)
    # a label, one short value, the next label: both labels are sub-headings
    for i, (font, t) in enumerate([("Helvetica-Bold", "Swap"), ("Helvetica", "Chive"), ("Helvetica-Bold", "Tip"),
                                   ("Helvetica", "Strain the paste.")]):
        c.setFont(font, 8)
        c.drawString(480, 700 - 11 * i, t)
    c.drawImage(ImageReader(Image.new("RGB", (300, 200), (200, 120, 60))), 60, 300, 300, 200)
    c.setFont("Helvetica", 10)
    for i, t in enumerate(["1 Cut the squid legs into", "small pieces and drain the", "water well."]):
        c.drawString(70, 310 - 13 * i, t)  # the first line sits in the bottom of the photo frame
    for i in range(12):
        c.drawString(60, 260 - 14 * i, f"Body line {i:02d} of the page set in the main text column here.")
    c.showPage()
    c.save()
    pdf = tmp_path / "recipe.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    texts = [b["content"].get("text", "").strip() for b in blocks if b["kind"] in ("paragraph", "heading")]
    for item in ("Squid legs from 1", "Mushrooms 1/4 pack", "Egg 1", "Ketchup 3", "Chili sauce 1", "Mustard 1",
                 "Beef > Ham", "Pepper > Broccoli", "Chive"):
        assert item in texts
    heads = [b["content"]["text"].strip() for b in blocks if b["kind"] == "heading"]
    assert "Swap" in heads and "Tip" in heads
    assert "Ingredients" in texts and "Sauce" in texts
    figures = [b for b in blocks if b["kind"] == "figure"]
    assert figures and all("squid" not in f["content"]["alt"] for f in figures)
    assert any(t.startswith("1 Cut the squid legs into small pieces") for t in texts)
    # columns side by side are read one column at a time, each under its heading
    order = [texts.index(t) for t in ("Ingredients", "Squid legs from 1", "Flour 1/4 cup", "Sauce", "Ketchup 3", "Mustard 1")]
    assert order == sorted(order)


def test_photo_top_moves_below_the_white_margin_over_another_photo():
    """A strip of the photo behind, then white, then the picture: the top goes under the
    white band (F-32); without such a band the box is kept."""
    from PIL import Image, ImageDraw

    from pubify.engines.native import _below_white_band

    img = Image.new("L", (200, 400), 255)
    d = ImageDraw.Draw(img)
    d.rectangle((0, 100, 199, 109), fill=90)  # strip of the photo behind (y 100-109)
    d.rectangle((0, 120, 199, 299), fill=60)  # the picture itself from y 120
    crop = (0, 0, 100, 200)  # page in PDF points, rendered at scale 2
    top = _below_white_band(img, crop, (0, 50, 100, 150), scale=2)
    assert top == 200 - 120 / 2
    plain = Image.new("L", (200, 400), 60)
    assert _below_white_band(plain, crop, (0, 50, 100, 150), scale=2) is None


def test_code_comments_in_a_cjk_face_stay_in_the_listing(tmp_path):
    """Comment lines set in a Japanese face, a comment wrapped to column 0 (its first
    line a third of a cell off the grid), "}" alone and a short assignment stay in the
    code block, without spaces between full-width glyphs (O-12)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HeiseiMin-W3"))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont("Helvetica", 11)
    for i in range(6):
        c.drawString(60, 790 - 15 * i, f"Body text line {i} that explains the listing below in plain words.")
    x, cw, y = 100, 6.0, 680  # Courier 10pt: 6pt cells
    listing = [
        ("Courier", 0, 'resource "aws_security_group_rule" "egress" {'),
        ("HeiseiMin-W3", 2, "# 出て行く通信の設定"),
        ("Courier", 2, 'type              = "egress"'),
        ("HeiseiMin-W3", 2.33, "# この規則で外へ出る通信を許可するかをここで定"),
        ("HeiseiMin-W3", 0, "義"),
        ("Courier", 2, "to_port = 0"),
        ("Courier", 0, "}"),
    ]
    for k, (font, col, text) in enumerate(listing):
        c.setFont(font, 10)
        c.drawString(x + col * cw, y - 20 * k, text)
    c.setFont("Helvetica", 11)
    c.drawString(60, 500, "The rule above lets every packet out of the subnet.")
    c.showPage()
    c.save()
    pdf = tmp_path / "tf.pdf"
    pdf.write_bytes(buf.getvalue())
    # The Japanese face is not embedded: the reader draws it with a font of the machine,
    # and the glyph boxes the rules go by are that font's. Where another font stands in
    # (a bare server) the boxes are not the ones this test's numbers were made for.
    import ctypes

    import pypdfium2 as pdfium
    import pypdfium2.raw as raw_c

    doc = pdfium.PdfDocument(pdf)
    text_page = doc[0].get_textpage()
    page = text_page.raw
    widths = {}
    for i in range(raw_c.FPDFText_CountChars(page)):
        ch = chr(raw_c.FPDFText_GetUnicode(page, i))
        if ch in "出義#":
            l, r, b, t = (ctypes.c_double() for _ in range(4))
            raw_c.FPDFText_GetCharBox(page, i, l, r, b, t)
            widths[ch] = (round(r.value - l.value, 1), round(t.value - b.value, 1))
    text_page.close()
    doc.close()
    measured = {"出": (8.1, 9.0), "義": (9.3, 9.2), "#": (4.3, 7.9)}  # with the font the test's numbers were made for
    if any(ch not in widths or max(abs(a - b) for a, b in zip(widths[ch], measured[ch])) > 0.3 for ch in measured):
        pytest.skip(f"another font stands in here for the face that is not embedded: glyph boxes {widths}")
    blocks = extract(pdf)["ir"]["blocks"]
    codes = [b["content"]["logical_text"] for b in blocks if b["kind"] == "code"]
    assert len(codes) == 1, codes
    assert codes[0].splitlines() == [
        'resource "aws_security_group_rule" "egress" {',
        "  # 出て行く通信の設定",
        '  type              = "egress"',
        "  # この規則で外へ出る通信を許可するかをここで定",
        "義",
        "  to_port = 0",
        "}",
    ]
    assert not [b for b in blocks if b["kind"] == "paragraph" and b["content"]["text"].strip() in ("}", "義")]


def _boxed_pages_pdf(tmp_path):
    """Three pages: a framed column of small print low on the page, a paragraph with
    marker highlights under some words, and a two-column table drawn as paths."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    words = "plain words that run across the whole measure of the column"

    def body(top, n):
        c.setFillGray(0)
        c.setFont("Helvetica", 11)
        for i in range(n):
            c.drawString(60, top - 16 * i, f"Body line {i} with {words} here.")

    # 1: a column box (frame, label tab, title rule) holding running text in 9 pt
    body(790, 18)
    c.setStrokeGray(0.3)
    c.rect(70, 120, 450, 230, stroke=1, fill=0)
    c.setFillGray(0.2)
    c.rect(80, 335, 50, 12, stroke=0, fill=1)
    c.line(90, 300, 300, 300)
    c.setFillGray(0)
    c.setFont("Helvetica", 9)
    c.drawString(90, 310, "Column title set apart")
    for i in range(8):
        c.drawString(90, 280 - 18 * i, f"Aside line {i}: {words} and a little more text.")
    c.showPage()

    # 2: highlight bars behind words in a paragraph
    body(790, 30)
    c.setFillColorRGB(1, 0.9, 0.4)
    for k in range(6):
        y = 790 - 16 * (8 + k)
        c.rect(150 + 20 * (k % 3), y - 3, 140, 13, stroke=0, fill=1)
    body(790 - 16 * 8, 6)
    c.showPage()

    # 3: a two-column table, its rules drawn one piece per cell
    body(790, 6)
    c.setStrokeGray(0.3)
    c.setFillGray(0.9)
    c.rect(70, 450, 90, 200, stroke=0, fill=1)
    for r in range(6):
        y = 650 - 40 * r
        c.line(70, y, 160, y)
        c.line(160, y, 520, y)
    c.line(160, 450, 160, 650)
    c.setFillGray(0)
    c.setFont("Helvetica", 11)
    for r in range(5):
        c.drawString(75, 625 - 40 * r, f"Term {r}")
        c.drawString(165, 625 - 40 * r, f"Description {r} with {words} in it.")
    c.showPage()
    c.save()
    pdf = tmp_path / "boxes.pdf"
    pdf.write_bytes(buf.getvalue())
    return pdf


def test_framed_text_and_highlights_are_not_figures(tmp_path):
    """A box around running text (a column, a memo) and marker highlights under words
    are decoration: the text stays text, and the column's small print low on the page
    is not a footnote. A table drawn as paths still is a picture (O-13)."""
    pdf = _boxed_pages_pdf(tmp_path)
    blocks = extract(pdf)["ir"]["blocks"]

    def on(p, kind):
        return [b for b in blocks if b["source_spans"][0]["page_index"] == p and b["kind"] == kind]

    assert not on(0, "figure") and not on(0, "footnote")
    aside = " ".join(b["content"].get("text", "") for b in on(0, "paragraph"))
    assert "Aside line 0" in aside and "Aside line 7" in aside
    assert not on(1, "figure")
    assert len(on(2, "figure")) == 1


def test_baseline_glosses_and_hangul_latin_line_joins(tmp_path):
    """A smaller Latin run printed straight after a Hangul word on its baseline is a
    gloss in parentheses, with a raised note number kept outside; Latin at the Hangul
    size stays as printed. A Korean line followed by a same-size Latin word gets a
    space where the lines are joined (REQ-01, REQ-02 of TR-M1B-GLOSS)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    ko = "HYSMyeongJo-Medium"
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)

    def run(x, y, parts):
        for text, font, size, rise in parts:
            c.setFont(font, size)
            c.drawString(x, y + rise, text)
            x += pdfmetrics.stringWidth(text, font, size)

    for i in range(10):  # body text sets the reference size
        run(60, 800 - 16 * i, [(f"본문 줄 {i}번은 이 쪽의 기준 크기를 정하는 평범한 한국어 문장입니다.", ko, 11, 0)])
    # Latin is set in the same face so sizes compare as printed (native measures the
    # loose glyph box, whose height differs between faces)
    run(60, 600, [("화가 라파엘로", ko, 11, 0), ("Raffaello Sanzio", ko, 8.5, 0), ("의 그림과 고도", ko, 11, 0),
                  ("Godot", ko, 8.5, 0), ("1", ko, 6, 4), ("는 엔진이고 결과는", ko, 11, 0),
                  ("PHP", ko, 11, 0), ("로 나온다.", ko, 11, 0)])
    run(60, 560, [("이 문단의 첫 줄은 한국어 낱말로 끝나고 다음 줄은 같은 크기의 영어로 시작하는 먼저", ko, 11, 0)])
    run(60, 544, [("OUN", ko, 11, 0), ("이라는 조직 이름으로 이어지는 둘째 줄입니다.", ko, 11, 0)])
    c.showPage()
    c.save()
    pdf = tmp_path / "gloss.pdf"
    pdf.write_bytes(buf.getvalue())
    text = " ".join(b["content"].get("text", "") for b in extract(pdf)["ir"]["blocks"])
    assert "라파엘로(Raffaello Sanzio)의" in text
    assert "고도(Godot)1는" in text
    assert "결과는PHP로" in text  # same size as the Hangul: as printed
    assert "먼저 OUN이라는" in text


def _card_page(tmp_path, background) -> "Path":
    """A rating card: title, four short star rows and three long lines of prose, set
    over a page-sized picture (REQ-01 of TR-M1B-SCP)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(background), 40, 40, 515, 760)
    c.setFont("HYSMyeongJo-Medium", 20)
    c.drawString(80, 740, "트롤")
    c.setFont("HYSMyeongJo-Medium", 11)
    for k, label in enumerate(["신체능력", "특이능력", "인간적대", "위험성"]):
        c.drawString(80, 700 - 18 * k, label)
        c.drawString(180, 700 - 18 * k, "★★★☆☆")
    for k in range(3):
        c.drawString(80, 560 - 18 * k, f"트롤하면 어떤 모습이 생각나는지 묻는 카드의 긴 본문 줄 {k}번이 여기에 이어진다.")
    c.showPage()
    c.save()
    pdf = tmp_path / "card.pdf"
    pdf.write_bytes(buf.getvalue())
    return pdf


def _split_box_pdf(tmp_path):
    """Three pages: a command box cut by the end of page 1 and ended at the top of
    page 2, then a heading over a rule at the top of page 3 after a page of prose."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    prose = "Kubernetes scales the pods of a deployment when the load on them grows over time."
    out = ["NAME READY STATUS RESTARTS AGE"] + [f"front-end-6f5fc69d6-{k:02d} 1/1 Running 0 2m31s" for k in range(14)]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setLineWidth(1)
    c.setFont("Helvetica", 10.5)
    for k in range(12):
        c.drawString(72, 800 - 15 * k, prose)
    c.line(70, 300, 525, 300)
    c.setFont("Helvetica", 9)
    for k, ln in enumerate(["$ kubectl get pods -n sock-shop"] + out[:15]):
        c.drawString(72, 285 - 13 * k, ln)
    c.showPage()
    c.setFont("Helvetica", 9)
    for k in range(4):
        c.drawString(72, 800 - 13 * k, f"front-end-6f5fc69d6-x{k} 1/1 Running 0 4m34s")
    c.line(70, 745, 525, 745)
    c.setFont("Helvetica", 10.5)
    for k in range(12):
        c.drawString(72, 720 - 15 * k, prose)
    c.showPage()
    c.setFont("Helvetica-Bold", 20)
    c.drawString(72, 720, "Scaling the nodes")
    c.line(70, 705, 525, 705)
    c.setFont("Helvetica", 10.5)
    for k in range(12):
        c.drawString(72, 680 - 15 * k, prose)
    c.showPage()
    c.save()
    pdf = tmp_path / "split.pdf"
    pdf.write_bytes(buf.getvalue())
    return pdf


def test_a_command_box_cut_by_the_page_end_is_one_block(tmp_path):
    """ADR-071: the box opened under the last rule of page 1 and closed by the first
    rule of page 2 (AWSとTerraformで学ぶKubernetes 67·110·161쪽) is one code block."""
    from pubify import cleanup

    pdf = _split_box_pdf(tmp_path)
    ir = extract(pdf)["ir"]
    assert cleanup.join_code_across_pages(ir) == 1
    codes = [b for b in ir["blocks"] if b["kind"] == "code"]
    assert len(codes) == 1 and [s["page_index"] for s in codes[0]["source_spans"]] == [0, 1]
    text = codes[0]["content"]["logical_text"].splitlines()
    assert text[0] == "$ kubectl get pods -n sock-shop" and len(text) == 20
    assert text[-1] == "front-end-6f5fc69d6-x3 1/1 Running 0 4m34s"
    # each part is read alike when its page is extracted alone
    top = [b for b in extract(pdf, pages=[1])["ir"]["blocks"] if b["kind"] == "code"]
    assert len(top) == 1 and top[0]["content"]["logical_text"].startswith("front-end-6f5fc69d6-x0")
    # a heading over a rule at the top of a page is no part of a box
    page3 = extract(pdf, pages=[2])["ir"]["blocks"]
    assert [b["kind"] for b in page3][0] == "heading" and not [b for b in page3 if b["kind"] == "code"]


def test_an_appendix_opener_reads_label_letter_and_title(tmp_path):
    """ADR-073: "APPENDIX", a giant "B" across the title and a two-line title read as
    one heading in that order, spaced (KO-TERRAFORM, page 356)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont("Helvetica", 15.7)
    c.drawString(57, 530, "APPENDIX")
    c.setFont("Times-Roman", 165)
    c.drawString(130, 521, "B")
    c.setFont("Helvetica", 32.7)
    c.drawString(59, 484, "How does a team")
    c.drawString(57, 451, "work on one state?")
    c.setFont("Helvetica", 11)
    for k in range(10):
        c.drawString(57, 400 - 15 * k, "When several people share one project and one environment, they share its state.")
    c.showPage()
    c.save()
    pdf = tmp_path / "opener.pdf"
    pdf.write_bytes(buf.getvalue())
    heads = [b["content"]["text"] for b in extract(pdf)["ir"]["blocks"] if b["kind"] == "heading"]
    assert heads[0] == "APPENDIX B How does a team work on one state?"


def test_a_rectangle_the_height_of_the_page_is_no_code_box(tmp_path):
    """ADR-072: a page background from the bottom edge to the top edge is no container:
    the prose under the listing box drawn on it stays prose (AWSとTerraformで学ぶ
    Kubernetes 80쪽)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFillGray(0.97)
    c.rect(60, 0, 475, 842, stroke=0, fill=1)
    c.setFillGray(0.9)
    c.rect(66, 740, 463, 102, stroke=0, fill=1)
    c.setFillGray(0)
    c.setFont("Courier", 10)
    for k, ln in enumerate(["        args: [\"s3\", \"ls\"]", "      restartPolicy: Never", "  backoffLimit: 0"]):
        c.drawString(72, 820 - 14 * k, ln)
    c.setFont("Helvetica", 10.5)
    for k, ln in enumerate(["spec.serviceAccountName names the service account of the pod.",
                            "With it, the pod may list the S3 buckets of the account.", "Nothing else is needed."]):
        c.drawString(72, 700 - 15 * k, ln)
    c.showPage()
    c.save()
    pdf = tmp_path / "background.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    codes = [b for b in blocks if b["kind"] == "code"]
    assert len(codes) == 1 and "restartPolicy" in codes[0]["content"]["logical_text"]
    assert "Nothing else" not in codes[0]["content"]["logical_text"]
    assert any(b["kind"] == "paragraph" and "service account" in b["content"]["text"] for b in blocks)


def test_a_page_background_cut_into_strips_is_no_figure(tmp_path):
    """A page background set as nine bands stacked edge to edge (a light header band, then
    white) under a page of prose is the background, not nine figures (KO-AISEC)."""
    import io

    from PIL import Image
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    from pubify import tiers

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    w, h = A4
    band = h / 9
    for k in range(9):
        img = Image.new("RGB", (100, 20), (220, 232, 245) if k == 8 else (255, 255, 255))
        c.drawImage(ImageReader(img), 0, k * band, w, band)
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(20):
        c.drawString(60, 720 - 18 * k, f"공격 대상이 되는 모델의 사전 지식에 따라 분류하는 본문의 긴 줄 {k}번입니다.")
    c.showPage()
    c.save()
    pdf = tmp_path / "bands.pdf"
    pdf.write_bytes(buf.getvalue())
    ir = extract(pdf)["ir"]
    assert not [b for b in ir["blocks"] if b["kind"] == "figure"]
    assert any("긴 줄 0번" in b["content"].get("text", "") for b in ir["blocks"])
    assert tiers.features(ir)["figure_area_share"] == 0


def test_plain_card_background_is_not_a_figure_but_a_photo_is(tmp_path):
    """Short star rows outnumber the prose lines, but the prose holds most characters:
    over a plain texture the text is read, over a photo the picture stays (TR-M1B-SCP)."""
    import random

    from PIL import Image

    plain = Image.new("RGB", (200, 300), (236, 224, 196))
    # a photo has large light and dark areas (noise would average out in the thumbnail)
    rng = random.Random(7)
    photo = Image.new("RGB", (200, 300))
    photo.putdata([(v, v // 2, 255 - v) for y in range(300) for x in range(200)
                   for v in [((x // 40 + y // 50) % 2) * 200 + rng.randrange(40)]])

    blocks = extract(_card_page(tmp_path, plain))["ir"]["blocks"]
    assert not [b for b in blocks if b["kind"] == "figure"]
    assert any("긴 본문 줄 0번" in b["content"].get("text", "") for b in blocks)

    blocks = extract(_card_page(tmp_path, photo))["ir"]["blocks"]
    assert [b for b in blocks if b["kind"] == "figure"]

    # TR-M1B-PHOTOTEXT: over the photo the text is read too, and the picture is marked to be
    # cut without it; a photo with only a few short labels keeps them as its labels
    fig = next(b for b in blocks if b["kind"] == "figure")
    assert fig["content"].get("without_text") is True and fig["content"]["alt"] == ""
    assert any("긴 본문 줄 0번" in b["content"].get("text", "") for b in blocks)
    assert schemas.errors("book-ir", extract(_card_page(tmp_path, photo))["ir"]) == []

    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(photo), 40, 40, 515, 760)
    c.setFont("Helvetica", 9)
    for k, label in enumerate(["Lid", "Pot", "Handle", "Base", "Rim", "Vent"]):
        c.drawString(100 + 60 * k, 400, label)
    c.showPage()
    c.save()
    labelled = tmp_path / "labelled.pdf"
    labelled.write_bytes(buf.getvalue())
    fig = next(b for b in extract(labelled)["ir"]["blocks"] if b["kind"] == "figure")
    assert "without_text" not in fig["content"] and "Lid" in fig["content"]["alt"]


def test_aside_box_titles_and_unnumbered_captions_stand_alone(tmp_path, monkeypatch):
    """A short title over smaller box text is a heading, not the start of the box's
    paragraph; a full-width body line or a contents row ending in a page number over
    smaller text is not. "그림 <title>" in a bold face is a caption (TR-M1B-HEADGLUE)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    import re

    from pubify.engines import native

    ko = "HYSMyeongJo-Medium"
    pdfmetrics.registerFont(UnicodeCIDFont(ko))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)

    def line(x, y, text, size):
        c.setFont(ko, size)
        c.drawString(x, y, text)

    body = "이 쪽 본문 글자의 크기와 단의 오른쪽 끝을 정하는 평범한 한국어 문장입니다"  # 39 chars
    for i in range(8):  # page body at 12 pt, full width
        line(60, 800 - 18 * i, body, 12)
    line(70, 640, "COLUMN LangChain과 LangGraph v1 릴리스", 12.5)  # a box title, as large as the body
    for i in range(3):
        line(70, 622 - 13 * i, f"상자 안 글 {i}번 줄은 본문보다 작은 크기로 짜인 칼럼 본문입니다.", 10.5)
    # 35 chars, no spaces, at 13 pt reach the column's right edge: a full line, not a title
    line(60, 540, "본문의이줄도단의오른쪽끝까지꽉차서이어지는문장으로쓰여있고그리고계속", 13)
    for i in range(2):
        line(60, 522 - 13 * i, f"작은 글씨 {i}번 줄이 바로 아래에 이어지는 경우도 있습니다.", 10.5)
    line(60, 470, "1-4 누구나 이야기 작가가 될 수 있다34", 12.5)
    for i in range(2):
        line(60, 452 - 13 * i, f"목차 아래 작은 글씨 {i}번 줄입니다 계속 이어집니다.", 10.5)
    line(60, 400, "그림 깃허브 메뉴", 10.5)
    for i in range(3):
        line(60, 380 - 18 * i, f"이어지는 본문 {i}번 줄은 캡션 아래 다른 자리의 평범하고 긴 한국어 문장입니다.", 12)
    c.showPage()
    c.save()
    pdf = tmp_path / "boxes.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    assert any(b["kind"] == "heading" and b["content"].get("text", "") == "COLUMN LangChain과 LangGraph v1 릴리스" for b in blocks)
    assert any(b["kind"] == "paragraph" and b["content"]["text"].startswith("상자 안 글 0번") for b in blocks)
    assert not any(b["kind"] == "heading" and "꽉차서" in b["content"].get("text", "") for b in blocks)
    assert not any(b["kind"] == "heading" and b["content"].get("text", "").startswith("1-4") for b in blocks)
    assert not any(b["kind"] == "caption" for b in blocks)  # not bold: an ordinary line
    # reportlab's CID faces carry no weight in their names; treat this one as the bold face
    monkeypatch.setattr(native, "_BOLD_NAME", re.compile(r"bold|myeongjo", re.IGNORECASE))
    blocks = extract(pdf)["ir"]["blocks"]
    assert any(b["kind"] == "caption" and b["content"].get("text", "") == "그림 깃허브 메뉴" for b in blocks)


def test_display_title_lines_and_gloss_heavy_last_line_is_not_a_footnote(tmp_path):
    """Lines of display type join with a space (each break on a title page is
    deliberate); a paragraph's last line whose small Latin gloss outnumbers its Hangul
    stays body text, not a footnote (TR-M1B-FRONT REQ-01, REQ-03)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    ko = "HYSMyeongJo-Medium"
    pdfmetrics.registerFont(UnicodeCIDFont(ko))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont(ko, 40)
    c.drawString(80, 760, "데이터 설계와 운영")
    c.drawString(80, 712, "실무 가이드")
    c.setFont(ko, 11)
    for i in range(8):
        c.drawString(60, 600 - 16 * i, f"본문 {i}번 줄은 이 쪽 본문 글자의 크기를 정하는 평범한 한국어 문장의 일부이고")
    x = 60
    for text, size in [("(Ukaina)", 9), ("”였다.", 11)]:  # the paragraph's last line
        c.setFont(ko, size)
        c.drawString(x, 600 - 16 * 8, text)
        x += pdfmetrics.stringWidth(text, ko, size)
    c.showPage()
    c.save()
    pdf = tmp_path / "front.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    texts = [b["content"].get("text", "") for b in blocks]
    assert any("운영 실무 가이드" in t for t in texts)
    assert not [b for b in blocks if b["kind"] == "footnote"]
    assert any(t.endswith("(Ukaina)”였다.") for t in texts)

@pytest.mark.parametrize(("label", "x", "gap", "expected"), [
    ("5", 300, 55, "page_artifact"),
    ("6", 300, 55, "paragraph"),
    ("5", 160, 55, "paragraph"),
    ("5", 300, 9, "paragraph"),
])
def test_only_isolated_printed_label_is_a_centered_folio(label, x, gap, expected):
    from pubify.engines.native import _mark_printed_folio

    def paragraph(text, box):
        return {"kind": "paragraph", "content": {"text": text}, "source_spans": [{"bbox": box}]}

    blocks = [paragraph("Body", [75, 600, 450, 690 - gap]), paragraph("5", [x - 3, 690, x + 3, 700])]
    _mark_printed_folio(blocks, {"printed_page_label": label, "canonical_width": 600, "canonical_height": 800})
    assert blocks[-1]["kind"] == expected


def test_paragraphs_set_apart_by_a_few_points_split_only_after_a_full_stop(tmp_path):
    """Justified text whose last lines reach the margin: only the slightly wider spacing
    shows a new paragraph (KO-GO). A closing bracket is not a full stop."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen import canvas

    paragraphs = [  # (lines, spacing before the paragraph)
        (["First paragraph opens on this line and goes", "on with more words to fill the measure out",
          "and one more line of plain running text so", "the paragraph closes on a full line here."], 0),
        (["Second paragraph starts after spacing that is", "only a few points wider than the line pitch",
          "and its last line also reaches the margin as", "a term in brackets (Load Shedding)"], 4.5),
        (["continues the same sentence after a gap the", "text layer shows, which is no paragraph break",
          "since the line above ends with a bracket and", "not with a full stop as the first one did."], 4.5),
        (["Fourth block follows at the usual line pitch", "so it stays in the paragraph above it in the",
          "book even though the line above ends with a", "full stop and the line reaches the margin."], 0),
    ]
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont("Helvetica", 11)
    y = 760.0
    for lines, extra in paragraphs:
        y -= extra
        for text in lines:
            w = stringWidth(text, "Helvetica", 11)
            c.drawString(80, y, text, charSpace=(430 - w) / (len(text) - 1))
            y -= 18
    c.showPage()
    c.save()
    pdf = tmp_path / "spacing.pdf"
    pdf.write_bytes(buf.getvalue())
    texts = [b["content"]["text"] for b in extract(pdf)["ir"]["blocks"] if b["kind"] == "paragraph"]
    assert len(texts) == 2, texts
    assert texts[0].startswith("First paragraph") and texts[0].endswith("full line here.")
    assert "(Load Shedding) continues" in texts[1] and texts[1].endswith("reaches the margin.")


def test_inline_code_line_is_not_a_heading_and_url_notes_are_footnotes(tmp_path):
    """A body line with long inline code in a face with taller glyph boxes stays body
    text; numbered URL notes low on the page are footnotes, not a short label over a
    paragraph (ADR-033)."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    ko = "HYSMyeongJo-Medium"
    pdfmetrics.registerFont(UnicodeCIDFont(ko))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont(ko, 11)
    for i in range(8):
        c.drawString(60, 700 - 18 * i, f"본문 {i}번 줄은 이 쪽 본문 글자의 크기를 정하는 평범한 한국어 문장의 일부이고")
    x = 60
    for text, font, size in [("지원하는 포맷은 ", ko, 11), ("json, toml, yaml, yml, props", "Courier", 15), ("입니다", ko, 11)]:
        c.setFont(font, size)
        c.drawString(x, 700 - 18 * 8, text)
        x += pdfmetrics.stringWidth(text, font, size)
    c.setFont(ko, 11)
    c.drawString(60, 700 - 18 * 9, "다음 줄도 본문으로 이어지는 평범한 한국어 문장입니다.")
    c.setFont("Helvetica", 9.3)  # glyph boxes a little taller than the Hangul's, as in the book
    c.drawString(60, 110, "24 https://etcd.io/")
    c.drawString(60, 96, "25 https://consul.io/")
    c.showPage()
    c.save()
    pdf = tmp_path / "notes.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    assert not [b for b in blocks if b["kind"] == "heading"]
    notes = [b["content"]["text"] for b in blocks if b["kind"] == "footnote"]
    assert notes == ["24 https://etcd.io/", "25 https://consul.io/"]


def test_text_level_with_a_thumb_index_glyph_is_not_page_furniture(tmp_path):
    """A vertical thumb index down the margin ("【형제】" one glyph a line): a formula
    fragment that happens to sit level with one of its glyphs stays text (ADR-037)."""
    import io

    from reportlab.lib.pagesizes import A5
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    ko = "HYSMyeongJo-Medium"
    pdfmetrics.registerFont(UnicodeCIDFont(ko))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A5, invariant=1)
    c.setFont(ko, 6)
    for i, ch in enumerate("【형제】분석"):
        c.drawString(400, 532 - 10.6 * i, ch)
    c.setFont(ko, 9)
    c.drawString(120, 521.4, "nxn-1")
    for i in range(6):
        c.drawString(40, 480 - 21 * i, f"이 됩니다. 여기서 {i}번 줄은 본문 글자 크기를 정하는 평범한 문장입니다.")
    c.showPage()
    c.save()
    pdf = tmp_path / "tab.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    assert [b["kind"] for b in blocks if "nxn-1" in b["content"].get("text", "")] == ["paragraph"]


def test_m_plus_monospace_faces_are_code_faces():
    """Pro Git sets its code in M+ 1mn; its proportional siblings are body faces."""
    from pubify.engines.native import _MONO_NAME

    assert all(_MONO_NAME.search(n) for n in ("c8bf69+mplus1mn-regular", "mplus-1m-bold", "mplus-2m-light"))
    assert not any(_MONO_NAME.search(n) for n in ("mplus1p-regular", "mplus-2c-light", "MPLUS1p-Bold"))


def test_a_line_across_two_ruled_boxes_is_split_per_box():
    """"파드 파드 파드" under two diagram panels side by side, read as one line of the text
    layer (BK-B 33쪽): each panel gets its own words as a label (ADR-060)."""
    from pubify.engines.native import Char, Line, _split_across

    def ch(c, x, space=False):
        return Char(c, (x, 100, x + 8, 110), x, 100, 10, "Body", False, space)

    ln = Line([ch("가", 60), ch("나", 80, True), ch("다", 300, True), ch("라", 320, True)], "가 나 다 라")
    left, right = (50, 90, 200, 200), (250, 90, 400, 200)
    parts = _split_across(ln, [left, right])
    assert [p.raw for p in parts] == ["가 나", "다 라"]
    assert _split_across(ln, [left]) is None and _split_across(ln, []) is None
    assert _split_across(ln, [left, (290, 90, 310, 200)]) is None  # "라" is outside: a label between panels


def _panel_page(tmp_path, prose: bool) -> "Path":
    """A tinted panel behind a section (BK-B 232·234쪽): code in Courier with long lines of
    prose above and below it, or only a figure caption under the code."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFillColorRGB(0.98, 0.94, 0.9)
    c.rect(80, 120, 420, 640, stroke=0, fill=1)
    c.setFillColorRGB(0, 0, 0)
    sentence = "패널 안의 본문 문장이 이 줄에서 길게 이어지며 다음 줄로 넘어간다"
    y = 730
    if prose:
        c.setFont("HYSMyeongJo-Medium", 10)
        for k in range(3):
            c.drawString(95, y, f"{sentence} {k}")
            y -= 16
    c.setFont("Courier", 9)
    y -= 10
    for k in range(6):
        c.drawString(110, y, f"$ kubectl get pods -n app-{k} -o wide")
        y -= 13
    y -= 12
    c.setFont("HYSMyeongJo-Medium", 10)
    if prose:
        for k in range(3):
            c.drawString(95, y, f"{sentence} {k + 3}")
            y -= 16
    else:
        c.drawString(95, y, "그림 4.2.B 생성된 역할")
    c.showPage()
    c.save()
    pdf = tmp_path / ("panel.pdf" if prose else "panel-caption.pdf")
    pdf.write_bytes(buf.getvalue())
    return pdf


def test_a_panel_holding_prose_and_a_listing_is_not_one_code_box(tmp_path):
    """ADR-060: the panel's prose stays text and only the Courier lines are code; a figure
    caption under the listing in the panel stays a caption."""
    blocks = extract(_panel_page(tmp_path, prose=True))["ir"]["blocks"]
    codes = [b for b in blocks if b["kind"] == "code"]
    assert len(codes) == 1 and "kubectl get pods -n app-0" in codes[0]["content"]["logical_text"]
    assert "패널" not in codes[0]["content"]["logical_text"]
    assert sum("패널 안의 본문" in b["content"].get("text", "") for b in blocks if b["kind"] == "paragraph") >= 2

    blocks = extract(_panel_page(tmp_path, prose=False))["ir"]["blocks"]
    codes = [b for b in blocks if b["kind"] == "code"]
    assert len(codes) == 1 and "그림" not in codes[0]["content"]["logical_text"]
    assert any(b["kind"] == "caption" and b["content"]["text"].startswith("그림 4.2.B") for b in blocks)


def test_a_font_whose_letters_all_step_alike_is_monospace():
    """ADR-061: a code face with no monospace name or flag (NanumGothicCoding) is told by
    its letters' advances; prose letters and tabular digits are not."""
    from pubify.engines.native import Char, Line, _mark_fixed_by_width

    def line(text, font, width):
        x, chars, space = 50.0, [], False
        for ch in text:
            if ch == " ":
                x, space = x + width(" "), True
                continue
            chars.append(Char(ch, (x, 100, x + width(ch), 110), x, 100, 10, font, False, space))
            x, space = x + width(ch), False
        return Line(chars, text)

    def prop(ch):
        return 2.8 if ch in "iljtfrI.:" else (8.3 if ch in "mwMW" else 5.5)

    code = line("kubectl get pods -n my-namespace --watch --tail=10 --filter", "SomeCodingFace", lambda ch: 6.0)
    prose = line("the system will monitor every pod in the namespace", "SomeSerif", prop)
    digits = line("2021-04-16 15:44:26 1234567890", "SomeSerif2", lambda ch: 5.0)
    _mark_fixed_by_width([code, prose, digits])
    assert all(c.fixed for c in code.chars)
    assert not any(c.fixed for c in prose.chars) and not any(c.fixed for c in digits.chars)
    isbn = line("ISBN 979-11-5768-747-3 (PDF)", "Arial", lambda ch: 3.14)  # one even-pitch line on a back cover
    _mark_fixed_by_width([isbn])
    assert not any(c.fixed for c in isbn.chars)


def _order_region(text, x, top, kind="paragraph"):
    from pubify.engines.native import Char, Line, Region

    chars = [Char(c, (x + 6 * i, top - 10, x + 6 * i + 6, top), x + 6 * i, top - 10, 10, "Body", False) for i, c in enumerate(text)]
    ln = Line(chars, text)
    return Region(kind, ln.box, [ln])


def test_index_columns_whose_gaps_line_up_are_read_column_by_column():
    """An index in two columns where a letter group ends at the same height in both
    (BK-B 찾아보기): the left column is read to its end before the right one (ADR-062).
    A term beside its description stays a row."""
    from pubify.engines.native import _xy_order

    def group(head, x, top, n):
        return [_order_region(head, x, top, "heading")] + [_order_region(f"{head.lower()}{i} 123", x, top - 20 - 13.5 * i) for i in range(n)]

    regions = group("A", 60, 700, 3) + group("B", 60, 610, 2) + group("C", 260, 700, 3) + group("D", 260, 610, 2)
    got = [rg.lines[0].text for rg in _xy_order(regions)]
    assert [t for t in got if len(t) == 1] == ["A", "B", "C", "D"]
    assert got.index("a2 123") < got.index("B") < got.index("b1 123") < got.index("C")

    rows = []
    for n, top in ((1, 700), (2, 600)):
        rows += [_order_region(f"term{n}", 60, top), _order_region(f"desc{n}a", 200, top), _order_region(f"desc{n}b", 200, top - 30)]
    assert [rg.lines[0].text for rg in _xy_order(rows)] == ["term1", "desc1a", "desc1b", "term2", "desc2a", "desc2b"]

    from pubify.engines.native import Region

    grid = []  # numbered step photos, three to a row: read row by row
    for n, (x, top) in enumerate(((60, 700), (200, 700), (340, 700), (60, 450), (200, 450), (340, 450)), 1):
        grid += [Region("figure", (x, top - 120, x + 100, top)), _order_region(f"step{n} a", x, top - 130), _order_region(f"step{n} b", x, top - 143.5)]
    assert [rg.lines[0].text[:5] for rg in _xy_order(grid) if rg.lines] == [f"step{n}" for n in range(1, 7) for _ in "ab"]


def test_numbered_step_title_over_smaller_panel_text_is_a_heading(tmp_path):
    """"① ..." larger and in another face than the panel text under it is a step title,
    even past 40 characters, not the first line of the paragraph (BK-B 232쪽, ADR-063).
    A numbered item in the face and size of the text under it stays text."""
    import io

    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    serif, sans = "HYSMyeongJo-Medium", "HYGothic-Medium"
    for f in (serif, sans):
        pdfmetrics.registerFont(UnicodeCIDFont(f))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)

    def line(x, y, text, size, font=serif):
        c.setFont(font, size)
        c.drawString(x, y, text)

    body = "이 쪽 본문 글자의 크기와 단의 오른쪽 끝을 정하는 평범한 한국어 문장입니다"
    for i in range(8):
        line(60, 800 - 18 * i, body, 12)
    title = "① EKS 클러스터의 OIDC 공급자 기능을 활성화하고 IAM과 연결"  # 41 chars
    line(70, 640, title, 11, sans)
    for i in range(3):
        line(70, 624 - 14 * i, f"패널 안 글 {i}번 줄은 본문보다 작은 크기로 짜인 단계 설명 문장입니다", 9.5)
    line(70, 560, "② 같은 글꼴과 크기로 시작하는 번호 항목", 9.5)
    for i in range(2):
        line(70, 546 - 14 * i, f"항목 설명 {i}번 줄은 번호 항목과 같은 크기로 이어지는 문장입니다", 9.5)
    for i in range(4):  # body text again under the panel: its small print is no footnote area
        line(60, 480 - 18 * i, body, 12)
    c.showPage()
    c.save()
    pdf = tmp_path / "steps.pdf"
    pdf.write_bytes(buf.getvalue())
    blocks = extract(pdf)["ir"]["blocks"]
    assert any(b["kind"] == "heading" and b["content"].get("text") == title for b in blocks)
    assert any(b["kind"] == "paragraph" and b["content"]["text"].startswith("패널 안 글 0번") for b in blocks)
    assert not any(b["kind"] == "heading" and b["content"].get("text", "").startswith("②") for b in blocks)


def _listing_rows(rows, cw=6.0, x0=100.0, pitch=12.0):
    """Lines of a listing on a grid: each row is [(column, text), ...], spaces not drawn."""
    from pubify.engines.native import Char, Line

    lines = []
    for r, cells in enumerate(rows):
        base = 700.0 - pitch * r
        chars = []
        for col, text in cells:
            for k, ch in enumerate(text):
                if ch != " ":
                    x = x0 + cw * (col + k)
                    chars.append(Char(ch, (x, base, x + cw, base + 10), x, base, 10.0, "Mono", True))
        lines.append(Line(chars, " ".join(t for _, t in cells)))
    return lines


def test_a_numbered_line_too_long_for_the_measure_is_one_line_again():
    """A book numbers its listings and sets them to both margins: a long line is spread
    to the right edge and goes on under the numbers. It is one line, with one space
    where each spread one was, and the rest of the listing starts at the code."""
    from pubify.engines.native import _reconstruct_code

    rows = [
        [(1, "1:"), (4, "a = 1")],
        [(3, "2:"), (8, "resource"), (19, '"aaaaaaaaaaaaaaaaaaaaaaaaaaaaa"')],  # each space is three cells wide
        [(0, '"bbbb" {')],
        [(1, "3:"), (6, "x = 2")],
        [(1, "4:"), (4, "}")],
        [(48, "5:")],  # alone on its row, at the right edge
        [(0, "#" * 50)],
        [(0, "####")],
    ]
    log, ann = [], []
    text, _, _ = _reconstruct_code(_listing_rows(rows), log, ann)
    assert text == 'a = 1\nresource "aaaaaaaaaaaaaaaaaaaaaaaaaaaaa" "bbbb" {\n  x = 2\n}\n' + "#" * 54 + "\n"
    assert [a["text"] for a in ann if a["kind"] == "line_number"] == ["1:", "2:", "3:", "4:", "5:"]


def test_a_menu_of_two_numbers_keeps_the_line_under_it():
    from pubify.engines.native import _reconstruct_code

    rows = [[(0, "2:"), (3, "unchanged one")], [(0, "3:"), (3, "unchanged two")], [(0, "Update>>")]]
    text, _, _ = _reconstruct_code(_listing_rows(rows), [], [])
    assert text.rstrip("\n").split("\n")[-1] == "Update>>"


def test_code_that_begins_with_a_digit_is_not_part_of_its_line_number():
    from pubify.engines.native import _reconstruct_code

    rows = [[(1, "8:"), (4, "<body>")], [(1, "9:"), (6, "3 + 4")], [(0, "10:"), (6, "5 * 12")], [(0, "11:"), (4, "</body>")]]
    ann = []
    text, _, _ = _reconstruct_code(_listing_rows(rows), [], ann)
    assert text == "<body>\n  3 + 4\n  5 * 12\n</body>\n"
    assert [a["text"] for a in ann] == ["8:", "9:", "10:", "11:"]


def test_the_keys_of_a_map_are_not_line_numbers():
    from pubify.engines.native import _reconstruct_code

    rows = [[(0, "m := map[int]string{")], [(4, "1:"), (7, '"January",')], [(4, "2:"), (7, '"February",')], [(4, "3:"), (7, '"March",')],
            [(0, "}")], [(0, "for k, v := range m {")], [(4, 'fmt.Println(k, "->", v)')], [(0, "}")]]
    text, _, _ = _reconstruct_code(_listing_rows(rows), [], [])
    assert text.split("\n")[1:5] == ['    1: "January",', '    2: "February",', '    3: "March",', "}"]
