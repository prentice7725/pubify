"""How a book is set: what the converter measures before it applies its rules (ADR-113).

A rule that is safe in one book is a guess in another: "code with no rule under it runs
on to the next page" holds where every listing stands between two rules and says
nothing where none does. So the conventions of the book are counted first, over the
whole book, and the rules that depend on one ask for it.

Each convention is a small record: ``value`` (what the rules use), ``source``
("measured", or "given" when ``<book folder>.conventions.json`` sets it) and the counts
it was decided from. The file beside the book folder holds only what a person (or, later,
a model that looked at sample pages) decided otherwise, e.g.::

    {"listing_rules": "framed"}

The records of a conversion are in its QA report under ``conventions``.
"""
from __future__ import annotations

import json
from pathlib import Path

LISTING_RULES = ("framed", "open", "mixed", "unknown")
MIN_LISTINGS = 10      # fewer listings than this show no habit
FRAMED_SHARE = 0.6     # of the listings begun or ended in the book, the share under or over a rule
OPEN_SHARE = 0.1
ALLOWED = {"listing_rules": LISTING_RULES}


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
    for name, value in doc.items():
        if name not in ALLOWED:
            raise ConventionsError(f"{path}: unknown convention {name!r} (known: {', '.join(ALLOWED)})")
        if value not in ALLOWED[name]:
            raise ConventionsError(f"{path}: {name} must be one of {', '.join(ALLOWED[name])}")
    return doc


def _ruled(block: dict, side: str) -> bool:
    from pubify.engines.native import LISTING_RULED

    return any(e.get("detail") == LISTING_RULED[side] for e in block["content"].get("normalization_log", []))


def _listing_rules(ir: dict) -> dict:
    """Does the book set its listings between rules? Counted on the code blocks as read,
    before any are joined: a block is the start of a listing, its end, both or (a part
    cut off by page ends on both sides) neither."""
    code = [b for b in ir["blocks"] if b["kind"] == "code"]
    over = sum(1 for b in code if _ruled(b, "over"))
    under = sum(1 for b in code if _ruled(b, "under"))
    either = sum(1 for b in code if _ruled(b, "over") or _ruled(b, "under"))
    counts = {"listings": len(code), "rule_over": over, "rule_under": under, "rule_over_or_under": either}
    if len(code) < MIN_LISTINGS:
        value = "unknown"
    else:
        share = either / len(code)
        value = "framed" if share >= FRAMED_SHARE else "open" if share <= OPEN_SHARE else "mixed"
    return {"value": value, "source": "measured", "counts": counts}


def measure(ir: dict, given: dict | None = None) -> dict:
    """The book's conventions. ``given`` values replace the measured ones; the counts and
    the measured value stay beside them."""
    out = {"listing_rules": _listing_rules(ir)}
    for name, value in (given or {}).items():
        rec = out[name]
        if value != rec["value"]:
            rec["measured"] = rec["value"]
        rec.update(value=value, source="given")
    return out
