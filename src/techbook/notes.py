"""Footnote references in the text are linked to their footnotes.

The native engine marks every run of digits set small and raised after a word
("언어²") with the characters printed before it (``native._note_marks``). This pass
runs on the finished IR, after cleanup and corrections changed the text: it finds the
footnote of the same page whose printed number is the mark's ("2 Go 프로그래밍 ...",
"2) ...", or on the next page when the layout pushed the note there), finds the mark
again in the text by the characters before it, and records

* on the text block, ``note_refs``: offset and length of the number, the footnote and
  the reference's element id;
* on the footnote, ``note_ref_id``: the element id of the first reference, for the
  link back.

A note the engine read as body text or page furniture becomes a footnote when a
reference points at it (``_promote_notes``). A mark without a note stays plain text
(an exponent, a numbered gloss).
"""
from __future__ import annotations

import re
import unicodedata

from techbook.engines.native import _NOTE_REF_KINDS

_LABEL = re.compile(r"^\s*([0-9０-９]{1,3})(?:[).）．.]|(?=\s))")
_GAP = r"[\s()（）]*"  # line joins add or drop spaces, glosses add parentheses
NOTE_REACH = 40  # pages after a reference where its note may stand (notes gathered at a chapter end)


def _char(ch: str) -> str:
    # a private-use glyph is replaced by the book's character map after extraction
    return ".{0,3}" if unicodedata.category(ch) == "Co" else re.escape(ch)


def _norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def footnote_label(text: str) -> re.Match | None:
    """The printed number at the start of a footnote ("1 ", "１  ", "2) ", "3. ")."""
    return _LABEL.match(text)


def ref_id(footnote_xml_id: str, k: int = 0) -> str:
    return f"nr-{footnote_xml_id}" + (f"-{k + 1}" if k else "")


def link(ir: dict, marks: list[dict]) -> dict:
    """Link marked references to their footnotes in place; returns counts."""
    from techbook.publish.xhtml import _xml_id

    notes: dict[tuple[int, str], dict] = {}
    for b in ir["blocks"]:
        if b["kind"] == "footnote":
            m = footnote_label(b["content"].get("text", ""))
            if m:
                notes.setdefault((b["source_spans"][0]["page_index"], _norm(m.group(1))), b)
    promoted = _promote_notes(ir, marks, notes)
    on_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        if b["kind"] in _NOTE_REF_KINDS and "toc" not in b["content"]:
            for pi in sorted({s["page_index"] for s in b["source_spans"]}):
                on_page.setdefault(pi, []).append(b)
    used: dict[str, list[tuple[int, int]]] = {}
    refs_to: dict[str, int] = {}
    linked = unmatched = 0
    marked = {(mk["page_index"], _norm(mk["label"])) for mk in marks}
    for mk in marks:
        note = _note_for((mk["page_index"], _norm(mk["label"])), notes, marked)
        if note is None:
            continue
        digit = "[０-９]" if mk["label"][0] in "０１２３４５６７８９" else "[0-9]"  # "솔저４1st": another kind of digit may follow
        pat = re.compile(_GAP.join(_char(ch) for ch in mk["before"]) + _GAP + "(" + re.escape(mk["label"]) + f"(?!{digit})"
                         + re.escape(mk.get("suffix", "")) + ")")
        blocks = on_page.get(mk["page_index"], [])
        blocks = sorted(blocks, key=lambda b: b["id"] != mk["block_id"])  # its own block first
        hit = None
        for b in blocks:
            for m in pat.finditer(b["content"].get("text", "")):
                if not any(a < m.end(1) and m.start(1) < e for a, e in used.get(b["id"], [])):
                    hit = (b, m.start(1), m.end(1))
                    break
            if hit:
                break
        if hit is None:
            unmatched += 1
            continue
        b, a, e = hit
        used.setdefault(b["id"], []).append((a, e))
        k = refs_to.get(note["id"], 0)
        refs_to[note["id"]] = k + 1
        b["content"].setdefault("note_refs", []).append({"offset": a, "length": e - a, "target_block_id": note["id"],
                                                         "id": ref_id(_xml_id(note["id"]), k)})
        b["content"]["note_refs"].sort(key=lambda r: r["offset"])
        if k == 0:
            note["content"]["note_ref_id"] = ref_id(_xml_id(note["id"]))
        linked += 1
    return {"footnote_refs_linked": linked, "footnote_refs_unmatched": unmatched, "footnotes_found_by_reference": promoted}


def _note_for(key: tuple[int, str], notes: dict[tuple[int, str], dict], marked: set) -> dict | None:
    """The footnote a reference on page ``key[0]`` with number ``key[1]`` points at: on
    its page, pushed to the next, or gathered at the end of the section further on
    (Re:VIEW books); a later reference with the same number owns the notes after it."""
    note = notes.get(key)
    for d in range(1, NOTE_REACH + 1):
        if note is not None or (key[0] + d, key[1]) in marked:
            break
        note = notes.get((key[0] + d, key[1]))
    return note


_EXPONENT = re.compile(r"(^|[^A-Za-z])[A-Za-z]$")  # "x²": a raised digit after a one-letter variable


def _promote_notes(ir: dict, marks: list[dict], notes: dict[tuple[int, str], dict]) -> int:
    """A reference without its footnote points at the note the engine read as body text
    or page furniture ("4 롭 파이크(Pike, Rob). ...", "2 https://arxiv.org/..." taken for
    a running footer): a block starting with the number, with some text after it, in the
    lower half of its page but not the lowest one there (the folio line), on that page
    or the next. Notes gathered at a chapter end run on to a page of their own, set from
    its top (JA-TERRAFORM 306쪽 "8. ignore_changes について …"): there, on a page within
    reach (``_note_for``) whose text blocks all start with a number, any of them may be
    the note. An exponent ("x²") points at nothing. The block becomes a footnote and
    ``notes`` gains it."""
    heights = {p["page_index"]: p["canonical_height"] for p in ir["pages"]}
    lowest: dict[int, float] = {}
    texts: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        s = b["source_spans"][0]
        lowest[s["page_index"]] = max(lowest.get(s["page_index"], 0.0), s["bbox"][3])
        if b["kind"] in ("paragraph", "list", "heading", "footnote"):
            texts.setdefault(s["page_index"], []).append(b)
    notes_pages = {pi for pi, bs in texts.items() if len(bs) >= 2 and all(footnote_label(b["content"].get("text", "")) for b in bs)}
    marked = {(mk["page_index"], _norm(mk["label"])) for mk in marks}
    promoted = 0
    for mk in marks:
        key = (mk["page_index"], _norm(mk["label"]))
        if _note_for(key, notes, marked) is not None or _EXPONENT.search(mk["before"]):
            continue
        reach = {key[0], key[0] + 1}
        for d in range(1, NOTE_REACH + 1):
            if (key[0] + d, key[1]) in marked:
                break
            if key[0] + d in notes_pages:
                reach.add(key[0] + d)
        for b in ir["blocks"]:
            s = b["source_spans"][0]
            pi = s["page_index"]
            if b["kind"] not in ("paragraph", "page_artifact", "list", "heading") or pi not in reach or len(b["source_spans"]) > 1:
                continue
            if pi not in notes_pages and (b["kind"] not in ("paragraph", "page_artifact") or pi not in (key[0], key[0] + 1)
                                          or s["bbox"][1] < 0.5 * heights.get(pi, 1e9) or s["bbox"][3] >= lowest[pi] - 0.5):
                continue
            text = b["content"].get("text", "")
            m = footnote_label(text)
            if m and _norm(m.group(1)) == key[1] and len("".join(text[m.end():].split())) >= 5:
                b["kind"] = "footnote"
                b["provenance"]["transforms"] = sorted(set(b["provenance"]["transforms"]) - {"running_furniture"} | {"footnote_by_reference"})
                notes[(pi, key[1])] = b
                promoted += 1
                break
    return promoted
