"""ADR-113: the book's conventions are counted before the rules that depend on them run."""
from __future__ import annotations

import json

import pytest

from pubify import cleanup, conventions
from pubify.engines.native import LISTING_RULED


def _code(bid, page, top, bottom, text, rules=()):
    log = [{"op": "other", "detail": LISTING_RULED[side], "line": None} for side in rules]
    return {"id": bid, "kind": "code", "qa": {"status": "NOT_EVALUATED"}, "provenance": {"transforms": []},
            "content": {"logical_text": text, "observed_text": text, "normalization_log": log, "annotations": [], "line_count": text.count("\n")},
            "source_spans": [{"page_index": page, "bbox": [60, top, 400, bottom], "order": 0}]}


def _text(bid, page, top, bottom):
    return {"id": bid, "kind": "paragraph", "content": {"text": "text"}, "qa": {"status": "NOT_EVALUATED"}, "provenance": {"transforms": []},
            "source_spans": [{"page_index": page, "bbox": [60, top, 400, bottom], "order": 0}]}


def _book(framed: bool):
    """Twelve pages: a listing on each, and one listing cut early on page 3 (it ends at
    400 of 600) that goes on at the top of page 4."""
    rules = ("over", "under") if framed else ()
    blocks = []
    for page in range(12):
        blocks.append(_text(f"p{page}-a", page, 60, 80))
        if page == 3:
            blocks.append(_code("first", 3, 300, 400, "if x:\n", rules[:1]))
        elif page == 4:
            blocks[-1] = _code("second", 4, 60, 90, "    y()\n", rules[1:])
            blocks.append(_text("p4-b", 4, 100, 600))
        else:
            blocks.append(_code(f"p{page}-c", page, 100, 200, "z = 1\n", rules))
            blocks.append(_text(f"p{page}-b", page, 220, 600))
    return {"blocks": blocks}


def test_listings_between_rules_are_a_convention_of_the_book():
    framed, plain = conventions.measure(_book(True)), conventions.measure(_book(False))
    assert framed["listing_rules"]["value"] == "framed" and framed["listing_rules"]["source"] == "measured"
    assert framed["listing_rules"]["counts"] == {"listings": 12, "rule_over": 11, "rule_under": 11, "rule_over_or_under": 12}
    assert plain["listing_rules"]["value"] == "open"
    few = {"blocks": _book(True)["blocks"][:6]}
    assert conventions.measure(few)["listing_rules"]["value"] == "unknown"  # three listings show no habit


def test_a_rule_that_depends_on_the_convention_asks_for_it():
    """The first part is under a rule and nothing closes it; the second part has no rule
    at all here (its closing rule is on a later page). In a book of framed listings that is
    a cut listing; elsewhere it is not enough."""
    def cut_book():
        ir = _book(True)
        second = next(b for b in ir["blocks"] if b["id"] == "second")
        second["content"]["normalization_log"] = []
        return ir

    ir = cut_book()
    assert cleanup.join_listings_across_pages(ir, framed=conventions.measure(ir)["listing_rules"]["value"] == "framed") == 1
    assert next(b for b in ir["blocks"] if b["id"] == "first")["content"]["logical_text"] == "if x:\n    y()\n"
    assert cleanup.join_listings_across_pages(cut_book(), framed=False) == 0


def test_a_person_can_decide_a_convention_for_a_book(tmp_path):
    out = tmp_path / "book"
    assert conventions.load_given(out) == {}
    conventions.given_path(out).write_text(json.dumps({"listing_rules": "framed"}), encoding="utf-8")
    rec = conventions.measure(_book(False), conventions.load_given(out))["listing_rules"]
    assert rec["value"] == "framed" and rec["source"] == "given" and rec["measured"] == "open" and rec["counts"]["listings"] == 12
    for bad in ('{"listing_rules": "sometimes"}', '{"no_such": "x"}', "[1]", "{"):
        conventions.given_path(out).write_text(bad, encoding="utf-8")
        with pytest.raises(conventions.ConventionsError):
            conventions.load_given(out)


def test_the_conversion_records_the_conventions_it_used(synthetic_dir, tmp_path):
    from pubify import schemas
    from pubify.convert import convert

    out = tmp_path / "book"
    convert(synthetic_dir / "text_mixed.pdf", out, epubcheck=False, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["conventions"]["listing_rules"]["source"] == "measured" and schemas.errors("qa-report", qa) == []
    first = qa["config_hash"]
    conventions.given_path(out).write_text('{"listing_rules": "framed"}', encoding="utf-8")
    convert(synthetic_dir / "text_mixed.pdf", out, epubcheck=False, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["conventions"]["listing_rules"]["value"] == "framed" and qa["conventions"]["listing_rules"]["source"] == "given"
    assert qa["config_hash"] != first  # a book built under other conventions is another build
