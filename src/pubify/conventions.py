"""How a book is set: what the converter measures before it applies its rules (ADR-113).

A rule that is safe in one book is a guess in another: "code with no rule under it runs
on to the next page" holds where every listing stands between two rules and says
nothing where none does. So the conventions of the book are counted first, over the
whole book, and the rules that depend on one ask for it.

Each convention is a small record: ``value`` (what the rules use), ``source``
("measured", or "given" when ``<book folder>.conventions.json`` sets it) and the counts
it was decided from. The file beside the book folder holds only what was decided
otherwise, e.g.::

    {"listing_rules": "framed"}

A file may also hold ``decided_by``: who set each value, where a model that looked at
sample pages did (ADR-114). The records of a conversion are in its QA report under
``conventions``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

LISTING_RULES = ("framed", "open", "mixed", "unknown")
MIN_LISTINGS = 10      # fewer listings than this show no habit
FRAMED_SHARE = 0.6     # of the listings begun or ended in the book, the share under or over a rule
OPEN_SHARE = 0.1
LISTING_BOXES = ("boxed", "unknown")
MIN_BOX_ENDS = 5       # boxes begun and boxes ended inside a page, to know the room a box leaves
FAR_ROOM = (3.0, 30.0)  # a box runs on past its text: this many times the usual room, and at least this many points
LISTING_BADGES = ("badged", "none", "unknown")
BADGE_REPEATS = 5      # listings that begin with the same lone word, for the word to be a badge
BADGED_SHARE = 0.3     # of the book's listings, the share that begins with a badge
BADGE_SIZE = 0.1        # a badge is set this much smaller or larger than the code under it, at least
BADGE_OPENS_CODE = 0.5  # of the listings a word heads, the share whose next line is set deeper: the word is code
ALLOWED = {"listing_rules": LISTING_RULES, "listing_boxes": LISTING_BOXES, "listing_badges": LISTING_BADGES}
DECIDED_BY = "decided_by"  # in the file: who set each value (a model's answers; a person's have no entry)


class ConventionsError(ValueError):
    """The conventions file of a book cannot be used."""


def given_path(out_dir: Path) -> Path:
    """Where a person's decisions for the book in ``out_dir`` are kept."""
    out_dir = Path(out_dir)
    return out_dir.with_name(out_dir.name + ".conventions.json")


def load_given(out_dir: Path) -> dict:
    path = given_path(out_dir)
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ConventionsError(f"{path}: not JSON ({exc})") from exc
    if not isinstance(doc, dict):
        raise ConventionsError(f"{path}: an object of convention names and values is expected")
    who = doc.pop(DECIDED_BY, {})
    if not isinstance(who, dict) or any(name not in doc for name in who):
        raise ConventionsError(f"{path}: {DECIDED_BY} names the conventions of this file that a model decided")
    for name, value in doc.items():
        if name not in ALLOWED:
            raise ConventionsError(f"{path}: unknown convention {name!r} (known: {', '.join(ALLOWED)})")
        if value not in ALLOWED[name]:
            raise ConventionsError(f"{path}: {name} must be one of {', '.join(ALLOWED[name])}")
    return doc


def _ruled(block: dict, side: str) -> bool:
    from pubify.engines.native import listing_ruled

    return listing_ruled(block, side)


def _listing_rules(ir: dict) -> dict:
    """Does the book set its listings between rules? Counted on the code blocks as read,
    before any are joined: a block is the start of a listing, its end, both or (a part
    cut off by page ends on both sides) neither."""
    from pubify.engines.native import listing_box

    # What holds a listing decides which habit it belongs to (ADR-115): one in a drawn
    # box is held by the box, and a book that sets its commands between rules and its
    # listings in tinted boxes has two habits, not a mixed one. The habit of rules is
    # counted on the listings outside boxes.
    every = [b for b in ir["blocks"] if b["kind"] == "code"]
    titled = {b["content"].get("target_block_id") for b in ir["blocks"] if b["kind"] == "caption"}
    boxed = [b for b in every if listing_box(b) is not None]
    code = [b for b in every if listing_box(b) is None]
    over = sum(1 for b in code if _ruled(b, "over"))
    under = sum(1 for b in code if _ruled(b, "under"))
    either = sum(1 for b in code if _ruled(b, "over") or _ruled(b, "under"))
    counts = {"listings": len(code), "rule_over": over, "rule_under": under, "rule_over_or_under": either,
              "in_a_box": len(boxed), "in_a_box_titled": sum(1 for b in boxed if b["id"] in titled),
              "titled": sum(1 for b in code if b["id"] in titled),
              "titled_rule_over_or_under": sum(1 for b in code if b["id"] in titled and (_ruled(b, "over") or _ruled(b, "under")))}
    if len(code) < MIN_LISTINGS:
        value = "unknown"
    else:
        share = either / len(code)
        value = "framed" if share >= FRAMED_SHARE else "open" if share <= OPEN_SHARE else "mixed"
    return {"value": value, "source": "measured", "counts": counts}


def _listing_boxes(ir: dict) -> dict:
    """The room a listing's box leaves over its first line and under its last, where the
    box begins and ends inside a page (something stands before it, or after it, on that
    page). A box drawn for the whole listing and cut by the page end leaves far more
    (ADR-115)."""
    import statistics

    from pubify.engines.native import listing_box

    blocks = [b for b in ir["blocks"] if b["kind"] not in ("page_artifact", "footnote")]
    over, under, boxed = [], [], 0
    for i, b in enumerate(blocks):
        box = listing_box(b) if b["kind"] == "code" else None
        if box is None:
            continue
        boxed += 1
        page = b["source_spans"][0]["page_index"]
        if i > 0 and blocks[i - 1]["source_spans"][-1]["page_index"] == page:
            over.append(box[0])
        if i + 1 < len(blocks) and blocks[i + 1]["source_spans"][0]["page_index"] == page:
            under.append(box[1])
    counts = {"listings": boxed, "begun_inside_a_page": len(over), "ended_inside_a_page": len(under)}
    if boxed < MIN_LISTINGS or min(len(over), len(under)) < MIN_BOX_ENDS:
        return {"value": "unknown", "source": "measured", "counts": counts}
    counts.update(room_over=round(statistics.median(over), 1), room_under=round(statistics.median(under), 1))
    return {"value": "boxed", "source": "measured", "counts": counts}


_BADGE = re.compile(r"[A-Za-z][A-Za-z+#.]{0,14}")


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _listing_badges(ir: dict) -> dict:
    """Does the book head its listings with a badge that names the language ("Kotlin"
    in a small tag over the first line)? The text layer gives the badge as the first
    line of the code. Counted: a lone word that opens many listings of two lines or
    more, where such words open a good share of the book's listings (ADR-116).

    A lone word that opens many listings may also be the code itself ("SELECT" over its
    columns, "BEGIN" over a transaction), and lifting it would take a line out of the
    code. Three counts tell such a word from a badge (ADR-117): the word is set in the
    type size of the code under it (where the block says how it is set, ``layout``),
    the line under it is set deeper than the word (the word opens a statement that the
    line continues), or the word is written in the code elsewhere more often than it
    stands as a label."""
    from collections import Counter

    code = [b for b in ir["blocks"] if b["kind"] == "code"]
    heads, deeper, labels, sized, same_size = Counter(), Counter(), Counter(), Counter(), Counter()
    for b in code:
        lines = b["content"]["logical_text"].split("\n")[:-1]
        for i, ln in enumerate(lines):
            word = ln.strip()
            under = next((x for x in lines[i + 1:] if x.strip()), None)
            if not _BADGE.fullmatch(word) or under is None:
                continue
            # where a badge stands: the first line, or after an empty line and right over a line of code
            if i and (lines[i - 1].strip() or not lines[i + 1].strip()):
                continue
            labels[word] += 1
            if i == 0:
                heads[word] += 1
                deeper[word] += _indent(under) > _indent(ln)
                size = (b["content"].get("layout") or {}).get("first_line_size")
                if size is not None:
                    sized[word] += 1
                    same_size[word] += abs(size - 1) < BADGE_SIZE
    often = sorted(w for w, n in heads.items() if n >= BADGE_REPEATS)
    written = Counter()
    if often:
        tokens = re.compile(r"(?<![\w+#.])(?:" + "|".join(re.escape(w) for w in often) + r")(?![\w+#.])")
        for b in code:
            written.update(tokens.findall(b["content"]["logical_text"]))
    refused = {w: {"heads": heads[w], "line_under_set_deeper": deeper[w], "elsewhere_in_code": written[w] - labels[w],
                   **({"set_in_the_size_of_the_code": same_size[w]} if sized[w] else {})} for w in often
               if deeper[w] > BADGE_OPENS_CODE * heads[w] or written[w] - labels[w] > labels[w] or same_size[w] > BADGE_OPENS_CODE * sized[w]}
    words = [w for w in often if w not in refused]
    badged = sum(heads[w] for w in words)
    rec = {"value": "unknown", "source": "measured", "counts": {"listings": len(code), "begin_with_a_badge": badged}}
    if len(code) >= MIN_LISTINGS:
        rec["value"] = "badged" if badged >= BADGED_SHARE * len(code) else "none"
    if rec["value"] == "badged":
        rec["words"] = words
    if refused:
        rec["not_badges"] = refused
    return rec


def badge_words(records: dict) -> list[str]:
    """The badges of a book that heads its listings with one, else nothing."""
    rec = records.get("listing_badges") or {}
    return rec.get("words", []) if rec.get("value") == "badged" else []


def far_room(records: dict) -> tuple[float, float] | None:
    """From how much room over and under its text a box counts as running on past the
    page, or None when the book's boxes do not tell."""
    rec = records.get("listing_boxes") or {}
    counts = rec.get("counts", {})
    if rec.get("value") != "boxed" or "room_over" not in counts:
        return None
    return max(FAR_ROOM[0] * counts["room_over"], FAR_ROOM[1]), max(FAR_ROOM[0] * counts["room_under"], FAR_ROOM[1])


def measure(ir: dict, given: dict | None = None) -> dict:
    """The book's conventions. ``given`` values replace the measured ones; the counts and
    the measured value stay beside them."""
    out = {"listing_rules": _listing_rules(ir), "listing_boxes": _listing_boxes(ir), "listing_badges": _listing_badges(ir)}
    for name, value in (given or {}).items():
        rec = out[name]
        if value != rec["value"]:
            rec["measured"] = rec["value"]
        rec.update(value=value, source="given")
    return out
