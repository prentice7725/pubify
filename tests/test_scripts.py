"""Exponents and indices in running text (ADR-085)."""
from __future__ import annotations

from techbook import schemas, scripts
from techbook.engines import native
from techbook.engines.native import Char, Line
from techbook.publish import xhtml


def _line(parts, x=50.0, base=100.0):
    """Line from (text, size, rise) parts: rise lifts the glyphs above the baseline."""
    chars = []
    for text, size, rise in parts:
        for ch in text:
            chars.append(Char(ch, (x, base + rise, x + 0.6 * size, base + rise + size), x, base + rise, size, "F", False,
                              space_before=False))
            x += 0.6 * size
    return Line(chars, "".join(t for t, _, _ in parts))


def _marks(parts):
    return [(m["kind"], m["text"]) for m in native._script_marks([_line(parts)])]


def test_a_raised_number_after_a_digit_is_an_exponent():
    ln = _line([("약 6×10", 10, 0), ("23", 6, 4), ("개의 입자", 10, 0)])
    assert native._script_marks([ln]) == [{"kind": "sup", "text": "23", "before": "약6×10"}]
    assert native._line_text_raw(ln) == "약 6×1023개의 입자"  # no gloss brackets around it


def test_a_raised_letter_and_a_signed_exponent():
    assert _marks([("f(x)=x", 10, 0), ("n", 6, 4), ("의 미분은 nx", 10, 0), ("n-1", 6, 4)]) == [("sup", "n"), ("sup", "n-1")]
    assert _marks([("(a+b)", 10, 0), ("2", 6, 4)]) == [("sup", "2")]


def test_a_lowered_character_is_an_index():
    assert _marks([("KNO", 10, 0), ("3", 6, -2), ("와 N", 10, 0), ("A", 6, -2)]) == [("sub", "3"), ("sub", "A")]


def test_a_small_digit_on_the_baseline_after_a_letter_is_an_index():
    assert _marks([("f(x", 12, 0), ("1", 7, 0.2), (")dx＋f(x", 12, 0), ("2", 7, 0.2), (")dx", 12, 0)]) == [("sub", "1"), ("sub", "2")]
    assert _marks([("10", 12, 0), ("2", 7, 0)]) == []  # after a digit it is no index
    assert _marks([("x", 12, 0), ("a", 7, 0)]) == []  # digits only


def test_a_raised_number_after_hangul_is_left_to_the_footnotes():
    assert _marks([("프로그래밍 언어", 10, 0), ("2", 6, 4), ("나", 10, 0)]) == []


def test_small_print_after_an_abbreviation_is_a_gloss_not_a_script():
    assert _marks([("OSGI", 10, 0), ("Open Service Gateway", 6, 3), ("는", 10, 0)]) == []
    assert _marks([("Merge Request", 10, 0), ("MR", 6, 3), ("을", 10, 0)]) == []
    assert _marks([("x", 10, 0), ("12345", 6, 4)]) == []  # too long for an exponent


def _blk(bid, text, **content):
    return {"id": bid, "kind": "paragraph", "content": {"text": text, **content},
            "source_spans": [{"page_index": 0, "bbox": [0, 0, 10, 10]}], "provenance": {"transforms": []}}


def test_link_finds_the_run_again_in_the_finished_text():
    ir = {"blocks": [_blk("p1-b1", "원자는 약 6×1023개이고 x2 + x25이다.")]}
    marks = [{"kind": "sup", "text": "23", "before": "약6×10", "page_index": 0, "block_id": "p1-b1"},
             {"kind": "sup", "text": "2", "before": "x", "page_index": 0, "block_id": "p1-b1"},
             {"kind": "sub", "text": "9", "before": "없는글", "page_index": 0, "block_id": "p1-b1"}]
    assert scripts.link(ir, marks) == {"superscripts": 2, "subscripts": 0, "scripts_not_found": 1}
    text, found = ir["blocks"][0]["content"]["text"], ir["blocks"][0]["content"]["scripts"]
    assert [(text[r["offset"]:r["offset"] + r["length"]], r["kind"]) for r in found] == [("23", "sup"), ("2", "sup")]
    assert text[found[1]["offset"] - 1:found[1]["offset"] + 2] == "x2 "  # not the "2" of "x25"


def test_link_leaves_a_linked_footnote_reference_alone():
    ir = {"blocks": [_blk("p1-b1", "함수 f2를 보라", note_refs=[{"offset": 4, "length": 1, "id": "p1-b9"}])]}
    marks = [{"kind": "sup", "text": "2", "before": "함수f", "page_index": 0, "block_id": "p1-b1"}]
    assert scripts.link(ir, marks)["scripts_not_found"] == 1
    assert "scripts" not in ir["blocks"][0]["content"]


def test_scripts_are_written_as_sup_and_sub():
    refs = [{"offset": 2, "length": 2, "kind": "sup"}, {"offset": 10, "length": 1, "kind": "sub"}]
    assert xhtml._with_refs("1023 < KNO3", refs) == "10<sup>23</sup> &lt; KNO<sub>3</sub>"


def test_the_schema_takes_scripts():
    import json
    spec = json.dumps(schemas.load_schema("book-ir"))
    assert '"scripts"' in spec and '"sup", "sub"' in spec
