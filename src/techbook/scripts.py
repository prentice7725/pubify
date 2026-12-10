"""Exponents and indices in running text keep their place (ADR-085).

The text layer gives "6×10²³" as "6×1023" and "KNO₃" as "KNO3": the raised or lowered
characters are only smaller and set off the baseline. The native engine marks each
such run with the characters printed before it (``native._script_marks``); this pass
finds it again in the finished text and records ``scripts`` on the block (offset,
length, kind), which the publisher writes as ``<sup>`` or ``<sub>``. A run that is a
linked footnote reference, or lies in a link to a chapter, is left to that link.
"""
from __future__ import annotations

import re

from techbook.notes import _GAP, _char


def link(ir: dict, marks: list[dict]) -> dict:
    """Record the marked runs on their blocks; returns counts."""
    by_id = {b["id"]: b for b in ir["blocks"]}
    on_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if "text" in b["content"] and "toc" not in b["content"]:
            for pi in sorted({s["page_index"] for s in b["source_spans"]}):
                on_page.setdefault(pi, []).append(b)
    used: dict[str, list[tuple[int, int]]] = {}
    for b in ir["blocks"]:
        c = b["content"]
        used[b["id"]] = [(r["offset"], r["offset"] + r["length"]) for r in (c.get("note_refs") or []) + (c.get("xrefs") or [])]
    found = {"sup": 0, "sub": 0}
    lost = 0
    for mk in marks:
        after = r"(?![0-9])" if mk["text"][-1:].isdigit() else ""  # "x2", not the first digit of "x25"
        pat = re.compile(_GAP.join(_char(ch) for ch in mk["before"]) + "(" + re.escape(mk["text"]) + ")" + after)
        own = by_id.get(mk["block_id"])
        blocks = ([own] if own is not None else []) + [b for b in on_page.get(mk["page_index"], []) if b is not own]
        hit = None
        for b in blocks:
            for m in pat.finditer(b["content"].get("text") or ""):
                if not any(a < m.end(1) and m.start(1) < e for a, e in used[b["id"]]):
                    hit = (b, m.start(1), m.end(1))
                    break
            if hit:
                break
        if hit is None:
            lost += 1
            continue
        b, a, e = hit
        used[b["id"]].append((a, e))
        b["content"].setdefault("scripts", []).append({"offset": a, "length": e - a, "kind": mk["kind"]})
        b["content"]["scripts"].sort(key=lambda r: r["offset"])
        found[mk["kind"]] += 1
    return {"superscripts": found["sup"], "subscripts": found["sub"], "scripts_not_found": lost}
