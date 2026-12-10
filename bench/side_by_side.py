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
import subprocess
import sys
from pathlib import Path

import pypdfium2 as pdfium

from techbook import externals
from techbook.convert import epub_path
from techbook.review.model import SHOTS, compose, lint_ids, stack_parts  # noqa: F401  (stack_parts: tests)

PLAYWRIGHT_PY = externals.playwright_python()  # see techbook.externals


def lint(ir: dict) -> dict:
    return {k: {"count": len(v), "examples": v[:5]} for k, v in lint_ids(ir).items()}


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
    subprocess.run([str(PLAYWRIGHT_PY), str(SHOTS), str(epub_path(ns.book)), str(ns.out)] + [str(p) for p in pages],
                   check=True)
    for p in pages:
        stack_parts(ns.out, p)
        if (ns.out / f"epub_{p}.png").exists():
            compose(ns.out / f"pdf_{p}.png", ns.out / f"epub_{p}.png", ns.out / f"cmp_{p}.png")
    print(json.dumps({"pages": pages, "lint": {k: v["count"] for k, v in report.items()}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
