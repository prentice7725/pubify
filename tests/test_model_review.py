"""Model review experiment (bench/model_review.py) and the engine fixes it led to."""
from __future__ import annotations

import copy

import pypdfium2 as pdfium
import pytest
from PIL import Image

from bench.model_review import compare, plan_seeds, translate
from bench.side_by_side import stack_parts
from techbook.convert import apply_overrides
from techbook.geometry import crop_box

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
    from techbook.engines.native import extract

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
    from techbook.publish.profile import DEFAULT, css
    from techbook.publish.xhtml import _NUMBERED_ITEM

    assert bool(_NUMBERED_ITEM.match(text)) is numbered
    assert "li.numbered { list-style: none; }" in css(DEFAULT)


def _line(text, x, y, size=10.0, font="Serif"):
    from techbook.engines.native import Char, Line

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
    from techbook.qa import preservation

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
    from techbook.qa import preservation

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
    from techbook.regions import _retarget_captions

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

    import bench.model_review as mr
    from techbook.convert import OverrideError

    book = tmp_path / "book"
    book.mkdir()
    (book / "content.json").write_text(json.dumps({"ir": _clean()}), encoding="utf-8")
    (book / "qa-report.json").write_text(json.dumps({"pages": [0]}), encoding="utf-8")
    corrections = tmp_path / "c.json"
    corrections.write_text(json.dumps({"reviewer": "m", "corrections": [
        {"action": "set_kind", "block_id": "p0-b0001", "kind": "paragraph"},
        {"action": "set_kind", "block_id": "p0-b0002", "kind": "heading"}]}), encoding="utf-8")
    calls = []

    def rebuild(pdf, out, pages, entries, sha, cache):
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
