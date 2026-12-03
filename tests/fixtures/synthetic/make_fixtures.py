"""Generate public, synthetic PDF fixtures (no copyrighted content).

Run:  uv run python -m tests.fixtures.synthetic.make_fixtures [--force]

Korean/Japanese text uses reportlab's built-in, non-embedded Adobe CID fonts
(HYSMyeongJo-Medium, HeiseiMin-W3), so no font files are redistributed.
Expected inspect results live in ``expected.json`` next to this file.
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from pypdf.generic import NameObject, RectangleObject, TextStringObject
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

HERE = Path(__file__).resolve().parent
W, H = A4
# Marker square for the geometry render cross-check, in PDF user space.
MARKER = (100.0, 600.0, 120.0, 620.0)
CROP = (10.0, 20.0, 585.0, 822.0)

KO_FONT = "HYSMyeongJo-Medium"
JA_FONT = "HeiseiMin-W3"

YAML_LINES = [
    "apiVersion: apps/v1",
    "kind: Deployment",
    "metadata:",
    "  name: fixture-app",
    "spec:",
    "  replicas: 3",
    "  template:",
    "    spec:",
    "      containers:",
    "        - name: web",
    "          image: example/web:1.0",
]

FIXTURES = [
    "text_mixed.pdf",
    "scan_like.pdf",
    "ocr_scan.pdf",
    "mixed.pdf",
    "geometry_rotated.pdf",
    "encrypted_owner.pdf",
    "encrypted_user.pdf",
    "not_a_pdf.pdf",
]


def _fonts() -> None:
    for name in (KO_FONT, JA_FONT):
        try:
            pdfmetrics.getFont(name)
        except KeyError:
            pdfmetrics.registerFont(UnicodeCIDFont(name))


def _canvas(buf: io.BytesIO) -> canvas.Canvas:
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle("Synthetic Fixture")
    c.setAuthor("techbook-reflow tests")
    return c


def _scan_image(seed: int) -> ImageReader:
    """A page-sized grey image with dark stripes that look like text lines."""
    img = Image.new("L", (620, 877), 245)
    d = ImageDraw.Draw(img)
    for i, y in enumerate(range(60, 820, 22)):
        length = 300 + ((seed * 37 + i * 53) % 220)
        d.rectangle([60, y, 60 + length, y + 9], fill=40)
    return ImageReader(img)


def text_mixed(path: Path) -> None:
    _fonts()
    buf = io.BytesIO()
    c = _canvas(buf)

    # Page 0: Korean heading/paragraph + YAML code in Courier
    c.bookmarkPage("p0")
    c.addOutlineEntry("1장 합성 문서", "p0", level=0)
    c.setFont(KO_FONT, 18)
    c.drawString(72, 780, "1장 합성 문서")
    c.setFont(KO_FONT, 10.5)
    for i, line in enumerate([
        "이 문서는 테스트용으로 직접 만든 합성 PDF입니다. 코드, 표, 도식이 들어 있습니다.",
        "아래 YAML은 들여쓰기가 의미를 가지므로 공백을 바꾸면 안 됩니다.",
    ]):
        c.drawString(72, 750 - i * 16, line)
    c.setFont("Courier", 9.5)
    for i, line in enumerate(YAML_LINES):
        c.drawString(88, 700 - i * 13, line)
    c.showPage()

    # Page 1: Japanese paragraph + ruled table
    c.bookmarkPage("p1")
    c.addOutlineEntry("第2章 合成の表", "p1", level=0)
    c.setFont(JA_FONT, 16)
    c.drawString(72, 780, "第2章 合成の表")
    c.setFont(JA_FONT, 10.5)
    c.drawString(72, 750, "これはテスト用の合成文書です。表のセル関係を保つ必要があります。")
    rows = [("項目", "値", "説明"), ("replicas", "3", "Pod の数"), ("image", "web:1.0", "コンテナ")]
    x0, y0, cw, rh = 72, 700, 140, 22
    c.setLineWidth(0.8)
    for r in range(len(rows) + 1):
        c.line(x0, y0 - r * rh, x0 + cw * 3, y0 - r * rh)
    for col in range(4):
        c.line(x0 + col * cw, y0, x0 + col * cw, y0 - rh * len(rows))
    for r, row in enumerate(rows):
        for col, text in enumerate(row):
            c.drawString(x0 + col * cw + 6, y0 - r * rh - 15, text)
    c.showPage()

    # Page 2: English paragraph + vector diagram (boxes and arrows)
    c.bookmarkPage("p2")
    c.addOutlineEntry("Chapter 3 Vector Diagram", "p2", level=0)
    c.addOutlineEntry("3.1 Boxes", "p2", level=1)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(72, 780, "Chapter 3 Vector Diagram")
    c.setFont("Helvetica", 10.5)
    c.drawString(72, 750, "The figure below is drawn with vector paths only; it has no embedded bitmap.")
    for i, label in enumerate(["Client", "Service", "Pod"]):
        bx = 90 + i * 160
        c.rect(bx, 560, 110, 60, stroke=1, fill=0)
        c.drawString(bx + 30, 586, label)
        if i < 2:
            c.line(bx + 110, 590, bx + 160, 590)
            c.line(bx + 160, 590, bx + 152, 595)
            c.line(bx + 160, 590, bx + 152, 585)
    c.drawString(72, 530, "Figure 3-1. Synthetic request flow")
    c.showPage()
    c.save()

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(buf.getvalue())))
    writer.set_page_label(0, 0, style="/r", start=1)
    writer.set_page_label(1, 2, style="/D", start=1)
    writer._root_object[NameObject("/Lang")] = TextStringObject("ko")
    with path.open("wb") as fh:
        writer.write(fh)


def scan_like(path: Path) -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    for seed in range(2):
        c.drawImage(_scan_image(seed), 0, 0, W, H)
        c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


def ocr_scan(path: Path) -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    for seed in range(2):
        c.drawImage(_scan_image(seed), 0, 0, W, H)
        t = c.beginText(60, 780)
        t.setTextRenderMode(3)  # invisible OCR layer
        t.setFont("Helvetica", 10)
        for i in range(20):
            t.textLine(f"Invisible OCR text line {i} on scanned page {seed}.")
        c.drawText(t)
        c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


def mixed(path: Path) -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    for i in range(4):
        if i % 2 == 0:
            c.setFont("Helvetica", 11)
            for j in range(30):
                c.drawString(72, 780 - j * 15, f"Native text line {j} on page {i}: the quick brown fox.")
        else:
            c.drawImage(_scan_image(i), 0, 0, W, H)
        c.showPage()
    c.save()
    path.write_bytes(buf.getvalue())


def geometry_rotated(path: Path) -> None:
    buf = io.BytesIO()
    c = _canvas(buf)
    for i in range(4):
        x0, y0, x1, y1 = MARKER
        c.setFillGray(0)
        c.rect(x0, y0, x1 - x0, y1 - y0, stroke=0, fill=1)
        c.setFont("Helvetica", 10)
        c.drawString(300, 100, f"Geometry page {i}")
        c.showPage()
    c.save()
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(buf.getvalue())))
    for page, rot in zip(writer.pages, (0, 90, 180, 270)):
        page.cropbox = RectangleObject(CROP)
        if rot:
            page.rotate(rot)
    with path.open("wb") as fh:
        writer.write(fh)


def _encrypt(src: Path, dst: Path, user_password: str) -> None:
    writer = PdfWriter(clone_from=PdfReader(src))
    writer.encrypt(user_password=user_password, owner_password="fixture-owner", algorithm="AES-128")
    with dst.open("wb") as fh:
        writer.write(fh)


def build(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    text_mixed(out / "text_mixed.pdf")
    scan_like(out / "scan_like.pdf")
    ocr_scan(out / "ocr_scan.pdf")
    mixed(out / "mixed.pdf")
    geometry_rotated(out / "geometry_rotated.pdf")
    _encrypt(out / "text_mixed.pdf", out / "encrypted_owner.pdf", user_password="")
    _encrypt(out / "text_mixed.pdf", out / "encrypted_user.pdf", user_password="fixture-user")
    (out / "not_a_pdf.pdf").write_bytes(b"This file is not a PDF.\n" * 4)


def ensure_fixtures(out: Path = HERE, force: bool = False) -> None:
    if force or not all((out / name).exists() for name in FIXTURES):
        build(out)


def expected(out: Path = HERE) -> dict:
    return json.loads((out / "expected.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--out", type=Path, default=HERE)
    ns = ap.parse_args()
    ensure_fixtures(ns.out, force=ns.force)
    print("fixtures ready in", ns.out)
