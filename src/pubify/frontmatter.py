"""Front matter that does not reflow well: the cover page and printed tables of contents.

Seen on device (F-20):

* A designed cover was split into loose text and a cropped picture
  ("클라우드네이티브G o" above the artwork). The cover page becomes one
  full-page image; its text is kept as the image's alt text.
* A printed TOC was merged into paragraphs (one paragraph per indented group)
  or justified across the screen with its dot leaders. Each TOC row becomes one
  entry: leaders are dropped, the page number is kept, and the entry links to
  the target page. The target comes from the PDF's own link annotation when
  there is one, else from the printed page number (page labels, or an offset
  learned from rows that match outline items).

A TOC page is a page after a TOC title ("목차", "CONTENTS", "目次", or an
outline item with that title) where at least half the rows carry a page
number or a link; following pages continue the TOC while the same holds.
"""
from __future__ import annotations

import ctypes
import functools
import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from pubify.engines.native import _page_lines
from pubify.geometry import apply, crop_box

TOC_TITLE = re.compile(r"^\s*(목\s*차|차\s*례|contents|table\s+of\s+contents|目\s*次|もくじ)\s*$", re.I)
COVER_TITLE = re.compile(r"^\s*(cover|표지|表紙|カバー)\s*$", re.I)
_LEADER = re.compile(r"(?:\s*[.·…‥・․⋯_]){3,}\s*")
_PAGE_REF = re.compile(r"^(?:(.*?\S)\s+|(.*?\D))?(\d{1,4}|[ivxlcdm]{1,7})$", re.I)
_CHAPTER_LABEL = re.compile(r"^(chapter|part|lesson)\s*\d+$", re.I)
_CHAPTER_LIKE = re.compile(r"^(chapter|part|appendix|부록|제?\s*\d+\s*[장부편]|第\s*\d+\s*[章部編]|序\s*章|付録)", re.I)
_SECTION_NO = re.compile(r"^(\d+(?:\.\d+)+)\.?\s")
_NUMBERED_TITLE = re.compile(r"^(chapter|part|section|appendix|lesson|step|day|제|第)$", re.I)
_FOLIO = re.compile(r"^\s*(\d{1,4}|[ivxlcdm]{1,7})\s*$", re.I)
# entries run in on one line, "3.1.1 LangChain 45 / 3.1.2 LlamaIndex 46": a slash after
# a page number and before a section number divides them
_RUN_IN = re.compile(r"(?<=\d)\s*[/／∕]\s*(?=\d+(?:\.\d+)+\.?\s)")
_SLASHES = "/／∕"
_CONTENT = {"paragraph", "heading", "list", "caption", "callout", "reference"}
MAX_TOC_PAGES = 30


@dataclass
class Row:
    parts: list[tuple[float, str]] = field(default_factory=list)  # (x0, text)
    box: list[float] = field(default_factory=lambda: [1e9, 1e9, -1e9, -1e9])
    base: float = 0.0
    size: float = 10.0
    target: int | None = None
    label: str | None = None
    text: str = ""
    boxes: list = field(default_factory=list)
    indent: float | None = None  # where the entry starts when its box does not say (a centred entry)

    @property
    def left(self) -> float:
        return self.box[0] if self.indent is None else self.indent

    def add(self, x0: float, text: str, box) -> None:
        self.parts.append((x0, text))
        self.boxes.append(box)
        self.box = [min(self.box[0], box[0]), min(self.box[1], box[1]), max(self.box[2], box[2]), max(self.box[3], box[3])]


def _norm(s: str) -> str:
    return re.sub(r"[\W_]+", "", s).lower()


def _page_text_blocks(ir: dict) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        out.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    return out


# ----------------------------------------------------------------------------- cover


COVER_GROUND = 0.8      # of the page under drawn colour: the page is artwork, not a page of text
COVER_SHAPE = 0.05      # of the page: a filled shape this large is part of the ground
COVER_TEXT = 600        # characters: more than this on the page is a page to read
_WHITE = 245            # a fill this light in every channel is paper, not artwork


def drawn_ground(pdf: Path, page_index: int, cells: int = 24) -> float:
    """The share of a page that lies under large shapes filled with a colour. A cover
    drawn as vectors (tinted fields, the title set as text over them) holds no picture,
    and its ground is what tells it from a page of text (ADR-119). White fills are left
    out: some books paint the paper of every page."""
    from pubify.engines.native import _clip, _path_bounds
    from pubify.geometry import crop_box

    doc = pdfium.PdfDocument(str(pdf))
    try:
        page = doc[page_index]
        try:
            crop = crop_box(page)
            width, height = crop[2] - crop[0], crop[3] - crop[1]
            if width <= 0 or height <= 0:
                return 0.0
            under = [[False] * cells for _ in range(cells)]
            for obj in page.get_objects(max_depth=3):
                if obj.type != pdfium_c.FPDF_PAGEOBJ_PATH:
                    continue
                fill, stroke = ctypes.c_int(0), ctypes.c_int(0)
                pdfium_c.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(fill), ctypes.byref(stroke))
                if not fill.value:
                    continue
                l, b, r, t = _clip(_path_bounds(obj), crop)
                if (r - l) * (t - b) < COVER_SHAPE * width * height:
                    continue
                rgba = [ctypes.c_uint(0) for _ in range(4)]
                if not pdfium_c.FPDFPageObj_GetFillColor(obj.raw, *(ctypes.byref(c) for c in rgba)):
                    continue
                if rgba[3].value == 0 or all(c.value >= _WHITE for c in rgba[:3]):
                    continue
                for y in range(cells):
                    cy = crop[1] + (y + 0.5) * height / cells
                    if b <= cy <= t:
                        for x in range(cells):
                            if l <= crop[0] + (x + 0.5) * width / cells <= r:
                                under[y][x] = True
            return sum(map(sum, under)) / (cells * cells)
        finally:
            page.close()
    finally:
        doc.close()


def cover_page(ir: dict, outline_items: list[dict], pdf: Path | None = None) -> int | None:
    """Turn the cover page into one full-page figure; return its page index or None.

    The cover is the page of an outline item titled "Cover"/"표지"/"表紙", else
    page 0 when it holds no code or table and either a large picture (>= 40 % of the
    page) or, with ``pdf`` given, a drawn ground: coloured shapes under most of the
    page and little text (``drawn_ground``). A page that is already a single full-page
    figure is left alone.
    """
    geo = {p["page_index"]: p for p in ir["pages"]}
    by_page = _page_text_blocks(ir)
    named = [i["page_index"] for i in outline_items if i.get("page_index") is not None and COVER_TITLE.match(i.get("title") or "")]
    pi = named[0] if named else 0
    if pi not in geo or pi not in by_page:
        return None
    g = geo[pi]
    area = g["canonical_width"] * g["canonical_height"]
    blocks = [b for b in by_page[pi] if b["kind"] != "page_artifact"]
    figs = [b for b in blocks if b["kind"] == "figure"]

    def frac(b):
        x0, y0, x1, y1 = b["source_spans"][0]["bbox"]
        return (x1 - x0) * (y1 - y0) / area

    if len(blocks) == 1 and figs and frac(figs[0]) >= 0.9:
        return None
    if not named:
        if any(b["kind"] in ("code", "table") for b in blocks):
            return None
        if not figs or max(frac(b) for b in figs) < 0.4:
            letters = sum(len(b["content"].get("text") or "") for b in blocks)
            if pdf is None or letters > COVER_TEXT or drawn_ground(pdf, pi) < COVER_GROUND:
                return None
    texts = [b["content"].get("text") or b["content"].get("alt") or "" for b in blocks]
    alt = " ".join(t for t in texts if t).strip()[:300] or "cover"
    cover = {
        "id": f"p{pi}-cover", "kind": "figure",
        "source_spans": [{"page_index": pi, "bbox": [0.0, 0.0, g["canonical_width"], g["canonical_height"]], "order": 0}],
        "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
        "provenance": {"engine": "native", "engine_version": blocks[0]["provenance"]["engine_version"] if blocks else "0", "transforms": ["cover_page"]},
        "content": {"asset_id": f"p{pi}-cover-img", "origin": "mixed", "alt": alt},
    }
    gone = {b["id"] for b in blocks}
    first = next(i for i, b in enumerate(ir["blocks"]) if b["id"] in gone)
    ir["blocks"] = [b for b in ir["blocks"][:first] if b["id"] not in gone] + [cover] + [b for b in ir["blocks"][first:] if b["id"] not in gone]
    return pi


LEAF_PICTURE = 0.5  # of the page under pictures: a leaf of the front matter that is a picture


def picture_leaves(ir: dict) -> list[int]:
    """A leaf of the front matter that is mostly picture becomes one picture of the page.

    A title page drawn like the cover (art across the page, the title and the authors set
    over it) comes out of the engine as the art cut where the words stand, in two or
    three pieces, and the words as paragraphs after them: three screens for one page.
    A leaf (``xhtml.front_leaves``: a page of the front matter with a few words, none of
    them running on) whose pictures cover LEAF_PICTURE of the page is shown as the page
    itself, its words kept as the picture's alt text (ADR-123). Runs after the sections
    are built; returns the page indexes.
    """
    from pubify.publish.xhtml import front_leaves

    geo = {p["page_index"]: p for p in ir["pages"]}
    done = []
    for pi in sorted(front_leaves(ir)):
        g = geo[pi]
        area = g["canonical_width"] * g["canonical_height"]
        blocks = [b for b in ir["blocks"] if b["kind"] != "page_artifact" and b["source_spans"][0]["page_index"] == pi]
        figs = [b for b in blocks if b["kind"] == "figure"]
        covered = sum((x1 - x0) * (y1 - y0) for x0, y0, x1, y1 in (b["source_spans"][0]["bbox"] for b in figs))
        if len(blocks) < 2 or not figs or covered < LEAF_PICTURE * area:
            continue  # one picture is the leaf already; a leaf of words stays words
        texts = [b["content"].get("alt" if b["kind"] == "figure" else "text") or "" for b in blocks]
        leaf = {
            "id": f"p{pi}-leaf", "kind": "figure",
            "source_spans": [{"page_index": pi, "bbox": [0.0, 0.0, g["canonical_width"], g["canonical_height"]], "order": 0}],
            "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
            "provenance": {"engine": "native", "engine_version": blocks[0]["provenance"]["engine_version"], "transforms": ["leaf_page"]},
            "content": {"asset_id": f"p{pi}-leaf-img", "origin": "mixed", "alt": " ".join(t for t in texts if t).strip()[:300] or "title page"},
        }
        gone = {b["id"] for b in blocks}
        first = next(i for i, b in enumerate(ir["blocks"]) if b["id"] in gone)
        ir["blocks"] = [b for b in ir["blocks"][:first] if b["id"] not in gone] + [leaf] + [b for b in ir["blocks"][first:] if b["id"] not in gone]
        for sec in ir.get("sections", []):
            if gone & set(sec["block_ids"]):
                at = next(i for i, x in enumerate(sec["block_ids"]) if x in gone)
                sec["block_ids"] = [x for x in sec["block_ids"][:at] if x not in gone] + [leaf["id"]] + [x for x in sec["block_ids"][at:] if x not in gone]
        done.append(pi)
    return done


# ----------------------------------------------------------------------------- printed TOC


def _links(doc, page, m) -> list[tuple[list[float], int]]:
    """(canonical rect, target page index) of internal link annotations."""
    out = []
    pos, link = ctypes.c_int(0), pdfium_c.FPDF_LINK()
    while pdfium_c.FPDFLink_Enumerate(page.raw, ctypes.byref(pos), ctypes.byref(link)):
        dest = pdfium_c.FPDFLink_GetDest(doc.raw, link)
        if not dest:
            action = pdfium_c.FPDFLink_GetAction(link)
            dest = pdfium_c.FPDFAction_GetDest(doc.raw, action) if action else None
        if not dest:
            continue
        target = pdfium_c.FPDFDest_GetDestPageIndex(doc.raw, dest)
        rect = pdfium_c.FS_RECTF()
        if target < 0 or not pdfium_c.FPDFLink_GetAnnotRect(link, ctypes.byref(rect)):
            continue
        x0, y0 = apply(m, rect.left, rect.top)
        x1, y1 = apply(m, rect.right, rect.bottom)
        out.append(([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], target))
    return out


@functools.lru_cache(maxsize=64)
def _read_again(pdf: str, stamp: tuple, pi: int, lang: str) -> list:
    """The lines of a page that was read off its picture, read once more: the IR keeps the
    text of its blocks, not the lines they were made of (ADR-128). ``stamp`` is the
    file's size and time, so another file at the same place is read anew."""
    from pubify.engines import ocr

    doc = pdfium.PdfDocument(pdf)
    try:
        page = doc[pi]
        try:
            return ocr.page_lines(page, crop_box(page), lang)[0]
        finally:
            page.close()
    finally:
        doc.close()


def _rows(doc, pi: int, geo: dict, blocks: list[dict], read: tuple | None = None) -> list[Row]:
    """Text rows (lines sharing a baseline) inside the page's text blocks. ``read`` is
    (the PDF's path, its stamp, the language) when pages were read by OCR: such a page
    has no text layer, and its rows are the lines the reader finds on it."""
    m = geo["user_to_canonical"]
    areas = [b["source_spans"][0]["bbox"] for b in blocks if b["kind"] in _CONTENT]
    # an entry at the top of a page can pass for a running head ("듀라한 … 036", KO-SCP
    # 10쪽); its lines join, but a row of them alone needs a page number or a link
    furniture = [b["source_spans"][0]["bbox"] for b in blocks if b["kind"] == "page_artifact"]
    page = doc[pi]
    tp = page.get_textpage()
    try:
        lines, aside = [], []
        layer = _page_lines(tp)
        if read is not None and any("ocr" in b["provenance"]["transforms"] for b in blocks):
            layer = _read_again(read[0], read[1], pi, read[2])
        for ln in layer:
            if not ln.text:
                continue
            l, b, r, t = ln.box
            x0, y1 = apply(m, l, b)
            x1, y0 = apply(m, r, t)
            box = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            inside = any(a[0] - 2 <= cx <= a[2] + 2 and a[1] - 2 <= cy <= a[3] + 2 for a in areas)
            if not inside and not any(a[0] - 2 <= cx <= a[2] + 2 and a[1] - 2 <= cy <= a[3] + 2 for a in furniture):
                continue
            base = apply(m, ln.x0, ln.baseline)[1]
            if not inside:
                for text, (pl, pr) in _run_in_pieces(ln):
                    u0, v0 = apply(m, pl, b)
                    u1, v1 = apply(m, pr, t)
                    aside.append([min(u0, u1), min(v0, v1), max(u0, u1), max(v0, v1)])
                    lines.append((base, aside[-1], text, ln.size))
                continue
            for text, (pl, pr) in _run_in_pieces(ln):
                u0, v0 = apply(m, pl, b)
                u1, v1 = apply(m, pr, t)
                lines.append((base, [min(u0, u1), min(v0, v1), max(u0, u1), max(v0, v1)], text, ln.size))
        links = _links(doc, page, m)
    finally:
        tp.close()
        page.close()
    lines.sort(key=lambda t: (t[0], t[1][0]))
    rows: list[Row] = []
    for base, box, text, size in lines:
        row = rows[-1] if rows and abs(rows[-1].base - base) <= 0.5 * min(rows[-1].size, size) else None
        if row is None:
            row = Row(base=base, size=size)
            rows.append(row)
        row.add(box[0], text, box)
    rows = _column_order([piece for r in rows for piece in _split_columns(r)])
    for row in rows:
        best, best_ov = None, 0.0
        for rect, target in links:
            ov = min(rect[3], row.box[3]) - max(rect[1], row.box[1])
            if ov > best_ov and min(rect[2], row.box[2]) > max(rect[0], row.box[0]):
                best, best_ov = target, ov
        if best is not None and best_ov >= 0.3 * (row.box[3] - row.box[1]):
            row.target = best
        raw = " ".join(t for _, t in sorted(row.parts))
        text = _LEADER.sub(" ", raw).strip()
        row.text = text
        mt = _PAGE_REF.match(text)
        if not mt or not (mt.group(1) or mt.group(2)) or TOC_TITLE.match(text):
            continue
        head, num = (mt.group(1) or mt.group(2)).rstrip(), mt.group(3)
        # "이 책의 계량법 ∙ 003"; "들어가며 _4" (ADR-069): a mark between title and number
        bare = re.sub(r"\s*[∙·•・|_]+$", "", head)
        marked = bool(bare) and bare != head and (mt.group(1) is not None or head.endswith("_"))
        head = bare or head
        separated = marked or bool(_LEADER.search(raw)) or sorted(row.parts)[-1][1].strip() == num
        if num.isdigit():
            # "Chapter 01" / "Part 2": the number belongs to the title, not a page
            ok = separated or (mt.group(1) and not _NUMBERED_TITLE.match(head))
        else:
            ok = separated and num.islower()
        if ok:
            row.text, row.label = head, num
    # a row that is only a number is the page's own folio ("xix"), not an entry
    rows = [r for r in rows if not all(any(bx is a for a in aside) for bx in r.boxes)
            or ((r.label or r.target is not None) and not TOC_TITLE.match(r.text))]  # not a running "CONTENTS 5"
    rows = _stacked(rows)
    return [r for r in rows if r.target is not None or not _FOLIO.match(r.text)]


STACK_MIN = 3  # page numbers set under their titles: fewer are a folio or a number in the text


def _stacked(rows: list[Row]) -> list[Row]:
    """Entries set as a stack, the page number on a line of its own under the title.

    "1장" / "숲의 나라" / "007", each line centred (ADR-128): the number is the
    entry's page, and the lines over it, up to the entry before, are its title. Such
    entries start where their lines happen to, so they are all of one depth."""
    def plain(r: Row) -> bool:
        return r.label is None and r.target is None and not TOC_TITLE.match(r.text)

    def number(r: Row) -> bool:
        return plain(r) and r.text.strip().isdigit() and len(r.text.strip()) <= 4

    def under(r: Row, above: Row) -> bool:  # the next line of the same stack
        size = max(r.size, above.size)
        return (0 < r.base - above.base <= 2.5 * size
                and abs((r.box[0] + r.box[2]) - (above.box[0] + above.box[2])) / 2 <= 1.5 * size)

    # a contents page is set one way: where entries carry their page beside them, a number
    # under a line is something else, and under "CHAPTER" it is the chapter's own ("03")
    if any((r.label or r.target is not None) and not TOC_TITLE.match(r.text) for r in rows):
        return rows
    numbers = [i for i in range(1, len(rows)) if number(rows[i]) and plain(rows[i - 1]) and not number(rows[i - 1])
               and not _NUMBERED_TITLE.match(rows[i - 1].text.strip()) and under(rows[i], rows[i - 1])]
    if len(numbers) < STACK_MIN:
        return rows
    gone: set[int] = set()
    for i in numbers:
        k = i - 1
        while k > 0 and plain(rows[k - 1]) and not number(rows[k - 1]) and under(rows[k], rows[k - 1]):
            k -= 1
        entry = rows[k]
        for r in rows[k + 1:i + 1]:
            entry.box = [min(entry.box[0], r.box[0]), min(entry.box[1], r.box[1]), max(entry.box[2], r.box[2]), max(entry.box[3], r.box[3])]
            entry.parts += r.parts
            entry.boxes += r.boxes
        entry.text = " ".join(r.text for r in rows[k:i])
        entry.label, entry.indent = rows[i].text.strip(), 0.0
        gone.update(range(k + 1, i + 1))
    return [r for n, r in enumerate(rows) if n not in gone]


def _run_in_pieces(ln) -> list[tuple[str, tuple[float, float]]]:
    """A line's entries run in one after another, each with its stretch in user space;
    the line itself when it holds one."""
    whole = [(ln.text, (ln.box[0], ln.box[2]))]
    cuts = list(_RUN_IN.finditer(ln.text))
    slashes = [c for c in ln.chars if c.ch in _SLASHES]
    if not cuts or len(slashes) != sum(ln.text.count(ch) for ch in _SLASHES):
        return whole
    out, start, left = [], 0, ln.box[0]
    for mt in cuts:
        k = sum(ln.text[:mt.start()].count(ch) for ch in _SLASHES) + sum(mt.group().count(ch) for ch in _SLASHES) - 1
        sl = slashes[k]
        out.append((ln.text[start:mt.start()].strip(), (left, sl.box[0])))
        start, left = mt.end(), sl.box[2]
    out.append((ln.text[start:].strip(), (left, ln.box[2])))
    return out


def _ends_entry(raw: str) -> bool:
    """A title followed by its page number ("Prologue ∙ 002"); not "Chapter 1" or a bare
    number, which start an entry whose title follows on the same line."""
    text = _LEADER.sub(" ", raw).strip()
    mt = _PAGE_REF.match(text)
    if not mt or not (mt.group(1) or mt.group(2)) or not mt.group(3).isdigit():
        return False
    return not (_CHAPTER_LABEL.match(text) or _NUMBERED_TITLE.match((mt.group(1) or mt.group(2)).strip()))


def _split_columns(row: Row) -> list[Row]:
    """Columns side by side: an entry that already ends in its page number, far left of
    the next text on the row, is a row of its own ("Prologue ∙ 002" | "10분 간단 요리")."""
    parts = sorted(zip(row.parts, row.boxes), key=lambda t: t[0][0])
    out: list[Row] = []
    cur = Row(base=row.base, size=row.size)
    for (x0, text), box in parts:
        if (cur.parts and (box[0] - cur.box[2] > 2.5 * row.size or _SECTION_NO.match(text))
                and not _FOLIO.match(text)  # a lone number is the page of the entry before it ("SCP-049 … 138")
                and _ends_entry(" ".join(t for _, t in cur.parts))):
            out.append(cur)
            cur = Row(base=row.base, size=row.size)
        cur.add(x0, text, box)
    out.append(cur)
    return out


def _column_order(rows: list[Row]) -> list[Row]:
    """Rows of a TOC set in columns, read one column at a time. Columns are runs of
    left edges far apart (more than four text sizes) that no row to their left runs
    into; a deep indent under long chapter titles stays in its column."""
    if len(rows) < 2:
        return rows
    size = statistics.median(r.size for r in rows)
    lefts = sorted({round(r.box[0], 1) for r in rows})
    starts = [lefts[0]] + [b for a, b in zip(lefts, lefts[1:]) if b - a > 4 * size
                           and not any(r.box[0] < b - 0.5 and r.box[2] > b for r in rows)]
    if len(starts) == 1:
        return rows

    def col(r):
        return max(k for k, x in enumerate(starts) if r.box[0] >= x - 0.5)

    return sorted(rows, key=lambda r: (col(r), r.base))


def _is_toc(rows: list[Row]) -> bool:
    body = [r for r in rows if not TOC_TITLE.match(r.text)]
    refs = sum(1 for r in body if r.label or r.target is not None)
    return len(body) >= 4 and refs >= 0.5 * len(body)


def _describes(row: Row, above: Row) -> bool:
    """A row without a page set well smaller right under an entry with one."""
    return ((above.label or above.target is not None) and not (row.label or row.target is not None)
            and row.size <= 0.8 * above.size and 0 < row.base - above.base <= 3 * above.size)


def _merge_wrapped(rows: list[Row]) -> list[Row]:
    """Join rows that are one entry.

    * "Chapter 01" alone on a row, followed by the chapter title;
    * a row without a reference followed by an indented row of the same size
      that has one (a wrapped long entry).
    """
    out: list[Row] = []
    i = 0
    while i < len(rows):
        r = rows[i]
        n = rows[i + 1] if i + 1 < len(rows) else None
        plain = r.label is None and r.target is None and not TOC_TITLE.match(r.text)
        if n is not None and plain and n.base - r.base < 2.5 * max(r.size, n.size):
            label_only = _CHAPTER_LABEL.match(r.text) is not None
            wrapped = ((n.label or n.target is not None) and n.box[0] > r.box[0] + 0.5 * r.size
                       and abs(n.size - r.size) <= 0.2 * r.size)
            if label_only or wrapped:
                n.text = f"{r.text} {n.text}"
                n.box = [min(r.box[0], n.box[0]), r.box[1], max(r.box[2], n.box[2]), n.box[3]]
                n.parts = r.parts[:1] + n.parts
                out.append(n)
                i += 2
                continue
        if out and _describes(r, out[-1]):
            # a line set well smaller under an entry describes it (KO-SCP 차례: "케찰코아틀
            # 018" over "▲최고신 △생명창조 …"): it reads on in that entry
            out[-1].text = f"{out[-1].text} {r.text}"
            out[-1].box = [min(out[-1].box[0], r.box[0]), out[-1].box[1], max(out[-1].box[2], r.box[2]), r.box[3]]
            i += 1
            continue
        out.append(r)
        i += 1
    return out


def _levels(rows: list[Row], state: dict | None = None) -> list[int]:
    """Entry depth: from the numbering when there is one ("1.2.1" -> 2, chapters and
    parts -> 0), else from the indent relative to numbered rows on the same page."""
    known: list[tuple[float, int]] = []
    out: list[int | None] = []
    for r in rows:
        t = r.text.strip()
        m = _SECTION_NO.match(t)
        if _CHAPTER_LIKE.match(t):
            lv = 0
        elif m:
            lv = min(3, m.group(1).count("."))
        else:
            lv = None
        out.append(lv)
        if lv is not None:
            known.append((r.left, lv))
    left = min((r.left for r in rows), default=0)
    tol = 0.8 * (statistics.median(r.size for r in rows) if rows else 10)
    res = []
    state = {} if state is None else state
    part_x = None  # left edge of the last entry without a page number (a part title)
    for r, lv in zip(rows, out):
        if lv is None and not known:
            # no numbering anywhere: a title without a page number heads the entries
            # after it at the same indent ("10분 간단 요리" / "북어 고추장구이 ∙ 012")
            if r.label is None and r.target is None:
                part_x, lv = r.left, 0
                state["part"] = True  # carries over to the next TOC page
            elif part_x is not None and abs(r.left - part_x) <= tol:
                lv = 1
            elif part_x is not None and r.left > part_x + tol:
                lv = 2
            elif state.get("part"):
                lv = 1  # the part title was on an earlier TOC page
        if lv is None:
            near = [k for k in known if abs(k[0] - r.left) <= tol]
            if near:
                lv = Counter(k[1] for k in near).most_common(1)[0][0]
            else:
                deeper = [k for k in known if k[0] < r.left - tol]
                lv = (max(k[1] for k in deeper) + 1) if deeper else (0 if r.left <= left + tol else 1)
        res.append(min(3, lv))
    return res


def _label_map(ir: dict, entries: list[tuple[int, Row]], outline_items: list[dict]) -> dict[str, int]:
    """Printed page label -> page index (PDF page labels, else an offset learned from the outline)."""
    labels = {p["printed_page_label"]: p["page_index"] for p in ir["pages"] if p.get("printed_page_label")}
    if labels:
        return labels
    outline = [(_norm(i.get("title") or ""), i["page_index"]) for i in outline_items if i.get("page_index") is not None]
    votes: Counter[int] = Counter()
    for _, r in entries:
        if not (r.label and r.label.isdigit()):
            continue
        key = _norm(r.text)
        for title, pi in outline:
            if len(title) >= 4 and len(key) >= 4 and (title in key or key in title):
                votes[pi - int(r.label)] += 1
                break
    if not votes or votes.most_common(1)[0][1] < 2:
        votes = _folio_votes(ir)
        if not votes:
            return {}
        offset, count = votes.most_common(1)[0]
        folios = sum(votes.values())
        if count < 5 or count < 0.3 * folios:
            return {}
    else:
        offset, count = votes.most_common(1)[0]
    n = max(p["page_index"] for p in ir["pages"]) + 1
    return {str(k): k + offset for k in range(0, 5000) if 0 <= k + offset < n}


def _folio_votes(ir: dict) -> Counter[int]:
    """Offsets between page index and the page numbers printed in each page's running
    head or foot ("012 013" under a spread): page index minus printed number."""
    votes: Counter[int] = Counter()
    for b in ir["blocks"]:
        if b["kind"] != "page_artifact":
            continue
        pi = b["source_spans"][0]["page_index"]
        for tok in re.findall(r"(?<!\d)\d{1,4}(?!\d)", b["content"].get("text") or ""):
            votes[pi - int(tok)] += 1
    return votes


def _lookup(labels: dict[str, int], label: str | None) -> int | None:
    """Target page of a printed label; "012" is page label "12" too."""
    if not label:
        return None
    if label in labels:
        return labels[label]
    if label.isdigit():
        return labels.get(str(int(label)))
    return None


def outline_from_toc(ir: dict) -> list[dict]:
    """Outline items made from the printed TOC, for a PDF without bookmarks: every
    linked entry, and an unlinked entry (a part title without a page number) at the
    page of the first entry after it."""
    entries = [b["content"] for b in ir["blocks"] if b["kind"] == "list" and "toc" in b["content"]]
    items: list[dict] = []
    for k, c in enumerate(entries):
        target = c["toc"]["target_page"]
        if target is None:
            target = next((e["toc"]["target_page"] for e in entries[k + 1:] if e["toc"]["target_page"] is not None), None)
        if target is None or not c["text"].strip():
            continue
        items.append({"title": c["text"].strip(), "level": c.get("level", 0), "page_index": target})
    # keep the book order: an entry pointing back before the previous one is dropped
    out: list[dict] = []
    for it in items:
        if not out or it["page_index"] >= out[-1]["page_index"]:
            out.append(it)
    return out


OPENER_SPOT = 3.0  # points: chapter titles set at the same place on their pages are this close
MIN_OPENERS = 3


def outline_from_openers(ir: dict) -> list[dict]:
    """Outline items for a book with neither bookmarks nor a printed TOC to go by (a
    novel whose contents page is a picture): the headings its chapters open with.

    The book's own make-up tells them from other headings: each is the first thing on
    its page, and they all stand at the same place on the page. Three or more headings
    like that are the chapters; fewer say nothing (ADR-127)."""
    first: dict[int, dict] = {}
    for b in ir["blocks"]:
        if b["kind"] != "page_artifact":
            first.setdefault(b["source_spans"][0]["page_index"], b)
    tops = [b for b in first.values() if b["kind"] == "heading" and len(b["source_spans"]) == 1
            and b["source_spans"][0].get("bbox") and (b["content"].get("text") or "").strip()]
    best: list[dict] = []
    for a in tops:
        ax, ay = a["source_spans"][0]["bbox"][:2]
        group = [b for b in tops if abs(b["source_spans"][0]["bbox"][0] - ax) <= OPENER_SPOT and abs(b["source_spans"][0]["bbox"][1] - ay) <= OPENER_SPOT]
        if len(group) > len(best):
            best = group
    if len(best) < MIN_OPENERS:
        return []
    return [{"title": b["content"]["text"].strip(), "level": 0, "page_index": b["source_spans"][0]["page_index"]}
            for b in sorted(best, key=lambda b: b["source_spans"][0]["page_index"])]


def _toc_rows(ir: dict, pdf_path: Path, outline_items: list[dict], ocr_lang: str | None = None) -> dict[int, list[Row]]:
    """The printed TOC pages and their rows: from a page titled "Contents" (or one the
    outline names so), the pages that read as TOC rows."""
    geo = {p["page_index"]: p for p in ir["pages"]}
    by_page = _page_text_blocks(ir)
    seeds = {i["page_index"] for i in outline_items if i.get("page_index") is not None and TOC_TITLE.match(i.get("title") or "")}
    for pi, blocks in by_page.items():
        if any(TOC_TITLE.match(b["content"].get("text") or b["content"].get("alt") or "") for b in blocks):
            seeds.add(pi)
    toc_rows: dict[int, list[Row]] = {}
    if not seeds:
        return toc_rows
    read = None
    if ocr_lang:
        st = Path(pdf_path).stat()
        read = (str(pdf_path), (st.st_size, st.st_mtime_ns), ocr_lang)
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        for seed in sorted(seeds):
            pi = seed
            while pi in geo and pi not in toc_rows and len(toc_rows) < MAX_TOC_PAGES:
                rows = _merge_wrapped(_rows(doc, pi, geo[pi], by_page.get(pi, []), read))
                if not _is_toc(rows):
                    # a page of the TOC the engine took for a picture (KO-SCP 13쪽, text on
                    # parchment) stays a picture; the TOC goes on after it
                    nxt = pi + 1
                    if (pi != seed and not rows and nxt in geo and nxt in by_page
                            and _is_toc(_merge_wrapped(_rows(doc, nxt, geo[nxt], by_page[nxt], read)))):
                        pi = nxt
                        continue
                    break
                toc_rows[pi] = rows
                pi += 1
    finally:
        doc.close()
    return toc_rows


def toc_pages(ir: dict, pdf_path: Path, outline_items: list[dict], ocr_lang: str | None = None) -> set[int]:
    return set(_toc_rows(ir, pdf_path, outline_items, ocr_lang))


def printed_toc(ir: dict, pdf_path: Path, outline_items: list[dict], ocr_lang: str | None = None) -> dict:
    """Rebuild printed TOC pages as entry lists; return stats. ``ocr_lang`` is the language pages
    without a text layer were read in: their rows are read off the page again (ADR-128)."""
    by_page = _page_text_blocks(ir)
    stats = {"pages": [], "entries": 0, "linked": 0}
    toc_rows = _toc_rows(ir, pdf_path, outline_items, ocr_lang)
    if not toc_rows:
        return stats
    entries = [(pi, r) for pi in sorted(toc_rows) for r in toc_rows[pi]]
    labels = _label_map(ir, entries, outline_items)
    first_page = min(toc_rows)
    replaced: dict[int, list[dict]] = {}
    level_state: dict = {}
    for pi in sorted(toc_rows):
        rows = [r for r in toc_rows[pi] if not (TOC_TITLE.match(r.text) and pi != first_page)]  # running TOC heads
        levels = _levels([r for r in rows if not TOC_TITLE.match(r.text)], level_state)
        levels_iter = iter(levels)
        levels = [0 if TOC_TITLE.match(r.text) else next(levels_iter) for r in rows]
        new = []
        for n, (r, lv) in enumerate(zip(rows, levels)):
            target = r.target if r.target is not None else _lookup(labels, r.label)
            kind = "heading" if TOC_TITLE.match(r.text) else "list"
            content = {"text": r.text, "level": lv}
            if kind == "list":
                content["toc"] = {"label": r.label, "target_page": target}
                stats["entries"] += 1
                stats["linked"] += target is not None
            new.append({
                "id": f"p{pi}-toc{n:03d}", "kind": kind,
                "source_spans": [{"page_index": pi, "bbox": [round(v, 2) for v in r.box], "order": n}],
                "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
                "provenance": {"engine": "native", "engine_version": by_page[pi][0]["provenance"]["engine_version"], "transforms": ["printed_toc"]},
                "content": content,
            })
        replaced[pi] = new
        stats["pages"].append(pi)
    # a part title without a page number opens at its first entry
    listed = [b for pi in sorted(replaced) for b in replaced[pi] if b["kind"] == "list"]
    for k, b in enumerate(listed):
        toc = b["content"]["toc"]
        if toc["target_page"] is None and toc["label"] is None:
            nxt = next((e for e in listed[k + 1:] if e["content"]["toc"]["target_page"] is not None), None)
            if nxt is not None and nxt["content"]["level"] > b["content"]["level"]:
                toc["target_page"] = nxt["content"]["toc"]["target_page"]
                stats["linked"] += 1
    blocks, done = [], set()
    for b in ir["blocks"]:
        pi = b["source_spans"][0]["page_index"]
        if pi in replaced and b["kind"] in _CONTENT:
            if pi not in done:
                blocks += replaced[pi]
                done.add(pi)
            continue
        blocks.append(b)
    ir["blocks"] = blocks
    return stats
