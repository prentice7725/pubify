"""Footnote references are linked to their footnotes (notes.link, native._note_marks)."""
from __future__ import annotations

from techbook import notes, schemas
from techbook.engines import native
from techbook.engines.native import Char, Line


def _line(parts, x=50.0, base=100.0):
    """Line from (text, size, rise) parts: rise lifts the glyphs above the baseline."""
    chars = []
    for text, size, rise in parts:
        for ch in text:
            chars.append(Char(ch, (x, base + rise, x + 0.6 * size, base + rise + size), x, base + rise, size, "F", False,
                              space_before=False))
            x += 0.6 * size
    return Line(chars, "".join(t for t, _, _ in parts))


def test_raised_digits_after_a_word_are_marked():
    ln = _line([("프로그래밍 언어", 10, 0), ("2", 6, 4), ("나 프레임워크", 10, 0)])
    assert native._note_marks([ln]) == [{"label": "2", "before": "프로그래밍언어"}]
    assert native._line_text_raw(ln) == "프로그래밍 언어2나 프레임워크"


def test_number_after_a_gloss_is_a_reference_not_part_of_the_gloss():
    """신인성(Dependability)⁵: the gloss at 5.9 pt, the number at 6.5 pt and higher."""
    ln = _line([("높은 신인성", 10.6, 0), ("Dependability", 5.9, 3.5), ("5", 6.5, 4.1), ("을", 10.6, 0)])
    assert native._line_text_raw(ln) == "높은 신인성(Dependability)5을"
    assert native._note_marks([ln]) == [{"label": "5", "before": "pendability"[-8:]}]


def test_a_number_in_another_face_after_a_gloss_is_a_reference():
    """관용구 idiom¹을 (ADR-093): gloss and number nearly of one size and height, the number in a heavy face."""
    ln = _line([("관용구", 10.6, 0), ("idiom", 7.2, 3.9), ("1", 6.9, 4.2), ("을", 10.6, 0)])
    assert native._note_marks([ln]) == []  # all in one face: the digit could be the gloss's own
    for c in ln.chars:
        c.font = "Heavy" if c.ch == "1" else "Light"
    assert native._note_marks([ln]) == [{"label": "1", "before": "관용구idiom"[-8:]}]
    assert native._line_text_raw(ln) == "관용구(idiom)1을"


def test_digits_of_a_gloss_are_not_a_reference():
    ln = _line([("웹", 10, 0), ("Web2", 6, 4), ("의 시대", 10, 0)])
    assert native._note_marks([ln]) == []
    assert native._line_text_raw(ln) == "웹(Web2)의 시대"


def test_a_reference_at_the_start_of_a_line_takes_the_end_of_the_line_before():
    a = _line([("이 장에서 살펴봅니다.", 10, 0)])
    b = _line([("3", 6, 4), ("다음 문장", 10, 0)], base=86.0)
    assert native._note_marks([a, b]) == [{"label": "3", "before": "에서살펴봅니다."}]


def _blk(bid, kind, page, text):
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": page, "bbox": [50, 50, 400, 70], "order": 0}],
            "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
            "provenance": {"engine": "native", "engine_version": "t", "transforms": []}, "content": {"text": text}}


def _ir(blocks):
    page = {"page_index": 0, "printed_page_label": None, "mediabox": [0, 0, 595, 842], "cropbox": [0, 0, 595, 842],
            "rotation": 0, "canonical_width": 595, "canonical_height": 842, "user_to_canonical": [1, 0, 0, -1, 0, 842]}
    return {"schema": "techbook.book-ir", "schema_version": "0.2",
            "document": {"source_sha256": "0" * 64, "source_page_count": 3, "title": None, "authors": [], "languages": ["ko"]},
            "pages": [dict(page, page_index=i) for i in range(3)], "sections": [], "blocks": blocks}


def test_link_records_the_reference_and_the_way_back():
    ir = _ir([_blk("p0-b1", "paragraph", 0, "올바른 프로그래밍 언어2나 프레임워크, 손대지 못한3 코드"),
              _blk("p0-b2", "footnote", 0, "2 Go 프로그래밍 언어를 이야기합니다."),
              _blk("p0-b3", "footnote", 0, "3) kludge를 옮긴 말입니다.")])
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "2", "before": "로그래밍언어"},
             {"page_index": 0, "block_id": "p0-b1", "label": "3", "before": "손대지못한"}]
    assert notes.link(ir, marks) == {"footnote_refs_linked": 2, "footnote_refs_unmatched": 0, "footnotes_found_by_reference": 0,
                                     "small_print_not_footnotes": 0}
    para, n2, n3 = ir["blocks"]
    text = para["content"]["text"]
    refs = para["content"]["note_refs"]
    assert [text[r["offset"]:r["offset"] + r["length"]] for r in refs] == ["2", "3"]
    assert [r["target_block_id"] for r in refs] == ["p0-b2", "p0-b3"]
    assert n2["content"]["note_ref_id"] == refs[0]["id"] == "nr-p0-b2"
    assert schemas.errors("book-ir", ir) == []


def test_link_survives_joined_lines_glosses_and_mapped_glyphs():
    ir = _ir([_blk("p1-b9", "paragraph", 0, "앞 쪽에서 이어진 문단. 높은 수준의 신인성(Dependability)5을 갖춘 잡지(Vistnik)29라고"),
              _blk("p1-b2", "footnote", 1, "5 옮긴이: 신인성으로 옮겼습니다."),
              _blk("p1-b3", "footnote", 1, "29) 잡지 이름.")])
    ir["blocks"][0]["source_spans"].append({"page_index": 1, "bbox": [50, 50, 400, 70], "order": 1})
    marks = [{"page_index": 1, "block_id": "p1-b1", "label": "5", "before": "dability"},
             {"page_index": 1, "block_id": "p1-b1", "label": "29", "before": "Vistnik\U000f0855"}]
    assert notes.link(ir, marks)["footnote_refs_linked"] == 2


def test_a_mark_without_its_footnote_stays_text_and_a_note_may_be_on_the_next_page():
    ir = _ir([_blk("p0-b1", "paragraph", 0, "넓이는 x2이고 마지막 문장이다.7"),
              _blk("p1-b1", "footnote", 1, "7 다음 쪽으로 밀린 각주.")])
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "2", "before": "넓이는x"},
             {"page_index": 0, "block_id": "p0-b1", "label": "7", "before": "지막문장이다."}]
    assert notes.link(ir, marks) == {"footnote_refs_linked": 1, "footnote_refs_unmatched": 0, "footnotes_found_by_reference": 0,
                                     "small_print_not_footnotes": 0}
    assert [r["target_block_id"] for r in ir["blocks"][0]["content"]["note_refs"]] == ["p1-b1"]


def test_a_full_width_number_may_be_followed_by_ascii_digits():
    ir = _ir([_blk("p0-b1", "paragraph", 0, "‘전 솔저４1st 클래스’에서"), _blk("p0-b2", "footnote", 0, "４  마황에 노출된 사람.")])
    assert notes.link(ir, [{"page_index": 0, "block_id": "p0-b1", "label": "４", "before": "‘전솔저"}])["footnote_refs_linked"] == 1


def test_render_links_both_ways(tmp_path):
    from techbook.publish import xhtml

    html = xhtml._with_refs("언어2나 <코드>", [{"offset": 2, "length": 1, "target_block_id": "p0-b2", "id": "nr-p0-b2"}])
    assert html == ('언어<a epub:type="noteref" role="doc-noteref" class="noteref" id="nr-p0-b2" href="#p0-b2">2</a>'
                    "나 &lt;코드&gt;")
    note = xhtml._footnote({"text": "2 Go 언어", "note_ref_id": "nr-p0-b2"}, "p0-b2", 'data-source-page="0"')
    assert note.startswith('<aside epub:type="footnote" role="doc-footnote" class="footnote" id="p0-b2"')
    assert '<p><a class="note-back" role="doc-backlink" href="#nr-p0-b2">2</a> Go 언어</p></aside>' in note
    assert xhtml._footnote({"text": "* 번호 없는 각주"}, "p0-b3", "").startswith('<p class="footnote"')


def test_links_across_documents_point_at_the_document():
    from techbook.convert import _resolve_note_links
    from techbook.publish.epub import SpineDoc
    from techbook.publish.xhtml import Rendered

    a = Rendered(body='<p id="p0-b1">x<a epub:type="noteref" role="doc-noteref" class="noteref" id="nr-p1-b2" href="#p1-b2">2</a>'
                      '<a epub:type="noteref" role="doc-noteref" class="noteref" id="nr-p9" href="#p9-b1">3</a></p>',
                 ids=["p0-b1", "nr-p1-b2", "nr-p9"])
    b = Rendered(body='<aside id="p1-b2"><p><a class="note-back" role="doc-backlink" href="#nr-p1-b2">2</a> y</p></aside>',
                 ids=["p1-b2"])
    docs = [SpineDoc("ch001.xhtml", "a", a), SpineDoc("ch002.xhtml", "b", b)]
    _resolve_note_links(docs)
    assert 'href="ch002.xhtml#p1-b2">2</a>' in a.body
    assert ">3</p>" in a.body and "p9-b1" not in a.body  # its note is not in this build
    assert 'href="ch001.xhtml#nr-p1-b2">2</a>' in b.body


def test_no_space_between_a_gloss_and_its_reference():
    """"태그(Struct Field Tags)14를", not "...Tags) 14를": the text layer had a space."""
    ln = _line([("태그", 10.6, 0), ("Struct", 5.9, 3.5), ("14", 6.5, 4.1), ("를", 10.6, 0)])
    ln.chars[2 + 6].space_before = True
    assert native._line_text_raw(ln) == "태그(Struct)14를"


def test_a_raised_closing_parenthesis_belongs_to_the_reference():
    ln = _line([("달랐다.", 10, 0), ("30)", 6, 4), (" 이들은", 10, 0)])
    assert native._note_marks([ln]) == [{"label": "30", "before": "달랐다.", "suffix": ")"}]
    ir = _ir([_blk("p0-b1", "paragraph", 0, "달랐다.30) 이들은"), _blk("p0-b2", "footnote", 0, "30) Arkhiv.")])
    notes.link(ir, [dict(native._note_marks([ln])[0], page_index=0, block_id="p0-b1")])
    r = ir["blocks"][0]["content"]["note_refs"][0]
    assert ir["blocks"][0]["content"]["text"][r["offset"]:r["offset"] + r["length"]] == "30)"



def test_a_raised_gloss_does_not_move_the_line_baseline():
    """Most of "박이 신인성^Dependability⁵" is the raised gloss; the line still sits on the
    body baseline, so it stays one visual line with the text set after it."""
    ln = _line([("박이 신인성", 10.6, 0), ("Dependability", 5.9, 3.5), ("5", 6.5, 4.1)])
    assert ln.baseline == 100.0


def test_a_large_section_number_keeps_its_title_in_the_line():
    """"1.1" in display size beside its smaller title set higher: without the title no
    letters would be left, so every character counts."""
    ln = _line([("1.1", 74.5, 0), ("유니티로", 30.8, 22.0)])
    assert ln.baseline == 122.0


def _at(b, top, bottom):
    b["source_spans"][0]["bbox"] = [50, top, 400, bottom]
    return b


def test_a_note_read_as_text_or_furniture_becomes_a_footnote_when_referenced():
    """"4 롭 파이크 ..." read as a paragraph and "2 https://arxiv.org/..." taken for a
    running footer: a reference to them makes them footnotes; the folio line stays."""
    ir = _ir([_at(_blk("p0-b1", "paragraph", 0, "결론 지어졌습니다.4 그리고 논문2에서"), 100, 300),
              _at(_blk("p0-b2", "paragraph", 0, "4 롭 파이크(Pike, Rob). 「Go at Google」."), 600, 620),
              _at(_blk("p0-b3", "page_artifact", 0, "2 https://arxiv.org/abs/2308.11432"), 700, 708),
              _at(_blk("p0-b4", "page_artifact", 0, "7 CHAPTER 1 LLM과 AI 에이전트"), 800, 808)])
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "4", "before": "어졌습니다."},
             {"page_index": 0, "block_id": "p0-b1", "label": "2", "before": "그리고논문"},
             {"page_index": 0, "block_id": "p0-b1", "label": "7", "before": "그리고논문2에서"}]
    stats = notes.link(ir, marks)
    assert stats["footnotes_found_by_reference"] == 2 and stats["footnote_refs_linked"] == 2
    assert [b["kind"] for b in ir["blocks"]] == ["paragraph", "footnote", "footnote", "page_artifact"]


def test_a_reference_in_a_caption_is_linked_and_rendered():
    from techbook.publish import xhtml

    ir = _ir([_blk("p0-b1", "caption", 0, "표 2-1 상대 벤치마크 테스트(단위: 초)20"), _blk("p0-b2", "footnote", 0, "20  아이작 구이.")])
    notes.link(ir, [{"page_index": 0, "block_id": "p0-b1", "label": "20", "before": "(단위:초)"}])
    cap = ir["blocks"][0]["content"]
    assert cap["note_refs"][0]["target_block_id"] == "p0-b2"
    assert xhtml._with_refs(cap["text"], cap["note_refs"]).endswith('href="#p0-b2">20</a>')


def test_punctuation_inside_a_gloss_stays_in_it():
    body = "오픈소스 재단들이 관리하는 여러 프로젝트를 살펴보면 "
    ln = _line([(body + "재단", 10.6, 0), ("CNCF, Cloud", 5.9, 3.5), ("은", 10.6, 0)])
    assert native._line_text_raw(ln) == body + "재단(CNCF, Cloud)은"
    ln = _line([(body + "오류", 10.6, 0), ("Deutsch’s Law", 5.9, 3.5), ("를", 10.6, 0)])
    assert native._line_text_raw(ln) == body + "오류(Deutsch’s Law)를"


def _pieces(parts, x=50.0):
    """Lines as the text layer splits them: each (text, size, rise) a line of its own."""
    out = []
    for text, size, rise in parts:
        ln = _line([(text, size, rise)], x=x)
        out.append(ln)
        x = ln.box[2]
    return out


def test_a_number_split_off_by_the_text_layer_rejoins_its_line():
    """KO-GO 57쪽: "『Introducing Go』" / "2" / "나 앨런 도노반" came out as three lines."""
    lines = native._rejoin_raised_marks(_pieces([("출간한 『Introducing Go』", 10.6, 0), ("2", 6.5, 4.1), ("나 앨런 도노반", 10.6, 0)]))
    assert len(lines) == 1 and lines[0].raw == "출간한 『Introducing Go』2나 앨런 도노반"
    assert native._note_marks(lines) == [{"label": "2", "before": "roducingGo』"[-8:]}]


def test_a_short_piece_ending_in_a_number_rejoins_the_rest_of_its_line():
    """KO-GO 232쪽: "명5" / "하지만 클라우드" (two characters cannot give the piece its baseline);
    a space the text layer had before the rest is kept."""
    a, b = _pieces([("명5", 10.6, 0), ("하지만 클라우드", 10.6, 0)])
    a.chars[1].oy += 4.1
    a.chars[1].size = 6.5
    lines = native._rejoin_raised_marks([a, b])
    assert len(lines) == 1 and lines[0].raw == "명5하지만 클라우드"
    a, b = _pieces([("남겼습니다.4", 10.6, 0), ("커민스는", 10.6, 0)])
    a.chars[-1].oy += 4.1
    a.chars[-1].size = 6.5
    b.chars[0].space_before = True
    assert native._rejoin_raised_marks([a, b])[0].raw == "남겼습니다.4 커민스는"


def test_lines_on_their_own_stay_apart():
    a, b = _pieces([("첫 줄이 끝납니다", 10.6, 0), ("다음 줄", 10.6, 0)])
    b.chars[:] = [native.Char(c.ch, (c.box[0], c.box[1] - 20, c.box[2], c.box[3] - 20), c.ox, c.oy - 20, c.size, c.font, c.fixed)
                  for c in b.chars]
    assert len(native._rejoin_raised_marks([a, b])) == 2


def test_a_sentence_about_a_figure_is_not_its_caption():
    assert native._CAPTION_IN_TEXT.match("그림 9-3은 요청 수를 보여줍니다", native._CAPTION.match("그림 9-3은 요청 수를").end())
    assert not native._CAPTION_IN_TEXT.match("그림 9-3 2초 재시도 지연", native._CAPTION.match("그림 9-3 2초 재시도 지연").end())
    assert native._CAPTION_IN_TEXT.match("図10.12は、PNG形式", native._CAPTION.match("図10.12は、PNG形式").end())


def _ir_pages(blocks, n):
    ir = _ir(blocks)
    ir["pages"] = [dict(ir["pages"][0], page_index=i) for i in range(n)]
    ir["document"]["source_page_count"] = n
    return ir


def test_a_note_gathered_pages_later_at_the_section_end_is_found():
    """JA-LARAVEL 20쪽 "Nuxt.js²" points at "2. https://ja.nuxtjs.org/" two pages on; a later
    reference with the same number owns the notes after it."""
    ir = _ir_pages([_blk("p0-b1", "paragraph", 0, "開発には、Nuxt.js2を使用します。"),
                    _blk("p2-b1", "footnote", 2, "2. https://ja.nuxtjs.org/"),
                    _blk("p5-b1", "paragraph", 5, "次の章のLaravel2を使います。"),
                    _blk("p7-b1", "footnote", 7, "2. https://laravel.com/")], 8)
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "2", "before": "、Nuxt.js"},
             {"page_index": 5, "block_id": "p5-b1", "label": "2", "before": "章のLaravel"}]
    assert notes.link(ir, marks)["footnote_refs_linked"] == 2
    assert [b["content"]["note_refs"][0]["target_block_id"] for b in (ir["blocks"][0], ir["blocks"][2])] == ["p2-b1", "p7-b1"]
    assert notes._note_for((0, "2"), {(7, "2"): ir["blocks"][3]}, {(0, "2"), (5, "2")}) is None  # p5's own note


def test_a_step_on_the_page_is_not_taken_for_a_note_found_further_on():
    """JA-TERRAFORM 18쪽: the reference's note is at the chapter end, so the numbered step
    "１．AWSマネジメントコンソール…" below it stays a paragraph."""
    ir = _ir_pages([_blk("p0-b1", "paragraph", 0, "管理するサービスです。1"),
                    _blk("p0-b2", "paragraph", 0, "１．AWSマネジメントコンソールを開き"),
                    _blk("p3-b1", "footnote", 3, "1. 無料利用枠の詳細")], 4)
    ir["blocks"][1]["source_spans"][0]["bbox"] = [50, 600, 400, 620]
    ir["blocks"].append(_blk("p0-b3", "page_artifact", 0, "18"))
    ir["blocks"][-1]["source_spans"][0]["bbox"] = [50, 800, 80, 810]
    stats = notes.link(ir, [{"page_index": 0, "block_id": "p0-b1", "label": "1", "before": "サービスです。"}])
    assert stats["footnotes_found_by_reference"] == 0 and ir["blocks"][1]["kind"] == "paragraph"
    assert ir["blocks"][0]["content"]["note_refs"][0]["target_block_id"] == "p3-b1"


def test_a_raised_number_at_body_size_is_a_reference_after_a_word_not_an_operator():
    """Re:VIEW books give the raised number a size near the body's ("Nuxt.js²" at 18 pt
    over 19.2 pt text, 6.7 pt up); a fraction's numerator is raised as much."""
    ln = _line([("開発にはNuxt.js", 19.2, 0), ("2", 18.0, 6.7), ("を使用します", 19.2, 0)])
    assert native._note_marks([ln]) == [{"label": "2", "before": "はNuxt.js"}]
    frac = _line([("3 = ", 12.2, 0), ("4", 12.2, 5.2)])
    assert native._note_marks([frac]) == []


def test_notes_run_on_to_a_page_of_their_own():
    """JA-TERRAFORM 306쪽: the chapter-end notes go on at the top of a page holding only
    them; the engine read them as paragraphs."""
    ir = _ir_pages([_blk("p0-b1", "paragraph", 0, "ignore_changesを使います。8 Importもできます。9"),
                    _blk("p2-b1", "paragraph", 2, "8. ignore_changes について（https://www.terraform.io/）"),
                    _blk("p2-b2", "paragraph", 2, "9. Import（https://www.terraform.io/docs/import/）")], 3)
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "8", "before": "を使います。"},
             {"page_index": 0, "block_id": "p0-b1", "label": "9", "before": "もできます。"}]
    stats = notes.link(ir, marks)
    assert stats["footnotes_found_by_reference"] == 2 and stats["footnote_refs_linked"] == 2
    assert [b["kind"] for b in ir["blocks"][1:]] == ["footnote", "footnote"]


def test_a_lone_number_at_the_page_foot_does_not_join_the_next_pages_note():
    """JA-TERRAFORM 304쪽: a reference wrapped onto its own line at the foot of the page
    ("12") is no note in progress to continue with "1. awslabs/git-secrets" overleaf."""
    from techbook import cleanup

    ir = _ir_pages([_blk("p0-b1", "footnote", 0, "12"), _blk("p1-b1", "footnote", 1, "awslabs/git-secrets（https://github.com/）")], 2)
    assert cleanup.join_footnotes_across_pages(ir) == 0


def test_small_print_that_is_no_note_becomes_a_paragraph():
    # ADR-081: a note keeps its kind when a reference links to it, when it is numbered or
    # marked, or when it follows such a note on its page; other small print is a paragraph
    ir = _ir([_blk("p0-b1", "paragraph", 0, "본문에 주석1 이 있다."),
              _blk("p0-b2", "footnote", 0, "1 연결되는 주석."),
              _blk("p0-b3", "footnote", 0, "주석의 둘째 문단."),
              _blk("p1-b1", "paragraph", 1, "그림이 있는 쪽."),
              _blk("p1-b2", "footnote", 1, "웹 서버"),
              _blk("p1-b3", "footnote", 1, "* 표시로 시작하는 주석"),
              _blk("p2-b1", "footnote", 2, "9 번호만 있고 본문에 표시가 없는 주석")])
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "1", "before": "본문에주석"}]
    stats = notes.link(ir, marks)
    assert stats["footnote_refs_linked"] == 1 and stats["small_print_not_footnotes"] == 1
    kinds = {b["id"]: b["kind"] for b in ir["blocks"]}
    assert kinds["p0-b2"] == kinds["p0-b3"] == kinds["p1-b3"] == kinds["p2-b1"] == "footnote"
    assert kinds["p1-b2"] == "paragraph"
    assert "small_print_not_footnote" in ir["blocks"][4]["provenance"]["transforms"]


def test_a_number_alone_does_not_make_small_print_a_note():
    # ADR-093: the lines of a table of contents set small, and the numbered steps beside a
    # screenshot, were kept as footnotes for their number
    ir = _ir([_blk("p0-b1", "footnote", 0, "4.7.1 REST와 HTTP 88 4.7.2 하이퍼미디어 89"),
              _blk("p0-b2", "footnote", 0, "5.1 데이터 전송 요금"),
              _blk("p5-b1", "paragraph", 5, "화면을 따라 한다."),
              _blk("p5-b2", "footnote", 5, "1 페이지를 누르겠습니다."),
              _blk("p5-b3", "footnote", 5, "2 옮기는 데 성공했습니다."),
              _blk("p9-b1", "paragraph", 9, "본문에 주석3 이 있다."),
              _blk("p9-b2", "footnote", 9, "3 연결되는 주석."),
              _blk("p10-b1", "footnote", 10, "4 표시를 찾지 못했지만 앞 쪽에 표시가 있는 주석."),
              _blk("p11-b1", "footnote", 11, "5. 앞의 앞 쪽까지 본다.")])
    stats = notes.link(ir, [{"page_index": 9, "block_id": "p9-b1", "label": "3", "before": "본문에주석"}])
    kinds = {b["id"]: b["kind"] for b in ir["blocks"]}
    assert kinds["p0-b1"] == kinds["p0-b2"] == kinds["p5-b2"] == kinds["p5-b3"] == "paragraph"
    assert kinds["p9-b2"] == kinds["p10-b1"] == kinds["p11-b1"] == "footnote"
    assert stats["small_print_not_footnotes"] == 4 and stats["footnote_refs_linked"] == 1
    # a book that links its references: a number far from any mark is a note whose mark was not read
    ir = _ir([_blk("p0-b1", "footnote", 0, "4.7.1 REST와 HTTP 88"), _blk("p5-b2", "footnote", 5, "14 옮긴이_ 본문의 표시를 읽지 못한 주석.")])
    assert notes._demote_small_print(ir, set(), None) == 1
    assert [b["kind"] for b in ir["blocks"]] == ["paragraph", "footnote"]


def test_small_print_stays_a_footnote_where_a_reference_found_no_note():
    # the page has a reference whose note was not found: its unnumbered small print may be that note
    ir = _ir([_blk("p0-b1", "paragraph", 0, "합금7 이야기."), _blk("p0-b2", "footnote", 0, "번호 없이 쓴 주석.")])
    stats = notes.link(ir, [{"page_index": 0, "block_id": "p0-b1", "label": "7", "before": "합금"}])
    assert stats["small_print_not_footnotes"] == 0 and ir["blocks"][1]["kind"] == "footnote"


def test_a_small_raised_mark_after_a_word_is_a_reference():
    # ADR-082: "빙정석◆", "철반석◆◆"; a bullet at body size is none
    ln = _line([("‘빙정석’", 10, 0), ("◆", 4, 6), ("을 섞어 ‘철반석’", 10, 0), ("◆◆", 4, 6), ("을 정제해", 10, 0)])
    assert native._note_marks([ln]) == [{"label": "◆", "before": "‘빙정석’"}, {"label": "◆◆", "before": "을섞어‘철반석’"}]
    assert native._note_marks([_line([("◆ 빙정석", 10, 0)])]) == []


def test_a_mark_reference_links_to_the_note_with_the_same_mark():
    # ADR-082: the note's first line is read as a list item and its text as a footnote
    blocks = [_blk("p0-b1", "paragraph", 0, "‘빙정석’◆ 을 섞어 ‘철반석’◆◆ 을 정제해"),
              _blk("p0-b2", "list", 0, "◆ 빙정석"), _blk("p0-b3", "footnote", 0, "빙정석은 광물이다."),
              _blk("p0-b4", "list", 0, "◆◆ 철반석"), _blk("p0-b5", "footnote", 0, "철반석은 광석이다.")]
    for b in blocks[1:]:
        b["source_spans"][0]["bbox"] = [50, 600, 400, 620]
    ir = _ir(blocks)
    marks = [{"page_index": 0, "block_id": "p0-b1", "label": "◆", "before": "‘빙정석’"},
             {"page_index": 0, "block_id": "p0-b1", "label": "◆◆", "before": "‘철반석’"}]
    stats = notes.link(ir, marks)
    assert stats["footnote_refs_linked"] == 2 and stats["footnotes_found_by_reference"] == 2
    para, n1, n2 = ir["blocks"]
    assert [(r["offset"], r["length"], r["target_block_id"]) for r in para["content"]["note_refs"]] == [(5, 1, "p0-b2"), (17, 2, "p0-b4")]
    assert (n1["kind"], n1["content"]["text"]) == ("footnote", "◆ 빙정석 빙정석은 광물이다.")
    assert (n2["kind"], n2["content"]["text"]) == ("footnote", "◆◆ 철반석 철반석은 광석이다.")
    assert len(n1["source_spans"]) == 2 and n1["content"]["note_ref_id"]


def test_small_print_starting_with_a_symbol_is_no_note_without_a_reference():
    ir = _ir([_blk("p0-b1", "paragraph", 0, "판권 쪽."), _blk("p0-b2", "footnote", 0, "※ 이 책은 저작권법에 따라 보호를 받습니다.")])
    assert notes.link(ir, [])["small_print_not_footnotes"] == 1 and ir["blocks"][1]["kind"] == "paragraph"
