"""Preservation checks (ADR-029, FR-025): what the PDF shows must survive into the book.

The other checks ask whether the EPUB is well formed and equals the IR. These compare
the IR with the source page by page and report review hints (never failures):

* ``preserve.text_missing``: characters of the PDF text layer that no block of the
  page shows. A character counts as shown when it is in a text, code or table block
  with a span on the page, inside the region of a figure or table of the page (it is
  in the picture), or in a page artifact (dropped on purpose). Text kept only in a
  figure's alt text, away from the figure, is missing.
* ``preserve.code_dropped``: characters a code block was read with (``observed_text``)
  that the book does not show in it: they are not in the code as written out
  (``logical_text``), nor in what was taken out of it on purpose (line numbers and
  callout marks, kept as annotations; a language badge, shown as the label). Whatever
  rule took them out, a reader who copies the code does not get them (ADR-117).
* ``preserve.graphic_uncovered``: a raster image or a cluster of drawn shapes (beyond
  rules and frames) that no figure, table or code region covers.
* ``preserve.running_header``: a short text block at the page edge whose text repeats
  at the same height on other pages (a running header or footer kept in the text).
* ``preserve.heading_repeats_title``: a heading inside a section that repeats the
  section's title.
* ``preserve.link_target``: a navigation entry whose target does not carry its title,
  or lands on a picture without text; a printed-TOC entry without a target or whose
  target page does not carry its text.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium

from pubify.engines import native
from pubify.geometry import bbox_to_canonical, crop_box, user_to_canonical

RULES = ("preserve.text_missing", "preserve.code_dropped", "preserve.graphic_uncovered", "preserve.running_header",
         "preserve.heading_repeats_title", "preserve.link_target")
MIN_MISSING_CHARS = 5
MAX_FINDINGS = 2000
MAX_CLUSTERED_SHAPES = 600
_TEXT_KINDS = ("heading", "paragraph", "list", "caption", "footnote", "reference", "callout")


_LEADERS = str.maketrans("", "", ".·…‥⋯•・_")  # and the "_" before a TOC page number (ADR-069)


def _n(s: str) -> str:
    """Text for comparison: NFKC, no white space, no leader dots (a printed table of
    contents is rebuilt without its dot leaders)."""
    return "".join(unicodedata.normalize("NFKC", s or "").split()).translate(_LEADERS)


_LEAD = re.compile(r"^\s*(?:(?:chapter|part|appendix|부록|第)\s*[0-9０-９ivxIVX]*\s*[章장부]?|[0-9０-９]+\s*[章장부]|[0-9０-９]+(?:[.\-][0-9０-９]+)*)[\s.:：]*", re.I)


def _title_key(s: str) -> str:
    """What a title must share with its target: its words after the number ("Chapter 1.",
    "1장", "3.2"), without punctuation, spacing or case; the number alone when that is all."""
    s = unicodedata.normalize("NFKC", s or "")
    rest = _LEAD.sub("", s, count=1)
    key = re.sub(r"[\W_]+", "", rest).casefold()
    return (key or re.sub(r"[\W_]+", "", s).casefold())[:8]


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inter(a, b) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _shown_text(b: dict) -> str:
    """The text of a block that a reader sees (a figure's alt text is not)."""
    c = b["content"]
    if b["kind"] == "code":
        return c.get("logical_text", "") + c.get("observed_text", "") + "".join(a.get("text", "") for a in c.get("annotations", []))
    if b["kind"] == "table":
        return "".join(x.get("text", "") for x in c.get("cells", []))
    if b["kind"] == "figure":
        return ""
    if "toc" in c:  # a printed-TOC entry shows its page label beside the text
        return c.get("text", "") + (c["toc"].get("label") or "")
    return c.get("text", "")


def check(ir: dict, pdf: Path) -> dict:
    """Run every check; returns the ``preservation`` record of the QA report."""
    findings: list[dict] = []
    by_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        for pi in {s["page_index"] for s in b["source_spans"]}:
            by_page.setdefault(pi, []).append(b)
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for g in ir["pages"]:
            pi = g["page_index"]
            page = doc[pi]
            try:
                m = user_to_canonical(crop_box(page), page.get_rotation())
                blocks = by_page.get(pi, [])
                pictures = [s["bbox"] for b in blocks if b["kind"] in ("figure", "table") for s in b["source_spans"] if s["page_index"] == pi]
                findings += _text(page, pi, m, blocks, pictures)
                covers = pictures + [s["bbox"] for b in blocks if b["kind"] == "code" for s in b["source_spans"] if s["page_index"] == pi]
                findings += _graphics(page, pi, m, g, covers)
            finally:
                page.close()
    finally:
        doc.close()
    findings = _without_ornaments(findings)
    findings += code_dropped(ir)
    findings += _running_headers(ir)
    findings += _repeated_titles(ir)
    findings += _links(ir, by_page)
    findings.sort(key=lambda f: (f["page_index"], RULES.index(f["rule"])))
    counts = {r: sum(1 for f in findings if f["rule"] == r) for r in RULES}
    return {"checked": True, "counts": counts, "pages": sorted({f["page_index"] for f in findings}),
            "findings": findings[:MAX_FINDINGS], "findings_total": len(findings)}


# ----------------------------------------------------------------------------- text


def _text(page, pi: int, m, blocks: list[dict], pictures: list) -> list[dict]:
    tp = page.get_textpage()
    try:
        lines = native._page_lines(tp)
    finally:
        tp.close()
    pool = Counter(_n("".join(_shown_text(b) for b in blocks)))
    joined = _n("".join(_shown_text(b) for b in blocks))
    outside: list[tuple[str, list[float]]] = []  # (normalized text, canonical box) of lines not in a picture
    for ln in lines:
        box = bbox_to_canonical(m, ln.box)
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if any(p[0] - 2 <= cx <= p[2] + 2 and p[1] - 2 <= cy <= p[3] + 2 for p in pictures):
            continue

        def shown(c) -> bool:
            b = bbox_to_canonical(m, c.box)
            x, y = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
            return any(p[0] - 2 <= x <= p[2] + 2 and p[1] - 2 <= y <= p[3] + 2 for p in pictures)

        if pictures and all(shown(c) for c in ln.chars):
            continue  # a line read across two pictures side by side, each showing its part (ADR-060)
        t = _n(ln.raw)
        if t:
            outside.append((t, box))
    need = Counter("".join(t for t, _ in outside))
    missing = sum((need - pool).values())
    if missing < MIN_MISSING_CHARS:
        return []
    lost = [(t, box) for t, box in outside if t not in joined]
    box = None
    if lost:
        t, box = max(lost, key=lambda x: len(x[0]))
    return [{"rule": "preserve.text_missing", "page_index": pi, "count": missing,
             "message": f"{missing} character(s) of the page's text are not shown in the book" + (f" ({len(lost)} line(s) not found)" if lost else ""),
             **({"bbox": [round(v, 2) for v in box]} if box else {})}]


# ----------------------------------------------------------------------------- code


def _ink(s: str) -> str:
    return "".join(unicodedata.normalize("NFKC", s or "").split())


def code_dropped(ir: dict) -> list[dict]:
    """Code blocks that do not show every character they were read with. The page check
    above counts a code block's ``observed_text`` as shown, so a rule that takes a line
    out of ``logical_text`` passes it, and the round trip compares the EPUB with the
    ``logical_text`` the rule left. This compares the two texts of the block itself.
    A block whose text a person or a reviewer model set is not compared."""
    out = []
    for b in ir["blocks"]:
        c = b["content"]
        if b["kind"] != "code" or not c.get("observed_text"):
            continue
        if c.get("evidence_grade") in ("logical_reviewed", "byte_exact_source") or "model_fix" in b.get("provenance", {}).get("transforms", []):
            continue
        shown = Counter(_ink(c.get("logical_text", "") + (c.get("language") or "") + "".join(a.get("text", "") for a in c.get("annotations", []))))
        lost = Counter(_ink(c["observed_text"])) - shown
        n = sum(lost.values())
        if not n:
            continue
        seen = Counter(_ink(c.get("logical_text", "")))
        lines = [ln.strip() for ln in c["observed_text"].split("\n") if _ink(ln) and Counter(_ink(ln)) - seen]
        sp = b["source_spans"][0]
        out.append({"rule": "preserve.code_dropped", "page_index": sp["page_index"], "block_id": b["id"], "bbox": sp["bbox"], "count": n,
                    "message": f"{n} character(s) read in this code are not in the code of the book" + (f": {lines[0][:40]!r}" if lines else "")})
    return out


# ----------------------------------------------------------------------------- graphics


def _graphics(page, pi: int, m, geom: dict, covers: list) -> list[dict]:
    pw, ph = geom["canonical_width"], geom["canonical_height"]
    page_area = pw * ph
    out = []

    def covered(box) -> bool:
        a = _area(box)
        return a <= 0 or sum(_inter(box, c) for c in covers) / a >= 0.5

    def edge(box) -> bool:
        return box[3] < 0.07 * ph or box[1] > 0.94 * ph

    for img in native._page_images(page, page_area):
        box = bbox_to_canonical(m, img)
        if not covered(box) and not edge(box) and _area(box) < 0.8 * page_area:
            out.append({"rule": "preserve.graphic_uncovered", "page_index": pi, "bbox": [round(v, 2) for v in box],
                        "message": "an image of the page is not shown as a figure"})
    h, v, other, rects = native._page_paths(page)
    shapes = [p[:4] for p in other] + [r[:4] for r in rects]
    shapes = [s for s in shapes if _area(s) < 0.8 * page_area]
    lines = list(h) + list(v)
    everything = shapes + lines
    if len(everything) > MAX_CLUSTERED_SHAPES:
        # thousands of paths are one drawing (a chart, a map); clustering them is quadratic
        whole = (min(i[0] for i in everything), min(i[1] for i in everything), max(i[2] for i in everything), max(i[3] for i in everything))
        groups = [(whole, len(everything), everything)]
    else:
        groups = native._cluster(everything, pad=8.0, members=True)
    is_shape = set(shapes)
    todo = list(groups)
    while todo:
        box, count, items = todo.pop()
        # a frame or background around the rest (85% of the cluster) is decoration: look
        # at what is inside it, grouped again (a text box may hold a small diagram)
        inner = [it for it in items if _area(it[:4]) < 0.85 * _area(box)]
        if len(inner) < len(items) and 0 < len(inner) <= MAX_CLUSTERED_SHAPES:
            todo += native._cluster(inner, pad=8.0, members=True)
            continue
        w, hgt = box[2] - box[0], box[3] - box[1]
        # the parts of a diagram: shapes smaller than the drawing and not flat. Bands
        # behind code lines, highlighter marks and rules are as wide as their group or flat;
        # a column of cells (memory slots) is as wide as its group but each cell is boxy
        parts = [it for it in items if it in is_shape
                 and ((it[2] - it[0]) < 0.6 * w or (it[2] - it[0]) < 3 * (it[3] - it[1]))
                 and (it[2] - it[0]) < 6 * (it[3] - it[1]) and (it[3] - it[1]) < 6 * (it[2] - it[0])]
        if len(parts) < 3:
            continue
        cbox = bbox_to_canonical(m, box)
        if cbox[2] - cbox[0] < 30 or cbox[3] - cbox[1] < 15 or edge(cbox) or covered(cbox):
            continue
        if cbox[2] < 0.08 * pw or cbox[0] > 0.92 * pw:
            continue  # index tabs at the side of the page
        out.append({"rule": "preserve.graphic_uncovered", "page_index": pi, "bbox": [round(v, 2) for v in cbox], "count": len(items),
                    "message": f"a drawing of {len(items)} shapes is not shown as a figure"})
    return out


def _without_ornaments(findings: list[dict], repeats: int = 3) -> list[dict]:
    """Drop drawings of the same size that recur on several pages: the book's own
    ornaments (a quiz banner, the icon beside a heading, a section badge), not content."""
    def key(f):
        b = f["bbox"]
        return (round((b[2] - b[0]) / 2), round((b[3] - b[1]) / 2))

    pages: dict[tuple, set[int]] = {}
    for f in findings:
        if f["rule"] == "preserve.graphic_uncovered":
            pages.setdefault(key(f), set()).add(f["page_index"])
    return [f for f in findings if f["rule"] != "preserve.graphic_uncovered" or len(pages[key(f)]) < repeats]


# ----------------------------------------------------------------------------- structure


def _running_headers(ir: dict) -> list[dict]:
    geo = {p["page_index"]: p for p in ir["pages"]}
    seen: dict[tuple, list[dict]] = {}
    for b in ir["blocks"]:
        if b["kind"] not in ("heading", "paragraph", "caption"):
            continue
        text = _n(b["content"].get("text", ""))
        s = b["source_spans"][0]
        hgt = geo[s["page_index"]]["canonical_height"]
        y0, y1 = s["bbox"][1], s["bbox"][3]
        zone = "top" if y1 <= 0.12 * hgt else "bottom" if y0 >= 0.90 * hgt else None
        if zone and 0 < len(text) <= 60:
            seen.setdefault((text, zone, round(y0 / 3)), []).append(b)
    out = []
    for (text, zone, _), group in seen.items():
        pages = {b["source_spans"][0]["page_index"] for b in group}
        if len(pages) < 2:
            continue
        for b in group:
            s = b["source_spans"][0]
            out.append({"rule": "preserve.running_header", "page_index": s["page_index"], "block_id": b["id"], "bbox": s["bbox"],
                        "message": f"the same text sits at the {zone} of {len(pages)} pages: a running header or footer kept as {b['kind']}"})
    return out


def _repeated_titles(ir: dict) -> list[dict]:
    by_id = {b["id"]: b for b in ir["blocks"]}
    out = []
    for s in ir["sections"]:
        title = _n(s.get("title", ""))
        if not title or s["id"] == "sec-front":
            continue
        for i in s["block_ids"][1:]:
            b = by_id.get(i)
            if b and b["kind"] == "heading" and _n(b["content"].get("text", "")) == title:
                sp = b["source_spans"][0]
                out.append({"rule": "preserve.heading_repeats_title", "page_index": sp["page_index"], "block_id": b["id"], "bbox": sp["bbox"],
                            "message": "a heading inside the section repeats the section's title"})
    return out


def _links(ir: dict, by_page: dict[int, list[dict]]) -> list[dict]:
    by_id = {b["id"]: b for b in ir["blocks"]}
    out = []

    def page_text(pi: int) -> str:
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", "".join(
            _shown_text(b) or b["content"].get("alt", "") for b in by_page.get(pi, [])))).casefold()

    for s in ir["sections"]:
        title = _title_key(s.get("title", ""))
        if s["id"] == "sec-front" or not title:
            continue
        first = next((by_id[i] for i in s["block_ids"] if i in by_id and by_id[i]["kind"] != "page_artifact"), None)
        if first is None:
            continue  # shares its anchor with the next section
        pi = first["source_spans"][0]["page_index"]
        if title in page_text(pi):
            continue
        if first["kind"] == "figure" and not _n(first["content"].get("alt", "")):
            msg = f"navigation entry '{s['title'][:30]}' lands on a picture without text"
        else:
            msg = f"navigation entry '{s['title'][:30]}' lands on a page that does not carry its title"
        out.append({"rule": "preserve.link_target", "page_index": pi, "block_id": first["id"], "message": msg})
    for b in ir["blocks"]:
        toc = b["content"].get("toc") if b["kind"] == "list" else None
        if toc is None:
            continue
        sp = b["source_spans"][0]
        entry = _title_key(b["content"].get("text", ""))
        target = toc.get("target_page")
        if target is None:
            out.append({"rule": "preserve.link_target", "page_index": sp["page_index"], "block_id": b["id"],
                        "message": "printed table of contents entry has no target"})
        elif entry and entry not in page_text(target):
            out.append({"rule": "preserve.link_target", "page_index": sp["page_index"], "block_id": b["id"],
                        "message": f"printed table of contents entry points at page index {target}, which does not carry its text"})
    return out
