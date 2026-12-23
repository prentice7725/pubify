"""Diagrams made of small drawn parts and short labels become one figure (ADR-030).

The native engine clusters drawn shapes that touch. A diagram of separate icons and
boxes with labels between them does not touch: its labels became paragraphs or
headings and only a part, or nothing, became a figure (preservation finding
``graphic_uncovered``, ADR-029). This pass runs on pages that have such an uncovered
drawing and joins it with what belongs to it:

(a) with a figure caption below: everything between the last full-width text above the
    drawing and the caption (drawn parts, partial figures, short label fragments);
(b) without a caption: the drawing and the short labels inside or beside it, when there
    are at least two.

The labels go into the figure's alt text and leave the body. An existing figure keeps
its id, so captions keep pointing at it.

A book that sets its captions over its figures has a pass of its own, from the caption
down (``under_captions``, ADR-123).
"""
from __future__ import annotations

import re
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from pubify import __version__
from pubify.engines import native
from pubify.geometry import bbox_to_canonical, crop_box, user_to_canonical
from pubify.qa import preservation

FIGURE_CAPTION = re.compile(r"^\s*(그림|Figure|Fig\.|図)\s*\S")
_TEXT = ("heading", "paragraph", "list", "footnote", "caption")
LABEL_CHARS, NEAR, CAPTION_GAP = 40, 14.0, 200.0
MAX_LABEL_TEXT, MAX_PAGE_SHARE = 200, 0.5  # more text or more of the page than this is a table, a text box or an opener page


def _box(b: dict):
    return b["source_spans"][0]["bbox"]


def _union(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def assemble(ir: dict, pdf: Path) -> int:
    """Join scattered diagrams in place; returns how many figures were made or grown."""
    by_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if len({s["page_index"] for s in b["source_spans"]}) == 1:
            by_page.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    geo = {p["page_index"]: p for p in ir["pages"]}
    heights = sorted(_box(b)[3] - _box(b)[1] for b in ir["blocks"] if b["kind"] == "paragraph" and len(b["content"].get("text", "")) <= 60)
    body_h = heights[len(heights) // 2] if heights else 11.0
    made = 0
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for pi, blocks in by_page.items():
            if not any(b["kind"] in _TEXT for b in blocks):
                continue
            page = doc[pi]
            try:
                m = user_to_canonical(crop_box(page), page.get_rotation())
                # Code blocks are not covers here: a diagram whose labels were read as code
                # (class boxes, memory cells) would vanish behind them. A drawing that code
                # mostly covers is still left alone unless a figure caption claims it.
                covers = [_box(b) for b in blocks if b["kind"] in ("figure", "table")]
                groups = [f["bbox"] for f in preservation._graphics(page, pi, m, geo[pi], covers)]
                _, _, other, rects = native._page_paths(page)
                shapes = [bbox_to_canonical(m, it[:4]) for it in list(other) + list(rects)]
            finally:
                page.close()
            code = [_box(b) for b in blocks if b["kind"] == "code"]
            code_hidden = {k for k, g in enumerate(groups)
                           if sum(preservation._inter(g, c) for c in code) >= 0.5 * max(preservation._area(g), 1e-6)}
            if groups:
                made += _page(ir, pi, blocks, groups, geo[pi], body_h, code_hidden, shapes)
    finally:
        doc.close()
    return made


def _page(ir: dict, pi: int, blocks: list[dict], groups: list, geom: dict, body_h: float, code_hidden: set[int] = frozenset(),
          shapes: list | None = None) -> int:
    paras = [b for b in blocks if b["kind"] == "paragraph"]
    body_w = max((_box(b)[2] - _box(b)[0] for b in paras), default=0.6 * geom["canonical_width"])

    def is_caption(b):
        return b["kind"] == "caption" and bool(FIGURE_CAPTION.match(b["content"].get("text", "")))

    def is_label(b):
        x0, y0, x1, y1 = _box(b)
        text = b["content"].get("text", "")
        # short, narrow and in small type: at most two lines of body-size text (a chapter
        # title in display type is not a label); a few words in small type may stack over
        # more lines ("다운스트림 / = 의존성"), display type has far wider letters
        stacked = len(text) <= 20 and (y1 - y0) <= 4 * body_h and (x1 - x0) / max(len(text), 1) <= 1.2 * body_h
        # labels far apart on one baseline read as one line ("kubectl  EKS  AWS IAM" under
        # three icons, BK-B 33쪽): wide, but at least two line heights per letter (ADR-060)
        spread = (y1 - y0) <= 1.6 * body_h and (x1 - x0) >= 2 * (y1 - y0) * len(text.replace(" ", ""))
        # a few words stacked in a narrow box ("RBAC / (Role-Based / Access Control)")
        narrow = (x1 - x0) < 0.2 * body_w and (y1 - y0) <= 4 * body_h
        return (b["kind"] in _TEXT and not is_caption(b) and 0 < len(text) <= LABEL_CHARS and ((x1 - x0) < 0.5 * body_w or spread)
                and ((y1 - y0) <= 2.6 * body_h or stacked or narrow))

    def is_furniture_label(b):
        # a label at the top of a page read as a running header: short words, not a number
        t = b["content"].get("text", "").strip()
        return b["kind"] == "page_artifact" and 0 < len(t) <= LABEL_CHARS and not t.isdecimal()

    made = 0
    used: set[int] = set()
    gone: set[str] = set()
    for gi, g in sorted(enumerate(groups), key=lambda x: x[1][1]):
        if gi in used:
            continue
        live = [b for b in blocks if b["id"] not in gone]
        caption = min((b for b in live if is_caption(b) and -5 <= _box(b)[1] - g[3] <= CAPTION_GAP),
                      key=lambda b: _box(b)[1], default=None)
        if caption is not None and any(  # body text between the drawing and the caption: it is another figure's caption
                b is not caption and b["kind"] in _TEXT + ("code", "table") and not is_label(b)
                and g[3] - 5 <= _box(b)[1] and _box(b)[3] <= _box(caption)[1] + 2 for b in live):
            caption = None
        if caption is None and gi in code_hidden:
            continue  # code over most of the drawing and no figure caption: a code listing's frame or bands
        if caption is not None:
            walls = [_box(b)[3] for b in live if b is not caption and not is_label(b) and b["kind"] not in ("figure", "page_artifact")
                     and _box(b)[3] <= g[1] + 5]
            top, bottom = max(walls, default=g[1] - 10), _box(caption)[1]
            if bottom - top > 0.6 * geom["canonical_height"]:
                continue
            inside = lambda bx: top - 2 <= (bx[1] + bx[3]) / 2 <= bottom + 2  # noqa: E731
            members = [b for b in live if b is not caption and (is_label(b) or b["kind"] == "figure") and inside(_box(b))]
            mine = [k for k, x in enumerate(groups) if inside(x)]
            if mine:
                drawn = _union([groups[k] for k in mine])
                # Text read as code inside the drawing (class boxes, memory cells) is the
                # diagram's, when a figure caption names it and the code is sparse in it:
                # a code listing fills its box, a diagram's labels do not.
                # Short code lines between the drawn parts (an address column beside the
                # memory cells) count too: within the drawing's extent, no line over 24 chars.
                in_drawing = [b for b in live if b["kind"] == "code" and inside(_box(b)) and (any(
                    preservation._inter(_box(b), groups[k]) >= 0.5 * max(preservation._area(_box(b)), 1e-6) for k in mine)
                    or (preservation._inter(_box(b), drawn) >= 0.5 * max(preservation._area(_box(b)), 1e-6)
                        and max(map(len, b["content"].get("logical_text", "").splitlines() or [""])) <= 24))]
                if in_drawing and sum(preservation._area(_box(b)) for b in in_drawing) <= 0.5 * preservation._area(drawn):
                    members += in_drawing
                # short text set inside one of the drawn boxes, whatever its line count
                # (a box of three stacked labels read as one footnote)
                members += [b for b in live if b not in members and b is not caption and b["kind"] in _TEXT
                            and 0 < len(b["content"].get("text", "")) <= 1.5 * LABEL_CHARS and inside(_box(b)) and any(
                                preservation._inter(_box(b), groups[k]) >= 0.5 * max(preservation._area(_box(b)), 1e-6) for k in mine)]
                # labels just outside the drawing, including ones read as page furniture
                reach = (drawn[0] - NEAR, drawn[1] - NEAR, drawn[2] + NEAR, drawn[3] + NEAR)
                members += [b for b in live if b not in members and b is not caption and (is_label(b) or is_furniture_label(b))
                            and preservation._inter(reach, _box(b)) > 0]
            if not members and not mine:
                continue
        else:
            box, members, mine = list(g), [], [gi]
            grown = True
            while grown:
                grown = False
                reach = (box[0] - NEAR, box[1] - NEAR, box[2] + NEAR, box[3] + NEAR)
                for b in live:
                    bx = _box(b)
                    hit = preservation._inter(reach, bx) > 0  # the label's box comes within NEAR of the drawing
                    if b not in members and hit and (is_label(b) or b["kind"] == "figure"):
                        members.append(b)
                        box = _union([box, bx])
                        grown = True
                for k, x in enumerate(groups):
                    if k not in mine and k not in used and preservation._inter(reach, x) > 0:
                        mine.append(k)
                        box = _union([box, x])
                        grown = True
            if len([b for b in members if b["kind"] != "figure"]) < 2:
                continue
        boxes = [_box(b) for b in members] + [groups[k] for k in mine]
        region = [round(v, 2) for v in _union(boxes)]
        labels = [b for b in members if b["kind"] != "figure"]
        swallowed = [b for b in live if b not in members and b is not caption and b["kind"] in _TEXT + ("code", "table")
                     and preservation._area(_box(b)) > 0
                     and preservation._inter(_box(b), region) / preservation._area(_box(b)) >= 0.5]
        if (swallowed or sum(len(b["content"].get("text", "")) for b in labels) > MAX_LABEL_TEXT
                or preservation._area(region) > MAX_PAGE_SHARE * geom["canonical_width"] * geom["canonical_height"]):
            continue  # body text inside, a table of text, or most of a page: not a diagram
        region = _whole_shapes(region, shapes or [], [b for b in live if b not in members and b is not caption], geom)
        used.update(mine)
        gone |= _join(ir, pi, blocks, members, region, caption)
        made += 1
    return made


_NUMBERED = re.compile(r"^\s*\d+(\.\d+)+\s")
CAPTION_REACH = 40.0  # a figure this close under or over its caption shows which side the book's captions are on
NOTE_CHARS, MAX_NOTE_TEXT = 160, 600  # a note beside a captioned drawing; all the text one drawing may hold


def captions_above(ir: dict) -> bool:
    """The book sets a figure's caption over the figure: of the figure captions that have
    their figure next to them, at least three have it below and far fewer have it above."""
    by_id = {b["id"]: b for b in ir["blocks"]}
    below = above = 0
    for b in ir["blocks"]:
        if b["kind"] != "caption" or not FIGURE_CAPTION.match(b["content"].get("text", "")):
            continue
        fig = by_id.get(b["content"].get("target_block_id"))
        if fig is None or fig["kind"] != "figure" or fig["source_spans"][0]["page_index"] != b["source_spans"][0]["page_index"]:
            continue
        if 0 <= _box(fig)[1] - _box(b)[3] <= CAPTION_REACH:
            below += 1
        elif 0 <= _box(b)[1] - _box(fig)[3] <= CAPTION_REACH:
            above += 1
    return below >= 3 and below >= 4 * above


def under_captions(ir: dict, pdf: Path) -> int:
    """In a book that sets captions over its figures, what is drawn between a figure caption
    and the next running text is that figure (ADR-123).

    The drawing may be bars, boxes and braces that never touch, with a label in each and
    a note beside them: the engine made a figure of a part of it, or of nothing, and the
    labels became paragraphs. From the caption down to the next text across the column
    (or code, a table, a heading in a title's type, another caption), the drawn shapes and the
    figures are one figure; text narrower than half the column that lies on or beside
    them joins it, and so do the words the engine had already read into a part.
    Returns the number of figures made or grown.
    """
    if not captions_above(ir):
        return 0
    geo = {p["page_index"]: p for p in ir["pages"]}
    paras = sorted(_box(b) for b in ir["blocks"] if b["kind"] == "paragraph" and len(b["content"].get("text", "")) >= 40)
    if not paras:
        return 0
    lefts, rights = sorted(x[0] for x in paras), sorted(x[2] for x in paras)
    body_w = rights[-1 - len(rights) // 20] - lefts[len(lefts) // 20]
    heights = sorted(_box(b)[3] - _box(b)[1] for b in ir["blocks"] if b["kind"] == "paragraph" and len(b["content"].get("text", "")) <= 60)
    body_h = heights[len(heights) // 2] if heights else 11.0
    by_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if len({s["page_index"] for s in b["source_spans"]}) == 1:
            by_page.setdefault(b["source_spans"][0]["page_index"], []).append(b)

    def is_caption(b):
        return b["kind"] == "caption" and bool(FIGURE_CAPTION.match(b["content"].get("text", "")))

    def is_wall(b, words):
        if b["kind"] in ("code", "table") or is_caption(b):
            return True
        x0, y0, x1, y1 = _box(b)
        if b["kind"] == "heading" and (y1 - y0 >= 1.3 * body_h or _NUMBERED.match(b["content"].get("text", ""))):
            return True  # a section's title in its own type, not a word of the drawing read as a heading
        if b["kind"] not in _TEXT or x1 - x0 < 0.5 * body_w:
            return False
        # labels on one baseline read as one wide line ("애플리케이션" in a bar and the note
        # at its brace, 100 pt apart): a gap of four line heights is not a space between words
        parts = sorted(w for w in words if x0 - 1 <= (w[0] + w[2]) / 2 <= x1 + 1 and y0 - 1 <= (w[1] + w[3]) / 2 <= y1 + 1)
        apart = any(b2[0] - a[2] >= 4 * (y1 - y0) for a, b2 in zip(parts, parts[1:]))
        return not (apart and len(parts) >= 2 and all(w[3] - w[1] >= 0.6 * (y1 - y0) for w in parts))

    made = 0
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for pi, blocks in by_page.items():
            captions = sorted((b for b in blocks if is_caption(b)), key=lambda b: _box(b)[1])
            if not captions:
                continue
            pw, ph = geo[pi]["canonical_width"], geo[pi]["canonical_height"]
            page = doc[pi]
            try:
                m = user_to_canonical(crop_box(page), page.get_rotation())
                _, _, other, rects = native._page_paths(page)
                shapes = [bbox_to_canonical(m, it[:4]) for it in list(other) + list(rects)]
                tp = page.get_textpage()
                try:
                    words = [bbox_to_canonical(m, tp.get_rect(k)) for k in range(tp.count_rects())]
                finally:
                    tp.close()
            finally:
                page.close()
            # drawn parts of the page: not its background, not the index tab at its edge
            shapes = [sh for sh in shapes if 0 < preservation._area(sh) < 0.25 * pw * ph
                      and not (sh[2] < 0.08 * pw or sh[0] > 0.92 * pw)]
            gone: set[str] = set()
            for caption in captions:
                live = [b for b in blocks if b["id"] not in gone and b["kind"] != "page_artifact"]
                top = _box(caption)[3]
                # what lies in a figure the engine made is that figure's (a code panel in a
                # diagram), not the text after it
                held = [_box(b) for b in live if b["kind"] == "figure"]
                free = [b for b in live if b["kind"] == "figure" or not any(
                    preservation._inter(_box(b), f) >= 0.5 * max(preservation._area(_box(b)), 1e-6) for f in held)]
                bottom = min((_box(b)[1] for b in free if b is not caption and is_wall(b, words) and _box(b)[1] >= top - 2), default=0.94 * ph)
                if bottom - top > 0.6 * ph:
                    continue
                inside = lambda bx: top - 2 <= (bx[1] + bx[3]) / 2 <= bottom  # noqa: E731
                figs = [b for b in live if b["kind"] == "figure" and inside(_box(b))]
                drawn = [sh for sh in shapes if inside(sh)]
                if not drawn and not figs:
                    continue
                # a frame or a ground around the rest is decoration, as in the check (ADR-029)
                whole = preservation._area(_union([_box(b) for b in figs] + drawn))
                inner = [sh for sh in drawn if preservation._area(sh) < 0.85 * whole]
                if inner or figs:
                    drawn = inner
                # a list is running text, not a label: a framed summary under a caption stays text
                notes = [b for b in live if b["kind"] in _TEXT and b["kind"] != "list" and b is not caption and inside(_box(b))
                         and 0 < len(b["content"].get("text", "")) <= NOTE_CHARS and not is_wall(b, words)]
                # a label read as page furniture (short words, not a page number)
                notes += [b for b in blocks if b["id"] not in gone and b["kind"] == "page_artifact" and inside(_box(b))
                          and 0 < len(b["content"].get("text", "").strip()) <= LABEL_CHARS
                          and not b["content"].get("text", "").strip().isdecimal()]
                box = _union([_box(b) for b in figs] + drawn)
                members = list(figs)
                grown = True
                while grown:  # labels on the drawing or just beside it, and what they reach in turn
                    grown = False
                    reach = (box[0] - NEAR, box[1] - NEAR, box[2] + NEAR, box[3] + NEAR)
                    for b in notes:
                        if b not in members and preservation._inter(reach, _box(b)) > 0:
                            members.append(b)
                            box, grown = _union([box, _box(b)]), True
                    for w in words:  # words the engine read into a part and cut through at its edge
                        if inside(w) and preservation._inter(box, w) > 0 and not (box[0] <= w[0] and w[2] <= box[2]):
                            box, grown = _union([box, w]), True
                region = [round(v, 2) for v in (max(box[0], 0.0), max(box[1], top), min(box[2], pw), min(box[3], bottom))]
                if len(members) == 1 and members[0] in figs and all(abs(a - c) <= 2 for a, c in zip(region, _box(members[0]))):
                    continue  # the engine's figure is already the whole drawing
                labels = [b for b in members if b["kind"] != "figure"]
                swallowed = [b for b in free if b not in members and b is not caption and b["kind"] in _TEXT + ("code", "table")
                             and preservation._area(_box(b)) > 0
                             and preservation._inter(_box(b), region) / preservation._area(_box(b)) >= 0.5]
                if (swallowed or sum(len(b["content"].get("text", "")) for b in labels) > MAX_NOTE_TEXT
                        or preservation._area(region) > MAX_PAGE_SHARE * pw * ph
                        or region[2] - region[0] < 30 or region[3] - region[1] < 15):
                    continue
                gone |= _join(ir, pi, blocks, members, region, caption)
                made += 1
    finally:
        doc.close()
    return made


def boxed_over_captions(ir: dict, pdf: Path) -> int:
    """A drawing made of boxes with words in them, over its figure caption (ADR-129).

    A flow chart set as rectangles with a line of text in each and arrows typed as
    characters has no part the engine takes for a picture: each rectangle is a frame
    round text, and the words come out as one paragraph ("식별·평가된 리스크▼ Q1. … ─ 예
    ─▶"). When a figure caption has no figure, table or listing over it, and between
    the running text above and the caption there are drawn shapes with only narrow text
    among them, all of it is the figure the caption names, shown as one picture."""
    if captions_above(ir):
        return 0
    by_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if len({s["page_index"] for s in b["source_spans"]}) == 1:
            by_page.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    geo = {p["page_index"]: p for p in ir["pages"]}
    todo = {pi: [b for b in blocks if b["kind"] == "caption" and FIGURE_CAPTION.match(b["content"].get("text", ""))]
            for pi, blocks in by_page.items()}
    made = 0
    doc = None
    try:
        for pi, captions in todo.items():
            blocks = by_page[pi]
            body_w = max((_box(b)[2] - _box(b)[0] for b in blocks if b["kind"] == "paragraph"), default=0.0)
            shapes = None
            for cap in captions:
                above = [b for b in blocks if b is not cap and b["kind"] != "page_artifact" and _box(b)[3] <= _box(cap)[1] + 2]
                if not above or body_w <= 0:
                    continue
                if max(above, key=lambda b: _box(b)[3])["kind"] in ("figure", "table", "code", "caption"):
                    continue  # the caption has its figure
                walls = [b for b in above if b["kind"] == "heading" or (b["kind"] in _TEXT and _box(b)[2] - _box(b)[0] >= 0.8 * body_w)]
                top = max((_box(b)[3] for b in walls), default=None)
                bottom = _box(cap)[1]
                if top is None or not 30 <= bottom - top <= 0.6 * geo[pi]["canonical_height"]:
                    continue
                members = [b for b in above if _box(b)[1] >= top - 2]
                if (not members or any(b["kind"] not in _TEXT for b in members)
                        or sum(len(b["content"].get("text", "")) for b in members) > MAX_NOTE_TEXT
                        # lines of text nearly as wide as the column are running text between two
                        # icons; one such line is a note or a row of headings in the drawing
                        or any(_box(b)[2] - _box(b)[0] >= 0.65 * body_w and _box(b)[3] - _box(b)[1] >= 2.2 * (_box(cap)[3] - _box(cap)[1])
                               for b in members)):
                    continue
                if shapes is None:
                    doc = doc or pdfium.PdfDocument(str(pdf))
                    page = doc[pi]
                    try:
                        m = user_to_canonical(crop_box(page), page.get_rotation())
                        _, _, other, rects = native._page_paths(page)
                        shapes = [bbox_to_canonical(m, it[:4]) for it in list(other) + list(rects)]
                    finally:
                        page.close()
                drawn = [sh for sh in shapes if top - 2 <= (sh[1] + sh[3]) / 2 <= bottom + 2
                         and min(sh[2] - sh[0], sh[3] - sh[1]) >= 6 and sh[2] - sh[0] < 0.95 * geo[pi]["canonical_width"]]
                if len(drawn) < 3:
                    continue
                hull = _union(drawn)
                reach = (hull[0] - NEAR, hull[1] - NEAR, hull[2] + NEAR, hull[3] + NEAR)
                if any(preservation._inter(_box(b), reach) < 0.5 * max(preservation._area(_box(b)), 1e-6) for b in members):
                    continue  # text beside the shapes, not among them
                region = [round(v, 2) for v in _union(drawn + [_box(b) for b in members])]
                _join(ir, pi, blocks, members, region, cap)
                made += 1
    finally:
        if doc is not None:
            doc.close()
    return made


def _join(ir: dict, pi: int, blocks: list[dict], members: list[dict], region: list, caption: dict | None) -> set[str]:
    """Make one figure of the members over the region; returns the ids of the blocks it replaced."""
    members.sort(key=lambda b: (round(_box(b)[1] / 6), _box(b)[0]))
    figures = [b for b in members if b["kind"] == "figure"]
    words = " ".join(" ".join(t.split()) for t in (
        (b["content"].get("alt") if b["kind"] == "figure" else b["content"].get("text") or b["content"].get("logical_text"))
        for b in members) if t)
    if figures:
        fig = figures[0]
        fig["source_spans"] = [{"page_index": pi, "bbox": region, "order": 0}]
        fig["content"]["alt"] = words
        fig["content"]["origin"] = "mixed" if fig["content"].get("origin") == "raster" else fig["content"].get("origin", "vector")
    else:
        n = 1 + sum(1 for b in ir["blocks"] if b["id"].startswith(f"p{pi}-d"))
        fig = {"id": f"p{pi}-d{n:02d}", "kind": "figure", "source_spans": [{"page_index": pi, "bbox": region, "order": 0}],
               "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
               "provenance": {"engine": "native", "engine_version": __version__, "transforms": ["render_crop"]},
               "content": {"asset_id": f"p{pi}-d{n:02d}-img", "origin": "vector", "alt": words}}
    fig["provenance"]["transforms"] = sorted(set(fig["provenance"]["transforms"]) | {"diagram_assembled"})
    drop = {b["id"] for b in members if b is not fig}
    at = min(ir["blocks"].index(b) for b in members) if members else _position(ir["blocks"], pi, region)
    if fig in ir["blocks"]:
        ir["blocks"].remove(fig)
        at = min(at, len(ir["blocks"]))
    ir["blocks"].insert(at, fig)
    ir["blocks"] = [b for b in ir["blocks"] if b["id"] not in drop]
    for b in ir["blocks"]:  # captions that pointed at an absorbed figure, and the caption below
        if b["kind"] == "caption" and (b["content"].get("target_block_id") in drop or b is caption):
            b["content"]["target_block_id"] = fig["id"]
    if fig not in blocks:
        blocks.append(fig)
    return drop


def _whole_shapes(region: list, shapes: list, others: list[dict], geom: dict) -> list:
    """Grow the region over the drawn shapes it mostly covers, so a panel or a box is not
    cut at its edge (a background panel taken for a frame and left out of the drawing,
    with its label inside the region). A shape whose growth would take in other text,
    or a large one (a page background), is left alone."""
    page_area = geom["canonical_width"] * geom["canonical_height"]
    grown = True
    while grown:
        grown = False
        for sh in shapes:
            a = preservation._area(sh)
            if not 0 < a < 0.25 * page_area or preservation._inter(sh, region) < 0.5 * a:
                continue
            if sh[0] >= region[0] and sh[1] >= region[1] and sh[2] <= region[2] and sh[3] <= region[3]:
                continue
            new = [round(v, 2) for v in _union([region, sh])]  # rounded before the test, or it never settles
            if new == region or new[0] < region[0] - 30 or new[2] > region[2] + 30 or new[1] < region[1] - 30 or new[3] > region[3] + 30:
                continue
            if any(preservation._inter(_box(b), new) > preservation._inter(_box(b), region) + 1 for b in others
                   if b["kind"] in _TEXT + ("code", "table")):
                continue
            region, grown = new, True
    return region


def _position(blocks: list[dict], pi: int, box) -> int:
    last = None
    for k, b in enumerate(blocks):
        s = b["source_spans"][0]
        if s["page_index"] == pi:
            if s["bbox"][1] > box[1]:
                return k
            last = k
        elif s["page_index"] > pi:
            return k if last is None else last + 1
    return len(blocks) if last is None else last + 1


def attach_side_parts(ir: dict, pdf: Path) -> int:
    """Parts drawn beside a figure, a little apart from it, belong to it: icons and
    badges at its ends (KO-AGENTOPS 29쪽, the brains and their "LLM" tags right of the
    arrows; 155쪽, the user icon left of the flow) or the marks of its rows (KO-SCENARIO
    60쪽, the circles "목 대 고 결" left of the strips). A small drawn part or
    picture within 25 pt left or right of a figure, centred within its height, takes the
    figure's region over it, and short labels (six characters or fewer) that then fall
    inside join the figure's alt text. A part whose growth would take in other text, a
    table, code or another figure is left alone. Returns the number of figures grown."""
    figs: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if b["kind"] == "figure" and len({s["page_index"] for s in b["source_spans"]}) == 1:
            figs.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    geo = {p["page_index"]: p for p in ir["pages"]}
    # the book's text column: parts outside it (a thumb index down the page edge) are
    # page furniture, not the figure's
    paras = sorted(_box(b) for b in ir["blocks"] if b["kind"] == "paragraph" and len(b["content"].get("text", "")) >= 40)
    lefts, rights = sorted(x[0] for x in paras), sorted(x[2] for x in paras)
    column = (lefts[len(lefts) // 20], rights[-1 - len(rights) // 20]) if paras else (0.0, 1e9)
    grown = 0
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for pi, page_figs in figs.items():
            on_page = [b for b in ir["blocks"] if len(b["source_spans"]) == 1 and b["source_spans"][0]["page_index"] == pi]
            if not any(_beside(f, b) for f in page_figs for b in on_page):
                continue  # reading a page's paths is costly; only a short label beside a figure starts it
            page = doc[pi]
            try:
                m = user_to_canonical(crop_box(page), page.get_rotation())
                _, _, other, rects = native._page_paths(page)
                parts = [bbox_to_canonical(m, it[:4]) for it in list(other) + list(rects)]
                crop = crop_box(page)
                for obj in page.get_objects(max_depth=3):  # picture positions only: no rendering
                    if obj.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
                        l, b, r, t = native._clip(obj.get_bounds(), crop)
                        if r > l and t > b:
                            parts.append(bbox_to_canonical(m, (l, b, r, t)))
            finally:
                page.close()
            page_area = geo[pi]["canonical_width"] * geo[pi]["canonical_height"]
            parts = [s for s in parts if column[0] - 10 <= (s[0] + s[2]) / 2 <= column[1] + 10]
            for fig in page_figs:
                if _side_parts(ir, fig, parts, on_page, page_area):
                    grown += 1
    finally:
        doc.close()
    return grown


def _beside(fig: dict, b: dict) -> bool:
    """A short label within 25 pt left or right of a figure, centred within its height."""
    if b["kind"] not in _TEXT or len((b["content"].get("text") or "").strip()) > 6:
        return False
    f, x = _box(fig), _box(b)
    return f[1] - 2 <= (x[1] + x[3]) / 2 <= f[3] + 2 and (0 <= f[0] - x[2] <= 25 or 0 <= x[0] - f[2] <= 25)


def _side_parts(ir: dict, fig: dict, parts: list, on_page: list[dict], page_area: float) -> bool:
    start = [round(v, 2) for v in _box(fig)]
    region = list(start)
    # only parts that could ever join: beside the figure, within reach of its growth
    parts = [s for s in parts if s[2] >= start[0] - 110 and s[0] <= start[2] + 110 and s[3] >= start[1] - 12 and s[1] <= start[3] + 12
             and not (s[0] >= start[0] and s[2] <= start[2] and s[1] >= start[1] and s[3] <= start[3])]
    if not parts:
        return False
    others = [b for b in on_page if b is not fig and b["kind"] != "page_artifact"]

    def center_in(box, b):
        x0, y0, x1, y1 = _box(b)
        return box[0] <= (x0 + x1) / 2 <= box[2] and box[1] <= (y0 + y1) / 2 <= box[3]

    def label(b):
        return b["kind"] in _TEXT and len((b["content"].get("text") or "").strip()) <= 6

    # running text that stands beside the figure, within its height: a note in the next column
    # (a few words there are a label with a leader line to the figure)
    column = [_box(b) for b in others if b["kind"] in _TEXT and len((b["content"].get("text") or "").strip()) > 30
              and start[1] <= (_box(b)[1] + _box(b)[3]) / 2 <= start[3] and (_box(b)[0] >= start[2] - 2 or _box(b)[2] <= start[0] + 2)]
    grew = True
    while grew:
        grew = False
        for s in parts:
            if preservation._area(s) > 0.03 * page_area or (s[0] >= region[0] and s[2] <= region[2] and s[1] >= region[1] and s[3] <= region[3]):
                continue
            if not region[1] - 2 <= (s[1] + s[3]) / 2 <= region[3] + 2:
                continue
            gap = s[0] - region[2] if s[0] >= region[2] - 1 else (region[0] - s[2] if s[2] <= region[0] + 1 else None)
            if gap is None or gap > 25:
                continue  # over the figure (ADR-039 handles that) or too far from it
            new = [round(v, 2) for v in _union([region, s])]
            if new[0] < start[0] - 80 or new[2] > start[2] + 80 or new[1] < region[1] - 10 or new[3] > region[3] + 10:
                continue
            if any(center_in(new, b) and not center_in(region, b) and not label(b) for b in others):
                continue  # it would take in running text, a table, code or another figure
            def into(box, b):
                return min(box[2], _box(b)[2]) - max(box[0], _box(b)[0]) > 2 and min(box[3], _box(b)[3]) - max(box[1], _box(b)[1]) > 2

            if any(b["kind"] == "figure" and into(new, b) for b in others):
                continue  # or run into another figure (the arrow between two pictures)
            if any(c[0] - 8 <= (s[0] + s[2]) / 2 <= c[2] + 8 for c in column):
                continue  # the part stands in a text beside the figure (an icon in a note's line, its bullet: ADR-150)
            region, grew = new, True
    if region == start:
        return False
    labels = [b for b in others if label(b) and center_in(region, b)]
    fig["source_spans"][0]["bbox"] = region
    words = " ".join(b["content"]["text"].strip() for b in sorted(labels, key=lambda b: (round(_box(b)[1] / 6), _box(b)[0])))
    fig["content"]["alt"] = " ".join(x for x in (fig["content"].get("alt", ""), words) if x)
    gone = {b["id"] for b in labels}
    ir["blocks"] = [b for b in ir["blocks"] if b["id"] not in gone]
    fig["provenance"]["transforms"] = sorted(set(fig["provenance"]["transforms"]) | {"side_parts"})
    return True
