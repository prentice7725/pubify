"""Mobile-width rendering check for EPUB content documents (M0c REQ-05).

Runs under the Playwright environment (stdlib + playwright only, no project
imports). For every spine document of every EPUB it loads the XHTML in
Chromium at 320/375/390 px, saves a full-page screenshot and measures:

* page_overflow_px - horizontal scroll width beyond the viewport
* pre_overflow     - <pre> blocks wider than their box (would need scrolling)
* img_overflow     - images reaching past the viewport edge
* table_overflow   - tables wider than the viewport
* min_pre_font_px  - smallest computed font size used for code

This is a browser approximation. It is NOT a reader test: Apple Books
pagination and fonts differ (reader_status stays NOT_TESTED until M1).

    <playwright-python> bench/mobile_check.py OUT_DIR name=EPUB [name=EPUB ...]

Set MOBILE_NO_SHOTS=1 to measure without saving screenshots (whole books).
"""
from __future__ import annotations

import json
import os
import posixpath
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from playwright.sync_api import sync_playwright

WIDTHS = (320, 375, 390)
HEIGHT = 740
MEASURE = """() => {
  const vw = window.innerWidth;
  const de = document.documentElement;
  const pres = [...document.querySelectorAll('pre')];
  const imgs = [...document.querySelectorAll('img')];
  const tables = [...document.querySelectorAll('table')];
  return {
    page_overflow_px: Math.max(0, de.scrollWidth - de.clientWidth),
    pre_count: pres.length,
    pre_overflow: pres.filter(p => p.scrollWidth > p.clientWidth + 1).length,
    img_count: imgs.length,
    img_overflow: imgs.filter(i => i.getBoundingClientRect().right > vw + 1).length,
    table_count: tables.length,
    table_overflow: tables.filter(t => t.getBoundingClientRect().width > vw + 1).length,
    min_pre_font_px: pres.length ? Math.min(...pres.map(p => parseFloat(getComputedStyle(p).fontSize))) : null,
    height_px: de.scrollHeight,
  };
}"""


def spine_docs(root: Path) -> list[Path]:
    container = ET.parse(root / "META-INF" / "container.xml").getroot()
    opf_rel = container.find(".//{urn:oasis:names:tc:opendocument:xmlns:container}rootfile").attrib["full-path"]
    opf = ET.parse(root / opf_rel).getroot()
    o = "{http://www.idpf.org/2007/opf}"
    items = {i.attrib["id"]: i.attrib for i in opf.iter(f"{o}item")}
    base = posixpath.dirname(opf_rel)
    docs = []
    for ref in opf.iter(f"{o}itemref"):
        it = items.get(ref.attrib.get("idref"))
        if it and "nav" not in it.get("properties", ""):
            docs.append(root / posixpath.join(base, it["href"]))
    return docs


def main(argv: list[str]) -> int:
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for spec in argv[1:]:
            name, epub = spec.split("=", 1)
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                with zipfile.ZipFile(epub) as z:
                    z.extractall(root)
                for n, doc in enumerate(spine_docs(root)):
                    for w in WIDTHS:
                        page = browser.new_page(viewport={"width": w, "height": HEIGHT})
                        page.goto(doc.resolve().as_uri())
                        page.wait_for_load_state("load")
                        m = page.evaluate(MEASURE)
                        if not os.environ.get("MOBILE_NO_SHOTS"):
                            page.screenshot(path=str(out / f"{name}__doc{n}__{w}.png"), full_page=True)
                        page.close()
                        results.append({"name": name, "doc": n, "width": w, **m})
        browser.close()
    (out / "mobile.json").write_text(json.dumps(results, indent=1), encoding="utf-8")
    print(json.dumps({"documents": len(results)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
