"""Inputs at the edges: a book that yields no text still makes a valid EPUB."""
from __future__ import annotations

import json

from reportlab.pdfgen import canvas

from techbook.convert import convert


def test_a_blank_pdf_makes_a_valid_epub(tmp_path):
    """A PDF whose pages hold nothing gave a spine without an itemref (RSC-005)."""
    pdf = tmp_path / "blank.pdf"
    c = canvas.Canvas(str(pdf))
    c.showPage()
    c.save()
    out = tmp_path / "b"
    convert(pdf, out, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["epubcheck"]["errors"] == 0, qa["epubcheck"].get("messages")


def _row(pieces, base, size=9.57):
    """A line from (text, x) pieces on one baseline, as the text layer joins two labels."""
    from techbook.engines.native import Char, Line

    chars = []
    for text, x in pieces:
        for ch in text:
            if ch != " ":
                chars.append(Char(ch, (x, base, x + 0.8 * size, base + size), x, base, size, "F", False))
            x += 0.8 * size
    return Line(chars, " ".join(t for t, _ in pieces))


def test_labels_joined_in_rows_are_not_a_paragraph_under_the_picture():
    """KO-AGENTOPS 155쪽: pairs of labels on one baseline come out as one line ("종합 보고서
    종합 보고서", "(Streamlit) AI 에이전트"); three or more of them read as a paragraph set
    under the picture, which was cut above them, and the labels below the cut vanished."""
    from techbook.engines import native

    box = (109.2, 235.1, 430.5, 344.8)
    lines = [_row([("사용자 질의", 130.7), ("사용자 질의", 223.7)], 312.0), _row([("승인/거부", 133.2), ("승인/거부", 233.6)], 297.1),
             _row([("종합 보고서", 130.6), ("종합 보고서", 225.1)], 282.4), _row([("GUI", 197.8)], 277.7),
             _row([("(Streamlit)", 187.8), ("AI 에이전트", 300.2)], 268.7), _row([("웹 검색", 388.6)], 262.3),
             _row([("파일 출력", 385.5)], 246.8)]
    assert native._text_under(box, lines) == set()


def test_small_print_in_a_drawing_is_not_text_under_it():
    """KO-SCENARIO 221쪽: three-line notes at 5.8 pt in a relation chart (body
    11.7 pt) read as a paragraph under the picture, and the chart was cut."""
    from techbook.engines import native

    box = (148.0, 248.0, 397.0, 474.0)
    notes = []
    for x, texts in ((216.0, ["신을 절대적으로 믿는", "것을 이해하지 못한다.", "흥미로운 대상"]),
                     (292.0, ["신을 믿지 않는 어리석", "은 자. 용인할 수 없다.", "말살 대상"])):
        notes += [_row([(t, x)], 290.0 - 9 * k, 5.8) for k, t in enumerate(texts)]
    assert native._text_under(box, notes) != set()  # without the body size, as before
    assert native._text_under(box, notes, ref=11.7) == set()


def test_labels_centred_in_a_stack_of_boxes_are_no_paragraph():
    """KO-AGENTOPS 412쪽: message boxes stacked at a steady pitch, their labels centred
    (x0 311 to 319, centres 335), read as a paragraph under the picture."""
    from techbook.engines import native

    box = (98.0, 539.0, 458.0, 643.0)
    col = []
    for k, (t, x0) in enumerate([("Human Message", 311.0), ("AI Message", 319.0), ("Tool Message", 315.0), ("AI Message", 319.0)]):
        ln = _row([(t, 0.0)], 612.0 - 14.1 * k)
        w = ln.box[2] - ln.box[0]
        col.append(_row([(t, 335.0 - w / 2)], 612.0 - 14.1 * k))
    assert native._text_under(box, col) == set()
