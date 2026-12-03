"""Synthetic fixtures for the native engine (M0b). Public, generated content only.

    uv run python -m tests.fixtures.synthetic_m0b.make_fixtures [--force]
"""
from __future__ import annotations

import argparse
import io
from pathlib import Path

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
W, H = A4
KO = "HYSMyeongJo-Medium"

# Expected logical text of the numbered, callout-annotated block (after removal).
NUMBERED_SOURCE = [
    "resource \"aws_vpc\" \"main\" {",
    "  cidr_block = \"10.0.0.0/16\"",
    "",
    "  tags = {",
    "    Name = \"main\"",
    "  }",
    "}",
]
CALLOUT_LINE = 1  # a circled digit is drawn at the end of this line
PLAIN_SOURCE = [
    "def handler(event):",
    "    if not event:",
    "        return None",
    "",
    "    return {",
    "        \"ok\": True,",
    "    }",
]
DOUBLE_SPACED = ["<?php", "", r"use App\Models\Message;", "", "Route::get('/m', 'C@show');", "Route::post('/m', 'C@store');"]
OUTPUT_LINES = ["2, 2", "2, 1"]
COMMANDS = ["$ terraform plan", "$ terraform apply"]
FIXTURES = ["code_features.pdf", "code_layouts.pdf", "code_boxes.pdf"]


def code_features(path: Path) -> None:
    try:
        pdfmetrics.getFont(KO)
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont(KO))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    size, pitch, x = 9.5, 13.0, 90.0

    c.setFont(KO, 10.5)
    c.drawString(x, 790, "아래 코드는 줄 번호와 콜아웃이 붙은 합성 예제입니다.")

    # Block 1: grey background, line numbers in a gutter, a circled callout.
    top = 760
    c.setFillGray(0.92)
    c.rect(80, top - pitch * len(NUMBERED_SOURCE) - 6, 430, pitch * len(NUMBERED_SOURCE) + 14, stroke=0, fill=1)
    c.setFillGray(0)
    cw = size * 0.6  # Courier advance
    for i, line in enumerate(NUMBERED_SOURCE):
        y = top - i * pitch
        c.setFont("Courier", size)
        # Books print "NN: code": numbers right-aligned to two cells, a colon, one space.
        c.drawString(x, y, f"{i + 1:>2}:")
        if line:
            c.drawString(x + 4 * cw, y, line)
        if i == CALLOUT_LINE:
            c.setFont(KO, size)
            c.drawString(x + (4 + len(line) + 2) * cw, y, "①")

    # Prose that starts at the same x as the code must stay prose.
    c.setFont(KO, 10.5)
    c.drawString(x, 640, "이 문장은 코드와 같은 위치에서 시작하지만 본문입니다.")

    # Block 2: no background, blank line inside, nested indentation.
    top = 610
    c.setFont("Courier", size)
    for i, line in enumerate(PLAIN_SOURCE):
        if line:
            c.drawString(x, top - i * pitch, line)
    c.setFont(KO, 10.5)
    c.drawString(x, 500, "코드 2-1 합성 예제")
    c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


def _frame(c, x0, y0, x1, y1) -> None:
    """A box drawn as four separate rules, the way some books draw code boxes."""
    c.setLineWidth(0.8)
    c.line(x0, y0, x1, y0)
    c.line(x0, y1, x1, y1)
    c.line(x0, y0, x0, y1)
    c.line(x1, y0, x1, y1)


def code_layouts(path: Path) -> None:
    try:
        pdfmetrics.getFont(KO)
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont(KO))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    size, x = 9.5, 90.0
    c.setFont(KO, 10.5)
    c.drawString(x, 800, "한 줄짜리 코드 상자:")
    _frame(c, 80, 765, 510, 785)
    c.setFont("Courier", size)
    c.drawString(x, 772, 'echo "*";')

    c.setFont(KO, 10.5)
    c.drawString(x, 740, "실행 결과:")
    _frame(c, 80, 690, 510, 730)
    c.setFont("Courier", size)
    for i, line in enumerate(OUTPUT_LINES):
        c.drawString(x, 715 - i * 13, line)

    c.setFont(KO, 10.5)
    c.drawString(x, 660, "줄 간격이 두 배인 코드:")
    c.setFont("Courier", size)
    y = 630
    for line in DOUBLE_SPACED:  # every line is 2 pitches apart; an empty line adds one more pitch
        if line:
            c.drawString(x, y, line)
        y -= 13 if not line else 26
    c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


def code_boxes(path: Path) -> None:
    """A rule-bounded shell command box in a proportional font, and an output box with a label."""
    try:
        pdfmetrics.getFont(KO)
    except KeyError:
        pdfmetrics.registerFont(UnicodeCIDFont(KO))
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setFont(KO, 10.5)
    c.drawString(90, 800, "다음 명령을 실행합니다.")
    c.setLineWidth(1)
    c.line(80, 785, 515, 785)
    c.setFont("Helvetica", 14)
    for i, cmd in enumerate(COMMANDS):
        c.drawString(80, 765 - i * 18, cmd)
    c.line(80, 738, 515, 738)
    c.setFont(KO, 10.5)
    c.drawString(90, 715, "출력은 다음과 같습니다.")
    _frame(c, 80, 640, 510, 700)
    c.setFont(KO, 9)
    c.drawString(88, 688, "실행 결과")
    c.setFont("Courier", 9.5)
    for i, line in enumerate(OUTPUT_LINES):
        c.drawString(88, 672 - i * 13, line)
    c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


def ensure_fixtures(out: Path = HERE, force: bool = False) -> None:
    if force or not all((out / n).exists() for n in FIXTURES):
        code_features(out / "code_features.pdf")
        code_layouts(out / "code_layouts.pdf")
        code_boxes(out / "code_boxes.pdf")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ns = ap.parse_args()
    ensure_fixtures(force=ns.force)
    print("ready")
