"""Regions a reviewer marked on the source page as a figure, a table or code (M2, ADR-026).

An override ``set_region`` names a page and a rectangle in canonical page points. On
rebuild, the blocks of that page lying mostly inside the rectangle (at least half of
their area) are replaced by one block of the chosen kind, in the reading position of
the first of them:

* figure: the region is cut from the page render; the text inside it stays in the
  picture and goes into the alt text;
* code: the characters inside the region are read again and rebuilt with the native
  code reconstruction (indentation from glyph positions);
* table: Docling runs isolated and cached on that page and the table overlapping the
  region most gives the cells; without one (or without Docling) cells come from the
  text positions and the block is marked for review. The region crop is always kept.

The replaced blocks are kept in the ledger. A region that would swallow a block
another correction changed is refused (the two cannot both apply).
"""
from __future__ import annotations

import copy
import statistics
from pathlib import Path

import pypdfium2 as pdfium

from techbook.engines import native as native_engine
from techbook.geometry import bbox_to_canonical, crop_box, user_to_canonical

INSIDE = 0.5  # share of a block's area inside the region for the region to take it


class RegionError(ValueError):
    pass


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inter(a, b) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def taken(block: dict, page_index: int, bbox) -> bool:
    """Whether a region on ``page_index`` takes this block: its spans there lie at least
    half inside the rectangle (a zero-area span counts by its centre)."""
    spans = [s for s in block["source_spans"] if s["page_index"] == page_index]
    if not spans:
        return False
    area = sum(_area(s["bbox"]) for s in spans)
    if area <= 0:
        return all(bbox[0] <= (s["bbox"][0] + s["bbox"][2]) / 2 <= bbox[2] and bbox[1] <= (s["bbox"][1] + s["bbox"][3]) / 2 <= bbox[3] for s in spans)
    return sum(_inter(s["bbox"], bbox) for s in spans) / area >= INSIDE


def apply_regions(ir: dict, overrides: dict, pdf: Path, sha: str, cache) -> list[dict]:
    """Apply the ``set_region`` overrides in place (after the other corrections); return
    ledger rows."""
    wanted = [ov for ov in overrides["overrides"] if ov["action"] == "set_region"]
    if not wanted:
        return []
    others = {ov["id"] for ov in overrides["overrides"] if ov["action"] not in ("set_region", "reparse_page")}
    pages = {p["page_index"]: p for p in ir["pages"]}
    ledger = []
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for ov in wanted:
            pi, box = ov["page_index"], [float(v) for v in ov["bbox"]]
            if pi not in pages:
                raise RegionError(f"override {ov['id']}: page {pi} is not in this conversion")
            g = pages[pi]
            if not (0 <= box[0] < box[2] <= g["canonical_width"] + 1 and 0 <= box[1] < box[3] <= g["canonical_height"] + 1):
                raise RegionError(f"override {ov['id']}: the region {box} is not on page {pi}")
            old = [b for b in ir["blocks"] if taken(b, pi, box)]
            for b in old:
                if b["provenance"].get("override_id") in others:
                    raise RegionError(f"override {ov['id']}: block {b['id']} inside the region has the correction "
                                      f"{b['provenance']['override_id']}; remove one of the two")
                if any(s["page_index"] != pi for s in b["source_spans"]):
                    raise RegionError(f"override {ov['id']}: block {b['id']} continues on another page; "
                                      "split it first or draw the region on each page")
            new = _region_block(doc[pi], pi, box, ov, pdf, sha, cache, ir)
            if old:
                at = ir["blocks"].index(old[0])
            else:
                at = _reading_position(ir["blocks"], pi, box)
            gone = {id(b) for b in old}
            kept = [b for b in ir["blocks"][:at] if id(b) not in gone]
            rest = [b for b in ir["blocks"][at:] if id(b) not in gone]
            ir["blocks"] = kept + [new] + rest
            _retarget_captions(ir, pi, {b["id"] for b in old}, new)
            ledger.append({"override_id": ov["id"], "block_id": new["id"], "action": "set_region",
                           "before": {"region_kind": ov["region_kind"], "page_index": pi, "bbox": box,
                                      "blocks": [{"id": b["id"], "kind": b["kind"], "content": copy.deepcopy(b["content"])} for b in old]}})
    finally:
        doc.close()
    return ledger


def _retarget_captions(ir: dict, pi: int, old_ids: set[str], new: dict) -> None:
    """Captions of the blocks a region took now belong to the region's block; a caption
    on the page without a target takes it when it is the nearest figure, table or code
    block (a diagram read as scattered pieces left its caption without one)."""
    if new["kind"] not in ("figure", "table", "code"):
        return
    by_id = {b["id"]: b for b in ir["blocks"]}
    nb = new["source_spans"][0]["bbox"]
    for c in ir["blocks"]:
        if c["kind"] != "caption" or c["source_spans"][0]["page_index"] != pi:
            continue
        tgt = c["content"].get("target_block_id")
        if tgt in old_ids:
            c["content"]["target_block_id"] = new["id"]
        elif tgt is None or tgt not in by_id:
            cb = c["source_spans"][0]["bbox"]

            def dist(tb):
                return min(abs(tb[1] - cb[3]), abs(cb[1] - tb[3]))

            near = [b for b in ir["blocks"] if b["kind"] in ("figure", "table", "code") and b["source_spans"][0]["page_index"] == pi]
            if min(near, key=lambda b: dist(b["source_spans"][0]["bbox"])) is new and dist(nb) <= 40:
                c["content"]["target_block_id"] = new["id"]


def _reading_position(blocks: list[dict], pi: int, box) -> int:
    """Where a region that took no block goes: before the first block of the page that
    starts below its top, else after the page's last block."""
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


def _region_block(page, pi: int, box, ov: dict, pdf: Path, sha: str, cache, ir: dict) -> dict:
    crop, rot = crop_box(page), page.get_rotation()
    m = user_to_canonical(crop, rot)
    tp = page.get_textpage()
    try:
        lines = native_engine._page_lines(tp)
    finally:
        tp.close()
    inside = []
    for ln in lines:
        b = bbox_to_canonical(m, ln.box)
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        if box[0] <= cx <= box[2] and box[1] <= cy <= box[3]:
            inside.append(ln)
    bid = f"p{pi}-{ov['id']}"
    kind = ov["region_kind"]
    rg = native_engine.Region(kind, _user_box(inside) if inside else (0, 0, 0, 0), inside)
    if kind == "code":
        if not inside:
            raise RegionError(f"override {ov['id']}: the code region on page {pi} holds no text")
        block = native_engine._to_block(rg, {id(rg): bid}, pi, m)
    elif kind == "figure":
        rg.extra["origin"] = "mixed"
        block = native_engine._to_block(rg, {id(rg): bid}, pi, m)
    else:
        block = _table_block(rg, bid, pi, box, m, pdf, sha, cache, ir, ov)
    block["source_spans"] = [{"page_index": pi, "bbox": [round(v, 2) for v in box], "order": 0}]
    block["provenance"]["override_id"] = ov["id"]
    checks = [{"rule": "human_override", "status": "PASS", "detail": f"{ov['author']}: {ov['reason']}"}]
    if block["qa"]["status"] == "REVIEW_REQUIRED":
        block["qa"] = {"status": "REVIEW_REQUIRED", "checks": checks + [c for c in block["qa"]["checks"] if c["status"] == "REVIEW_REQUIRED"]}
    else:
        block["qa"] = {"status": "PASS", "checks": checks}
    return block


def _user_box(lines) -> tuple[float, float, float, float]:
    boxes = [ln.box for ln in lines]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _table_block(rg, bid: str, pi: int, box, m, pdf: Path, sha: str, cache, ir: dict, ov: dict) -> dict:
    from techbook.engines import hybrid

    found = None
    if hybrid.available():
        from techbook.engines import docling_adapter

        doc, _rec = hybrid.run_docling(pdf, sha, [pi], cache)
        if doc is not None:
            blocks = docling_adapter.to_ir(doc, sha, [pi], ir["document"]["source_page_count"], hybrid.DOCLING_VERSION)["blocks"]
            best, share = None, 0.0
            for b in blocks:
                if b["kind"] != "table":
                    continue
                sb = b["source_spans"][0]["bbox"]
                s = _inter(sb, box) / max(1e-6, min(_area(sb), _area(box)))
                if s > share:
                    best, share = b, s
            if best is not None and share >= 0.3:
                found = best
    if found is not None:
        content = copy.deepcopy(found["content"])
        content["crop_asset_id"] = f"{bid}-crop"
        return {"id": bid, "kind": "table", "source_spans": [], "links": {}, "content": content,
                "provenance": copy.deepcopy(found["provenance"]), "qa": {"status": "NOT_EVALUATED", "checks": []}}
    cells, n_rows, n_cols = _cells_from_text(rg.lines, m)
    return {"id": bid, "kind": "table", "source_spans": [], "links": {},
            "content": {"n_rows": n_rows, "n_cols": n_cols, "cells": cells, "crop_asset_id": f"{bid}-crop", "has_merged_cells": False},
            "provenance": native_engine._provenance(["region_text_cells"]),
            "qa": {"status": "REVIEW_REQUIRED", "checks": [{"rule": "table.cells_from_text_positions", "status": "REVIEW_REQUIRED",
                                                            "detail": "no Docling table in the region; cells split at gaps in the text"}]}}


def _cells_from_text(lines, m) -> tuple[list[dict], int, int]:
    """Rows are text lines (top to bottom); a line is cut into cells at gaps wider than
    two character widths, and cells take the column whose start is nearest left of them."""
    if not lines:
        return [{"row": 0, "col": 0, "text": ""}], 1, 1
    rows = []
    for ln in sorted(lines, key=lambda ln: -ln.baseline):
        chars = sorted(ln.chars, key=lambda c: c.box[0])
        widths = [c.box[2] - c.box[0] for c in chars if c.ch.strip()] or [ln.size * 0.5]
        gap = 2 * statistics.median(widths)
        parts, cur = [], [chars[0]]
        for prev, c in zip(chars, chars[1:]):
            if c.box[0] - prev.box[2] > gap:
                parts.append(cur)
                cur = []
            cur.append(c)
        parts.append(cur)
        rows.append([(min(c.box[0] for c in p), "".join(c.ch for c in p).strip()) for p in parts])
    starts = sorted(x for r in rows for x, _ in r)
    cols = [starts[0]]
    for x in starts[1:]:
        if x - cols[-1] > 12:
            cols.append(x)
    cells = []
    for r, row in enumerate(rows):
        used = set()
        for x, text in row:
            col = max(k for k, c in enumerate(cols) if c <= x + 12)
            while col in used:
                col += 1
            used.add(col)
            cells.append({"row": r, "col": col, "text": text})
    n_cols = max(max(c["col"] for c in cells) + 1, len(cols))
    return cells, len(rows), n_cols
