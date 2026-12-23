"""Book-level cleanups after the table hybrid (F-21).

Seen on device in KO-PHP:

* One diagram came out as two cropped images. Native saw part of it as a ruled
  table; Docling did not confirm the table, so it was turned back into a figure
  next to the native figure it overlaps. Overlapping figures on a page are now
  merged into one, and short text blocks lying inside a figure (its labels,
  e.g. "abc.net 서버") become part of the figure's alt text instead of loose
  paragraphs.
* A running footer ("16 KO-PHP") sat above the page's
  footer zone and was emitted as a footnote in the middle of the text. A short
  block near the top or bottom edge whose text, digits removed, repeats on at
  least three pages is a page artifact.
"""
from __future__ import annotations

import copy
import re
import statistics
import unicodedata

_ORDER = {"PASS": 0, "NOT_EVALUATED": 1, "NOT_APPLICABLE": 1, "REVIEW_REQUIRED": 2, "FAIL": 3}
_TEXT_KINDS = ("paragraph", "heading", "list", "footnote", "callout")
LABEL_MAX_CHARS = 40
LABEL_OVERLAP_MAX_CHARS = 200
EDGE_ZONE = 0.12
MIN_REPEATS = 3


def _box(b):
    return b["source_spans"][0]["bbox"]


def _overlap(a, c, pad=4.0) -> bool:
    return not (a[2] + pad < c[0] or c[2] + pad < a[0] or a[3] + pad < c[1] or c[3] + pad < a[1])


def _union(a, c):
    return [min(a[0], c[0]), min(a[1], c[1]), max(a[2], c[2]), max(a[3], c[3])]


def _inside(box, inner, pad=3.0) -> bool:
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return box[0] - pad <= cx <= box[2] + pad and box[1] - pad <= cy <= box[3] + pad


def _overlap_ratio(fig, b) -> float:
    """Share of block b's area that lies inside fig."""
    w = min(fig[2], b[2]) - max(fig[0], b[0])
    h = min(fig[3], b[3]) - max(fig[1], b[1])
    area = max((b[2] - b[0]) * (b[3] - b[1]), 1e-6)
    return max(0.0, w) * max(0.0, h) / area


def _photos_apart(a: dict, c: dict) -> bool:
    """Two raster pictures that only touch are separate photos (a dish photo and the
    row of step photos under it, F-32); native already merged the ones that overlap."""
    if a["content"].get("origin") != "raster" or c["content"].get("origin") != "raster":
        return False
    fa, fc = _box(a), _box(c)
    w = min(fa[2], fc[2]) - max(fa[0], fc[0])
    h = min(fa[3], fc[3]) - max(fa[1], fc[1])
    smaller = min((fa[2] - fa[0]) * (fa[3] - fa[1]), (fc[2] - fc[0]) * (fc[3] - fc[1]))
    return w <= 0 or h <= 0 or w * h < 0.2 * smaller


def _contained(outer, inner, pad=3.0) -> bool:
    return outer[0] - pad <= inner[0] and outer[1] - pad <= inner[1] and outer[2] + pad >= inner[2] and outer[3] + pad >= inner[3]


_FIGURE_CAPTION = re.compile(r"^\s*\[?\s*(그림|図|Figure|Fig\.)\s*[0-9０-９]")


def _has_figure_caption(fig: dict, inner: list[dict], page_blocks: list[dict]) -> bool:
    """A figure caption ("[그림 2-1]", "図3.1", "Figure 2") points at the figure or one of
    its code panels, or sits just above/below it."""
    fb = _box(fig)
    ids = {fig["id"]} | {b["id"] for b in inner}
    for b in page_blocks:
        if b["kind"] not in ("caption", "paragraph") or not _FIGURE_CAPTION.match(b["content"].get("text", "")):
            continue
        cb = _box(b)
        if b["content"].get("target_block_id") in ids:
            return True
        if min(abs(cb[1] - fb[3]), abs(fb[1] - cb[3])) <= 40 and cb[0] < fb[2] and cb[2] > fb[0]:
            return True
    return False


def merge_figures(ir: dict) -> dict:
    """Merge overlapping figures per page and absorb label text inside figures."""
    stats = {"figures_merged": 0, "labels_absorbed": 0, "code_in_figures": 0, "code_frames_dropped": 0}
    blocks = ir["blocks"]
    gone: set[str] = set()
    renamed: dict[str, str] = {}
    by_page: dict[int, list[dict]] = {}
    for b in blocks:
        by_page.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    for pi, page_blocks in by_page.items():
        figs = [b for b in page_blocks if b["kind"] == "figure"]
        changed = True
        while changed:
            changed = False
            for i, a in enumerate(figs):
                for c in figs[i + 1:]:
                    if _overlap(_box(a), _box(c)) and not _photos_apart(a, c):
                        a["source_spans"][0]["bbox"] = [round(v, 2) for v in _union(_box(a), _box(c))]
                        ca, cc = a["content"], c["content"]
                        ca["origin"] = ca["origin"] if ca["origin"] == cc["origin"] else "mixed"
                        ca["alt"] = " ".join(t for t in (ca.get("alt"), cc.get("alt")) if t)
                        if cc.get("without_text"):
                            ca["without_text"] = True
                        if _ORDER.get(c["qa"]["status"], 1) > _ORDER.get(a["qa"]["status"], 1):
                            a["qa"]["status"] = c["qa"]["status"]
                        a["qa"]["checks"] = a["qa"]["checks"] + c["qa"]["checks"] + [{"rule": "figure.merged_fragments", "status": "PASS"}]
                        a["provenance"]["transforms"] = sorted(set(a["provenance"]["transforms"]) | set(c["provenance"]["transforms"]) | {"figure_merge"})
                        gone.add(c["id"])
                        renamed[c["id"]] = a["id"]
                        figs.remove(c)
                        stats["figures_merged"] += 1
                        changed = True
                        break
                if changed:
                    break
        for f in figs:
            fb = _box(f)
            # Code panels drawn inside a diagram (F-23): two or more code blocks inside a
            # figure, or one that fills less than half of it, are part of the picture.
            inner = [b for b in page_blocks if b["kind"] == "code" and b["id"] not in gone and _contained(fb, _box(b))]
            fig_area = (fb[2] - fb[0]) * (fb[3] - fb[1])
            code_area = sum((_box(b)[2] - _box(b)[0]) * (_box(b)[3] - _box(b)[1]) for b in inner)
            captioned = _has_figure_caption(f, inner, page_blocks)
            if inner and captioned and (len(inner) >= 2 or code_area <= 0.5 * fig_area):
                for b in inner:
                    f["content"]["alt"] = " ".join(t for t in (f["content"].get("alt"), b["content"]["logical_text"].strip()) if t)
                    gone.add(b["id"])
                    renamed[b["id"]] = f["id"]
                    stats["code_in_figures"] += 1
                f["provenance"]["transforms"] = sorted(set(f["provenance"]["transforms"]) | {"code_in_figure"})
            elif inner and not captioned and len((f["content"].get("alt") or "").strip()) <= 20:
                # Uncaptioned "figure" that only wraps code: the listing's frame or
                # background (O-13). The code stays; the duplicate picture goes.
                gone.add(f["id"])
                stats["code_frames_dropped"] += 1
                continue
            if f["content"].get("without_text"):
                continue  # text set over a photo was read as text on purpose (TR-M1B-PHOTOTEXT)
            # Short labels sitting right on the figure's top or bottom edge; not under a
            # photo, where short text is its caption (a step under its photo, F-32).
            for b in (page_blocks if f["content"].get("origin") != "raster" else []):
                bb = _box(b)
                text = b["content"].get("text", "")
                h = bb[3] - bb[1]
                near = (0 <= fb[1] - bb[3] <= max(6.0, 0.8 * h)) or (0 <= bb[1] - fb[3] <= max(6.0, 0.8 * h))
                if (b["kind"] in ("paragraph", "list") and b["id"] not in gone and near and 0 < len(text) <= 30
                        and bb[0] >= fb[0] - 2 and bb[2] <= fb[2] + 2):
                    f["content"]["alt"] = " ".join(t for t in (f["content"].get("alt"), text) if t)
                    f["source_spans"][0]["bbox"] = [round(v, 2) for v in _union(fb, bb)]
                    fb = _box(f)
                    gone.add(b["id"])
                    stats["labels_absorbed"] += 1
            grown = True
            while grown:  # the box grows with each label, which may reach the next one
                grown = False
                for b in page_blocks:
                    text = b["content"].get("text", "")
                    if b["kind"] not in _TEXT_KINDS or b["id"] in gone or not text:
                        continue
                    short_inside = len(text) <= LABEL_MAX_CHARS and _inside(_box(f), _box(b))
                    # A label that starts in the drawing and runs past its edge (F-24):
                    # most of it overlaps the figure; the crop is widened to hold it.
                    if short_inside or (len(text) <= LABEL_OVERLAP_MAX_CHARS and _overlap_ratio(_box(f), _box(b)) >= 0.3):
                        f["content"]["alt"] = " ".join(t for t in (f["content"].get("alt"), text) if t)
                        if not _contained(_box(f), _box(b)):
                            f["source_spans"][0]["bbox"] = [round(v, 2) for v in _union(_box(f), _box(b))]
                            grown = True
                        gone.add(b["id"])
                        stats["labels_absorbed"] += 1
    for b in blocks:
        if b["kind"] == "caption" and b["content"].get("target_block_id") in renamed:
            b["content"]["target_block_id"] = renamed[b["content"]["target_block_id"]]
    ir["blocks"] = [b for b in blocks if b["id"] not in gone]
    return stats


def _furniture_key(text: str) -> str:
    return re.sub(r"[\d\s]+", " ", text).strip().lower()


def running_furniture(ir: dict) -> int:
    """Mark repeated running headers/footers near the page edges as page artifacts."""
    geo = {p["page_index"]: p for p in ir["pages"]}
    cands = []
    for b in ir["blocks"]:
        if b["kind"] not in _TEXT_KINDS:
            continue
        text = b["content"].get("text", "")
        g = geo[b["source_spans"][0]["page_index"]]
        h = g["canonical_height"]
        x0, y0, x1, y1 = _box(b)
        if 0 < len(text) <= 60 and (y1 <= EDGE_ZONE * h or y0 >= (1 - EDGE_ZONE) * h) and re.search(r"\d", text):
            cands.append((b, _furniture_key(text), "top" if y1 <= EDGE_ZONE * h else "bottom"))
    pages: dict[tuple[str, str], set[int]] = {}
    for b, key, zone in cands:
        if key:
            pages.setdefault((key, zone), set()).add(b["source_spans"][0]["page_index"])
    marked = 0
    for b, key, zone in cands:
        if key and len(pages[(key, zone)]) >= MIN_REPEATS:
            b["kind"] = "page_artifact"
            b["provenance"]["transforms"] = sorted(set(b["provenance"]["transforms"]) | {"running_furniture"})
            marked += 1
    return marked + _plain_running_heads(ir, geo)


def _plain_running_heads(ir: dict, geo: dict) -> int:
    """Running headers and footers without a digit (ADR-030): a one-line text at the page
    edge that repeats, at the same height, on a page at most four pages away, and is no
    taller than body text. A larger heading that opens several chapters stays."""
    heights = sorted(_box(b)[3] - _box(b)[1] for b in ir["blocks"] if b["kind"] == "paragraph" and len(b["content"].get("text", "")) <= 60)
    body = heights[len(heights) // 2] if heights else 11.0
    seen: dict[tuple, list[dict]] = {}
    for b in ir["blocks"]:
        if b["kind"] not in ("paragraph", "heading", "footnote") or len(b["source_spans"]) != 1:
            continue
        if b["kind"] == "footnote" and _NOTE_START.match(b["content"].get("text", "")):
            continue  # small print under the text reads as a footnote (ADR-081); a numbered one is a note
        text = "".join(b["content"].get("text", "").split())
        h = geo[b["source_spans"][0]["page_index"]]["canonical_height"]
        x0, y0, x1, y1 = _box(b)
        zone = "top" if y1 <= EDGE_ZONE * h else "bottom" if y0 >= (1 - EDGE_ZONE) * h else None
        if zone and 0 < len(text) <= 60 and not re.search(r"\d", text) and (y1 - y0) <= 1.15 * body:
            seen.setdefault((text, zone, round(y0 / 3)), []).append(b)
    marked = 0
    for group in seen.values():
        at = sorted(b["source_spans"][0]["page_index"] for b in group)
        for b in group:
            pi = b["source_spans"][0]["page_index"]
            if any(0 < abs(pi - q) <= 4 for q in at):
                b["kind"] = "page_artifact"
                b["provenance"]["transforms"] = sorted(set(b["provenance"]["transforms"]) | {"running_furniture"})
                marked += 1
    return marked


_SENTENCE_END = re.compile(r"[.!?。！？:：」』)）\"”’]\s*(\d{1,3}\)?)?\s*$")  # a footnote number may follow (F-30)
_CHAPTER_START = re.compile(r"^\s*(第\s*\d+\s*[章部]|chapter\s*\d+|part\s*\d+|제?\s*\d+\s*[장부]\s"
                            # a part or front/back-matter opener on its own ("CHAPTER" / "02"),
                            # or an appendix section ("A.1 워크플로 ...")
                            r"|(chapter|part|prologue|epilogue|appendix|부록|프롤로그|에필로그)\b|[A-Z]\.\d+\s)", re.I)
_BETWEEN = ("page_artifact", "footnote", "figure", "caption")
_PAGE_REFS = re.compile(r"(?:^|[^\d.])\d{1,4}(?:\s*[,\-–~]\s*\d{1,4})*\s*$")  # "... 문트 2세 77"; not "219, 411, 412,": its numbers go on
_PICTURE_PAGE = 0.3  # of the page height: less read on a page passed over, and it is not passed over
_SAME_TYPE = 0.8  # of the larger size: under it two paragraphs are set in different type


def _wide(ch: str) -> bool:
    import unicodedata
    return bool(ch) and unicodedata.east_asian_width(ch) in ("W", "F")


def join_across_pages(ir: dict) -> int:
    """Join a paragraph cut by a page break (F-25).

    The last paragraph of a page that does not end a sentence continues in the
    first paragraph of the next page; figures, captions, footnotes and running
    heads may sit between them. The join keeps the source's word break: native
    leaves a trailing space when the line ended between words.

    A paragraph goes on in the type it is set in (ADR-142). Text in another size on the
    next page (the note beside a picture that opens the page) is passed over when the
    paragraph is in the book's body size, and the body text after it is the one that
    continues; a paragraph in another size than the body is joined only to its like.
    """
    blocks = ir["blocks"]
    page_of = [b["source_spans"][-1]["page_index"] for b in blocks]
    heights = {p["page_index"]: p["mediabox"][3] - p["mediabox"][1] for p in ir.get("pages", []) if p.get("mediabox")}
    gone: set[str] = set()
    joined = 0
    # the body's width: a paragraph cut by a page break fills it, however many lines it has
    widths = sorted(_box(b)[2] - _box(b)[0] for b in blocks if b["kind"] == "paragraph" and len(b["content"].get("text", "")) > 80)
    body_width = widths[int(0.9 * (len(widths) - 1))] if widths else 0.0
    by_size: dict[float, int] = {}
    for b in blocks:
        if b["kind"] == "paragraph" and b["content"].get("type_size"):
            by_size[b["content"]["type_size"]] = by_size.get(b["content"]["type_size"], 0) + len(b["content"].get("text", ""))
    body_size = max(by_size, key=by_size.get) if by_size else 0.0

    def other_type(x: dict, y: dict, same: float = _SAME_TYPE) -> bool:
        zx, zy = x["content"].get("type_size"), y["content"].get("type_size")
        return bool(zx and zy) and min(zx, zy) < same * max(zx, zy)

    i = 0
    while i < len(blocks):
        a = blocks[i]
        if a["kind"] != "paragraph" or a["id"] in gone:
            i += 1
            continue
        pa = page_of[i]
        j = i + 1
        in_body = bool(body_size) and not other_type(a, {"content": {"type_size": body_size}})
        # notes, figures and running heads in between may belong to this page, the next,
        # or (after an earlier join) the page the paragraph started on; so may text in
        # another size, on this page or the next, when the paragraph is body text
        # a page of nothing but pictures and their notes lies between, too (reach)
        reach = pa
        came_over = len(a["source_spans"]) > 1  # joined already: what was passed over stands after it
        while j < len(blocks) and page_of[j] <= reach + 1 and (blocks[j]["kind"] in _BETWEEN or (
                in_body and blocks[j]["kind"] == "paragraph" and other_type(a, blocks[j])
                and (page_of[j] > pa or came_over))):
            reach = max(reach, page_of[j])
            j += 1
        if j < len(blocks) and page_of[j] <= pa:  # more text follows on the same page
            i += 1
            continue
        if j < len(blocks) and page_of[j] > pa + 1:
            # a page passed over whole is one of pictures: what was passed fills it. Where little
            # of the page was read, its text is somewhere we did not see, and nothing goes on over it
            for p in range(pa + 1, page_of[j]):
                on = [s["bbox"] for k in range(i + 1, j) for s in blocks[k]["source_spans"] if s["page_index"] == p]
                if p in heights and sum(b[3] - b[1] for b in on) < _PICTURE_PAGE * heights[p]:
                    j = len(blocks)
                    break
        if j >= len(blocks) or not pa < page_of[j] <= max(reach, pa) + 1 or blocks[j]["kind"] != "paragraph":
            i += 1
            continue
        ta, tb = a["content"]["text"], blocks[j]["content"]["text"]
        if (not ta.strip() or not tb.strip() or _SENTENCE_END.search(ta) or _CHAPTER_START.match(tb)
                or other_type(a, blocks[j])
                # over a page of pictures only body text goes on, in the very same size
                or (page_of[j] > pa + 1 and (other_type(a, blocks[j], 0.97) or other_type(a, {"content": {"type_size": body_size}}, 0.97)))):
            i += 1
            continue
        if len(ta.strip()) <= 40 and len(a["source_spans"]) == 1 and _box(a)[2] - _box(a)[0] < 0.75 * body_width:
            # a short line standing alone (a byline, a title page, a divider title), not
            # the start of a paragraph the next page continues
            i += 1
            continue
        if _PAGE_REFS.search(ta) and _box(a)[2] - _box(a)[0] < 0.75 * body_width:
            # an entry of an index, in its narrow column: it ends in the pages it points to,
            # and the next column or page starts another entry (ADR-143)
            i += 1
            continue
        if _BREAK_END.search(ta) and tb[:1].isascii() and tb[:1].islower():
            text = ta[:-1] + BREAK_HYPHEN + tb  # a word broken at the page end; see resolve_break_hyphens
        elif ta[-1:].isspace():
            text = ta + tb
        elif _wide(ta[-1:]) or _wide(tb[:1]):
            text = ta + tb
        else:
            text = ta + " " + tb
        a["content"]["text"] = text
        a["source_spans"] = a["source_spans"] + [dict(s, order=len(a["source_spans"]) + k) for k, s in enumerate(blocks[j]["source_spans"])]
        a["provenance"]["transforms"] = sorted(set(a["provenance"]["transforms"]) | {"joined_across_pages"})
        gone.add(blocks[j]["id"])
        page_of[i] = page_of[j]  # the joined paragraph may continue onto the next page too
        joined += 1
        # stay on i: the paragraph now ends on the next page
        blocks = [b for b in blocks if b["id"] not in gone]
        page_of = [b["source_spans"][-1]["page_index"] for b in blocks]
        i = blocks.index(a)
    ir["blocks"] = blocks
    return joined


def join_code_across_pages(ir: dict) -> int:
    """Join a command box cut by the page end (ADR-071).

    native marks the part under the last rule of a page and the part above the first
    rule of the next page (``native.open_box``). The two are one box when nothing but
    page furniture, footnotes or figures stands between them.
    """
    from .engines.native import OPEN_BOX, open_box

    def marked(b, side):
        return b["kind"] == "code" and open_box(b, side)

    blocks = ir["blocks"]
    gone: set[str] = set()
    joined = 0
    for i, a in enumerate(blocks):
        if a["id"] in gone or not marked(a, "bottom"):
            continue
        pa = a["source_spans"][-1]["page_index"]
        j = i + 1
        while j < len(blocks) and blocks[j]["kind"] in _BETWEEN and blocks[j]["source_spans"][0]["page_index"] <= pa + 1:
            j += 1
        if j >= len(blocks) or blocks[j]["source_spans"][0]["page_index"] != pa + 1 or not marked(blocks[j], "top"):
            continue
        b = blocks[j]
        _append_code(a, b, "command box joined across a page break", (OPEN_BOX["bottom"], OPEN_BOX["top"]))
        (a["content"].get("layout") or {}).pop("open", None)  # the box is whole now
        gone.add(b["id"])
        joined += 1
    ir["blocks"] = [b for b in blocks if b["id"] not in gone]
    return joined


_CONTINUED = re.compile(r"[(（]\s*(?:표\s*)?(?:계속|이어짐|continued|cont\.?|続き|つづき)\s*[)）]\s*$", re.I)


def join_tables_across_pages(ir: dict) -> int:
    """A table that goes on over the page is one table.

    The part on the next page is the first thing on that page, has as many columns and
    is as wide; only page furniture and footnotes stand between the two. Its rows go
    under the first part's. Its first row is the header again when it repeats the first
    part's header (then it is dropped); otherwise it is a row like the others. A table
    that begins with the first part's first field and other values is the next record
    of a form (one character sheet to a page) and stays its own table. The caption said
    again over the second part ("... (계속)") goes with the join (ADR-144)."""
    blocks = ir["blocks"]
    gone: dict[str, str] = {}
    said_again: set[str] = set()
    for i, a in enumerate(blocks):
        if a["id"] in gone or a["kind"] != "table":
            continue
        while True:
            pa = a["source_spans"][-1]["page_index"]
            j = i + 1
            again = []  # the caption said again over the second part: "표 13.1 ... (계속)"
            while j < len(blocks) and (blocks[j]["id"] in gone or (
                    blocks[j]["kind"] in ("page_artifact", "footnote") and blocks[j]["source_spans"][0]["page_index"] <= pa + 1)
                    or (blocks[j]["kind"] == "caption" and blocks[j]["source_spans"][0]["page_index"] == pa + 1
                        and _CONTINUED.search(blocks[j]["content"].get("text", "")))):
                if blocks[j]["kind"] == "caption":
                    again.append(blocks[j]["id"])
                j += 1
            b = blocks[j] if j < len(blocks) else None
            if b is None or b["kind"] != "table" or b["source_spans"][0]["page_index"] != pa + 1:
                break
            ca, cb = a["content"], b["content"]
            wa = a["source_spans"][-1]["bbox"][2] - a["source_spans"][-1]["bbox"][0]
            wb = b["source_spans"][0]["bbox"][2] - b["source_spans"][0]["bbox"][0]
            if ca["n_cols"] != cb["n_cols"] or abs(wa - wb) > 0.03 * max(wa, wb):
                break
            row_text = lambda c, r: [x.get("text", "").split() for x in sorted(c["cells"], key=lambda x: x["col"]) if x["row"] == r]  # noqa: E731
            has_header = any(x.get("is_header") for x in ca["cells"] if x["row"] == 0)
            repeated = has_header and row_text(ca, 0) == row_text(cb, 0)
            if not repeated and row_text(ca, 0)[:1] == row_text(cb, 0)[:1] and row_text(ca, 0)[:1] != [[]]:
                break  # the same first field with other values: the next record of a form, a table of its own
            shift = ca["n_rows"] - (1 if repeated else 0)
            for x in cb["cells"]:
                if repeated and x["row"] == 0:
                    continue
                ca["cells"].append(dict(x, row=x["row"] + shift, is_header=False))
            ca["n_rows"] = shift + cb["n_rows"]
            ca["has_merged_cells"] = bool(ca.get("has_merged_cells") or cb.get("has_merged_cells"))
            a["source_spans"] = a["source_spans"] + [dict(sp, order=len(a["source_spans"]) + k) for k, sp in enumerate(b["source_spans"])]
            a["provenance"]["transforms"] = sorted(set(a["provenance"]["transforms"]) | {"joined_across_pages"})
            if b["qa"]["status"] == "REVIEW_REQUIRED":
                a["qa"] = b["qa"]
            gone[b["id"]] = a["id"]
            said_again.update(again)
    if gone:
        for blk in blocks:
            if blk["kind"] == "caption" and blk["content"].get("target_block_id") in gone:
                blk["content"]["target_block_id"] = gone[blk["content"]["target_block_id"]]
        ir["blocks"] = [blk for blk in blocks if blk["id"] not in gone and blk["id"] not in said_again]
    return len(gone)


_CELLS = re.compile(r"cell width ([\d.]+)pt, left ([\d.]+)pt")


def _grid(b: dict) -> tuple[float, float] | None:
    """(cell width, left) of the grid a listing was laid on, when it has one of its own
    that starts at its code: line numbers set the left by their gutter instead."""
    log = b["content"].get("normalization_log") or []
    if any(e.get("op") == "line_number_removed" for e in log):
        return None
    m = _CELLS.search(next((e.get("detail") or "" for e in log if e.get("op") == "indent_from_geometry"), ""))
    return (float(m.group(1)), float(m.group(2))) if m else None


def _code_left(ir: dict) -> dict[int, float]:
    """Where listings begin on even and on odd pages (bound books mirror their margins):
    the left that most listings of that side share, when at least three and half of them do."""
    lefts: dict[int, list[float]] = {0: [], 1: []}
    for b in ir["blocks"]:
        g = _grid(b) if b["kind"] == "code" else None
        if g:
            lefts[b["source_spans"][0]["page_index"] % 2].append(round(g[1], 1))
    sides = {}
    for side, xs in lefts.items():
        if xs:
            x = max(set(xs), key=xs.count)
            if xs.count(x) >= max(3, 0.5 * len(xs)):
                sides[side] = x
    return sides


def _carry_indent(sides: dict[int, float], a: dict, b: dict) -> int:
    """Set the second part of a listing in the columns of the first (ADR-125).

    Each part was laid on a grid that starts at its own leftmost glyph, so a part that
    holds only the deep end of the listing lost that depth. Both parts say where their
    grid starts; the listings of the book say where one starts on a page of that side.
    Returns the cells added to the second part (negative: to the first).
    """
    ga, gb = _grid(a), _grid(b)
    pa, pb = a["source_spans"][0]["page_index"], b["source_spans"][0]["page_index"]
    if not ga or not gb or pa % 2 not in sides or pb % 2 not in sides or abs(gb[0] - ga[0]) > 0.05 * ga[0]:
        return 0
    cw = ga[0]
    cells = ((gb[1] - sides[pb % 2]) - (ga[1] - sides[pa % 2])) / cw
    n = round(cells)
    if n == 0 or abs(n) > 40 or abs(cells - n) > 0.15:
        return 0
    part = b if n > 0 else a
    c = part["content"]
    pad = " " * abs(n)
    c["logical_text"] = "".join(pad + ln if ln.strip() else ln for ln in c["logical_text"].splitlines(keepends=True))
    if c.get("leading_whitespace_signature"):
        c["leading_whitespace_signature"] = [len(x) - len(x.lstrip(" ")) for x in c["logical_text"].split("\n")[:-1]]
    c["normalization_log"].append({"op": "other", "detail": f"{abs(n)} cells of indentation carried across the page break", "line": None})
    return n


def _append_code(a: dict, b: dict, note: str, drop: tuple = ()) -> None:
    """Code block ``b`` becomes the end of ``a``: text, annotations (their lines moved
    down), log, source spans."""
    ca, cb = a["content"], b["content"]
    lines_before = ca["logical_text"].count("\n")
    for key in ("observed_text", "logical_text"):
        ca[key] = ca[key] + cb[key]
    ca["line_count"] = ca["logical_text"].count("\n")
    ca["leading_whitespace_signature"] = ca.get("leading_whitespace_signature", []) + cb.get("leading_whitespace_signature", [])
    moved = [dict(an, line=an["line"] + lines_before) if an.get("kind") in ("callout", "highlight") else an for an in cb.get("annotations", [])]
    if moved or ca.get("annotations"):
        ca["annotations"] = ca.get("annotations", []) + moved
    kept = [e for e in ca["normalization_log"] if e.get("detail") not in drop]
    ca["normalization_log"] = kept + [e for e in cb["normalization_log"] if e.get("detail") not in drop and e not in kept]
    ca["normalization_log"].append({"op": "other", "detail": note, "line": None})
    # how the whole is set: what either part says (a rule over or under it, a side cut by
    # the page end), and the first part's own values where both have one (its box)
    la, lb = ca.get("layout") or {}, cb.get("layout") or {}
    if la or lb:
        both = {**lb, **la}
        if "open" in la and "open" in lb:
            both["open"] = la["open"] + [s for s in lb["open"] if s not in la["open"]]
        ca["layout"] = both
    if cb.get("evidence_grade") == "uncertain":
        ca["evidence_grade"] = "uncertain"
    a["source_spans"] = a["source_spans"] + [dict(s, order=len(a["source_spans"]) + k) for k, s in enumerate(b["source_spans"])]
    a["provenance"]["transforms"] = sorted(set(a["provenance"]["transforms"]) | {"joined_across_pages"})
    if _ORDER.get(b["qa"]["status"], 0) > _ORDER.get(a["qa"]["status"], 0):
        a["qa"] = b["qa"]


LISTING_BADGED = "language badge lifted from the first line"


def _badged(b: dict) -> bool:
    return any((e.get("detail") or "").startswith(LISTING_BADGED) for e in b["content"].get("normalization_log", []))


def _split_at_badges(b: dict, words: list[str]) -> list[dict]:
    """A block that holds several badged listings one under another (the badge after an
    empty line) as one block per listing; the first keeps the id. The box of each part
    is its share of the lines."""
    c = b["content"]
    lines = c["logical_text"].split("\n")[:-1]
    cuts = [i for i, ln in enumerate(lines) if i and ln.strip() in words and not lines[i - 1].strip() and i + 1 < len(lines) and lines[i + 1].strip()]
    if not cuts or len(b["source_spans"]) != 1:
        return [b]
    seen = c["observed_text"].split("\n")[:-1]
    seen_cuts = [i for i, ln in enumerate(seen) if i and ln.strip() in words]
    if len(seen_cuts) != len(cuts):  # the text as observed does not show the same heads: it stays with the first part
        seen_cuts = [len(seen)] * len(cuts)
    span = b["source_spans"][0]
    l, top, r, bottom = span["bbox"]
    sig = c.get("leading_whitespace_signature") or []
    parts = []
    for k, (start, end) in enumerate(zip([0] + cuts, cuts + [len(lines)])):
        body = lines[start:end]
        while body and not body[-1].strip():
            body.pop()  # the empty line between two listings belongs to neither
        o0, o1 = ([0] + seen_cuts)[k], (seen_cuts + [len(seen)])[k]
        part = copy.deepcopy(b)
        pc = part["content"]
        pc["logical_text"] = "\n".join(body) + "\n"
        pc["observed_text"] = "\n".join(seen[o0:o1]) + "\n" if o1 > o0 else ""
        pc["line_count"] = len(body)
        if sig:
            pc["leading_whitespace_signature"] = sig[start:start + len(body)]
        pc["annotations"] = [dict(an, line=an["line"] - start) if an.get("kind") in ("callout", "highlight") else an for an in c.get("annotations", [])
                             if an.get("kind") not in ("callout", "highlight") or start <= an["line"] < start + len(body)]
        pc["normalization_log"] = [e for e in c.get("normalization_log", []) if e.get("line") is None or start <= e["line"] < start + len(body)]
        if k:
            pc.pop("layout", None)  # measured on the whole block
            part["id"] = f"{b['id']}-{k + 1}"
            pc["normalization_log"].append({"op": "other", "detail": "listing split off at its language badge", "line": None})
        part["source_spans"] = [dict(span, bbox=[l, round(top + (bottom - top) * start / len(lines), 2), r, round(top + (bottom - top) * (start + len(body)) / len(lines), 2)])]
        parts.append(part)
    return parts


def lift_listing_badges(ir: dict, words: list[str]) -> int:
    """A badge over a listing that names its language is read as the first line of the
    code (ADR-116). In a book that heads its listings so (``conventions.badge_words``)
    the line leaves the code and becomes the block's ``language``, shown as a label.
    A listing with a badge is a new one: it is not the rest of the code before it, and
    a badge inside a block, after an empty line, begins a block of its own."""
    if not words:
        return 0
    lifted = 0
    out = []
    for whole in ir["blocks"]:
        parts = _split_at_badges(whole, words) if whole["kind"] == "code" else [whole]
        if len(parts) > 1:
            for sec in ir.get("sections", []):
                if whole["id"] in sec.get("block_ids", []):
                    at = sec["block_ids"].index(whole["id"])
                    sec["block_ids"][at + 1:at + 1] = [p["id"] for p in parts[1:]]
        for b in parts:
            out.append(b)
            c = b["content"]
            if b["kind"] != "code":
                continue
            first, _, rest = c["logical_text"].partition("\n")
            if first.strip() not in words or not rest.strip():
                continue
            c["logical_text"], c["language"] = rest, first.strip()
            c.pop("layout", None)  # it described the line that left
            c["line_count"] = rest.count("\n")
            if c.get("leading_whitespace_signature"):
                c["leading_whitespace_signature"] = c["leading_whitespace_signature"][1:]
            if c.get("annotations"):
                c["annotations"] = [dict(an, line=an["line"] - 1) if an.get("kind") in ("callout", "highlight") else an
                                    for an in c["annotations"] if not (an.get("kind") in ("callout", "highlight") and an["line"] == 0)]
            c.setdefault("normalization_log", []).append({"op": "other", "detail": f"{LISTING_BADGED}: {first.strip()}", "line": None})
            lifted += 1
    ir["blocks"] = out
    return lifted


def listing_seams(ir: dict) -> list[tuple[str, str]]:
    """Code that ends a page and the code that opens the next one, left as two blocks:
    the rules did not show them to be one listing (ADR-111). Whether they are is for a
    reviewer to see on the pages (ADR-112)."""
    blocks = ir["blocks"]
    out = []
    for i, a in enumerate(blocks):
        if a["kind"] != "code":
            continue
        pa = a["source_spans"][-1]["page_index"]
        j = i + 1
        while j < len(blocks) and blocks[j]["kind"] in ("page_artifact", "footnote"):
            j += 1
        if j < len(blocks) and blocks[j]["kind"] == "code" and blocks[j]["source_spans"][0]["page_index"] == pa + 1 and not _badged(blocks[j]):
            out.append((a["id"], blocks[j]["id"]))
    return out


def join_listing(a: dict, b: dict) -> None:
    """Code block ``b`` becomes the end of ``a`` by a correction (ADR-112)."""
    _append_code(a, b, "listing joined by a correction")


_OPENERS, _CLOSERS = "([{", ")]}"


def _unfinished(first: str, second: str) -> bool:
    """Does the code of ``first`` stop in the middle: a bracket left open, its last line
    indented, or ``second`` beginning indented or with a closing bracket? Counted, not
    understood: brackets inside strings count too."""
    depth = sum(first.count(c) for c in _OPENERS) - sum(first.count(c) for c in _CLOSERS)
    last = next((ln for ln in reversed(first.split("\n")) if ln.strip()), "")
    start = next((ln for ln in second.split("\n") if ln.strip()), "")
    return depth > 0 or last[:1] in (" ", "\t") or start[:1] in (" ", "\t") or start.lstrip()[:1] in _CLOSERS


_NUMBER = re.compile(r"(?m)^\s*(\d+)[:.](?:\s|$)")


def _numbers_go_on(a: dict, b: dict) -> bool:
    """Do the line numbers of listing ``b`` go on from those of ``a``? The numbers were
    taken off the code; the text as it was observed still has them, the first after
    the rest of a line the page end cut, when there is one."""
    last = [an["text"] for an in a["content"].get("annotations", []) if an.get("kind") == "line_number"]
    m = _NUMBER.search(b["content"].get("observed_text", ""))
    return bool(last and m and int(m.group(1)) == int(re.sub(r"\D", "", last[-1])) + 1)


PAGE_EDGE = 36.0  # pt from the edge of the text area: a listing this close runs to (or from) the edge


def join_listings_across_pages(ir: dict, framed: bool = False, far_room: tuple[float, float] | None = None) -> int:
    """Join a listing cut by the page end (ADR-111): the code that ends a page at the
    bottom of the text area and the code that opens the next page at its top, with
    nothing but page furniture and footnotes between them. A listing that opens a page
    under its own caption is a new one (the caption stands between), and so is one under
    a rule; a listing with a rule under it has ended.

    ``framed``: the book sets its listings between rules (``conventions``, ADR-113).
    There one rule is enough to tell a cut listing wherever on the page it was cut: the
    first part under a rule with none below it, or the second part over a rule with none
    above it. Elsewhere it takes both rules, or both parts at the edges of the text area.

    ``far_room``: the room (over, under) from which a listing's box runs on past its
    text (``conventions.far_room``, ADR-115). Two boxed parts that both do are one listing."""
    from .engines.native import listing_box, listing_ruled as ruled

    blocks = ir["blocks"]
    lows: dict[int, float] = {}
    highs: dict[int, float] = {}
    for b in blocks:
        if b["kind"] in ("page_artifact", "footnote"):
            continue
        for sp in b["source_spans"]:
            if sp.get("bbox"):
                pi = sp["page_index"]
                highs[pi] = min(highs.get(pi, sp["bbox"][1]), sp["bbox"][1])
                lows[pi] = max(lows.get(pi, sp["bbox"][3]), sp["bbox"][3])
    if len(lows) < 4:
        return 0
    bottom = sorted(lows.values())[int(0.9 * (len(lows) - 1))]  # where full pages end
    top = sorted(highs.values())[int(0.1 * (len(highs) - 1))]
    sides = _code_left(ir)
    gone: set[str] = set()
    joined = 0
    i = 0
    while i < len(blocks):
        a = blocks[i]
        if a["id"] in gone or a["kind"] != "code":
            i += 1
            continue
        last = a["source_spans"][-1]
        pa = last["page_index"]
        j = i + 1
        while j < len(blocks) and blocks[j]["kind"] in ("page_artifact", "footnote") and blocks[j]["source_spans"][0]["page_index"] <= pa + 1:
            j += 1
        b = blocks[j] if j < len(blocks) else None
        if (b is None or b["kind"] != "code" or b["source_spans"][0]["page_index"] != pa + 1 or not last.get("bbox") or not b["source_spans"][0].get("bbox")
                or ruled(a, "under") or ruled(b, "over") or _badged(b)):
            i += 1
            continue
        # either both parts reach the edges of the text area, or the rules say so: one
        # opens the first part and one closes the second, with none between (the page
        # was broken early, before a line that would not fit)
        at_edges = last["bbox"][3] >= bottom - PAGE_EDGE and b["source_spans"][0]["bbox"][1] <= top + PAGE_EDGE
        # the habit of rules is that of the listings held by rules: one in a box (a tint,
        # a border) is not expected under a rule, so a missing rule says nothing (ADR-115)
        one_rule = framed and listing_box(a) is None and listing_box(b) is None
        by_rules = (ruled(a, "over") or ruled(b, "under")) if one_rule else (ruled(a, "over") and ruled(b, "under"))
        # at the edges alone, the first part must also be unfinished: a listing that ends
        # with the page and another that opens the next one look the same from afar
        # a box drawn for the whole listing and cut by the page end runs on far past the
        # text on both pages: under the last line of the first part, over the first of the second
        box_a, box_b = listing_box(a), listing_box(b)
        by_boxes = far_room is not None and box_a is not None and box_b is not None and box_a[1] >= far_room[1] and box_b[0] >= far_room[0]
        if not (by_rules or by_boxes or (at_edges and (_unfinished(a["content"]["logical_text"], b["content"]["logical_text"]) or _numbers_go_on(a, b)))):
            i += 1
            continue
        _carry_indent(sides, a, b)
        _append_code(a, b, "listing joined across a page break")
        gone.add(b["id"])
        joined += 1
        # stay on a: the listing may run over the next page too
        blocks = [x for x in blocks if x["id"] not in gone]
    ir["blocks"] = [b for b in blocks if b["id"] not in gone]
    return joined


_NOTE_START = re.compile(r"^\s*(\d{1,3}\)|\d{1,3}\s|[*†‡])")


BREAK_HYPHEN = "­"  # native.BREAK_HYPHEN
_BREAK_END = re.compile(r"[A-Za-z]-$")
_WORD = re.compile(r"[A-Za-z]+(?:-[A-Za-z]+)*")
_AROUND = re.compile(r"([A-Za-z]*)­([A-Za-z]*)")


def resolve_break_hyphens(ir: dict) -> dict:
    """A hyphen at a line or page break either splits one word ("expres-sion") or is
    part of a hyphenated word ("fast-forward", "docker-compose"). The book decides:
    the hyphen goes when the joined word occurs elsewhere in it more often than the
    hyphenated one, or, in an English book, when neither piece is a word of the book.
    Otherwise it stays: an unknown word keeps its hyphen, which never glues two words
    together."""
    counts: dict[str, int] = {}
    blocks = [b for b in ir["blocks"] if isinstance(b["content"].get("text"), str)]
    for b in blocks:
        for w in _WORD.findall(_AROUND.sub(" ", b["content"]["text"])):  # the broken words themselves do not count
            counts[w.lower()] = counts.get(w.lower(), 0) + 1
    text = "".join(b["content"]["text"] for b in blocks)
    latin = sum(ch.isascii() and ch.isalpha() for ch in text)
    prose = latin > 0.8 * sum(ch.isalpha() for ch in text)  # an English book, not Latin names in Korean text
    dropped = kept = 0

    def decide(m):
        nonlocal dropped, kept
        left, right = m.group(1), m.group(2)
        joined, hyph = counts.get((left + right).lower(), 0), counts.get(f"{left}-{right}".lower(), 0)
        # in English prose, two pieces that are not words of the book are syllables
        # ("immate-rial", "stan-dard"); identifiers in other books ("nc-sa") are not
        syllables = prose and not hyph and not counts.get(left.lower()) and not counts.get(right.lower())
        if joined > hyph or syllables or (prose and not hyph and _english_word(left, right, counts)):
            dropped += 1
            return left + right
        kept += 1
        return f"{left}-{right}"

    for b in blocks:
        if BREAK_HYPHEN in b["content"]["text"]:
            b["content"]["text"] = _AROUND.sub(decide, b["content"]["text"])
    return {"break_hyphens_dropped": dropped, "break_hyphens_kept": kept}


_INFLECTION = ("ings", "ing", "nesses", "ness", "ships", "ship", "ments", "ment", "ers", "er", "ed", "es", "s", "ly")
_PREFIX = {"re", "de", "in", "un", "as", "mis", "dis", "pre", "con", "com", "ex", "im"}


def _english_word(left: str, right: str, counts: dict[str, int]) -> bool:
    """A word the book does not spell out whole, split at a syllable: an inflection of a
    word of the book ("thick-ness", "Maintain-ing", "relation-ships"), or a prefix
    ("re-lationships", "De-cember", "mis-behaves") where one piece is not a word of the
    book (so "in-memory" or "pre-commit" stay compounds)."""
    word = (left + right).lower()
    for suf in _INFLECTION:
        stem = word[:-len(suf)]
        if word.endswith(suf) and len(stem) >= 3 and len(right) <= len(suf) + 4 and (
                counts.get(stem) or counts.get(stem + "e") or (len(stem) > 3 and stem[-1] == stem[-2] and counts.get(stem[:-1]))):
            return True
    return left.lower() in _PREFIX and (not counts.get(right.lower()) or not counts.get(left.lower()))


def _garbled(text: str) -> int:
    """Characters of a text with no readable meaning: private-use slots and U+FFFD."""
    return sum(1 for ch in text if unicodedata.category(ch) == "Co" or ch == "�")


def garbled_text(ir: dict) -> dict:
    """Text from a font whose character map is broken (KO-UKRAINE 171쪽 "[푾�않핂빦…]",
    F-28) cannot be read back. A text block of one page that is mostly such text (three
    or more unreadable characters, 8% or more of it) shows as the printed area instead:
    a picture of the page there. A figure keeps its picture and drops such alt text. Returns the counts."""
    pictured = cleaned = 0
    for b in ir["blocks"]:
        c = b["content"]
        if b["kind"] == "figure":
            alt = c.get("alt", "")
            n = _garbled(alt)
            if n >= 3 and n >= 0.08 * len(alt):
                c["alt"] = ""  # the rest of a broken map's text is no more readable
                cleaned += 1
            continue
        text = c.get("text")
        if (b["kind"] in ("paragraph", "heading", "caption", "list", "callout", "footnote", "reference")
                and isinstance(text, str) and len(b["source_spans"]) == 1):
            n = _garbled(text)
            if n >= 3 and n >= 0.08 * len(text):
                b["kind"] = "figure"
                b["content"] = {"asset_id": f"{b['id']}-img", "origin": "vector", "alt": ""}
                b["provenance"]["transforms"] = sorted(set(b["provenance"]["transforms"]) | {"garbled_text_as_image"})
                pictured += 1
    return {"garbled_text_as_image": pictured, "garbled_alt_cleaned": cleaned}


def icon_marks(ir: dict) -> int:
    """An admonition icon read on its own (Pro Git's Font Awesome "ℹ" beside each note,
    large enough to pass for a heading) marks the text block after it on its page: it
    goes in front of that text, and no empty heading opens a section. Returns the number
    moved."""
    from pubify.engines.native import _ICON_GLYPHS

    icons = set(_ICON_GLYPHS.values())
    blocks = ir["blocks"]
    keep, moved = [], 0
    for i, b in enumerate(blocks):
        text = (b["content"].get("text") or "").strip()
        if b["kind"] in ("heading", "paragraph", "page_artifact") and text in icons:
            pi = b["source_spans"][0]["page_index"]
            nxt = next((n for n in blocks[i + 1:] if n["kind"] != "page_artifact"), None)
            if nxt is not None and nxt["source_spans"][0]["page_index"] == pi and nxt["kind"] in ("paragraph", "list", "callout"):
                nxt["content"]["text"] = f"{text} {nxt['content'].get('text', '')}"
                moved += 1
                continue
            b["kind"] = "paragraph"
        keep.append(b)
    ir["blocks"] = keep
    return moved


def caption_tags(ir: dict) -> int:
    """The file a listing is from, set on a line of its own between the caption and the
    listing ("File  part5/chapter15/main.tf", at the right): it belongs to the caption, as
    it does where it was read on the caption's line. One short line with no sentence in
    it, that starts to the right of the caption's start; it goes after the caption's
    text. Returns the number joined (ADR-146)."""
    blocks = ir["blocks"]
    at = {b["id"]: i for i, b in enumerate(blocks)}
    gone: set[str] = set()
    for i, cap in enumerate(blocks):
        j = at.get(cap["content"].get("target_block_id")) if cap["kind"] == "caption" else None
        if j != i + 2 or blocks[j]["kind"] != "code":
            continue
        tag = blocks[i + 1]
        text = tag["content"].get("text", "").strip()
        cb, tb = _box(cap), _box(tag)
        if (tag["kind"] != "paragraph" or len(tag["source_spans"]) != 1 or tag["source_spans"][0]["page_index"] != cap["source_spans"][0]["page_index"]
                or not text or len(text) > 80 or _SENTENCE_END.search(text) or tb[3] - tb[1] > 2 * (cb[3] - cb[1])
                or tb[0] < cb[0] + 0.25 * (cb[2] - cb[0])):
            continue
        base = cap["content"]["text"]
        cap["content"]["text"] = base.rstrip() + "  " + text
        cap["source_spans"] = cap["source_spans"] + [dict(sp, order=len(cap["source_spans"]) + k) for k, sp in enumerate(tag["source_spans"])]
        cap["provenance"]["transforms"] = sorted(set(cap["provenance"]["transforms"]) | {"tag_joined"})
        gone.add(tag["id"])
    if gone:
        ir["blocks"] = [b for b in blocks if b["id"] not in gone]
    return len(gone)


def captions_across_pages(ir: dict) -> int:
    """A caption and its figure, table or code on two pages (JA-LARAVEL 16쪽 "図1: OGP
    アプリケーションの例" closes the page, the picture opens the next): a caption with
    no target that is the last content block of its page, with an uncaptioned figure,
    table or code first on the next page, captions it; so does one opening a page under
    such a block closing the page before. Returns the number paired."""
    blocks = ir["blocks"]
    content = [b for b in blocks if b["kind"] not in ("page_artifact", "footnote")]
    targeted = {b["content"].get("target_block_id") for b in blocks if b["kind"] == "caption"}
    paired = 0
    for i, cap in enumerate(content):
        if cap["kind"] != "caption" or cap["content"].get("target_block_id"):
            continue
        pi = cap["source_spans"][0]["page_index"]
        nxt = content[i + 1] if i + 1 < len(content) else None
        prev = content[i - 1] if i else None
        tgt = None
        if nxt is not None and nxt["source_spans"][0]["page_index"] == pi + 1 and cap["source_spans"][-1]["page_index"] == pi:
            tgt = nxt  # the caption closes its page, the target opens the next
        elif prev is not None and prev["source_spans"][-1]["page_index"] == pi - 1:
            tgt = prev  # the target closes the page before, the caption opens this one
        if tgt is not None and tgt["kind"] in ("figure", "table", "code") and tgt["id"] not in targeted:
            cap["content"]["target_block_id"] = tgt["id"]
            targeted.add(tgt["id"])
            paired += 1
    return paired


def join_footnotes_across_pages(ir: dict) -> int:
    """A footnote that ends a page mid-sentence continues in the first, unnumbered
    footnote of the next page (F-26)."""
    by_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if b["kind"] == "footnote":
            by_page.setdefault(b["source_spans"][-1]["page_index"], []).append(b)
    gone: set[str] = set()
    joined = 0
    for pi in sorted(by_page):
        notes = [b for b in by_page[pi] if b["id"] not in gone]
        if not notes:
            continue
        a = notes[-1]
        nxt = [b for b in by_page.get(pi + 1, []) if b["id"] not in gone]
        if not nxt:
            continue
        if not any(_NOTE_START.match(n["content"]["text"]) or "joined_across_pages" in n["provenance"]["transforms"] for n in notes):
            continue  # no note on the page: small print of another kind (labels, a running foot; ADR-081)
        b = nxt[0]
        ta, tb = a["content"]["text"], b["content"]["text"]
        if (not ta.strip() or not tb.strip() or _SENTENCE_END.search(ta) or _NOTE_START.match(tb)
                or re.fullmatch(r"\s*[0-9０-９]{1,3}\s*", ta)):  # a lone number (a reference wrapped onto its own line) is no note in progress
            continue
        sep = "" if ta[-1:].isspace() or _wide(ta[-1:]) or _wide(tb[:1]) else " "
        a["content"]["text"] = ta + sep + tb
        a["source_spans"] = a["source_spans"] + [dict(s, order=len(a["source_spans"]) + k) for k, s in enumerate(b["source_spans"])]
        a["provenance"]["transforms"] = sorted(set(a["provenance"]["transforms"]) | {"joined_across_pages"})
        gone.add(b["id"])
        # the joined note is now the first note of the next page (it may continue again)
        by_page[pi + 1] = [a] + [x for x in by_page.get(pi + 1, []) if x["id"] != b["id"]]
        joined += 1
    ir["blocks"] = [b for b in ir["blocks"] if b["id"] not in gone]
    return joined


def apply_char_map(ir: dict, char_map: dict[str, str]) -> int:
    """Replace private-use code points by the characters a book's sidecar names (F-28)."""
    table = str.maketrans(char_map)
    count = 0

    def fix(v: str) -> str:
        nonlocal count
        n = sum(v.count(k) for k in char_map)
        if n:
            count += n
            return v.translate(table)
        return v

    for b in ir["blocks"]:
        c = b["content"]
        for key in ("text", "alt", "logical_text", "observed_text"):
            if isinstance(c.get(key), str):
                c[key] = fix(c[key])
        for cell in c.get("cells", []):
            if isinstance(cell.get("text"), str):
                cell["text"] = fix(cell["text"])
    return count
