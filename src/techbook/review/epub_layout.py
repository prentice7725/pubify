"""Open every document of an EPUB in a browser at phone sizes and list what does not fit
(ADR-087; Playwright env, stdlib only).

A reading app lays a book out with a browser engine. This opens each spine document
the way a phone would, at each width and text size asked for, and reports:

* ``overflow``: an element that reaches past the right or left edge of the screen
  (a table, a long word, an image with a fixed size);
* ``scrolls``: a box that scrolls sideways, which a reader that turns pages may not let
  the reader do (a wide table: the book repeats its rows as cards below);
* ``broken_image``: an image that did not load;
* ``broken_link``: a link to a document or an id the book does not have;
* ``taller_than_screen``: an element the stylesheet asks to keep on one page
  (``break-inside: avoid``) that is taller than the screen, so a paginating reader has
  to cut it anyway.

It is a hint for a person, not a reader test: the engine is Chromium, not the reading
app, and nothing is paginated. Run by a Python that has Playwright, not the package's:

    <playwright-python> src/techbook/review/epub_layout.py EPUB OUT.json
        [--width 390 --width 320] [--font-scale 1 --font-scale 1.5] [--height 844]
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

CHECK = """(screenHeight) => {
  const out = [];
  const width = document.documentElement.clientWidth;
  const name = (e) => { const o = e.closest('[id]'); return o ? o.id : null; };
  const reported = new Set();
  for (const e of document.body.querySelectorAll('*')) {
    if (e.tagName.toLowerCase() === 'img' && e.complete && !e.naturalWidth) {
      out.push({rule: 'broken_image', block_id: name(e), tag: 'img', cls: e.className || null, amount: 0});
    }
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const st = getComputedStyle(e);
    if (st.overflowX !== 'visible' && e.scrollWidth - e.clientWidth > 1 && ![...reported].some((p) => p.contains(e))) {
      // a box that scrolls sideways (a wide table): its content is not an overflow, but a
      // reader that turns pages may not let the box scroll
      reported.add(e);
      out.push({rule: 'scrolls', block_id: name(e.querySelector('[id]') || e), tag: e.tagName.toLowerCase(), cls: e.className || null,
                amount: e.scrollWidth - e.clientWidth});
    }
    // the box itself, or what is in it when the box does not clip or scroll (a word too long to break)
    const inner = st.overflowX === 'visible' && st.display !== 'inline' ? e.scrollWidth - e.clientWidth : 0;
    const over = Math.max(r.right - width, -r.left, inner > 1 ? r.left + e.clientLeft + e.scrollWidth - width : 0);
    if (over > 1.5 && ![...reported].some((p) => p.contains(e))) {
      reported.add(e);
      out.push({rule: 'overflow', block_id: name(e), tag: e.tagName.toLowerCase(), cls: e.className || null, amount: Math.round(over)});
    }
    if ((st.breakInside === 'avoid' || st.pageBreakInside === 'avoid') && r.height > screenHeight) {
      out.push({rule: 'taller_than_screen', block_id: name(e), tag: e.tagName.toLowerCase(), cls: e.className || null,
                amount: Math.round(r.height - screenHeight)});
    }
  }
  return out;
}"""


ENGINES = ("chromium", "webkit")


def spine(root: Path) -> list[Path]:
    """Content documents in reading order (the OPF spine)."""
    container = ET.parse(root / "META-INF" / "container.xml").getroot()
    opf = root / container.find(".//{*}rootfile").attrib["full-path"]
    package = ET.parse(opf).getroot()
    items = {i.attrib["id"]: i.attrib["href"] for i in package.findall("./{*}manifest/{*}item")}
    return [opf.parent / unquote(items[r.attrib["idref"]]) for r in package.findall("./{*}spine/{*}itemref")]


def broken_links(docs: list[Path]) -> list[dict]:
    """Links to a document or an id the book does not have (links out of the book are not followed)."""
    ids: dict[Path, set[str]] = {}
    links: list[tuple[Path, str | None, str]] = []
    for doc in docs:
        tree = ET.parse(doc).getroot()
        ids[doc.resolve()] = {e.attrib["id"] for e in tree.iter() if "id" in e.attrib}
        owner: dict[ET.Element, str | None] = {tree: None}
        for parent in tree.iter():
            for child in parent:
                owner[child] = child.attrib.get("id", owner[parent])
        links += [(doc, owner[e], e.attrib["href"]) for e in tree.iter() if e.tag.endswith("}a") and "href" in e.attrib]
    out = []
    for doc, block_id, href in links:
        if ":" in href.split("#")[0].split("/")[0]:  # a scheme: the web, mail
            continue
        path, _, frag = href.partition("#")
        target = (doc.parent / unquote(path)).resolve() if path else doc.resolve()
        known = ids.get(target)
        if known is None and target.is_file() and not frag:
            continue  # a file of the book that is not a spine document (an image)
        if known is None or (frag and unquote(frag) not in known):
            out.append({"document": doc.name, "rule": "broken_link", "block_id": block_id, "tag": "a", "cls": None, "href": href})
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("epub", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--width", type=int, action="append")
    ap.add_argument("--font-scale", type=float, action="append")
    ap.add_argument("--height", type=int, default=844)
    ap.add_argument("--engine", choices=ENGINES, default="chromium")
    ns = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright  # here, so the link check runs without it

    widths, scales = ns.width or [390, 320], ns.font_scale or [1.0, 1.5]
    root = Path(tempfile.mkdtemp())
    with zipfile.ZipFile(ns.epub) as z:
        z.extractall(root)
    docs = spine(root)
    findings: list[dict] = broken_links(docs)
    with sync_playwright() as p:
        browser = getattr(p, ns.engine).launch()  # webkit: the engine family of Apple Books (ADR-095)
        version = browser.version
        page = browser.new_page(viewport={"width": widths[0], "height": ns.height})
        for doc in docs:
            for width in widths:
                page.set_viewport_size({"width": width, "height": ns.height})
                page.goto(doc.as_uri())
                page.wait_for_load_state("load")
                for scale in scales:
                    # the text size setting of a reader: the book's CSS sizes everything in em
                    page.evaluate("(pct) => { document.documentElement.style.fontSize = pct + '%'; }", round(scale * 100))
                    for f in page.evaluate(CHECK, ns.height):
                        findings.append({"document": doc.name, "width": width, "font_scale": scale, **f})
        browser.close()
    counts: dict[str, int] = {}
    for f in findings:
        counts[f["rule"]] = counts.get(f["rule"], 0) + 1
    report = {"schema": "techbook.reader-check", "schema_version": "0.1",
              "engine": {"name": ns.engine, "version": version},
              "screens": [{"width": w, "height": ns.height, "font_scale": s} for w in widths for s in scales],
              "documents": len(docs), "counts": counts, "findings": findings}
    ns.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
