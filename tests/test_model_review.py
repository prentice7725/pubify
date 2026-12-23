"""Model review experiment (bench/model_review.py) and the engine fixes it led to."""
from __future__ import annotations

import copy
from pathlib import Path

import pypdfium2 as pdfium
import pytest
from PIL import Image

from bench.model_review import compare, plan_seeds, translate
from bench.side_by_side import stack_parts
from pubify.convert import apply_overrides
from pubify.geometry import crop_box
from pubify.review.model import fixed_code as model_fixed

LONG = " is a sentence long enough to count as a real paragraph in the book, and too long to hide."


def _blk(bid, kind, y, text=None, content=None):
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": 0, "bbox": [50.0, y, 400.0, y + 20], "order": 0}], "links": {},
            "qa": {"status": "NOT_EVALUATED", "checks": []}, "provenance": {"engine": "native", "engine_version": "0", "transforms": []},
            "content": content if content is not None else {"text": text}}


def _clean():
    code = {"language": None, "observed_text": "", "logical_text": "let a = 1;\n  let b = 2;\nlet c = 3;\nconsole.log(a);\n",
            "evidence_grade": "observed", "line_count": 4, "normalization_log": []}
    return {"document": {"source_sha256": "a" * 64}, "blocks": [
        _blk("p0-b0001", "heading", 40, "Chapter title"),
        _blk("p0-b0002", "paragraph", 70, "Filler one" + LONG),
        _blk("p0-b0003", "paragraph", 100, "The first" + LONG),
        _blk("p0-b0004", "paragraph", 130, "The second" + LONG),
        _blk("p0-b0005", "paragraph", 160, "Filler two" + LONG),
        _blk("p0-b0006", "code", 190, content=code),
        _blk("p0-b0007", "paragraph", 280, "Filler three" + LONG),
        _blk("p0-b0008", "figure", 310, content={"asset_id": "x", "origin": "vector", "alt": ""}),
        _blk("p0-b0009", "caption", 420, content={"text": "Figure 1. A diagram", "target_block_id": "p0-b0008"}),
        _blk("p0-b0010", "paragraph", 450, "Filler four" + LONG),
        _blk("p0-b0011", "paragraph", 480, "Filler five" + LONG),
        _blk("p0-b0012", "page_artifact", 700, "7"),
    ]}


def _doc(entries):
    return {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": "a" * 64, "overrides": entries}


def _oracle(clean, seeds):
    by_id = {b["id"]: b for b in clean["blocks"]}
    back = {"code_as_paragraph": "code", "heading_as_paragraph": "heading", "caption_as_paragraph": "caption",
            "page_number_in_text": "page_artifact"}
    out = []
    for s in seeds:
        if s["type"] == "merged_paragraphs":
            out.append({"action": "split", "block_id": s["block_ids"][0], "before_text": by_id[s["block_ids"][1]]["content"]["text"][:20]})
        else:
            out.append({"action": "set_kind", "block_id": s["block_ids"][0], "kind": back[s["type"]]})
    return out


def test_planted_defects_are_seen_and_the_right_corrections_undo_them():
    clean = _clean()
    seeds = plan_seeds(clean)
    assert {s["type"] for s in seeds} == {"code_as_paragraph", "heading_as_paragraph", "caption_as_paragraph",
                                          "page_number_in_text", "merged_paragraphs"}
    seeded = copy.deepcopy(clean)
    apply_overrides(seeded, _doc([s["override"] for s in seeds]))
    before = compare(clean, seeded, seeds)
    assert before["seeds_fixed"] == 0 and before["clean_blocks_changed"] == []

    fixes, rejected = translate(seeded, _oracle(clean, seeds), "oracle")
    assert rejected == []
    fixed = copy.deepcopy(clean)
    apply_overrides(fixed, _doc([s["override"] for s in seeds] + fixes))
    after = compare(clean, fixed, seeds)
    assert after["seeds_fixed"] == after["seeds_total"] == 5
    assert after["clean_blocks_changed"] == [] and after["blocks_not_in_clean"] == []
    # a block made a caption again points at its figure, so it renders under it
    assert next(b for b in fixed["blocks"] if b["kind"] == "caption")["content"]["target_block_id"] == "p0-b0008"


def test_a_dropped_page_number_counts_as_fixed_and_a_changed_clean_block_is_reported():
    clean = _clean()
    seeds = [s for s in plan_seeds(clean) if s["type"] == "page_number_in_text"]
    ovs = [s["override"] for s in seeds]
    fixes, _ = translate(clean, [{"action": "set_kind", "block_id": "p0-b0007", "kind": "heading"}], "m")
    book = copy.deepcopy(clean)
    apply_overrides(book, _doc(ovs + [dict(f, id="x-1") for f in fixes] +
                               [{"id": "x-2", "action": "drop", "block_id": "p0-b0012", "reason": "r", "author": "m"}]))
    res = compare(clean, book, seeds)
    assert res["seeds_fixed"] == 1
    assert res["clean_blocks_changed"] == ["p0-b0007"]


def test_corrections_that_would_lose_or_invent_text_are_refused():
    ir = _clean()
    ir["blocks"][2]["content"]["text"] = "Twice here. Twice here." + LONG
    corrections = [
        {"action": "set_kind", "block_id": "p0-b0099", "kind": "code"},
        {"action": "split", "block_id": "p0-b0003", "before_text": "Twice here."},
        {"action": "split", "block_id": "p0-b0003", "before_text": "Twice"},
        {"action": "set_kind", "block_id": "p0-b0004", "kind": "page_artifact"},
        {"action": "drop", "block_id": "p0-b0004"},
        {"action": "set_kind", "block_id": "p0-b0008", "kind": "paragraph"},
        {"action": "replace_text", "block_id": "p0-b0004", "text": "better"},
        {"action": "merge_next", "block_id": "p0-b0006"},
        {"action": "set_region", "block_ids": ["p0-b0003", "p0-b0004"], "region_kind": "photo"},
    ]
    accepted, rejected = translate(ir, corrections, "m")
    assert accepted == [] and len(rejected) == len(corrections)

    ok, rejected = translate(ir, [{"action": "split", "block_id": "p0-b0003", "before_text": "Twice here. is"},
                                  {"action": "set_region", "block_ids": ["p0-b0003", "p0-b0004"], "region_kind": "code"}], "m")
    assert rejected == []
    assert ok[0]["at"] == 12
    assert ok[1]["page_index"] == 0 and ok[1]["bbox"] == [50.0, 100.0, 400.0, 150.0]


def _pdf_with_inherited_box(path):
    content = b"BT /F1 12 Tf 100 742 Td (Hello) Tj ET"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 /MediaBox [0 0 595 842] >>",
            b"<< /Type /Page /Parent 2 0 R /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))


def test_a_page_box_inherited_from_the_page_tree_is_used(tmp_path):
    from pubify.engines.native import extract

    pdf = tmp_path / "inherited.pdf"
    _pdf_with_inherited_box(pdf)
    doc = pdfium.PdfDocument(str(pdf))
    try:
        assert crop_box(doc[0]) == (0.0, 0.0, 595.0, 842.0)
    finally:
        doc.close()
    ir = extract(pdf, body_hint=12.0)["ir"]
    page = ir["pages"][0]
    assert (page["canonical_width"], page["canonical_height"]) == (595.0, 842.0)
    top = ir["blocks"][0]["source_spans"][0]["bbox"][1]
    assert 85 <= top <= 105  # 842 - 742 - 12; a US Letter fallback would put it near 40


def test_epub_shots_of_a_page_split_over_two_documents_are_joined(tmp_path):
    Image.new("RGB", (390, 100), "red").save(tmp_path / "epub_5.png")
    Image.new("RGB", (390, 60), "blue").save(tmp_path / "epub_5-1.png")
    stack_parts(tmp_path, 5)
    img = Image.open(tmp_path / "epub_5.png")
    assert img.size == (390, 172)
    assert img.getpixel((10, 10)) == (255, 0, 0) and img.getpixel((10, 150)) == (0, 0, 255)
    assert not (tmp_path / "epub_5-1.png").exists()


@pytest.mark.parametrize("cut", ["", "Filler one"])
def test_split_needs_text_after_the_start(cut):
    _, rejected = translate(_clean(), [{"action": "split", "block_id": "p0-b0002", "before_text": cut}], "m")
    assert len(rejected) == 1


@pytest.mark.parametrize(("text", "numbered"), [
    ("1. Store the number 0 in memory location 0.", True), ("(a) first case", True), ("12) twelfth", True),
    ("① first", True), ("Speed", False), ("1.5 times faster than before", False), ("A sentence", False),
])
def test_a_list_item_with_its_printed_number_gets_no_bullet(text, numbered):
    from pubify.publish.profile import DEFAULT, css
    from pubify.publish.xhtml import _NUMBERED_ITEM

    assert bool(_NUMBERED_ITEM.match(text)) is numbered
    assert "li.numbered { list-style: none; }" in css(DEFAULT)


def _line(text, x, y, size=10.0, font="Serif"):
    from pubify.engines.native import Char, Line

    chars = [Char(ch, (x + 5 * i, 0, x + 5 * i + 5, size), x + 5 * i, 0, size, font, False) for i, ch in enumerate(text)]
    return ([x, y, x + 5 * len(text), y + size], Line(chars, text))


def test_a_new_paragraph_inside_a_block_is_hinted_with_where_to_split():
    from bench.model_review import _paragraph_hints

    indented = [_line("The first paragraph ends here.", 50, 100), _line("Its last line.", 50, 114),
                _line("A second paragraph starts", 62, 128), _line("and goes on.", 50, 142)]
    text = "The first paragraph ends here. Its last line. A second paragraph starts and goes on."
    hints = _paragraph_hints(text, indented)
    assert len(hints) == 1 and '후보 "A second paragraph starts"' in hints[0] and "들여쓰기" in hints[0]

    spaced = [_line("One paragraph ends.", 50, 100), _line("Still the same one.", 50, 114),
              _line("Another one starts", 50, 136), _line("after a wider gap.", 50, 150)]
    hints = _paragraph_hints("One paragraph ends. Still the same one. Another one starts after a wider gap.", spaced)
    assert len(hints) == 1 and "간격" in hints[0] and '"Another one starts"' in hints[0]

    # an indented line after a line that does not end a sentence is a continuation
    wrapped = [_line("A sentence that", 50, 100), _line("keeps going", 50, 114), _line("on an indented line", 62, 128)]
    assert _paragraph_hints("A sentence that keeps going on an indented line", wrapped) == []


def test_monospaced_source_lines_are_hinted_as_code():
    from bench.model_review import _paragraph_hints

    code = [_line("let a = 1;", 50, 100, font="Courier"), _line("  a += 1;", 50, 112, font="Courier")]
    assert _paragraph_hints("let a = 1;\n  a += 1;", code) == ["원본 줄이 고정폭 글꼴이다(코드나 출력 예제일 수 있다)."]


def test_a_paragraph_matching_the_printed_page_number_is_hinted():
    from bench.model_review import source_hints

    ir = _clean()
    ir["pages"] = [{"page_index": 0, "printed_page_label": "7"}]
    ir["blocks"][-1]["kind"] = "paragraph"
    hints = source_hints(None, ir, [])
    assert "이 쪽의 인쇄 쪽번호와 글자가 같다." in hints["p0-b0012"]
    assert any("1~3글자" in h for h in hints["p0-b0012"])
    assert "p0-b0002" not in hints


def test_a_modest_paragraph_gap_is_seen_past_a_line_split_by_a_superscript():
    from bench.model_review import _paragraph_hints

    lines = [_line("A list item explains the term.", 50, 100), _line("It ends here.", 50, 118),
             _line("A second paragraph", 50, 140), _line("note", 200, 140.3), _line("goes on.", 50, 158)]
    hints = _paragraph_hints("A list item explains the term. It ends here. A second paragraph note goes on.", lines)
    assert len(hints) == 1 and '"A second paragraph"' in hints[0]


def test_a_figure_region_named_by_its_labels_grows_over_the_drawing(tmp_path, monkeypatch):
    from bench.model_review import grow_regions
    from pubify.qa import preservation

    pdf = tmp_path / "page.pdf"
    _pdf_with_inherited_box(pdf)
    drawing, elsewhere = [60.0, 300.0, 380.0, 420.0], [60.0, 600.0, 200.0, 650.0]
    monkeypatch.setattr(preservation, "_graphics", lambda *a: [{"bbox": drawing}, {"bbox": elsewhere}])
    ir = {"pages": [{"page_index": 0, "canonical_width": 595.0, "canonical_height": 842.0}], "blocks": []}
    entries = [{"action": "set_region", "region_kind": "figure", "page_index": 0, "bbox": [100.0, 320.0, 300.0, 400.0]},
               {"action": "set_region", "region_kind": "code", "page_index": 0, "bbox": [100.0, 500.0, 300.0, 520.0]}]
    grow_regions(ir, entries, pdf)
    assert entries[0]["bbox"] == drawing
    assert entries[1]["bbox"] == [100.0, 500.0, 300.0, 520.0]


def test_page_picks_prefer_flagged_body_pages_and_keep_one_front_page():
    from bench.model_review import pick_pages

    blocks = []
    for p in range(40):
        kind = "code" if p in (12, 25, 33) else "paragraph"
        content = {"logical_text": "a = 1\nb = 2\nc = 3\n"} if kind == "code" else None
        blocks.append(dict(_blk(f"p{p}-b0001", kind, 100, "Body text of the page" + LONG, content), source_spans=[
            {"page_index": p, "bbox": [50.0, 100.0, 400.0, 120.0], "order": 0}]))
    blocks.append(dict(_blk("p30-b0002", "paragraph", 300, "7"), source_spans=[
        {"page_index": 30, "bbox": [290.0, 700.0, 300.0, 710.0], "order": 0}]))  # a lone page number: a hint
    ir = {"pages": [{"page_index": p, "printed_page_label": None} for p in range(40)], "blocks": blocks}
    qa = {"front_matter": {"cover_page": 0, "toc_pages": [2, 3, 4]},
          "preservation": {"findings": [{"page_index": p, "rule": "preserve.link_target"} for p in (0, 2, 3, 4)]
                           + [{"page_index": 20, "rule": "preserve.graphic_uncovered"}]}}
    picks = pick_pages(ir, qa, 6)
    assert len(picks) == 6
    assert len(set(picks) & {0, 2, 3, 4}) == 1
    assert {20, 30} <= set(picks) and {12, 25, 33} <= set(picks)


def test_a_region_does_not_grow_over_a_frame_around_body_text(tmp_path, monkeypatch):
    from bench.model_review import grow_regions
    from pubify.qa import preservation

    pdf = tmp_path / "page.pdf"
    _pdf_with_inherited_box(pdf)
    frame = [50.0, 50.0, 420.0, 350.0]  # a sidebar box: body paragraphs and a formula inside
    monkeypatch.setattr(preservation, "_graphics", lambda *a: [{"bbox": frame}])
    body = dict(_blk("p0-b0001", "paragraph", 0, "Body text in the box" + LONG), source_spans=[
        {"page_index": 0, "bbox": [60.0, 90.0, 400.0, 140.0], "order": 0}])
    ir = {"pages": [{"page_index": 0, "canonical_width": 595.0, "canonical_height": 842.0}], "blocks": [body]}
    entries = [{"action": "set_region", "region_kind": "figure", "page_index": 0, "bbox": [210.0, 160.0, 260.0, 190.0]}]
    grow_regions(ir, entries, pdf)
    assert entries[0]["bbox"] == [210.0, 160.0, 260.0, 190.0]


def test_a_region_takes_over_the_captions_of_the_blocks_it_replaces():
    from pubify.regions import _retarget_captions

    def at(b, y):
        b["source_spans"] = [{"page_index": 0, "bbox": [50.0, y, 400.0, y + 20], "order": 0}]
        return b

    new = at(_blk("p0-m-1", "figure", 0, content={"asset_id": "x", "origin": "vector", "alt": ""}), 100)
    pointed = at(_blk("p0-b0009", "caption", 0, content={"text": "Figure 1", "target_block_id": "p0-b0003"}), 125)
    loose = at(_blk("p0-b0010", "caption", 0, content={"text": "Figure 1 note"}), 150)
    far = at(_blk("p0-b0011", "caption", 0, content={"text": "Table 2"}), 600)
    ir = {"blocks": [new, pointed, loose, far]}
    _retarget_captions(ir, 0, {"p0-b0003"}, new)
    assert pointed["content"]["target_block_id"] == "p0-m-1"
    assert loose["content"]["target_block_id"] == "p0-m-1"
    assert "target_block_id" not in far["content"]


def test_a_correction_the_engine_refuses_is_set_aside_and_the_rest_apply(tmp_path, monkeypatch):
    import json

    import pubify.review.model as mr
    from pubify.convert import OverrideError

    book = tmp_path / "book"
    book.mkdir()
    (book / "content.json").write_text(json.dumps({"ir": _clean()}), encoding="utf-8")
    (book / "qa-report.json").write_text(json.dumps({"pages": [0], "tables_hybrid": {"mode": "hybrid"}, "tier": {"applied": 2}}),
                                         encoding="utf-8")
    corrections = tmp_path / "c.json"
    corrections.write_text(json.dumps({"reviewer": "m", "corrections": [
        {"action": "set_kind", "block_id": "p0-b0001", "kind": "paragraph"},
        {"action": "set_kind", "block_id": "p0-b0002", "kind": "heading"}]}), encoding="utf-8")
    calls = []

    def rebuild(pdf, out, entries, sha, cache, opts):
        # the draft's settings, so the rebuild has the blocks it named
        assert (opts["pages"], opts["tables"], opts["tier"], opts["force"]) == ([0], "hybrid", 2, True)
        calls.append([e["id"] for e in entries])
        if any(e["id"] == "m-2" for e in entries):
            raise OverrideError("override m-2: block p0-b0002 inside the region has the correction m-1; remove one of the two")
        out.mkdir(parents=True, exist_ok=True)
        return {"exit_code": 2}

    monkeypatch.setattr(mr, "_rebuild", rebuild)
    report = mr.apply(book, tmp_path / "unused.pdf", corrections, tmp_path / "out")
    assert calls == [["m-1", "m-2"], ["m-1"]]
    assert [e["id"] for e in report["accepted"]] == ["m-1"]
    assert report["rejected"][0]["id"] == "m-2" and report["rejected"][0]["rejected"].startswith("engine:")


def test_a_reviewer_cannot_remove_a_figure_or_a_table():
    """Their content is not text the length limit sees: a table with 900 characters in
    its cells used to be dropped."""
    ir = _clean()
    cells = [{"row": r, "col": c, "text": "x" * 100} for r in range(3) for c in range(3)]
    ir["blocks"].append(_blk("p0-b0013", "table", 520, content={"n_rows": 3, "n_cols": 3, "cells": cells, "crop_asset_id": "a"}))
    ok, rejected = translate(ir, [{"action": "drop", "block_id": "p0-b0008"}, {"action": "drop", "block_id": "p0-b0013"},
                                  {"action": "drop", "block_id": "p0-b0012"}], "m")
    assert [o["block_id"] for o in ok] == ["p0-b0012"]  # the page number
    assert [r["block_id"] for r in rejected] == ["p0-b0008", "p0-b0013"] and all("unresolved" in r["rejected"] for r in rejected)


def test_corrections_on_top_of_a_base_get_ids_of_their_own(tmp_path, monkeypatch):
    """With --base the new corrections are numbered after the base's: two ``m-1`` in
    one file were undone together in the review page."""
    import json

    import pubify.review.model as mr

    book = tmp_path / "book"
    book.mkdir()
    (book / "content.json").write_text(json.dumps({"ir": _clean()}), encoding="utf-8")
    (book / "qa-report.json").write_text(json.dumps({"pages": [0], "tables_hybrid": {"mode": "native"}}), encoding="utf-8")
    base = tmp_path / "base.json"
    base.write_text(json.dumps({"overrides": [{"id": "m-1", "action": "drop", "block_id": "p0-b0012", "reason": "r", "author": "m"},
                                              {"id": "ov-0007", "action": "drop", "block_id": "p0-b0012", "reason": "r", "author": "t"},
                                              {"id": "m-4", "action": "drop", "block_id": "p0-b0012", "reason": "r", "author": "m"}]}),
                    encoding="utf-8")
    corrections = tmp_path / "c.json"
    corrections.write_text(json.dumps({"corrections": [{"action": "set_kind", "block_id": "p0-b0001", "kind": "paragraph"},
                                                       {"action": "set_kind", "block_id": "p0-b0002", "kind": "heading"}]}), encoding="utf-8")
    seen = []

    def rebuild(pdf, out, entries, sha, cache, opts):
        seen.extend(e["id"] for e in entries)
        out.mkdir(parents=True, exist_ok=True)
        return {"exit_code": 2}

    monkeypatch.setattr(mr, "_rebuild", rebuild)
    mr.apply(book, tmp_path / "unused.pdf", corrections, tmp_path / "out", base=base)
    assert seen == ["m-1", "ov-0007", "m-4", "m-5", "m-6"]


def test_a_correction_the_build_held_is_reported_as_rejected(tmp_path, monkeypatch):
    """A correction whose block was not the one it was written for (ADR-075) is not
    counted as applied."""
    import json

    import pubify.review.model as mr
    from pubify.convert import block_target

    book = tmp_path / "book"
    book.mkdir()
    (book / "content.json").write_text(json.dumps({"ir": _clean()}), encoding="utf-8")
    (book / "qa-report.json").write_text(json.dumps({"pages": [0], "tables_hybrid": {"mode": "native"}}), encoding="utf-8")
    corrections = tmp_path / "c.json"
    corrections.write_text(json.dumps({"reviewer": "m", "corrections": [
        {"action": "set_kind", "block_id": "p0-b0001", "kind": "paragraph"},
        {"action": "set_kind", "block_id": "p0-b0002", "kind": "heading"}]}), encoding="utf-8")

    def rebuild(pdf, out, entries, sha, cache, opts):
        assert entries[0]["target"] == block_target(_clean()["blocks"][0])
        out.mkdir(parents=True, exist_ok=True)
        return {"exit_code": 2, "held": [{"override_id": "m-2", "block_id": "p0-b0002", "action": "set_kind", "reason": "not the block"}]}

    monkeypatch.setattr(mr, "_rebuild", rebuild)
    report = mr.apply(book, tmp_path / "unused.pdf", corrections, tmp_path / "out")
    assert [e["id"] for e in report["accepted"]] == ["m-1"]
    assert report["rejected"][0]["id"] == "m-2" and report["rejected"][0]["rejected"] == "engine: not the block"


def test_apply_rebuilds_the_draft_with_its_title_profile_and_pages(synthetic_dir, tmp_path, monkeypatch):
    """The corrected book is the draft plus the corrections (ADR-074): it used to lose
    the title and profile the draft was converted with, even with no correction."""
    import json
    import re
    import zipfile

    import pubify.review.model as mr
    from pubify.convert import convert, epub_path

    monkeypatch.setattr(mr, "convert", lambda *a, **k: convert(*a, **{**k, "epubcheck": False}))
    pdf, draft, out = synthetic_dir / "text_mixed.pdf", tmp_path / "draft", tmp_path / "v1"
    convert(pdf, draft, pages=[0, 1], tables="native", epubcheck=False, title="내 제목", profile="compact")
    corrections = tmp_path / "c.json"
    corrections.write_text(json.dumps({"reviewer": "m", "corrections": []}), encoding="utf-8")
    mr.apply(draft, pdf, corrections, out)
    was, now = (json.loads((d / "qa-report.json").read_text(encoding="utf-8")) for d in (draft, out))
    for key in ("pages", "build", "profile", "counts"):
        assert now[key] == was[key], key
    with zipfile.ZipFile(epub_path(out)) as z:
        opf = z.read(next(n for n in z.namelist() if n.endswith(".opf"))).decode("utf-8")
    assert re.findall(r"<dc:title[^>]*>([^<]*)<", opf) == ["내 제목"]


def test_reorder_puts_the_named_blocks_into_their_places_in_the_order_given():
    """Two index columns read across: the reviewer lists the page's blocks in reading
    order and they take the places they hold; blocks not named, such as the folio, stay
    (ADR-064). The text is untouched and the old order is kept in the ledger."""
    ir = _clean()
    order = ["p0-b0001", "p0-b0004", "p0-b0002", "p0-b0005", "p0-b0003"]
    ok, rejected = translate(ir, [{"action": "reorder", "block_ids": order, "reason": "two columns"}], "m")
    assert rejected == [] and ok[0]["block_ids"] == order
    texts = {b["id"]: copy.deepcopy(b["content"]) for b in ir["blocks"]}
    ledger = apply_overrides(ir, _doc(ok))
    assert [b["id"] for b in ir["blocks"]][:5] == order
    assert [b["id"] for b in ir["blocks"]][5:] == [f"p0-b{n:04d}" for n in range(6, 13)]
    assert all(b["content"] == texts[b["id"]] for b in ir["blocks"])
    assert ledger[0]["before"]["order"] == [f"p0-b{n:04d}" for n in range(1, 6)]

    other_page = copy.deepcopy(ir["blocks"][6])
    other_page["id"], other_page["source_spans"][0]["page_index"] = "p1-b0001", 1
    ir["blocks"].append(other_page)
    for bad in (["p0-b0001"], ["p0-b0001", "p0-b0001"], ["p0-b0001", "p0-b0099"], ["p0-b0001", "p1-b0001"], order):
        assert translate(ir, [{"action": "reorder", "block_ids": bad}], "m")[0] == []  # the last is already in that order


def test_model_review_command_checks_its_inputs_and_names_a_missing_playwright(tmp_path, monkeypatch, capsys):
    """pubify model-review (the plugin's steps, ADR-065): a folder that is not a
    conversion, a PDF that is not its source and a missing Playwright Python each stop
    with exit 3 and say why."""
    import json

    from pubify import externals
    from pubify.cli import main
    from pubify.preflight import sha256_file

    pdf = tmp_path / "book.pdf"
    _pdf_with_inherited_box(pdf)
    assert main(["model-review", "bundle", str(tmp_path / "nothing"), str(pdf), str(tmp_path / "b")]) == 3
    assert "need a converted book folder" in capsys.readouterr().err

    book = tmp_path / "book"
    book.mkdir()
    ir = _clean()
    (book / "content.json").write_text(json.dumps({"ir": ir}), encoding="utf-8")
    (book / "qa-report.json").write_text(json.dumps({"pages": [0]}), encoding="utf-8")
    assert main(["model-review", "bundle", str(book), str(pdf), str(tmp_path / "b")]) == 3
    assert "hash differs" in capsys.readouterr().err

    ir["document"]["source_sha256"] = sha256_file(pdf)
    ir["pages"] = [{"page_index": 0, "canonical_width": 595.0, "canonical_height": 842.0}]
    (book / "content.json").write_text(json.dumps({"ir": ir}), encoding="utf-8")
    monkeypatch.setattr(externals, "playwright_python", lambda: None)
    assert main(["model-review", "bundle", str(book), str(pdf), str(tmp_path / "b"), "--pages", "1", "--no-hints"]) == 3
    assert "TECHBOOK_PLAYWRIGHT_PY" in capsys.readouterr().err


def test_a_reviewer_corrects_the_characters_of_a_listing_read_by_ocr_and_nothing_else():
    # ADR-099: OCR misreads characters; the reviewer reads them off the page picture, the lines and indentation stay
    ir = _clean()
    code = next(b for b in ir["blocks"] if b["kind"] == "code")
    code["content"]["logical_text"] = "let a = 0×1F;\n  let b = l0;\nconsole.1og(a);\n"
    fix = {"action": "fix_code", "block_id": code["id"], "text": "let a = 0x1F;\nlet b = 10;\nconsole.log(a);", "reason": "x, 10, log"}
    assert translate(ir, [fix], "m")[0] == []  # read from a text layer: its characters are the book's
    code["provenance"]["transforms"].append("ocr")
    (ov,), rejected = translate(ir, [fix], "m")
    assert rejected == [] and ov["action"] == "replace_code" and ov["grade"] == "logical_unreviewed"
    assert ov["logical_text"] == "let a = 0x1F;\n  let b = 10;\nconsole.log(a);\n"
    apply_overrides(ir, _doc([ov]))
    assert code["content"]["evidence_grade"] == "logical_unreviewed" and "model_fix" in code["provenance"]["transforms"]
    assert "reviewer model" in code["content"]["normalization_log"][-1]["detail"]
    for text in ("let a = 0x1F;\n  let b = 10;\nconsole.log(a);\n",                  # nothing to change
                 "let a = 0x1F;\nlet b = 10;\nconsole.log(a);\nprocess.exit(0);\nreturn;",  # a rewrite, or another block
                 "let a = 0x1F; let b = 10;console.log(a)extra"):
        ok, rejected = translate(ir, [dict(fix, text=text)], "m")
        assert ok == [] and len(rejected) == 1, text
    assert model_fixed("ab\ncd\n", "aXd") is None  # would join two lines
    assert model_fixed("retur x\n", "return x") == ("return x\n", 1)


def test_screenshots_that_fail_stop_the_review_with_the_reason(tmp_path, monkeypatch):
    # seen once in a second look: the command ended in a traceback instead of keeping the corrections and saying so
    import subprocess
    import sys

    from pubify import externals
    from pubify.review import model

    monkeypatch.setattr(externals, "playwright_python", lambda: Path(sys.executable))
    bad = tmp_path / "shots.py"
    bad.write_text("import sys\nsys.stderr.write('browser did not start')\nsys.exit(3)\n", encoding="utf-8")
    monkeypatch.setattr(model, "SHOTS", bad)
    with pytest.raises(model.ModelReviewError, match="exit 3.*browser did not start"):
        model._shots(tmp_path / "b.epub", tmp_path, [0])
    assert not issubclass(model.ModelReviewError, subprocess.CalledProcessError)


def test_the_instructions_of_both_model_runs_are_in_the_package():
    # ADR-089: the reviewer and the second look read their instructions from the package
    from pubify.review import model

    folder = Path(model.__file__).parent
    assert "corrections" in (folder / "reviewer.md").read_text(encoding="utf-8")
    assert '"wrong"' in (folder / "recheck.md").read_text(encoding="utf-8")
    assert "교정안을 쓸 경로" in model.reviewer_prompt(Path("b"), Path("c.json"))


def test_the_review_command_reviews_the_book_in_place_and_puts_it_back_when_it_stops(synthetic_dir, tmp_path, monkeypatch, capsys):
    import json

    from pubify import cli, exitcodes
    from pubify.review import model

    pdf, book = synthetic_dir / "text_mixed.pdf", tmp_path / "book"
    assert cli.main(["convert", str(pdf), "--out", str(book), "--no-epubcheck", "--tables", "native"]) == exitcodes.OK
    para = next(b for b in json.loads((book / "content.json").read_text(encoding="utf-8"))["ir"]["blocks"] if b["kind"] == "paragraph")
    monkeypatch.setattr(model, "bundle", lambda b, p, out, pages=None, **_: (out.mkdir(parents=True), {"pages": pages, "out": str(out)})[1])

    def run(work, bundle_dir, result, prompt=None, **_):
        doc = {"wrong": []} if prompt else {"corrections": [{"action": "set_kind", "block_id": para["id"], "kind": "heading", "reason": "t"}]}
        result.write_text(json.dumps(doc), encoding="utf-8")

    monkeypatch.setattr(model, "run_reviewer", run)
    capsys.readouterr()
    assert cli.main(["model-review", "run", str(book), str(pdf), "--pages", "1"]) == exitcodes.OK
    said = capsys.readouterr()
    res = json.loads(said.out)
    assert (res["pages_counted_from_1"], res["accepted"], res["withdrawn"]) == ([1], 1, 0) and "recheck: 1 pages" in said.err
    saved = tmp_path / "book.overrides.json"
    assert [o["action"] for o in json.loads(saved.read_text(encoding="utf-8"))["overrides"]] == ["set_kind"]
    kept = saved.read_bytes()

    def stops(*a, **kw):
        raise model.ModelReviewError("the reviewer stopped with an error: not logged in")

    monkeypatch.setattr(model, "run_reviewer", stops)
    assert cli.main(["model-review", "run", str(book), str(pdf), "--auto", "3"]) == exitcodes.INPUT_FAILURE
    assert "not logged in" in capsys.readouterr().err and saved.read_bytes() == kept


def test_a_reviewer_that_runs_is_ended_with_what_it_started_when_the_review_is_cancelled(tmp_path):
    # ADR-092: Claude Code is a launcher with a child; both go
    import sys
    import threading
    import time

    from pubify.review import model

    work = tmp_path / "work"
    (work / "bundle").mkdir(parents=True)
    beat = tmp_path / "beat.txt"
    child = tmp_path / "child.py"
    child.write_text("import sys, time\nwhile True:\n    open(sys.argv[1], 'a').write('x')\n    time.sleep(0.1)\n", encoding="utf-8")
    if sys.platform == "win32":
        claude = tmp_path / "claude.cmd"
        claude.write_text(f'@"{sys.executable}" "{child}" "{beat}"\r\n', encoding="utf-8")
    else:
        claude = tmp_path / "claude"
        claude.write_text(f'#!/bin/sh\n"{sys.executable}" "{child}" "{beat}"\n', encoding="utf-8")
        claude.chmod(0o755)
    cancel = threading.Event()

    def cancel_once_it_runs():  # not after a fixed wait: on a busy machine the child starts late
        end = time.monotonic() + 20
        while time.monotonic() < end and not (beat.exists() and beat.stat().st_size):
            time.sleep(0.05)
        cancel.set()

    threading.Thread(target=cancel_once_it_runs, daemon=True).start()
    began = time.monotonic()
    with pytest.raises(model.ReviewCancelled):
        model.run_reviewer(work, work / "bundle", work / "corrections.json", claude=claude, cancel=cancel)
    assert time.monotonic() - began < 30 and beat.stat().st_size > 0  # it ran, and the call came back
    size = beat.stat().st_size
    time.sleep(1.0)
    assert beat.stat().st_size == size  # the child no longer writes
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(model.ReviewCancelled):
        model.run_reviewer(work, work / "bundle", work / "corrections.json", claude=claude, cancel=cancel)  # not even started


def test_the_reviewer_runs_without_command_tools_inside_its_folder(tmp_path, monkeypatch):
    from pubify.review import model

    work = tmp_path / "review"
    (work / "bundle").mkdir(parents=True)
    seen = {}

    class Reviewer:  # the process run_reviewer starts and waits on
        code, err = 0, ""

        def __init__(self, cmd, cwd, **_):
            self.returncode = None
            seen.update(cmd=cmd, cwd=cwd)

        def communicate(self, input=None, timeout=None):
            seen["prompt"] = input
            if not self.code:
                (work / "corrections.json").write_text('{"reviewer": "m", "corrections": [], "unresolved": []}', encoding="utf-8")
            self.returncode = self.code
            return "done", self.err

    monkeypatch.setattr(model.subprocess, "Popen", Reviewer)
    doc = model.run_reviewer(work, work / "bundle", work / "corrections.json", claude=Path("claude"))
    assert doc["corrections"] == [] and seen["cwd"] == work.resolve()
    cmd = seen["cmd"]
    assert "--restricted" in cmd and "--strict-mcp-config" in cmd and "bypassPermissions" not in cmd
    assert cmd[cmd.index("--tools") + 1:cmd.index("--tools") + 4] == ["Read", "Write", "Glob"]
    assert str((work / "bundle").resolve()) in seen["prompt"] and "구조 결함" in seen["prompt"]
    with pytest.raises(model.ModelReviewError):  # the corrections may not lie outside the folder the model can write in
        model.run_reviewer(work, work / "bundle", tmp_path / "elsewhere.json", claude=Path("claude"))
    Reviewer.code, Reviewer.err = 1, "not logged in"
    with pytest.raises(model.ModelReviewError, match="not logged in"):
        model.run_reviewer(work, work / "bundle", work / "corrections.json", claude=Path("claude"))


def _title_run_into_text():
    blk = lambda bid, kind, text: {  # noqa: E731
        "id": bid, "kind": kind, "source_spans": [{"page_index": 0, "bbox": [50, 100, 400, 120], "order": 0}], "links": {},
        "qa": {"status": "NOT_EVALUATED", "checks": []}, "provenance": {"engine": "native", "engine_version": "0", "transforms": []},
        "content": {"text": text}}
    return {"document": {"source_sha256": "a" * 64}, "blocks": [
        blk("p0-b0001", "paragraph", "1. 사전 설정 스티비는 이메일 마케팅 플랫폼이다."),
        blk("p0-b0002", "paragraph", "본문은 이렇게 끝난다. 2. 메시지 전송 구성"),
        blk("p0-b0003", "paragraph", "쪽 장식" + "가" * 90 + " 본문의 시작")]}


def test_a_split_says_what_its_two_parts_are():
    """A title run into the text under it is cut off and made a heading in one correction:
    the part after the cut has no id when the reviewer writes, so the split names its kind."""
    from pubify.convert import apply_overrides

    ir = _title_run_into_text()
    ovs, rejected = translate(ir, [
        {"action": "split", "block_id": "p0-b0001", "before_text": "스티비는", "first_kind": "heading", "reason": "소제목"},
        {"action": "split", "block_id": "p0-b0002", "before_text": "2. 메시지", "second_kind": "heading", "first_kind": "paragraph"},
    ], "m")
    assert not rejected
    assert [(o["id"], o["action"], o["block_id"], o.get("kind")) for o in ovs] == [
        ("m-1", "split", "p0-b0001", None), ("m-1a", "set_kind", "p0-b0001", "heading"),
        ("m-2", "split", "p0-b0002", None), ("m-2b", "set_kind", "p0-b0002s1", "heading")]  # a part that keeps the kind needs no entry
    assert "target" in ovs[1] and "target" not in ovs[3]
    apply_overrides(ir, {"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": "a" * 64, "overrides": ovs})
    assert [(b["id"], b["kind"], b["content"]["text"]) for b in ir["blocks"][:4]] == [
        ("p0-b0001", "heading", "1. 사전 설정"), ("p0-b0001s1", "paragraph", "스티비는 이메일 마케팅 플랫폼이다."),
        ("p0-b0002", "paragraph", "본문은 이렇게 끝난다."), ("p0-b0002s1", "heading", "2. 메시지 전송 구성")]


def test_a_split_cannot_hide_text_or_name_an_unknown_kind():
    ir = _title_run_into_text()
    ovs, rejected = translate(ir, [
        {"action": "split", "block_id": "p0-b0003", "before_text": "본문의 시작", "first_kind": "page_artifact"},
        {"action": "split", "block_id": "p0-b0001", "before_text": "스티비는", "second_kind": "title"},
        {"action": "split", "block_id": "p0-b0002", "before_text": "2. 메시지", "second_kind": "page_artifact"},
    ], "m")
    assert [r["rejected"].split(" ")[0] for r in rejected] == ["first_kind", "second_kind"]
    assert "hide" in rejected[0]["rejected"] and "one of" in rejected[1]["rejected"]
    assert [(o["action"], o["block_id"]) for o in ovs] == [("split", "p0-b0002"), ("set_kind", "p0-b0002s1")]


def test_items_counted_with_bare_figures_get_no_bullet():
    """"1 Open the console" / "2 Pick the balancer": the figures follow one another, so they
    are the printed numbers; a lone figure at the start of an item is its text."""
    from pubify.publish.xhtml import _counted

    item = lambda bid, text, kind="list": {"id": bid, "kind": kind, "content": {"text": text}}  # noqa: E731
    blocks = [item("a", "1 Open the console."), item("b", "2 Pick the balancer."), item("n", "12", "page_artifact"),
              item("c", "3 Delete it."), item("d", "A paragraph.", "paragraph"), item("e", "4 cores are enough."),
              item("f", "• 8 GB of memory"), item("g", "1 Open the other console."), item("h", "20 minutes later it is gone.")]
    assert _counted(blocks) == {"a", "b", "c"}


def test_the_reviewer_puts_back_a_word_space_and_nothing_else():
    """A Korean line may end inside a word or between two: where the text layer does not say,
    only a reader knows. The reviewer marks the place; the correction adds spaces only."""
    ir = _title_run_into_text()
    ir["blocks"][0]["content"]["text"] = "기업에일임하고 단위또는 기업에 맡긴다."
    ovs, rejected = translate(ir, [
        {"action": "add_space", "block_id": "p0-b0001", "at": ["기업에|일임", "단위|또는"]},
        {"action": "add_space", "block_id": "p0-b0001", "at": ["기업에|"]},           # nothing after the mark
        {"action": "add_space", "block_id": "p0-b0001", "at": ["에|일"]},             # fine: once in the block
        {"action": "add_space", "block_id": "p0-b0001", "at": ["기업|에"]},           # twice in the block
        {"action": "add_space", "block_id": "p0-b0001", "at": ["기업을|일임"]},        # not the block's text
        {"action": "add_space", "block_id": "p0-b0001", "at": []},
    ], "m")
    assert [(o["action"], o["text"]) for o in ovs] == [("replace_text", "기업에 일임하고 단위 또는 기업에 맡긴다."),
                                                       ("replace_text", "기업에 일임하고 단위또는 기업에 맡긴다.")]
    assert len(rejected) == 4 and all("at must list" in r["rejected"] for r in rejected)
    assert all(o["text"].replace(" ", "") == ir["blocks"][0]["content"]["text"].replace(" ", "") for o in ovs)


def test_a_block_over_the_top_edge_of_the_page_is_still_drawn(tmp_path):
    """The reviewer's page picture names each block over its box; a box that starts above
    the page (or is given upside down) stopped the whole bundle."""
    from pubify.review.model import _boxed_page

    class _Page:
        def render(self, scale):
            return self

        def to_pil(self):
            return Image.new("RGB", (200, 300), "white")

    blocks = [{"id": "p0-b0001", "kind": "figure", "source_spans": [{"page_index": 0, "bbox": [10, -8, 90, 40]}]},
              {"id": "p0-b0002", "kind": "paragraph", "source_spans": [{"page_index": 0, "bbox": [10, 120, 90, 100]}]}]
    _boxed_page({0: _Page()}, {"page_index": 0, "canonical_width": 100}, blocks, tmp_path / "p.png")
    assert (tmp_path / "p.png").stat().st_size > 0
