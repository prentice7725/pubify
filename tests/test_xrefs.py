"""References to a chapter or a numbered section become links (ADR-083)."""
from techbook import xrefs
from techbook.publish import xhtml


def _blk(bid, kind, text, page=0):
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": page, "bbox": [50, 50, 400, 70], "order": 0}],
            "provenance": {"engine": "native", "engine_version": "t", "transforms": []}, "content": {"text": text}}


def _sec(sid, level, title, ids):
    return {"id": sid, "level": level, "title": title, "parent_id": None, "block_ids": ids}


def _book():
    blocks = [_blk("f1", "paragraph", "13장에서는 2.1절과 2.1.1절, 그리고 9장을 다룬다. 종이 2장을 준비한다."),
              _blk("c2h", "page_artifact", "CHAPTER 2 running head"), _blk("c2", "heading", "CHAPTER 2 네트워크"),
              _blk("s21", "heading", "2.1 서브넷"), _blk("s211", "heading", "2.1.1 CIDR"),
              _blk("p1", "paragraph", "자세한 내용은 13장 참조. Section 2.1 and Chapter 13 say more."),
              _blk("c13", "heading", "CHAPTER 13 정리"), _blk("p2", "paragraph", "2장에서 만든 것을 지운다(2.1절).")]
    sections = [_sec("sec-front", 0, "", ["f1"]), _sec("s-2", 0, "CHAPTER 2 네트워크", ["c2h", "c2"]),
                _sec("s-21", 1, "2.1 서브넷", ["s21", "s211", "p1"]), _sec("s-13", 0, "CHAPTER 13 정리", ["c13", "p2"])]
    return {"blocks": blocks, "sections": sections}


def _linked(b):
    t = b["content"]["text"]
    return [(t[r["offset"]:r["offset"] + r["length"]], r["target_block_id"]) for r in b["content"].get("xrefs", [])]


def test_targets_come_from_the_outline_and_from_numbered_headings():
    chapters, sections = xrefs.targets(_book())
    assert chapters == {"2": "c2", "13": "c13"}  # the first block that is written, not the running head
    assert sections == {"2.1": "s21", "2.1.1": "s211"}  # 2.1.1 is no section of the outline: its heading


def test_references_are_linked_to_the_one_section_with_that_number():
    ir = _book()
    stats = xrefs.link(ir)
    by = {b["id"]: b for b in ir["blocks"]}
    assert _linked(by["f1"]) == [("13장", "c13"), ("2.1절", "s21"), ("2.1.1절", "s211"), ("2장", "c2")]  # "9장": no such chapter
    assert _linked(by["p1"]) == [("13장", "c13"), ("Section 2.1", "s21"), ("Chapter 13", "c13")]
    assert _linked(by["p2"]) == [("2장", "c2"), ("2.1절", "s21")]
    assert "xrefs" not in by["c2"]["content"] and "xrefs" not in by["s21"]["content"]  # headings are not linked
    assert stats == {"xrefs_linked": 9, "xrefs_without_target": 1, "caption_refs_linked": 0, "caption_refs_without_target": 0}


def test_a_number_two_sections_carry_is_not_linked():
    ir = _book()
    ir["blocks"].append(_blk("c2b", "heading", "제2장 다시"))
    ir["sections"].append(_sec("s-2b", 0, "제2장 다시", ["c2b"]))
    xrefs.link(ir)
    assert all(t != "2장" for b in ir["blocks"] for t, _ in _linked(b))


def test_a_book_without_numbered_chapters_gets_no_link():
    ir = {"blocks": [_blk("p", "paragraph", "다시마 1장을 넣어 졸인다.")], "sections": [_sec("s", 0, "10분 간단 요리", ["p"])]}
    assert not any(xrefs.link(ir).values()) and "xrefs" not in ir["blocks"][0]["content"]


def test_references_to_a_numbered_figure_table_or_listing_are_linked():
    # ADR-094
    fig, lst = _blk("fig", "figure", ""), _blk("code", "code", "")
    cap1 = _blk("cap1", "caption", "그림 4-10 서브넷의 구성(표 3-2 참고)")  # under its figure
    cap1["content"]["target_block_id"] = "fig"
    cap2 = _blk("cap2", "caption", "リスト5.1: main.tf")                    # over its listing
    cap2["content"]["target_block_id"] = "code"
    blocks = [_blk("p1", "paragraph", "[그림 4-10]과 표 3-2를 보자. 발표 3-2와 그림 9-9는 아니다. Fig. 2 and Table 3-2. 코드 2개로 설명한다."),
              fig, cap1, _blk("cap3", "caption", "표 3-2 서비스 목록"), cap2, lst,
              _blk("p2", "paragraph", "は図３．１に、リスト5.1のように書く。地図3.1ではない。"), _blk("cap4", "caption", "図3.1 全体像"),
              _blk("cap5", "caption", "Figure 2. Overview"), _blk("cap6", "caption", "코드 2 예"), _blk("d1", "caption", "코드 1-1 첫째"), _blk("d2", "caption", "코드 1-1 둘째"),
              _blk("p3", "paragraph", "코드 1-1은 두 번 나온다.")]
    ir = {"blocks": blocks, "sections": [_sec("s", 0, "", [b["id"] for b in blocks])]}
    stats = xrefs.link(ir)
    by = {b["id"]: b for b in ir["blocks"]}
    assert _linked(by["p1"]) == [("그림 4-10", "fig"), ("표 3-2", "cap3"), ("Fig. 2", "cap5")]  # "Table" is not the book's "표"
    assert _linked(by["cap1"]) == [("표 3-2", "cap3")]  # not its own label
    assert _linked(by["p2"]) == [("図３．１", "cap4"), ("リスト5.1", "cap2")]  # the caption comes before its listing
    assert "xrefs" not in by["p3"]["content"] and "xrefs" not in by["cap3"]["content"]
    assert stats == {"xrefs_linked": 0, "xrefs_without_target": 0, "caption_refs_linked": 6, "caption_refs_without_target": 3}


def test_the_link_is_written_and_resolved_to_its_document():
    from techbook.convert import _resolve_note_links
    from techbook.publish.epub import SpineDoc
    from techbook.publish.xhtml import Rendered

    c = {"text": "주석1과 13장 <참조>", "note_refs": [{"offset": 2, "length": 1, "target_block_id": "p0-b9", "id": "nr-p0-b9"}],
         "xrefs": [{"offset": 5, "length": 3, "target_block_id": "c13"}, {"offset": 0, "length": 2, "target_block_id": "gone"}]}
    html = xhtml._with_refs(c["text"], xhtml._refs(c))
    assert '<a class="xref" href="#c13">13장</a> &lt;참조&gt;' in html and 'class="noteref"' in html
    docs = [SpineDoc("ch001.xhtml", "a", Rendered(body=f"<p>{html}</p>", ids=["p0-b9"])),
            SpineDoc("ch002.xhtml", "b", Rendered(body='<h1 id="c13">x</h1>', ids=["c13"]))]
    _resolve_note_links(docs)
    assert '<a class="xref" href="ch002.xhtml#c13">13장</a>' in docs[0].rendered.body
    assert ">주석</a>" not in docs[0].rendered.body and "주석<a" in docs[0].rendered.body  # a link to a block not written is text
