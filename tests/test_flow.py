"""Text that stays whole: lines joined with a space where the break is between words, a
bullet item's wrapped line in small type, a drawing placed as one object, a table over
two pages (ADR-129)."""
from __future__ import annotations

import io

from pubify import cleanup
from pubify.engines import native
from pubify.engines.native import Char, Line, extract


def _line(text, x, base, size=10.0, width=None):
    """A line starting at ``x``; ``width`` stretches it (a justified line), else each glyph is ``size`` wide."""
    step = (width / len(text)) if width else size
    chars = [Char(ch, (x + k * step, base, x + (k + 1) * step, base + size), x + k * step, base, size, "F", False)
             for k, ch in enumerate(text) if ch != " "]
    return Line(chars, text)


def test_lines_set_to_the_right_are_joined_with_spaces():
    """A part opener lists its chapters flush right: each line is an entry, not a wrapped line."""
    rows = ["패턴 1 이벤트 사이트", "패턴 2 기업 웹사이트", "패턴 3 성능을 중시한 인트라 웹", "패턴 4 가용성을 중시한 인트라 웹"]
    lines = [_line(t, 460 - 10 * len(t), 300 - 16 * k) for k, t in enumerate(rows)]
    assert native._text_of(lines) == " ".join(rows)


def test_full_lines_of_a_paragraph_still_join_inside_a_word():
    full = [_line("가나다라마바사아자차카타파하가나다라마바사", 50, 300, width=300), _line("아자차카타파하가나다라마바사아자차카타파하", 50, 284, width=300),
            _line("가나다라.", 50, 268)]
    assert " " not in native._text_of(full)


def test_text_running_round_a_picture_is_not_read_as_set_to_the_right():
    """Lines of two widths that all end at the margin: full lines, cut where they were full."""
    wide = [_line("가나다라마바사아자차카타파하가나다라마바사", 50, 300 - 16 * k, width=300) for k in range(3)]
    narrow = [_line("아자차카타파하가나다", 200, 252 - 16 * k, width=150) for k in range(6)]
    assert " " not in native._text_of(wide + narrow)


def test_a_short_title_line_over_its_text_is_a_word_boundary():
    lines = [_line("웹서버다중화", 74, 300), _line("로드밸런서로장애에대비하고부하가높아진경우", 74, 285)]
    assert native._text_of(lines) == "웹서버다중화 로드밸런서로장애에대비하고부하가높아진경우"
    # a line that begins with a particle goes on the word before it
    caption = [_line("폴리아미드수지에탄소섬유", 74, 300), _line("를 넣어 강화한 소재로 제작한 자전거 프레임", 74, 285)]
    assert native._text_of(caption).startswith("폴리아미드수지에탄소섬유를 넣어")


def test_a_heading_in_two_lines_set_to_the_right_gets_its_space():
    lines = [_line("다중화로가용성을확보하기", 415 - 19 * 12, 559, size=19.0), _line("서비스활용으로비용절감하기", 415 - 19 * 13, 540, size=19.0)]
    assert native._text_of(lines, heading=True) == "다중화로가용성을확보하기 서비스활용으로비용절감하기"
    assert " " not in native._text_of(lines)  # in running text a first line may be indented


def _korean_canvas():
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    buf = io.BytesIO()
    return canvas.Canvas(buf, pagesize=A4, invariant=1), buf


def _blocks(tmp_path, c, buf, name):
    c.showPage()
    c.save()
    pdf = tmp_path / name
    pdf.write_bytes(buf.getvalue())
    return extract(pdf)["ir"]["blocks"]


def test_the_wrapped_line_of_a_bullet_in_small_type_stays_in_its_item(tmp_path):
    """Small print under the last body line is read as a footnote; indented under a bullet
    of the same size it is the rest of that item."""
    c, buf = _korean_canvas()
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(12):
        c.drawString(60, 760 - 18 * k, f"최대 재시도 횟수를 설정하지 않은 생성과 검증의 루프를 설명하는 본문의 긴 줄 {k}번입니다.")
    c.setFont("HYSMyeongJo-Medium", 8.5)
    c.drawString(72, 500, "● 문제점: 같은 실패 메시지가 세 번 이상 반복되고 루프 앞뒤의 산출물이 실질적으로 같으며 토큰 사용량이 예산")
    c.drawString(79, 487, "을 넘는다.")
    c.drawString(72, 470, "● 해결 방법: 재시도를 두세 번으로 제한한다.")
    blocks = _blocks(tmp_path, c, buf, "bullets.pdf")
    items = [b["content"]["text"] for b in blocks if b["kind"] == "list"]
    assert any(t.startswith("● 문제점") and t.rstrip().endswith("예산을 넘는다.") for t in items), [b["content"].get("text") for b in blocks][-4:]
    assert not any(b["content"].get("text", "").startswith("을 넘는다") for b in blocks)


def test_a_drawing_placed_as_one_object_is_one_figure_with_its_labels(tmp_path):
    """Ovals and boxes that do not touch, drawn inside one form: one picture, and the
    labels set over it on the page go with it."""
    c, buf = _korean_canvas()
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(4):
        c.drawString(60, 780 - 18 * k, f"지금까지 살펴본 작업 흐름을 그림으로 그리면 다음과 같다는 본문의 긴 줄 {k}번입니다.")
    c.beginForm("flow")
    c.ellipse(150, 560, 250, 600)
    c.ellipse(330, 520, 450, 560)
    c.rect(150, 440, 100, 40)
    c.rect(330, 380, 120, 40)
    c.endForm()
    c.doForm("flow")
    c.setFont("HYSMyeongJo-Medium", 9)
    for x, y, t in ((170, 576, "미분류 우편"), (355, 536, "검증 전 견적서"), (185, 456, "검증"), (350, 396, "배송 및 청구")):
        c.drawString(x, y, t)
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(4):
        c.drawString(60, 330 - 18 * k, f"이 그림은 우리가 파악한 모든 것을 담지는 않는다는 본문의 긴 줄 {k}번입니다.")
    blocks = _blocks(tmp_path, c, buf, "placed.pdf")
    figures = [b for b in blocks if b["kind"] == "figure"]
    assert len(figures) == 1, [(b["kind"], b["source_spans"][0]["bbox"]) for b in blocks]
    x0, y0, x1, y1 = figures[0]["source_spans"][0]["bbox"]
    assert x0 <= 152 and x1 >= 448 and y1 - y0 >= 215  # all four shapes
    texts = " ".join(b["content"].get("text", "") for b in blocks if b["kind"] != "figure")
    assert "미분류 우편" not in texts and "배송 및 청구" not in texts  # the labels are in the picture
    assert "미분류 우편" in figures[0]["content"]["alt"]


def _boxed_chart(tmp_path, name, caption):
    from pubify import figures

    c, buf = _korean_canvas()
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(8):
        c.drawString(60, 780 - 18 * k, f"수용 역시 한 번으로 끝나는 결정이 아니라는 점을 설명하는 본문의 아주 긴 줄 {k}번입니다.")
    c.setFont("HYSMyeongJo-Medium", 9)
    for k, t in enumerate(("식별하고 평가한 위험", "남은 위험이 감내할 수준 안인가", "완화로 낮출 수 있는가", "회피한다")):
        c.rect(200, 560 - 50 * k, 200, 26)
        c.drawString(215, 569 - 50 * k, t)
    c.setFont("HYSMyeongJo-Medium", 10)
    c.drawString(60, 370, caption)
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(6):
        c.drawString(60, 330 - 18 * k, f"이 흐름에서 답하지 않는 것은 선택지에 없다는 설명이 이어지는 본문의 긴 줄 {k}번.")
    c.showPage()
    c.save()
    pdf = tmp_path / name
    pdf.write_bytes(buf.getvalue())
    ir = extract(pdf)["ir"]
    return ir, figures.boxed_over_captions(ir, pdf)


def test_boxes_of_words_over_a_figure_caption_are_the_figure(tmp_path):
    """A flow chart of framed lines came out as text; its caption says it is a figure."""
    ir, made = _boxed_chart(tmp_path, "chart.pdf", "그림 4-3 위험 대응을 정하는 흐름")
    figs = [b for b in ir["blocks"] if b["kind"] == "figure"]
    assert made == 1 and len(figs) == 1, [(b["kind"], b["content"].get("text", "")[:16]) for b in ir["blocks"]]
    assert "회피한다" in figs[0]["content"]["alt"] and "식별하고 평가한 위험" in figs[0]["content"]["alt"]
    assert not any("회피한다" in b["content"].get("text", "") for b in ir["blocks"])
    cap = next(b for b in ir["blocks"] if b["kind"] == "caption")
    assert cap["content"]["target_block_id"] == figs[0]["id"]
    assert ir["blocks"].index(figs[0]) == ir["blocks"].index(cap) - 1
    # without a figure caption the framed lines stay text
    ir, made = _boxed_chart(tmp_path, "nochart.pdf", "위험 대응을 정하는 흐름은 위와 같이 네 단계로 나뉜다고 정리할 수 있다.")
    assert made == 0 and any("회피한다" in b["content"].get("text", "") for b in ir["blocks"])


def test_a_band_behind_a_title_is_not_a_placed_drawing(tmp_path):
    c, buf = _korean_canvas()
    c.beginForm("band")
    for k in range(4):
        c.rect(40 + 130 * k, 700, 120, 90, stroke=0, fill=1)
    c.endForm()
    c.setFillColorRGB(0.9, 0.9, 0.95)
    c.doForm("band")
    c.setFillColorRGB(0, 0, 0)
    c.setFont("HYSMyeongJo-Medium", 22)
    c.drawString(60, 735, "설치 방법 세 가지")
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(12):
        c.drawString(60, 640 - 18 * k, f"자동화 도구의 실행 환경을 먼저 골라야 한다는 내용을 담은 본문의 긴 줄 {k}번입니다.")
    blocks = _blocks(tmp_path, c, buf, "band.pdf")
    assert any(b["kind"] == "heading" and "설치 방법" in b["content"]["text"] for b in blocks), [(b["kind"], b["content"].get("text", "")[:12]) for b in blocks]


def test_section_titles_listed_under_one_another_are_each_a_heading(tmp_path):
    """A chapter opener lists its sections in the type of a title: three titles, not a
    title and a paragraph of the rest run together."""
    c, buf = _korean_canvas()
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(4):
        c.drawString(60, 780 - 18 * k, f"이 장에서는 고객 지원을 자동화 팀으로 구축하는 방법을 다룬다는 본문의 긴 줄 {k}번.")
    c.setFont("HYSMyeongJo-Medium", 12.4)
    for k, t in enumerate(("3.1 고객 지원 업무의 자동화 구조", "3.2 실습: 고객 지원 팀 만들기", "3.3 자료: 대화형 모델로 고객 문의에 자동으로 답하는 챗봇 만들기")):
        c.drawString(64, 680 - 22 * k, t)
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(10):
        c.drawString(60, 560 - 18 * k, f"고객 지원은 반복이 많은 업무라는 설명이 이어지는 본문의 긴 줄 {k}번입니다.")
    blocks = _blocks(tmp_path, c, buf, "sections.pdf")
    heads = [b["content"]["text"] for b in blocks if b["kind"] == "heading"]
    assert [h[:3] for h in heads] == ["3.1", "3.2", "3.3"], [(b["kind"], b["content"].get("text", "")[:20]) for b in blocks]


def _table(bid, page, rows, header=True, x0=70.0, x1=460.0):
    cells = [{"row": r, "col": c, "text": t, "is_header": header and r == 0} for r, row in enumerate(rows) for c, t in enumerate(row)]
    return {"id": bid, "kind": "table", "source_spans": [{"page_index": page, "bbox": [x0, 500.0, x1, 620.0], "order": 0}],
            "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
            "provenance": {"engine": "native", "engine_version": "t", "transforms": ["ruled_grid"]},
            "content": {"n_rows": len(rows), "n_cols": len(rows[0]), "cells": cells, "crop_asset_id": f"{bid}-crop", "has_merged_cells": False}}


def _other(bid, kind, page, text):
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": page, "bbox": [70.0, 640.0, 460.0, 650.0], "order": 0}],
            "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
            "provenance": {"engine": "native", "engine_version": "t", "transforms": []}, "content": {"text": text}}


def test_a_table_that_goes_on_over_the_page_is_one_table():
    a = _table("p31-b7", 31, [["역량 축", "핵심 질문"], ["기술", "무엇을 지키는가"]])
    b = _table("p32-b1", 32, [["법·규제", "책임은 어디까지인가"], ["경영", "얼마를 쓸 것인가"]], x0=50.0, x1=440.0)  # the facing page
    ir = {"blocks": [a, _other("p31-b8", "page_artifact", 31, "31"), b, _other("p32-b2", "paragraph", 32, "본문")]}
    assert cleanup.join_tables_across_pages(ir) == 1
    assert [x["id"] for x in ir["blocks"]] == ["p31-b7", "p31-b8", "p32-b2"]
    c = a["content"]
    assert c["n_rows"] == 4 and [x["text"] for x in c["cells"] if x["col"] == 0] == ["역량 축", "기술", "법·규제", "경영"]
    assert [x["is_header"] for x in c["cells"] if x["col"] == 0] == [True, False, False, False]  # the second part's first row is a row
    assert [s["page_index"] for s in a["source_spans"]] == [31, 32] and "joined_across_pages" in a["provenance"]["transforms"]


def test_a_repeated_header_is_dropped_and_other_tables_stay_apart():
    a = _table("p1-b1", 1, [["이름", "설명"], ["가", "나"]])
    b = _table("p2-b1", 2, [["이름", "설명"], ["다", "라"]])
    ir = {"blocks": [a, b]}
    assert cleanup.join_tables_across_pages(ir) == 1
    assert [x["text"] for x in a["content"]["cells"] if x["col"] == 0] == ["이름", "가", "다"]
    # text between the two, another number of columns, or the next record of a form: not joined
    for second, between in ((_table("p2-b1", 2, [["다", "라"]]), [_other("p2-b0", "paragraph", 2, "표 2는 다음과 같다.")]),
                            (_table("p2-b1", 2, [["다", "라", "마"]]), []),
                            (_table("p2-b1", 2, [["이름", "다른 사람"], ["체격", "크다"]], header=False), [])):
        first = _table("p1-b1", 1, [["이름", "한 사람"], ["체격", "작다"]], header=False)
        ir = {"blocks": [first, *between, second]}
        assert cleanup.join_tables_across_pages(ir) == 0 and len(ir["blocks"]) == 2 + len(between)


def _page_with_a_title_line(tmp_path, name, face):
    c, buf = _korean_canvas()
    body = "본문은 이렇게 한 줄을 가득 채우는 긴 문장으로 이어지고 다음 줄에서도 같은 글꼴로 계속 이어집니다 끝"
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(6):
        c.drawString(60, 760 - 18 * k, body)
    c.setFont(face, 11)
    c.drawString(60, 760 - 18 * 5 - 40, "Identifying Binary Files")
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(6):
        c.drawString(60, 760 - 18 * 5 - 58 - 18 * k, body)
    return _blocks(tmp_path, c, buf, name)


def test_a_short_line_in_a_face_of_its_own_set_apart_over_its_text_is_a_heading(tmp_path):
    """A sub-heading in body size is told by its face and the space over it: 24 letters in
    bold, more space above than below, the text under it in the body face."""
    blocks = _page_with_a_title_line(tmp_path, "subhead.pdf", "Helvetica-Bold")
    assert [b["content"]["text"] for b in blocks if b["kind"] == "heading"] == ["Identifying Binary Files"]
    assert sum(b["kind"] == "paragraph" for b in blocks) == 2


def test_the_same_line_in_the_body_face_stays_text(tmp_path):
    blocks = _page_with_a_title_line(tmp_path, "nosubhead.pdf", "HYSMyeongJo-Medium")
    assert not any(b["kind"] == "heading" for b in blocks), [(b["kind"], b["content"].get("text", "")[:20]) for b in blocks]


def test_a_list_item_of_the_second_level_is_written_set_in():
    """The engine marks the description under a bullet label with a level; the book shows it."""
    from pubify.publish import xhtml
    from pubify.publish import profile

    items = [_other("p0-b1", "list", 0, "● Temperature: Deterministic"), _other("p0-b2", "list", 0, "- 일관된 답변을 원할 때 선택")]
    items[1]["content"]["level"] = 1
    ir = {"blocks": items, "pages": [{"page_index": 0, "canonical_width": 595.0, "canonical_height": 842.0}], "reading_order": ["p0-b1", "p0-b2"]}
    html = xhtml.render(ir, None, cropper=object()).body
    assert 'class="sub1"' in html and html.count("<li") == 2
    assert "li.sub1" in profile.css()


def test_full_lines_get_a_space_where_no_word_can_go_on():
    """A text layer that marks no line end leaves a Korean paragraph without its spaces. Some
    places are certain all the same: after a full stop or a comma, before an opening quotation
    mark, and where a figure or a Latin word starts or ends -- but not before its particle."""
    def para(*rows):
        return native._text_of([_line(t, 50, 300 - 16 * k, width=300) for k, t in enumerate(rows)])

    assert para("가나다라 마바사 등장했다.", "컴퓨터는 가나다 이메일,", "문서로 가나다") == "가나다라 마바사 등장했다. 컴퓨터는 가나다 이메일, 문서로 가나다"
    assert para("가나다라 마바사 같이", "‘네트워크’를 가나다 따라서", "4개의 가나다라 마바사 Support", "플랜은 가나다 AWS", "에서 가나다") == \
        "가나다라 마바사 같이 ‘네트워크’를 가나다 따라서 4개의 가나다라 마바사 Support 플랜은 가나다 AWS에서 가나다"
    assert para("가나다라 마바사 기업에", "일임한다") == "가나다라 마바사 기업에일임한다"  # between Hangul only a reader knows


def test_a_text_layer_that_marks_its_line_ends_is_taken_at_its_word():
    lines = [_line("가나다라 마바사 소프트웨어 ", 50, 300, width=300), _line("가나다 프로그램", 50, 284, width=300), _line("3개를 쓴다", 50, 268, width=300)]
    assert native._text_of(lines) == "가나다라 마바사 소프트웨어 가나다 프로그램3개를 쓴다"


def test_a_table_set_tightly_keeps_the_spaces_of_its_text_layer():
    """Cell text is put together from the characters in the cell. The gap between two words
    of a tightly set table is narrower than the gap a space is read from, so the spaces the
    text layer has count too -- and a line end it does not mark is inside a word."""
    def row(text, x, base, step=6.0, size=10.0):
        chars = [Char(ch, (x + k * step, base, x + k * step + 5.5, base + size), x + k * step, base, size, "F", False)
                 for k, ch in enumerate(text.replace(" ", ""))]
        return Line(chars, text)

    lines = [row("NIST CSF 가나 다라 ", 10, 100), row("쓰", 10, 80), row("레기 위의 ", 10, 60), row("모델", 10, 40)]
    spaced, ends = native._layer_spaces(lines)
    marks = [("" if id(c) not in spaced else "_") + ("" if id(c) not in ends else "$") for ln in lines for c in ln.chars]
    assert "".join(c.ch + m for ln in lines for c, m in zip(ln.chars, [marks.pop(0) for _ in ln.chars])) == \
        "NIST_CSF_가나_다라_$쓰$레기_위의_$모델$"
    mismatched = Line(lines[0].chars[:3], "NIST CSF")  # the text is not these characters: it says nothing
    assert native._layer_spaces([mismatched]) == (set(), set())


def test_words_that_run_across_the_columns_of_a_grid_are_counted():
    """The boxes of a diagram make a grid of rules, and so do the axes of a graph. Its
    labels are not set in cells: a word runs from one column into the next where no rule
    is drawn. A word of a table is cut by a rule only where the rule is (a tight cell),
    and a word after a space is another word."""
    def row(text, x, base, step=6.0, size=10.0):
        chars = [Char(ch, (x + k * step, base, x + k * step + 5.5, base + size), x + k * step, base, size, "F", False)
                 for k, ch in enumerate(text.replace(" ", ""))]
        return Line(chars, text)

    cols = [0.0, 30.0, 100.0]
    label, second = row("인프라스트럭처", 10, 100), row("Security", 12, 60)
    spaced, _ = native._layer_spaces([label, second])
    assert native._words_across([label, second], cols, [], spaced) == 2
    # a rule between the characters there: the column edge of a table, not of a drawing
    assert native._words_across([label, second], cols, [(29.5, 50.0, 30.5, 120.0)], spaced) == 0
    # ... and a rule elsewhere on the page does not count for this line
    assert native._words_across([label, second], cols, [(29.5, 0.0, 30.5, 55.0)], spaced) == 2
    # two words either side of the edge, each in its cell
    cells = row("가나 다라마 ", 10, 100)
    spaced, _ = native._layer_spaces([cells])
    assert native._words_across([cells], [0.0, 21.0, 100.0], [], spaced) == 0


def test_the_pieces_of_one_drawing_are_put_together():
    """A drawing grouped as two (its halves, or two panels side by side), the icon beside it
    and the label set over its edge are one figure. A caption is no label, drawings with a
    caption each stay apart, and so do drawings with running text between them."""
    ref, pw = 10.0, 500.0

    def join(figs, lines, clusters=(), shapes=None):
        merged = [[bx, "vector", [bx]] for bx in figs]
        native._join_figure_pieces(merged, list(clusters), shapes or {}, lines, lines, ref, pw, [])
        return sorted(tuple(round(v) for v in m[0]) for m in merged)

    upper, lower = (110.0, 250.0, 430.0, 345.0), (80.0, 150.0, 430.0, 236.0)
    assert join([upper, lower], []) == [(80, 150, 430, 345)]
    # running text between them
    far = (80.0, 215.0, 430.0, 236.0)
    assert len(join([upper, far], [_line("본문의 한 줄이 두 그림 사이에 있다", 100, 238)])) == 2
    # two panels side by side, a label between them; each with a caption of its own stays
    left, right = (100.0, 480.0, 220.0, 635.0), (310.0, 510.0, 420.0, 635.0)
    between = _line("로컬에 저장", 235, 560, size=8.0)
    assert join([left, right], [between]) == [(100, 480, 420, 635)]
    caps = [_line("그림 1-1 왼쪽", 120, 462, size=8.0), _line("그림 1-2 오른쪽", 330, 492, size=8.0)]
    assert len(join([left, right], caps)) == 2
    # an icon beside the drawing, and a label over its top edge; the caption under it is left
    icon = (76.0, 280.0, 97.0, 314.0)
    label, caption = _line("발송지", 128, 346, size=8.0), _line("그림 4-25 시스템", 200, 232, size=8.0)
    assert join([upper], [label, caption], clusters=[(icon, 21)], shapes={icon: 21}) == [(76, 250, 430, 354)]
    assert join([upper], [_line("그림 구조도", 200, 236, size=8.0)]) == [(110, 250, 430, 345)]
    # the titles of two panels read as one line, each on its band over the drawing: the line is
    # measured label by label, and the bands come with it
    def title(x):
        return [Char(ch, (x + 8 * k, 352, x + 8 * k + 8, 360), x + 8 * k, 352, 8.0, "F", False) for k, ch in enumerate("확장사고없음")]

    titles = Line(title(130) + title(330), "확장사고없음 확장사고없음")
    bands = [(110.0, 349.0, 260.0, 364.0), (290.0, 349.0, 430.0, 364.0)]
    assert join([upper], [titles], clusters=[(bx, 1) for bx in bands], shapes={bx: 1 for bx in bands}) == [(110, 250, 430, 364)]
    assert native._label_pieces(titles) == [(130, 178, 6), (330, 378, 6)]


def test_labels_in_the_size_of_the_text_and_pieces_under_a_drawing_join_it():
    """A drawing's labels may be set in the size of the text, in a face of their own: a few
    words in that face beside the drawing are its labels, not paragraphs (ADR-149). A piece
    close under the drawing is its other half, an arrow that leaves it downwards comes with
    it, and a screenshot with leader lines drawn over it has its labels at the end of them."""
    ref, pw = 10.0, 500.0

    def faced(text, x, base, font, size=10.0):
        ln = _line(text, x, base, size=size)
        return Line([Char(c.ch, c.box, c.ox, c.oy, c.size, font, c.fixed) for c in ln.chars], text)

    def join(box, lines, origin="vector", clusters=(), body_font="Body"):
        merged = [[box, origin, [box]]]
        native._join_figure_pieces(merged, [(bx, n) for bx, n in clusters], {bx: n for bx, n in clusters}, lines, lines, ref, pw, [], body_font)
        return tuple(round(v) for v in merged[0][0])

    box = (100.0, 500.0, 250.0, 600.0)
    beside = faced("메시지 큐", 252, 540, "Label")
    assert join(box, [beside]) == (100, 500, 302, 600)
    # in the face of the text it is text, and so it is where the page's face is not known
    assert join(box, [faced("메시지 큐", 252, 540, "Body")]) == (100, 500, 250, 600)
    assert join(box, [beside], body_font=None) == (100, 500, 250, 600)
    # under the drawing a few words in another face are a heading or an item, not a label
    assert join(box, [faced("프론트엔드", 150, 486, "Label")]) == (100, 500, 250, 600)
    # a label that starts in the drawing and runs out of it is shown whole
    assert join(box, [faced("메시지 서버", 200, 540, "Label")]) == (100, 500, 260, 600)
    # an arrow that leaves the drawing downwards, the half it points at, and the title between them
    arrow, half = (255.0, 487.0, 280.0, 520.0), (180.0, 450.0, 300.0, 474.0)
    title = faced("감싼 함수", 200, 476, "Label")
    assert join(box, [title], clusters=[(arrow, 5), (half, 40)]) == (100, 450, 300, 600)
    assert join(box, [title], clusters=[(half, 40)]) == (100, 500, 250, 600)  # without the arrow it is too far under it
    near = (180.0, 460.0, 300.0, 484.0)
    assert join(box, [], clusters=[(near, 40)]) == (100, 460, 300, 600)
    assert join(box, [_line("본문의 한 줄이 그림과 조각 사이에 있다", 120, 487)], clusters=[(near, 40)]) == (100, 500, 250, 600)
    # small labels beside a screenshot with lines drawn over it; under it they are left
    small = _line("옵션 추가", 253, 540, size=8.0)
    assert join(box, [small], origin="mixed") == (100, 500, 293, 600)
    assert join(box, [small], origin="raster") == (100, 500, 250, 600)
    assert join(box, [_line("옵션 추가", 150, 490, size=8.0)], origin="mixed") == (100, 500, 250, 600)


def test_a_note_beside_what_is_drawn_in_a_panel_is_not_text_under_the_picture(tmp_path):
    """Lines in the foot of a framed drawing are text set under a picture where they run
    across it or stand alone there. Beside something drawn in the same panel they are a note
    of the drawing, and it is not cut above them (ADR-149)."""
    def page(name, drawn):
        c, buf = _korean_canvas()
        c.setFont("HYSMyeongJo-Medium", 11)
        for k in range(4):
            c.drawString(60, 780 - 18 * k, f"강함에는 두 가지가 있다는 것을 그림으로 그리면 다음과 같다는 본문 {k}번입니다.")
        for x in (100, 300):
            c.rect(x, 536, 180, 144)
            c.rect(x + 40, 655, 100, 18, fill=1)
            c.line(x + 90, 580, x + 90, 536)
        c.rect(100, 380, 380, 150)
        c.setFont("HYSMyeongJo-Medium", 8)
        for k, text in enumerate(("다른 장소로 이동하여도 절", "대적 강함은 빛을 잃지 않지", "만 상대적 강함은 다른 것과", "섞이면 존재감을 잃는다.")):
            c.drawString(110, 460 - 12 * k, text)
        if drawn:
            c.setFillColorRGB(0.0, 0.6, 1.0)
            c.circle(380, 445, 32, stroke=0, fill=1)
        return _blocks(tmp_path, c, buf, name)

    def figure(blocks):
        (fig,) = [b for b in blocks if b["kind"] == "figure"]
        return fig, [b["content"]["text"] for b in blocks if b["kind"] != "figure" and "강함은" in b["content"].get("text", "") and "본문" not in b["content"]["text"]]

    fig, loose = figure(page("note.pdf", drawn=True))
    assert fig["source_spans"][0]["bbox"][3] >= 458 and not loose
    assert "존재감을 잃는다" in fig["content"]["alt"]
    fig, loose = figure(page("under.pdf", drawn=False))
    assert fig["source_spans"][0]["bbox"][3] <= 380 and loose


def test_two_drawings_joined_side_by_side_are_shown_as_panels(tmp_path):
    """Two diagrams standing apart side by side under one caption are one figure. It keeps
    where they were joined, and the book shows a picture for each: in a row on a wide
    screen, one over the other on a phone, where the whole would be too small to read."""
    import re
    import zipfile

    from pubify.convert import convert

    c, buf = _korean_canvas()
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(4):
        c.drawString(60, 780 - 18 * k, f"두 방식의 차이를 그림으로 그리면 다음과 같다는 본문의 긴 줄 {k}번입니다.")
    for x in (100, 320):  # the same diagram twice, 80 pt apart
        for dx, dy in ((0, 0), (90, 0), (0, 110), (90, 110), (45, 55)):
            c.rect(x + dx, 520 + dy, 50, 30)
            c.line(x + dx + 25, 535 + dy, x + 70, 590)
    c.setFont("HYSMyeongJo-Medium", 8)
    c.drawString(110, 530, "메일 서버")
    c.drawString(330, 530, "메일 서버")
    c.drawString(225, 500, "그림 1-1 두 방식의 차이")
    c.setFont("HYSMyeongJo-Medium", 11)
    for k in range(4):
        c.drawString(60, 460 - 18 * k, f"이 그림은 두 방식이 어떻게 다른지 보여 준다는 본문의 긴 줄 {k}번입니다.")
    blocks = _blocks(tmp_path, c, buf, "panels.pdf")
    figures = [b for b in blocks if b["kind"] == "figure"]
    assert len(figures) == 1, [(b["kind"], b["source_spans"][0]["bbox"]) for b in blocks]
    x0, _, x1, _ = figures[0]["source_spans"][0]["bbox"]
    assert x0 <= 102 and x1 >= 458
    (cut,) = figures[0]["content"]["split_x"]
    assert 240 < cut < 320  # in the gap between the two
    out = tmp_path / "out"
    convert(tmp_path / "panels.pdf", out, epubcheck=False, tables="native")
    with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
        html = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
        fig = re.search(r'<figure[^>]*class="panels".*?</figure>', html, re.S).group(0)
        names = re.findall(r'<img src="([^"]+)"', fig)
        assert len(names) == 2 and "figcaption" in fig
        assert all(any(n.endswith(name) for n in z.namelist()) for name in names)
        css = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".css"))
        assert "figure.panels img" in css


def test_the_caption_said_again_over_the_second_part_goes_with_the_join():
    """"표 13.1 ... (표 계속)" over the part on the next page is no caption of another table:
    the two parts are one table under the first caption (ADR-144)."""
    a = _table("p1-b2", 1, [["유형", "목적"], ["가이드", "안내"]])
    b = _table("p2-b2", 2, [["회의록", "기록"], ["보고서", "공유"]], header=False)
    ir = {"blocks": [_other("p1-b1", "caption", 1, "표 13.1 문서 유형별 목적"), a,
                     _other("p2-b1", "caption", 2, "표 13.1 문서 유형별 목적(표 계속)"), b]}
    assert cleanup.join_tables_across_pages(ir) == 1
    assert [x["id"] for x in ir["blocks"]] == ["p1-b1", "p1-b2"] and a["content"]["n_rows"] == 4
    # another table's caption stays, and so do the two tables
    a = _table("p1-b2", 1, [["유형", "목적"], ["가이드", "안내"]])
    b = _table("p2-b2", 2, [["회의록", "기록"], ["보고서", "공유"]], header=False)
    ir = {"blocks": [a, _other("p2-b1", "caption", 2, "표 13.2 회의 문서"), b]}
    assert cleanup.join_tables_across_pages(ir) == 0 and len(ir["blocks"]) == 3


def test_the_file_named_between_a_caption_and_its_listing_goes_with_the_caption():
    """"File  part5/main.tf" on a line of its own at the right, between the caption and the
    listing, is part of the caption; a sentence there is not (ADR-146)."""
    def cap():
        c = _other("p1-b1", "caption", 1, "코드 15-6 제공하지 않는 API를 호출하는 예시")
        c["source_spans"][0]["bbox"] = [57.0, 278.0, 342.0, 286.0]
        c["content"]["target_block_id"] = "p1-b3"
        return c

    def mid(text, x0):
        m = _other("p1-b2", "paragraph", 1, text)
        m["source_spans"][0]["bbox"] = [x0, 290.0, 454.0, 298.0]
        return m

    code = dict(_other("p1-b3", "code", 1, ""), kind="code")
    ir = {"blocks": [cap(), mid("File  part5/chapter15/main.tf", 262.0), code]}
    assert cleanup.caption_tags(ir) == 1
    assert [b["id"] for b in ir["blocks"]] == ["p1-b1", "p1-b3"]
    assert ir["blocks"][0]["content"]["text"] == "코드 15-6 제공하지 않는 API를 호출하는 예시  File  part5/chapter15/main.tf"
    for text, x0 in (("다음 코드는 그 예시다.", 262.0), ("File  part5/chapter15/main.tf", 57.0)):
        ir = {"blocks": [cap(), mid(text, x0), code]}
        assert cleanup.caption_tags(ir) == 0 and len(ir["blocks"]) == 3


def test_line_numbers_that_go_on_say_the_listing_does():
    from pubify.cleanup import _numbers_go_on

    def part(observed, numbers):
        return {"content": {"observed_text": observed, "annotations": [{"kind": "line_number", "text": n, "line": 0} for n in numbers]}}

    first = part("7: a\n8: }\n", ["7:", "8:"])
    assert _numbers_go_on(first, part("9: # next\n10: b\n", ["9:", "10:"]))
    assert not _numbers_go_on(first, part("1: # another listing\n", ["1:"]))
    assert _numbers_go_on(first, part("the rest of line 8\n9: b\n", ["9:"]))
    assert not _numbers_go_on(part("a\n", []), part("9: b\n", ["9:"]))
