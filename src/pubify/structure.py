"""Book structure from the PDF outline (R-13, ARCHITECTURE D4).

The PDF bookmarks seed the hierarchy. Each outline item is anchored to the
first block on its target page whose text starts like the item title (or the
first block of that page), and owns the blocks up to the next item's anchor.
Top-level items become the EPUB spine documents; blocks before the first item
form a front-matter document.
"""
from __future__ import annotations

import re
import unicodedata


def _n(s: str) -> str:
    return "".join(unicodedata.normalize("NFKC", s).split()).lower()


def _key(s: str) -> str:
    """Letters and digits only: the bookmark "1.1.2. 자율성" names the heading "1.1.2 자율성" (ADR-067)."""
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s)).casefold()


def _text(b: dict) -> str:
    c = b["content"]
    return c.get("text") or c.get("logical_text") or c.get("alt") or ""


def build_sections(ir: dict, outline_items: list[dict]) -> list[dict]:
    """Fill ``ir["sections"]`` and return it. ``outline_items`` come from the preflight report."""
    blocks = ir["blocks"]
    pages = {p["page_index"] for p in ir["pages"]}
    first_on_page: dict[int, int] = {}
    for i, b in enumerate(blocks):
        first_on_page.setdefault(b["source_spans"][0]["page_index"], i)
    items = [it for it in outline_items if it.get("page_index") is not None and it["page_index"] in pages and it.get("title", "").strip()]
    anchors: list[int] = []
    last = 0
    for it in items:
        pi = it["page_index"]
        start = first_on_page.get(pi)
        if start is None:  # page without blocks: next page that has some
            later = [i for p, i in first_on_page.items() if p > pi]
            start = min(later) if later else len(blocks)
        want = _n(it["title"])[:12]
        loose = _key(it["title"])[:12]
        if loose.isdigit():
            loose = ""  # a bare number would match any paragraph that starts with it
        anchor = start
        for j in range(start, len(blocks)):
            b = blocks[j]
            if b["source_spans"][0]["page_index"] != pi:
                break
            if b["kind"] in ("heading", "paragraph", "caption", "list") and (
                    (want and _n(_text(b)).startswith(want)) or (loose and _key(_text(b)).startswith(loose))):
                anchor = j
                break
        anchor = max(anchor, last)
        anchors.append(anchor)
        last = anchor

    sections: list[dict] = []
    if not items or anchors[0] > 0:
        end = anchors[0] if items else len(blocks)
        sections.append({"id": "sec-front", "level": 0, "title": "", "parent_id": None, "block_ids": [b["id"] for b in blocks[:end]]})
    min_level = min((it["level"] for it in items), default=0)
    stack: list[tuple[int, str]] = []
    for k, (it, a) in enumerate(zip(items, anchors)):
        end = anchors[k + 1] if k + 1 < len(anchors) else len(blocks)
        level = it["level"] - min_level
        while stack and stack[-1][0] >= level:
            stack.pop()
        sid = f"sec-{k + 1:04d}"
        sections.append({"id": sid, "level": level, "title": it["title"].strip(), "parent_id": stack[-1][1] if stack else None,
                         "block_ids": [b["id"] for b in blocks[a:end]]})
        stack.append((level, sid))
    ir["sections"] = sections
    return sections


def heading_levels(ir: dict) -> dict[str, int]:
    """h1-h6 for every heading block (ADR-027): a heading that starts a section of outline
    level L is h(L+1); any other heading sits one level below its section; headings in
    front matter or outside sections are h2."""
    by_id = {b["id"]: b for b in ir["blocks"]}
    out: dict[str, int] = {}
    for s in ir["sections"]:
        if s["id"] == "sec-front":
            continue
        ids = s["block_ids"]
        if ids and by_id.get(ids[0], {}).get("kind") == "heading":
            out[ids[0]] = min(6, s["level"] + 1)
        for i in ids[1:] if ids and ids[0] in out else ids:
            if by_id.get(i, {}).get("kind") == "heading":
                out[i] = min(6, s["level"] + 2)
    return out


SPLIT_CHARS = 8000


def documents(ir: dict, split_chars: int = SPLIT_CHARS) -> list[dict]:
    """Spine documents (ADR-028): front matter, then a new document at every section of
    outline level 0 or 1, and at a deeper section that would take the current document
    over ``split_chars`` characters (text, code and table cells). A document is longer
    only when one section is. Same shape as ``chapters``."""
    by_id = {b["id"]: b for b in ir["blocks"]}

    def size(ids):
        n = 0
        for i in ids:
            c = by_id[i]["content"] if i in by_id else {}
            n += len(c.get("text") or c.get("logical_text") or "") + sum(len(x.get("text", "")) for x in c.get("cells", []))
        return n

    out: list[dict] = []
    held = 0
    for s in ir["sections"]:
        add = size(s["block_ids"])
        new = (s["id"] == "sec-front" or s["level"] <= 1 or not out or out[-1]["id"] == "sec-front"
               or (held > 0 and held + add > split_chars))
        if new:
            out.append({"id": s["id"], "title": s["title"], "section_ids": [s["id"]], "block_ids": list(s["block_ids"])})
            held = add
        else:
            out[-1]["section_ids"].append(s["id"])
            out[-1]["block_ids"] += s["block_ids"]
            held += add
    # an empty front matter is dropped, unless nothing else is left: a book without any
    # text still needs one document, or its spine is empty (RSC-005)
    return [c for c in out if c["block_ids"] or c["id"] != "sec-front"] or out[:1]


def chapters(ir: dict) -> list[dict]:
    """Group sections into spine documents: front matter, then one per top-level section
    (with its descendants). Returns [{"id", "title", "section_ids", "block_ids"}]."""
    out: list[dict] = []
    for s in ir["sections"]:
        if s["id"] == "sec-front" or s["level"] == 0 or not out:
            out.append({"id": s["id"], "title": s["title"], "section_ids": [s["id"]], "block_ids": list(s["block_ids"])})
        else:
            out[-1]["section_ids"].append(s["id"])
            out[-1]["block_ids"] += s["block_ids"]
    return [c for c in out if c["block_ids"] or c["id"] != "sec-front"]
