"""ADR-113: the book's conventions are counted before the rules that depend on them run."""
from __future__ import annotations

import json

import pytest

from pubify import cleanup, conventions


def _code(bid, page, top, bottom, text, rules=()):
    return {"id": bid, "kind": "code", "qa": {"status": "NOT_EVALUATED"}, "provenance": {"transforms": []},
            "content": {"logical_text": text, "observed_text": text, "normalization_log": [], "annotations": [], "line_count": text.count("\n"),
                        "layout": {f"rule_{side}": True for side in rules}},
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
    assert {k: framed["listing_rules"]["counts"][k] for k in ("listings", "rule_over", "rule_under", "rule_over_or_under", "in_a_box")} == {
        "listings": 12, "rule_over": 11, "rule_under": 11, "rule_over_or_under": 12, "in_a_box": 0}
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
        second["content"]["layout"] = {}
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


# ------------------------------------------------------------------ asking a model (ADR-114)


def test_only_what_counting_left_open_is_asked():
    records = {"listing_rules": {"value": "mixed", "source": "measured", "counts": {"listings": 40}}}
    assert conventions.undecided(records) == ["listing_rules"]
    for value, source, listings, asked in (("framed", "measured", 40, False), ("open", "measured", 40, False), ("unknown", "measured", 4, True),
                                           ("unknown", "measured", 0, False), ("mixed", "given", 40, False)):
        rec = {"listing_rules": {"value": value, "source": source, "counts": {"listings": listings}}}
        assert (conventions.undecided(rec) == ["listing_rules"]) is asked


def test_a_model_answers_with_a_declared_value_seen_on_the_shown_pages():
    shown = [3, 9, 20]
    ok, refused = conventions.accept([
        {"name": "listing_rules", "value": "framed", "pages": [3, 9], "evidence": "rules over and under"},
        {"name": "listing_rules", "value": "open", "pages": [3]},           # twice
        {"name": "margins", "value": "wide", "pages": [3]},                  # not asked
    ], ["listing_rules"], shown)
    assert ok == {"listing_rules": {"value": "framed", "evidence": "rules over and under", "pages": [3, 9]}} and len(refused) == 2
    for bad in ({"name": "listing_rules", "value": "unknown", "pages": [3]},   # not an answer
                {"name": "listing_rules", "value": "boxed", "pages": [3]},     # not declared
                {"name": "listing_rules", "value": "framed", "pages": []},     # seen nowhere
                {"name": "listing_rules", "value": "framed", "pages": [4]},    # a page that was not shown
                "framed"):
        assert conventions.accept([bad], ["listing_rules"], shown) == ({}, [{"answer": bad, "reason": conventions.accept([bad], ["listing_rules"], shown)[1][0]["reason"]}])


def test_the_answers_are_kept_beside_the_book_and_a_persons_value_stays(tmp_path):
    out = tmp_path / "book"
    decided = {"listing_rules": {"value": "framed", "evidence": "seen", "pages": [3]}}
    assert conventions.save_decisions(out, decided, "sonnet") == {"listing_rules": "framed"}
    doc = json.loads(conventions.given_path(out).read_text(encoding="utf-8"))
    assert doc == {"listing_rules": "framed", "decided_by": {"listing_rules": {"by": "model", "model": "sonnet", "evidence": "seen", "pages": [3]}}}
    assert conventions.load_given(out) == {"listing_rules": "framed"}  # the values alone: who decided is not part of the build
    # a model may change its own answer, never a person's
    assert conventions.save_decisions(out, {"listing_rules": {"value": "open", "evidence": "", "pages": [3]}}, "sonnet") == {"listing_rules": "open"}
    conventions.given_path(out).write_text('{"listing_rules": "mixed"}', encoding="utf-8")
    assert conventions.save_decisions(out, decided, "sonnet") == {}
    assert json.loads(conventions.given_path(out).read_text(encoding="utf-8")) == {"listing_rules": "mixed"}


def test_probe_shows_sample_pages_and_keeps_the_usable_answer(synthetic_dir, tmp_path):
    from pubify.convert import convert

    pdf, out = synthetic_dir.parent / "synthetic_m0b" / "code_layouts.pdf", tmp_path / "book"
    convert(pdf, out, epubcheck=False, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["conventions"]["listing_rules"]["counts"]["listings"] > 0
    seen = {}

    def model(work, bundle_dir, answers, model, prompt, key):
        q = json.loads((bundle_dir / "questions.json").read_text(encoding="utf-8"))
        seen.update(q=q, images=sorted(p.name for p in bundle_dir.glob("page_*.png")), prompt=prompt, key=key)
        doc = {"answers": [{"name": "listing_rules", "value": "framed", "pages": [q["pages"][0]["page"]], "evidence": "rules"}]}
        answers.write_text(json.dumps(doc), encoding="utf-8")
        return doc

    r = conventions.probe(out, pdf, tmp_path / "work", ask_all=True, run=model)
    assert r["asked"] == ["listing_rules"] and r["decided"] == {"listing_rules": "framed"} and r["refused"] == []
    assert seen["images"] == [p["image"] for p in seen["q"]["pages"]] and seen["images"] and seen["key"] == "answers"
    assert set(seen["q"]["conventions"][0]["options"]) == {"framed", "open", "mixed"} and "questions.json" in seen["prompt"]
    assert conventions.load_given(out) == {"listing_rules": "framed"}
    assert r["changed"] == (["listing_rules"] if qa["conventions"]["listing_rules"]["value"] != "framed" else [])
    # nothing left open: no model is run
    done = {"n": 0}
    convert(pdf, out, epubcheck=False, tables="native")
    assert conventions.probe(out, pdf, tmp_path / "work2", run=lambda *a, **k: done.update(n=1))["asked"] == [] and done["n"] == 0


# ------------------------------------------------------------- what holds a listing (ADR-115)


def _boxed(block, over, under):
    block["content"]["layout"]["box"] = {"over": over, "under": under}
    return block


def _box_book(cut=(90.0, 80.0), text=("done()\n", "next_thing = 1\n")):
    """Commands between rules and listings in tinted boxes, twelve pages; the boxed
    listing that ends page 3 has ``cut[0]`` of room under its last line, and the one
    that opens page 4 has ``cut[1]`` over its first. Neither text says the first part
    is unfinished."""
    blocks = []
    for page in range(12):
        blocks.append(_text(f"p{page}-a", page, 60, 80))
        blocks.append(_code(f"p{page}-cmd", page, 90, 110, "$ run\n", ("over", "under")))
        if page == 4:
            blocks[-2:] = [_boxed(_code("second", 4, 60, 90, text[1]), cut[1], 12.0), _text("p4-b", 4, 100, 600)]
        elif page == 3:
            blocks.append(_boxed(_code("first", 3, 300, 600, text[0]), 15.0, cut[0]))
        else:
            blocks.append(_boxed(_code(f"p{page}-c", page, 120, 200, "z = 1\n"), 15.0, 12.0))
            blocks.append(_text(f"p{page}-b", page, 220, 600))
    return {"blocks": blocks}


def test_the_habit_of_rules_is_counted_on_the_listings_outside_boxes():
    rec = conventions.measure(_box_book())
    rules = rec["listing_rules"]
    assert rules["value"] == "framed"  # twelve commands, all between rules: not "mixed" with the twelve boxes
    assert rules["counts"]["listings"] == 11 and rules["counts"]["rule_over_or_under"] == 11 and rules["counts"]["in_a_box"] == 12
    boxes = rec["listing_boxes"]
    assert boxes["value"] == "boxed" and boxes["counts"]["room_over"] == 15.0 and boxes["counts"]["room_under"] == 12.0
    assert conventions.far_room(rec) == (45.0, 36.0)
    # too few boxes to know their room: the rule that reads it does not run
    few = conventions.measure({"blocks": _box_book()["blocks"][:9]})
    assert few["listing_boxes"]["value"] == "unknown" and conventions.far_room(few) is None
    assert conventions.undecided(few) == []  # nothing a model is asked about boxes


def test_two_boxes_that_run_on_past_their_text_are_one_listing():
    ir = _box_book()
    rec = conventions.measure(ir)
    # a box that only looks cut from one side, or neither, is left to the review
    for cut in ((90.0, 15.0), (12.0, 80.0), (12.0, 15.0)):
        other = _box_book(cut)
        assert cleanup.join_listings_across_pages(other, framed=True, far_room=conventions.far_room(conventions.measure(other))) == 0
        assert ("first", "second") in cleanup.listing_seams(other)
    assert cleanup.join_listings_across_pages(_box_book(), framed=True) == 0  # not without the book's usual room
    assert cleanup.join_listings_across_pages(ir, framed=True, far_room=conventions.far_room(rec)) == 1
    first = next(b for b in ir["blocks"] if b["id"] == "first")
    assert first["content"]["logical_text"] == "done()\nnext_thing = 1\n" and not any(b["id"] == "second" for b in ir["blocks"])


def test_one_rule_does_not_join_listings_held_by_boxes():
    # a framed book: a boxed listing has no rule under it by habit, so the rule over a
    # command on the next page... is not what closes it; only the boxes can tell
    ir = _box_book(cut=(12.0, 15.0))
    first = next(b for b in ir["blocks"] if b["id"] == "first")
    first["content"]["layout"]["rule_over"] = True
    assert cleanup.join_listings_across_pages(ir, framed=True) == 0


# ------------------------------------------------------------- language badges (ADR-116)


def _badge_book(badge="Kotlin"):
    """Twelve pages of listings headed by a badge. The listing that ends page 3 runs to
    the page end with an open bracket; page 4 opens with a new listing under its badge,
    and page 6 with the rest of the listing cut on page 5 (no badge)."""
    blocks = []
    for page in range(12):
        blocks.append(_text(f"p{page}-a", page, 60, 80))
        if page == 3:
            blocks.append(_code("first", 3, 100, 600, f" {badge}\nfun f() {{\n    g(\n"))
        elif page == 4:
            blocks[-1] = _code("second", 4, 60, 200, f" {badge}\nval x = 1\n")
            blocks.append(_text("p4-b", 4, 220, 600))
        elif page == 5:
            blocks.append(_code("third", 5, 100, 600, f" {badge}\nfun h() {{\n"))
        elif page == 6:
            blocks[-1] = _code("fourth", 6, 60, 200, "    i()\n}\n")
            blocks.append(_text("p6-b", 6, 220, 600))
        else:
            blocks.append(_code(f"p{page}-c", page, 100, 200, f" {badge}\nz = 1\n"))
            blocks.append(_text(f"p{page}-b", page, 220, 600))
    return {"blocks": blocks}


def test_a_word_that_heads_many_listings_is_a_badge():
    rec = conventions.measure(_badge_book())["listing_badges"]
    assert rec["value"] == "badged" and rec["words"] == ["Kotlin"] and rec["counts"] == {"listings": 12, "begin_with_a_badge": 11}
    assert conventions.badge_words({"listing_badges": rec}) == ["Kotlin"]
    # a first line that is code, or a word that opens only a few listings, is no badge
    assert conventions.measure(_book(True))["listing_badges"]["value"] == "none"
    few = _book(True)
    for b in [b for b in few["blocks"] if b["kind"] == "code"][:4]:
        b["content"]["logical_text"] = "BEGIN\n" + b["content"]["logical_text"]
    rec = conventions.measure(few)
    assert rec["listing_badges"]["value"] == "none" and conventions.badge_words(rec) == []
    # a person may say the book has none
    assert conventions.badge_words(conventions.measure(_badge_book(), {"listing_badges": "none"})) == []


def _headed(first_lines: list[str], body: str, extra: str = "") -> dict:
    """A book of listings: one per page, the first ``len(first_lines)`` headed by those lines."""
    blocks = []
    for page in range(max(10, len(first_lines))):
        head = first_lines[page] + "\n" if page < len(first_lines) else ""
        blocks += [_text(f"p{page}-a", page, 60, 80), _code(f"p{page}-c", page, 100, 200, head + body + extra)]
    return {"blocks": blocks}


def test_a_word_that_opens_the_code_itself_is_no_badge():
    """ADR-117: what must not be lifted. A lone word may open many listings and be their
    first line of code; lifting it takes a line out of the code a reader copies."""
    # SQL set with the keyword on a line of its own: the line under it is set deeper
    sql = _headed(["SELECT"] * 10, "    customer_id,\n    customer_name\nFROM customers;\n")
    rec = conventions.measure(sql)["listing_badges"]
    assert rec["value"] == "none" and "words" not in rec
    assert rec["not_badges"] == {"SELECT": {"heads": 10, "line_under_set_deeper": 10, "elsewhere_in_code": 0}}
    before = [b["content"]["logical_text"] for b in sql["blocks"] if b["kind"] == "code"]
    assert cleanup.lift_listing_badges(sql, conventions.badge_words({"listing_badges": rec})) == 0
    assert [b["content"]["logical_text"] for b in sql["blocks"] if b["kind"] == "code"] == before
    # a word the code also writes elsewhere (here inside the statements) more often than it heads a listing
    plsql = _headed(["BEGIN"] * 10, "UPDATE t SET a = 1;\nIF a THEN\nBEGIN\nNULL;\nEND;\nBEGIN TRANSACTION;\nCOMMIT;\n")
    rec = conventions.measure(plsql)["listing_badges"]
    assert rec["value"] == "none" and rec["not_badges"]["BEGIN"]["elsewhere_in_code"] == 20
    # half the listings of a book: still code
    half = _headed(["SELECT"] * 5, "    a, b\nFROM t;\n")
    assert conventions.measure(half)["listing_badges"]["value"] == "none"
    # a badge beside such a word stays a badge, and only the badge is lifted
    both = _headed(["SELECT"] * 5, "    a, b\nFROM t;\n")
    for b in [b for b in both["blocks"] if b["kind"] == "code"][5:]:
        b["content"]["logical_text"] = " Kotlin\nval x = 1\n"
    rec = conventions.measure(both)["listing_badges"]
    assert rec["value"] == "badged" and rec["words"] == ["Kotlin"] and list(rec["not_badges"]) == ["SELECT"]
    assert cleanup.lift_listing_badges(both, conventions.badge_words({"listing_badges": rec})) == 5
    assert sum(b["content"]["logical_text"].startswith("SELECT\n") for b in both["blocks"] if b["kind"] == "code") == 5
    # the badge's own word inside its listings (a comment, a string) does not undo it
    named = _headed([" Kotlin"] * 10, "val a = 1\n", "// Kotlin\n")
    assert conventions.measure(named)["listing_badges"]["value"] == "badged"


def test_a_lone_word_set_in_the_size_of_the_code_is_code():
    """ADR-117: a keyword on a line of its own with nothing set deeper under it, written
    nowhere else in the code, reads exactly like a badge. The type tells them apart: a
    badge is set in another size than the code under it (11.3pt over 15.9pt in the book
    of ADR-116), a first line of code is not."""
    def sized(ir, size):
        for b in ir["blocks"]:
            if b["kind"] == "code":
                b["content"]["layout"] = {"first_line_size": size}
        return ir

    flat = sized(_headed(["SELECT"] * 10, "customer_id\nFROM\ncustomers;\n"), 1.0)
    rec = conventions.measure(flat)["listing_badges"]
    assert rec["value"] == "none" and rec["not_badges"]["SELECT"] == {"heads": 10, "line_under_set_deeper": 0, "elsewhere_in_code": 0, "set_in_the_size_of_the_code": 10}
    small = sized(_headed([" Kotlin"] * 10, "val a = 1\n"), 0.711)
    rec = conventions.measure(small)["listing_badges"]
    assert rec["value"] == "badged" and "not_badges" not in rec
    cleanup.lift_listing_badges(small, rec["words"])
    assert not any("layout" in b["content"] for b in small["blocks"] if b["kind"] == "code")  # it described the line that left
    # left open: a book read without the sizes (read by OCR, or an IR from before) is told by the letters alone
    unsized = _headed(["SELECT"] * 10, "customer_id\nFROM\ncustomers;\n")
    assert conventions.measure(unsized)["listing_badges"]["value"] == "badged"
    assert conventions.badge_words(conventions.measure(unsized, {"listing_badges": "none"})) == []


def test_a_badge_leaves_the_code_and_a_badged_listing_is_a_new_one():
    ir = _badge_book()
    words = conventions.badge_words(conventions.measure(ir))
    # as read, the badge line looks like an indented line: the new listing would be joined
    assert cleanup.join_listings_across_pages(_badge_book()) == 2
    assert cleanup.lift_listing_badges(ir, words) == 11
    second = next(b for b in ir["blocks"] if b["id"] == "second")
    assert second["content"]["logical_text"] == "val x = 1\n" and second["content"]["language"] == "Kotlin" and second["content"]["line_count"] == 1
    assert cleanup.listing_seams(ir) == [("third", "fourth")]  # the badged one is not in doubt
    assert cleanup.join_listings_across_pages(ir) == 1
    ids = [b["id"] for b in ir["blocks"]]
    assert "second" in ids and "fourth" not in ids
    assert next(b for b in ir["blocks"] if b["id"] == "third")["content"]["logical_text"] == "fun h() {\n    i()\n}\n"
    assert cleanup.lift_listing_badges(_badge_book(), []) == 0


def test_the_badge_is_shown_as_a_label_of_the_listing():
    from pubify.publish import profile

    assert "pre.code[data-lang]::before { content: attr(data-lang);" in profile.css()


def test_a_badge_inside_a_block_begins_a_listing_of_its_own():
    ir = _badge_book()
    two = next(b for b in ir["blocks"] if b["id"] == "p8-c")
    two["content"].update(logical_text=" Kotlin\nval a = 1\nval b = 2\n\n TypeScript\nconst a = 1;\n", observed_text=" Kotlin\nval a = 1\nval b = 2\n TypeScript\nconst a = 1;\n",
                          annotations=[{"kind": "callout", "text": "1", "line": 5}])
    for b in [b for b in ir["blocks"] if b["kind"] == "code"][:5]:
        b["content"]["logical_text"] = b["content"]["logical_text"].replace(" Kotlin\n", " TypeScript\n")
    words = conventions.badge_words(conventions.measure(ir))
    assert words == ["Kotlin", "TypeScript"]
    assert cleanup.lift_listing_badges(ir, words) == 12
    a, b = (next(x for x in ir["blocks"] if x["id"] == i) for i in ("p8-c", "p8-c-2"))
    assert (a["content"]["language"], a["content"]["logical_text"]) == ("Kotlin", "val a = 1\nval b = 2\n")
    assert (b["content"]["language"], b["content"]["logical_text"], b["content"]["annotations"]) == ("TypeScript", "const a = 1;\n", [{"kind": "callout", "text": "1", "line": 0}])
    assert a["content"]["observed_text"] + b["content"]["observed_text"] == " Kotlin\nval a = 1\nval b = 2\n TypeScript\nconst a = 1;\n"  # nothing observed is dropped
    ids = [x["id"] for x in ir["blocks"]]
    assert ids.index("p8-c-2") == ids.index("p8-c") + 1
    assert a["source_spans"][0]["bbox"][3] <= b["source_spans"][0]["bbox"][1] and b["source_spans"][0]["bbox"][3] == 200
    # a word after an empty line that is not followed by code is left alone
    lone = _badge_book()
    next(x for x in lone["blocks"] if x["id"] == "p8-c")["content"]["logical_text"] = " Kotlin\nval a = 1\n\n Kotlin\n"
    cleanup.lift_listing_badges(lone, ["Kotlin"])
    assert not any(x["id"] == "p8-c-2" for x in lone["blocks"])
