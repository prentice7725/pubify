"""Original page next to the reflowed EPUB view, plus a lint of common reflow defects (F-25).

    python -m bench.side_by_side OUT_DIR BOOK_OUT_DIR PDF [--pages 12,36 | --sample N]

Writes ``OUT_DIR/cmp_<page>.png`` (PDF page left, EPUB at phone width right) and
``OUT_DIR/lint.json``. The images contain book content: keep OUT_DIR outside the
repository (``output/`` or a scratch directory).

Lint (counts, with up to five examples each):

* ``page_cut``: a paragraph ends a page mid-sentence and the next page starts
  with a paragraph that was not joined to it;
* ``tiny_paragraph``: a paragraph of one to three characters (split remnants);
* ``text_over_figure``: a text block that overlaps a figure by 30 % or more;
* ``code_fragment``: one-line code blocks next to another code block;
* ``glued_word``: Hangul directly followed by a Latin letter
  inside a paragraph, where the source may have had a space.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image

from techbook import externals
from techbook.cleanup import _BETWEEN, _SENTENCE_END, _overlap_ratio
from techbook.convert import epub_path

PLAYWRIGHT_PY = externals.playwright_python()  # see techbook.externals
_GLUED = re.compile(r"[가-힣][A-Za-z]")


def lint(ir: dict) -> dict:
    return {k: {"count": len(v), "examples": v[:5]} for k, v in lint_ids(ir).items()}


def lint_ids(ir: dict) -> dict[str, list[str]]:
    """Every block id each lint rule flags (``lint`` keeps counts and five examples)."""
    blocks = ir["blocks"]
    out: dict[str, list] = {"page_cut": [], "tiny_paragraph": [], "text_over_figure": [], "code_fragment": [], "glued_word": []}
    pages = [b["source_spans"][-1]["page_index"] for b in blocks]
    for i, b in enumerate(blocks):
        t = b["content"].get("text", "")
        if b["kind"] == "paragraph" and 0 < len(t.strip()) <= 3:
            out["tiny_paragraph"].append(b["id"])
        if b["kind"] == "paragraph" and t.strip() and not _SENTENCE_END.search(t):
            j = i + 1
            while j < len(blocks) and blocks[j]["kind"] in _BETWEEN:
                j += 1
            if j < len(blocks) and pages[j] == pages[i] + 1 and blocks[j]["kind"] == "paragraph" and all(
                    pages[k] in (pages[i], pages[i] + 1) for k in range(i + 1, j)):
                out["page_cut"].append(b["id"])
        if b["kind"] == "paragraph" and _GLUED.search(t):
            out["glued_word"].append(b["id"])
        if b["kind"] == "code" and b["content"]["logical_text"].count("\n") <= 1:
            nb = [blocks[k] for k in (i - 1, i + 1) if 0 <= k < len(blocks)]
            if any(n["kind"] == "code" and n["source_spans"][0]["page_index"] == b["source_spans"][0]["page_index"] for n in nb):
                out["code_fragment"].append(b["id"])
    figs: dict[int, list] = {}
    for b in blocks:
        if b["kind"] == "figure":
            figs.setdefault(b["source_spans"][0]["page_index"], []).append(b["source_spans"][0]["bbox"])
    for b in blocks:
        if b["kind"] in ("paragraph", "heading", "list"):
            pi = b["source_spans"][0]["page_index"]
            if any(_overlap_ratio(f, b["source_spans"][0]["bbox"]) >= 0.3 for f in figs.get(pi, [])):
                out["text_over_figure"].append(b["id"])
    return out


def sample_pages(ir: dict, n: int) -> list[int]:
    """Pages spread over the book, preferring pages with figures, code, tables or lists."""
    kinds: dict[int, set] = {}
    for b in ir["blocks"]:
        kinds.setdefault(b["source_spans"][0]["page_index"], set()).add(b["kind"])
    rich = [p for p, k in sorted(kinds.items()) if k & {"figure", "code", "table", "list"}]
    pool = rich or sorted(kinds)
    if len(pool) <= n:
        return pool
    step = len(pool) / n
    return [pool[int(i * step)] for i in range(n)]


def stack_parts(out: Path, page: int, suffix: str = "") -> None:
    """Join epub_<page>-1.png ... (later documents holding the page) under epub_<page>.png."""
    first = out / f"epub_{page}{suffix}.png"
    parts = sorted(out.glob(f"epub_{page}{suffix}-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    if not first.exists() or not parts:
        return
    imgs = [Image.open(p).convert("RGB") for p in [first, *parts]]
    canvas = Image.new("RGB", (max(i.width for i in imgs), sum(i.height for i in imgs) + 12 * len(parts)), "white")
    y = 0
    for k, img in enumerate(imgs):
        if k:
            canvas.paste((150, 150, 150), (0, y + 5, canvas.width, y + 7))  # document boundary
            y += 12
        canvas.paste(img, (0, y))
        y += img.height
    for img in imgs:
        img.close()
    canvas.save(first)
    for p in parts:
        p.unlink()


def compose(pdf_png: Path, epub_png: Path, out: Path, height: int = 1100) -> None:
    a, b = Image.open(pdf_png).convert("RGB"), Image.open(epub_png).convert("RGB")
    a = a.resize((int(a.width * height / a.height), height))
    if b.height > 2 * height:
        b = b.crop((0, 0, b.width, 2 * height))
    canvas = Image.new("RGB", (a.width + b.width + 20, max(a.height, b.height)), "white")
    canvas.paste(a, (0, 0))
    canvas.paste(b, (a.width + 20, 0))
    canvas.save(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("book", type=Path, help="convert output directory")
    ap.add_argument("pdf", type=Path)
    ap.add_argument("--pages")
    ap.add_argument("--sample", type=int, default=6)
    ns = ap.parse_args(argv)
    ns.out.mkdir(parents=True, exist_ok=True)
    ir = json.loads((ns.book / "content.json").read_text(encoding="utf-8"))["ir"]
    report = lint(ir)
    (ns.out / "lint.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    pages = [int(p) for p in ns.pages.split(",")] if ns.pages else sample_pages(ir, ns.sample)
    pdf = pdfium.PdfDocument(str(ns.pdf))
    try:
        for p in pages:
            pdf[p].render(scale=1.5).to_pil().save(ns.out / f"pdf_{p}.png")
    finally:
        pdf.close()
    subprocess.run([str(PLAYWRIGHT_PY), str(Path(__file__).with_name("epub_page_shots.py")), str(epub_path(ns.book)), str(ns.out)] + [str(p) for p in pages],
                   check=True)
    for p in pages:
        stack_parts(ns.out, p)
        if (ns.out / f"epub_{p}.png").exists():
            compose(ns.out / f"pdf_{p}.png", ns.out / f"epub_{p}.png", ns.out / f"cmp_{p}.png")
    print(json.dumps({"pages": pages, "lint": {k: v["count"] for k, v in report.items()}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
