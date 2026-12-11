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


TITLE_LINE = 60  # characters: a paragraph longer than this is no title


def build_sections(ir: dict, outline_items: list[dict]) -> list[dict]:
    """Fill ``ir["sections"]`` and return it. ``outline_items`` come from the preflight report."""
    blocks = ir["blocks"]
    pages = {p["page_index"] for p in ir["pages"]}
    first_on_page: dict[int, int] = {}
    for i, b in enumerate(blocks):
        first_on_page.setdefault(b["source_spans"][0]["page_index"], i)
    items = [it for it in outline_items if it.get("page_index") is not None and it["page_index"] in pages and it.get("title", "").strip()]
    def titled(it: dict, pi: int, kinds: tuple) -> int | None:
        """The block of page ``pi`` that starts with the entry's title."""
        want = _n(it["title"])[:12]
        loose = _key(it["title"])[:12]
        if loose.isdigit():
            loose = ""  # a bare number would match any paragraph that starts with it
        for j in range(first_on_page.get(pi, len(blocks)), len(blocks)):
            b = blocks[j]
            if b["source_spans"][0]["page_index"] != pi:
                break
            if b["kind"] in kinds and ((want and _n(_text(b)).startswith(want)) or (loose and _key(_text(b)).startswith(loose))):
                return j
        return None

    def opener(it: dict, pi: int) -> int | None:
        """Where the entry starts on page ``pi`` when a heading there is the end of its
        title ("3장 클래스" over a heading "클래스", its number set as an ornament): at
        the top of the page if only pictures and page furniture come before the heading."""
        top = first_on_page.get(pi, len(blocks))
        for j in range(top, len(blocks)):
            b = blocks[j]
            if b["source_spans"][0]["page_index"] != pi:
                break
            if b["kind"] == "heading" and _names(it["title"], _text(b)):
                return top if all(x["kind"] in ("figure", "page_artifact") for x in blocks[top:j]) else j
        return None

    # Where each entry starts: the block of its page that carries its title, else the top
    # of the page. The bookmarks of a book made from spreads name the left page of the
    # spread: a title that is not on the entry's page but is a heading of the next one
    # starts there (ADR-104).
    # A short paragraph that is the title word for word is the title too, set in body
    # type (the pieces before chapter 1): it becomes a heading, on the entry's page or
    # the next. And a bookmark that names the page after its heading starts at that
    # heading, if it is the title word for word (ADR-105).
    def exact(it: dict, pi: int, kinds: tuple) -> int | None:
        key = _key(it["title"])
        if not key or key.isdigit():
            return None
        for j in range(first_on_page.get(pi, len(blocks)), len(blocks)):
            b = blocks[j]
            if b["source_spans"][0]["page_index"] != pi:
                break
            if b["kind"] in kinds and len(_text(b)) <= TITLE_LINE and _key(_text(b)) == key:
                return j
        return None

    found: list[int | None] = []
    moved: list[bool] = []
    for it in items:
        pi = it["page_index"]
        j = titled(it, pi, ("heading", "paragraph", "caption", "list"))
        nxt = None
        if j is None:
            nxt = titled(it, pi + 1, ("heading",))
            if nxt is None:
                nxt = exact(it, pi + 1, ("paragraph",))
            if nxt is None:
                j = exact(it, pi - 1, ("heading",))
        at = j if j is not None else nxt
        if at is not None and blocks[at]["kind"] == "paragraph" and exact(it, blocks[at]["source_spans"][0]["page_index"], ("paragraph",)) == at:
            blocks[at]["kind"] = "heading"
        found.append(at)
        moved.append(nxt is not None)
    anchors: list[int] = []
    last = 0
    for k, it in enumerate(items):
        pi = it["page_index"]
        anchor = found[k]
        if anchor is None:
            anchor = opener(it, pi)
            if anchor is None:
                anchor = opener(it, pi + 1)
        if anchor is None and (k + 1 < len(items) and moved[k + 1] and items[k + 1]["page_index"] == pi
                               and items[k + 1]["level"] > it["level"]):
            # its title is not on the page as text (a chapter title set over a picture, or
            # worded otherwise) and its first part starts on the next page: so does it
            anchor = first_on_page[pi + 1]
        if anchor is None:
            anchor = first_on_page.get(pi)
        if anchor is None:  # page without blocks: next page that has some
            later = [i for p, i in first_on_page.items() if p > pi]
            anchor = min(later) if later else len(blocks)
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


def _names(title: str, text: str) -> bool:
    """The heading text is the entry's title, or the end of it ("3장 클래스" over "클래스")."""
    words = title.split()
    t = _n(text)
    return bool(t) and (t.startswith(_n(title)[:12]) or t in {_n("".join(words[k:])) for k in range(1, len(words))})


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
        else:
            # an opener that starts with its ornament: the title under it is the section's heading (ADR-104)
            rest = [i for i in ids if by_id.get(i, {}).get("kind") not in ("figure", "page_artifact")]
            if rest and len(rest) < len(ids) and by_id[rest[0]]["kind"] == "heading" and _names(s["title"], _text(by_id[rest[0]])):
                out[rest[0]] = min(6, s["level"] + 1)
        for i in ids:
            if i not in out and by_id.get(i, {}).get("kind") == "heading":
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
        if new and out and out[-1]["id"] != "sec-front" and not out[-1]["block_ids"]:
            # a section without blocks (its title stands with the next one) is no document
            # of its own, a blank page in the reader: the next section opens it (ADR-104)
            new = False
            out[-1]["title"] = s["title"]
        if new:
            out.append({"id": s["id"], "title": s["title"], "section_ids": [s["id"]], "block_ids": list(s["block_ids"])})
            held = add
        else:
            out[-1]["section_ids"].append(s["id"])
            out[-1]["block_ids"] += s["block_ids"]
            held += add
    if len(out) > 1 and out[-1]["id"] != "sec-front" and not out[-1]["block_ids"]:
        out[-2]["section_ids"] += out.pop()["section_ids"]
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
