"""References to a chapter or a numbered section become links (ADR-083).

"13장에서 설명한다", "3.2.2절 참조", "Chapter 5", "第3章" name a place in the book by
its number. The section titles (from the PDF outline, ``structure.build_sections``)
say which numbers the book has: a chapter is a section whose title starts with
"3장", "제3장", "Chapter 3" or "第3章", a numbered section one whose title starts with
"3.2" or "3.2.2". A reference whose number names exactly one section is recorded
on its block as ``xrefs`` (offset, length, target block), the same shape as
``note_refs``; the publisher writes the link. A number no section has, or that two
sections have, is left as text.

A numbered figure, table or listing is named the same way ("그림 4-10", "표 3-2",
"リスト5.1", "Figure 3.1"; ADR-094). The captions say which the book has: a caption
that starts with such a label and number is the target of the references with the
same label and number, when it is the only one.
"""
from __future__ import annotations

import re
import unicodedata

_CHAPTER_TITLE = re.compile(r"^\s*(?:제\s*(\d{1,2})\s*장|(\d{1,2})\s*장(?=\s|$)|chapter\s*(\d{1,2})(?!\d)|第\s*(\d{1,2})\s*章)", re.I)
_SECTION_TITLE = re.compile(r"^\s*(\d{1,2}(?:\.\d{1,2}){1,3})\.?(?=\s|$)")
# "13장에서", "(5장 참조)", "제3장", "4장과 5장"; not "김 1장" before a counted thing's verb
# alone: the book must have a chapter of that number, which a cookbook has not
_CHAPTER_REF = re.compile(r"(?<![\d.A-Za-z])(?:제\s?)?(\d{1,2})장(?=(?:에서|에는|에|을|를|의|과|와|은|는|이|도|부터|까지|\s?참[조고])|[\s,.)\]」』’”]|$)"
                          r"|(?<![\d.A-Za-z])第?(\d{1,2})章"
                          r"|\b[Cc]hapter\s(\d{1,2})(?![\d.])")
_SECTION_REF = re.compile(r"(?<![\d.A-Za-z])(\d{1,2}(?:\.\d{1,2}){1,3})\s?[절節]"
                          r"|\b[Ss]ection\s(\d{1,2}(?:\.\d{1,2}){1,3})(?![\d.])")
_KINDS = ("paragraph", "list", "footnote", "caption", "callout")
# The label a caption opens with, and its number: "그림 4-10", "표 3.2", "図3.1", "Listing 5-1a".
_LABEL = r"(그림|도표|표|코드|예제|리스트|図|表|リスト|コード|figure|fig\.?|table|listing)"
_NUMBER = r"(\d{1,2}(?:[-.．‐–]\d{1,3}){0,2}[a-z]?)"
_CAPTION_TITLE = re.compile(r"^\s*[\[<〈【]?\s*" + _LABEL + r"\s*" + _NUMBER + r"(?![\d])", re.I)
# not "발표 3", "地図3" or "portable 2": the label is a word of its own. Kana may come before
# it, as Japanese is written without spaces ("は図3.1に").
# ... and "예제 3개로 설명" counts examples: a counter after the number is no reference
_CAPTION_REF = re.compile(r"(?<![가-힣A-Za-z一-鿿])" + _LABEL + r"\s?" + _NUMBER + r"(?![\d]|\s?(?:개|가지|번째|건|종류|つ|個|枚))", re.I)
_SAME_LABEL = {"fig": "figure", "fig.": "figure"}


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def targets(ir: dict) -> tuple[dict[str, str], dict[str, str]]:
    """({chapter number: block id}, {section number: block id}).

    The numbers come from the section titles (the PDF outline); a number the outline
    has not, from the heading blocks that start with it (a book whose outline stops
    at chapters still prints "4.5.2 프로바이더 블록" over the section). A number two
    sections, or two such headings, carry points nowhere. The target is the first
    block of the section that is written (a running head is not), looked for in the
    sections after it when the section itself holds none (a chapter whose text is
    all in its sub-sections).
    """
    by_id = {b["id"]: b for b in ir["blocks"]}
    secs = ir["sections"]

    def first_block(k: int) -> str | None:
        return next((i for x in secs[k:] for i in x["block_ids"] if i in by_id and by_id[i]["kind"] != "page_artifact"), None)

    def collect(items) -> tuple[dict[str, str], dict[str, str]]:
        chapters: dict[str, set[str]] = {}
        sections: dict[str, set[str]] = {}
        for title, target in items:
            title = _norm(title)
            if target is None:
                continue
            m = _CHAPTER_TITLE.match(title)
            if m:
                chapters.setdefault(str(int(next(g for g in m.groups() if g))), set()).add(target)
            elif m := _SECTION_TITLE.match(title):
                sections.setdefault(m.group(1), set()).add(target)
        return ({k: next(iter(v)) for k, v in chapters.items() if len(v) == 1},
                {k: next(iter(v)) for k, v in sections.items() if len(v) == 1})

    chapters, sections = collect((s["title"], first_block(k)) for k, s in enumerate(secs))
    named = {_norm(s["title"]) for s in secs}
    by_heading = collect((b["content"].get("text") or "", b["id"]) for b in ir["blocks"]
                         if b["kind"] == "heading" and _norm(b["content"].get("text") or "") not in named)
    outline_numbers = [set(), set()]
    for s in secs:  # a number the outline has twice stays without a target
        t = _norm(s["title"])
        if m := _CHAPTER_TITLE.match(t):
            outline_numbers[0].add(str(int(next(g for g in m.groups() if g))))
        elif m := _SECTION_TITLE.match(t):
            outline_numbers[1].add(m.group(1))
    for table, extra, known in ((chapters, by_heading[0], outline_numbers[0]), (sections, by_heading[1], outline_numbers[1])):
        for k, v in extra.items():
            if k not in known:
                table[k] = v
    return chapters, sections


def _caption_key(m: re.Match) -> tuple[str, str]:
    label = _norm(m.group(1)).lower()
    return _SAME_LABEL.get(label, label), re.sub(r"[.‐–]", "-", _norm(m.group(2)).lower())  # "図３．１" is "図3.1"


def caption_targets(ir: dict) -> tuple[dict[tuple[str, str], str], set[str]]:
    """({(label, number): block id}, the captions that carry one) (ADR-094).

    The target of "그림 4-10" is the caption that starts with it, or the figure, table
    or listing the caption belongs to when that comes before it (a caption under its
    figure: the reader lands on the figure). A label and number two captions carry
    points nowhere."""
    place = {b["id"]: k for k, b in enumerate(ir["blocks"]) if b["kind"] in ("figure", "table", "code")}
    order = {b["id"]: k for k, b in enumerate(ir["blocks"])}
    found: dict[tuple[str, str], list[str]] = {}
    captions: set[str] = set()
    for b in ir["blocks"]:
        if b["kind"] != "caption":
            continue
        m = _CAPTION_TITLE.match(_norm(b["content"].get("text") or ""))
        if not m:
            continue
        captions.add(b["id"])
        owner = b["content"].get("target_block_id")
        found.setdefault(_caption_key(m), []).append(owner if owner in place and place[owner] < order[b["id"]] else b["id"])
    return {k: v[0] for k, v in found.items() if len(v) == 1}, captions


def link(ir: dict) -> dict:
    """Record the references on their blocks; returns counts."""
    chapters, sections = targets(ir)
    numbered, captions = caption_targets(ir)
    linked = unknown = cap_linked = cap_unknown = 0
    if not chapters and not sections and not numbered:
        return {"xrefs_linked": 0, "xrefs_without_target": 0, "caption_refs_linked": 0, "caption_refs_without_target": 0}
    heads = set(chapters.values()) | set(sections.values())
    for b in ir["blocks"]:
        c = b["content"]
        if b["kind"] not in _KINDS or "toc" in c or b["id"] in heads:
            continue
        text = c.get("text") or ""
        taken = [(r["offset"], r["offset"] + r["length"]) for r in c.get("note_refs") or []]
        refs = []
        for rx, table in ((_SECTION_REF, sections), (_CHAPTER_REF, chapters)):
            for m in rx.finditer(text):
                k = next(i for i, g in enumerate(m.groups(), 1) if g)
                num = _norm(m.group(k))
                target = table.get(num if "." in num else str(int(num)))
                if target is None:
                    unknown += 1
                    continue
                a, e = m.start(), m.end()
                if any(x < e and a < y for x, y in taken) or target == b["id"]:
                    continue
                taken.append((a, e))
                refs.append({"offset": a, "length": e - a, "target_block_id": target})
        linked += len(refs)
        for m in _CAPTION_REF.finditer(text) if numbered else ():  # the text as it is: the offsets are its own
            a, e = m.start(), m.end()
            if b["id"] in captions and not text[:a].strip(" [<〈【"):
                continue  # the caption's own label
            target = numbered.get(_caption_key(m))
            if target is None:
                cap_unknown += 1
                continue
            if any(x < e and a < y for x, y in taken):
                continue
            taken.append((a, e))
            refs.append({"offset": a, "length": e - a, "target_block_id": target})
            cap_linked += 1
        if refs:
            c["xrefs"] = sorted(refs, key=lambda r: r["offset"])
    return {"xrefs_linked": linked, "xrefs_without_target": unknown, "caption_refs_linked": cap_linked, "caption_refs_without_target": cap_unknown}
