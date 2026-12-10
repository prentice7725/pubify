"""Adapter: DoclingDocument JSON -> Book IR (FR-002, review v0.2 R-11).

Docling is a structured-IR engine, so it gets a real adapter. Text that Docling
reports is engine output: for code it becomes both ``observed_text`` and
``logical_text`` with grade ``logical_unreviewed`` and a log entry saying so;
nothing is reconstructed here.
"""
from __future__ import annotations

from typing import Any

_KIND = {
    "title": "heading",
    "section_header": "heading",
    "text": "paragraph",
    "paragraph": "paragraph",
    "reference": "reference",
    "list_item": "list",
    "code": "code",
    "caption": "caption",
    "footnote": "footnote",
    "page_header": "page_artifact",
    "page_footer": "page_artifact",
    "formula": "paragraph",
    "checkbox_selected": "paragraph",
    "checkbox_unselected": "paragraph",
}


def _resolve(doc: dict, ref: str) -> dict:
    _, coll, idx = ref.split("/")
    return doc[coll][int(idx)]


def _texts_under(doc: dict, node: dict) -> list[dict]:
    out = []
    for child in node.get("children", []):
        item = _resolve(doc, child["$ref"])
        if child["$ref"].startswith("#/texts/"):
            out.append(item)
        out += _texts_under(doc, item)
    return out


def _walk(doc: dict, node: dict, out: list[tuple[dict, str]]) -> None:
    """Flatten the body into reading order as (item, alt_text) pairs.

    Docling nests a picture's or table's caption and the text found inside a
    picture under that item. Captions become their own blocks right after the
    picture/table; other text inside a picture becomes the figure's alt text.
    """
    for child in node.get("children", []):
        item = _resolve(doc, child["$ref"])
        ref = child["$ref"]
        if ref.startswith("#/groups/"):
            _walk(doc, item, out)
        elif ref.startswith(("#/pictures/", "#/tables/")):
            inner = _texts_under(doc, item)
            captions = [t for t in inner if t.get("label") == "caption"]
            labels = [t.get("text", "") for t in inner if t.get("label") != "caption"]
            out.append((item, " ".join(x for x in labels if x)))
            out += [(c, "") for c in captions]
        else:
            out.append((item, ""))
            if ref.startswith("#/texts/"):
                _walk(doc, item, out)  # list items can nest


def _bbox(doc: dict, prov: dict, page_heights: dict[int, float]) -> list[float]:
    b = prov["bbox"]
    h = page_heights[prov["page_no"]]
    if b.get("coord_origin", "BOTTOMLEFT") == "BOTTOMLEFT":
        y0, y1 = h - b["t"], h - b["b"]
    else:
        y0, y1 = b["t"], b["b"]
    return [round(b["l"], 2), round(min(y0, y1), 2), round(b["r"], 2), round(max(y0, y1), 2)]


def to_ir(doc: dict, source_sha256: str, page_map: list[int], source_page_count: int, engine_version: str) -> dict:
    """Convert a DoclingDocument dict. ``page_map[i]`` is the original page index of subset page ``i + 1``."""
    heights = {int(k): v["size"]["height"] for k, v in doc["pages"].items()}
    widths = {int(k): v["size"]["width"] for k, v in doc["pages"].items()}
    items: list[tuple[dict, str]] = []
    _walk(doc, doc["body"], items)
    furniture: list[tuple[dict, str]] = []
    _walk(doc, doc.get("furniture", {"children": []}), furniture)

    blocks = []
    for n, (item, alt) in enumerate(items + furniture):
        ref = item["self_ref"]
        provs = item.get("prov") or []
        if not provs:
            continue
        spans = [{"page_index": page_map[p["page_no"] - 1], "bbox": _bbox(doc, p, heights), "order": i} for i, p in enumerate(provs)]
        prov = {"engine": "docling", "engine_version": engine_version, "transforms": []}
        base: dict[str, Any] = {"id": f"d{n:05d}", "source_spans": spans, "provenance": prov, "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []}}
        if ref.startswith("#/tables/"):
            data = item["data"]
            cells = []
            for c in data.get("table_cells", []):
                cell = {
                    "row": c["start_row_offset_idx"], "col": c["start_col_offset_idx"],
                    "rowspan": max(1, c["end_row_offset_idx"] - c["start_row_offset_idx"]),
                    "colspan": max(1, c["end_col_offset_idx"] - c["start_col_offset_idx"]),
                    "text": c.get("text", ""), "is_header": bool(c.get("column_header")),
                }
                cb = c.get("bbox")
                if cb and provs:
                    h = heights[provs[0]["page_no"]]
                    if cb.get("coord_origin", "TOPLEFT") == "BOTTOMLEFT":
                        y0, y1 = h - cb["t"], h - cb["b"]
                    else:
                        y0, y1 = cb["t"], cb["b"]
                    cell["bbox"] = [round(cb["l"], 2), round(min(y0, y1), 2), round(cb["r"], 2), round(max(y0, y1), 2)]
                cells.append(cell)
            if not cells:
                cells = [{"row": 0, "col": 0, "text": ""}]
                base["qa"] = {"status": "REVIEW_REQUIRED", "checks": [{"rule": "table.no_cells", "status": "REVIEW_REQUIRED"}]}
            base.update(kind="table", content={
                "n_rows": max(1, data.get("num_rows", 1)), "n_cols": max(1, data.get("num_cols", 1)), "cells": cells,
                "crop_asset_id": f"{base['id']}-crop", "has_merged_cells": any(c.get("rowspan", 1) > 1 or c.get("colspan", 1) > 1 for c in cells),
            })
        elif ref.startswith("#/pictures/"):
            base.update(kind="figure", content={"asset_id": f"{base['id']}-img", "origin": "raster", "alt": alt})
        else:
            kind = _KIND.get(item.get("label", "text"), "paragraph")
            text = item.get("text", "")
            if kind == "code":
                base.update(kind="code", content={
                    "language": item.get("code_language") if item.get("code_language") not in (None, "unknown") else None,
                    "observed_text": text, "logical_text": text if text.endswith("\n") else text + "\n",
                    "evidence_grade": "logical_unreviewed", "line_count": text.count("\n") + 1,
                    "normalization_log": [{"op": "other", "detail": "text as reported by docling (not reconstructed)", "line": None}],
                })
                base["qa"] = {"status": "REVIEW_REQUIRED", "checks": [{"rule": "code.engine_text_unverified", "status": "REVIEW_REQUIRED"}]}
            else:
                base.update(kind=kind, content={"text": text})
        blocks.append(base)

    pages = []
    for i, orig in enumerate(page_map):
        w, h = widths.get(i + 1, 1.0), heights.get(i + 1, 1.0)
        pages.append({
            "page_index": orig, "printed_page_label": None, "mediabox": [0, 0, w, h], "cropbox": [0, 0, w, h], "rotation": 0,
            "canonical_width": w, "canonical_height": h, "user_to_canonical": [1, 0, 0, -1, 0, h],
        })
    return {
        "schema": "techbook.book-ir", "schema_version": "0.2",
        "document": {"source_sha256": source_sha256, "source_page_count": source_page_count, "title": None, "authors": [], "languages": ["und"]},
        "pages": pages, "sections": [], "blocks": blocks,
    }
