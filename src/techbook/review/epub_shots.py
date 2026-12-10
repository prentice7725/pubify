"""Screenshot what an EPUB shows for given source pages (Playwright env, stdlib only).

For each source page N, every spine document holding elements with
``data-source-page="N"`` is opened at phone width and the region covering those
elements is captured (``epub_N.png``, then ``epub_N-1.png`` ... when the page
starts a new chapter; ``techbook.review.model.stack_parts`` joins them). The model
review and ``bench/side_by_side.py`` put the original page and the reflowed result next
to each other with it (F-25). Run by a Python that has Playwright, not the package's:

    <playwright-python> src/techbook/review/epub_shots.py EPUB OUT_DIR PAGE [PAGE ...]
        [--label] [--font-scale 1.5] [--suffix _large]

``--label`` writes each block's id above it in small red type, so a reviewer can
name the block it wants to correct. ``--font-scale`` enlarges the root font size,
like a reader's larger text setting (the book's CSS sizes everything in em).
"""
from __future__ import annotations

import argparse
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from playwright.sync_api import sync_playwright

WIDTH = 390
REGION = """(n) => {
  const els = [...document.querySelectorAll(`[data-source-page="${n}"]`)];
  if (!els.length) return null;
  let top = Infinity, bottom = -Infinity;
  for (const e of els) { const r = e.getBoundingClientRect(); top = Math.min(top, r.top + scrollY); bottom = Math.max(bottom, r.bottom + scrollY); }
  return {top: Math.max(0, top - 8), bottom: bottom + 8};
}"""
LABEL_CSS = ("[data-source-page][id]::before { content: attr(id); display: block; font: 9px/1.2 monospace; color: #c00; "
             "text-align: left; text-indent: 0; padding: 0; margin: 0; }")


def spine(root: Path) -> list[Path]:
    """Content documents in reading order (the OPF spine), not by file name."""
    container = ET.parse(root / "META-INF" / "container.xml").getroot()
    opf = root / container.find(".//{*}rootfile").attrib["full-path"]
    package = ET.parse(opf).getroot()
    items = {i.attrib["id"]: i.attrib["href"] for i in package.findall("./{*}manifest/{*}item")}
    return [opf.parent / unquote(items[r.attrib["idref"]]) for r in package.findall("./{*}spine/{*}itemref")]


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("epub", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("pages", type=int, nargs="+")
    ap.add_argument("--label", action="store_true")
    ap.add_argument("--font-scale", type=float, default=1.0)
    ap.add_argument("--suffix", default="")
    ns = ap.parse_args(argv)
    ns.out.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp())
    with zipfile.ZipFile(ns.epub) as z:
        z.extractall(root)
    docs = spine(root)
    css = (LABEL_CSS if ns.label else "") + (f" html {{ font-size: {ns.font_scale * 100:.0f}%; }}" if ns.font_scale != 1.0 else "")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for n in ns.pages:
            holding = [d for d in docs if f'data-source-page="{n}"' in d.read_text(encoding="utf-8")]
            if not holding:
                print(f"page {n}: not in EPUB")
                continue
            # a page that starts a chapter is split over two documents: epub_N.png, epub_N-1.png, ...
            for k, doc in enumerate(holding):
                page = browser.new_page(viewport={"width": WIDTH, "height": 800})
                page.goto(doc.as_uri())
                page.wait_for_load_state("load")
                if css:
                    page.add_style_tag(content=css)
                reg = page.evaluate(REGION, n)
                height = min(reg["bottom"] - reg["top"], 4000)
                name = f"epub_{n}{ns.suffix}{'' if k == 0 else f'-{k}'}.png"
                page.screenshot(path=str(ns.out / name), full_page=True,
                                clip={"x": 0, "y": reg["top"], "width": WIDTH, "height": max(height, 40)})
                page.close()
        browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
