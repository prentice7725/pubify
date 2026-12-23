"""Scanned pages read by OCR (FR-023, ADR-086). The reader itself (RapidOCR) is an
optional extra, so these tests stand in for it; what they check is what is made of
its lines."""
from __future__ import annotations

import json

import pytest
from PIL import Image, ImageDraw

from pubify import schemas
from pubify.convert import convert
from pubify.engines import native, ocr


def _items(text, width=10.0, gaps=None, x=50.0):
    """(character, left, right) for the characters of ``text``; ``gaps`` maps the index
    of a character to the white before it, in character widths."""
    out = []
    for k, ch in enumerate(text):
        x += (gaps or {}).get(k, 0.0) * width
        out.append((ch, x, x + width))
        x += width
    return out


def test_a_space_the_model_saw_is_kept():
    ln = ocr.line_from(_items("가나다라"), "가나 다라", 110.0, 100.0)
    assert ln.raw == "가나 다라" and [c.space_before for c in ln.chars] == [False, False, True, False]


def test_a_wide_gap_between_hangul_is_a_space_the_model_missed():
    ln = ocr.line_from(_items("가나다라마", gaps={2: 0.5, 4: 0.3}), "가나다라마", 110.0, 100.0)
    assert ln.raw == "가나 다라마"  # 0.5 of a character is a space, 0.3 is not


def test_a_space_follows_a_full_stop_or_comma_before_hangul():
    assert ocr.line_from(_items("했다.그리고,다시"), "했다.그리고,다시", 110.0, 100.0).raw == "했다. 그리고, 다시"
    assert ocr.line_from(_items("3.14배"), "3.14배", 110.0, 100.0).raw == "3.14배"  # not inside a number


def test_latin_text_keeps_the_models_spaces_only():
    ln = ocr.line_from(_items("fmtPrintln", gaps={3: 0.5}), "fmt Println", 110.0, 100.0)
    assert ln.raw == "fmt Println"
    assert ocr.line_from(_items("fmtPrintln", gaps={3: 0.5}), "fmtPrintln", 110.0, 100.0).raw == "fmtPrintln"


def test_hangul_next_to_latin_takes_a_smaller_gap():
    assert ocr.line_from(_items("서버API를", gaps={2: 0.25}), "서버API를", 110.0, 100.0).raw.startswith("서버 API")


def test_a_line_ending_in_a_particle_ends_a_word():
    assert ocr.line_from(_items("책상 위에 사과를".replace(" ", "")), "책상위에사과를", 110.0, 100.0).raw.endswith("를 ")
    assert not ocr.line_from(_items("소프트웨"), "소프트웨", 110.0, 100.0).raw.endswith(" ")
    a = ocr.line_from(_items("우리는"), "우리는", 110.0, 100.0)
    b = ocr.line_from(_items("걷는다"), "걷는다", 96.0, 86.0)
    assert native._text_of([a, b]) == "우리는 걷는다"


def test_every_character_of_a_line_has_the_lines_size_and_baseline():
    ln = ocr.line_from(_items("가나다"), "가나다", 110.0, 100.0)
    assert {round(c.size, 3) for c in ln.chars} == {7.8} and {round(c.oy, 3) for c in ln.chars} == {102.0}
    assert round(ocr.line_from(_items("가나다"), "가나다", 113.0, 100.0, height=10.0).size, 3) == 7.8  # the page's usual height


def test_ink_beside_the_text_is_a_picture():
    np = pytest.importorskip("numpy")
    gray = np.full((800, 600), 255, dtype=np.uint8)
    gray[100:300, 150:450] = 90          # a photo
    gray[400:412, 100:500] = 0           # a line of text
    gray[500:502, 100:500] = 0           # a rule: too thin for a picture
    boxes = ocr.picture_boxes(gray, [[(100, 400), (500, 400), (500, 412), (100, 412)]])
    assert len(boxes) == 1
    left, top, right, bottom = boxes[0]
    assert left <= 150 and top <= 100 and right >= 450 and bottom >= 300 and bottom < 400


def test_a_band_along_the_head_of_the_page_is_not_a_picture():
    # ADR-090: the dress of a page (a coloured strip with the chapter's name) is not a picture on it
    np = pytest.importorskip("numpy")
    gray = np.full((800, 600), 255, dtype=np.uint8)
    gray[0:60, 0:600] = 90               # a strip across the head
    gray[300:500, 150:450] = 90          # a photo
    boxes = ocr.picture_boxes(gray, [])
    assert len(boxes) == 1 and boxes[0][1] >= 250


def test_the_pieces_of_a_diagram_are_one_picture():
    # ADR-090: the labels went out with the text and left the drawing in pieces
    np = pytest.importorskip("numpy")
    gray = np.full((800, 600), 255, dtype=np.uint8)
    gray[200:320, 60:270] = 90           # two boxes side by side, a label's width apart
    gray[200:320, 310:540] = 90
    gray[600:720, 60:270] = 90           # far below: a picture of its own
    boxes = sorted(ocr.picture_boxes(gray, []), key=lambda b: b[1])
    assert len(boxes) == 2
    assert boxes[0][0] <= 60 and boxes[0][2] >= 540 and boxes[1][1] >= 580


def test_a_few_words_of_speech_are_a_line_of_the_usual_size():
    # ADR-090: the quotation marks make the box of the line a third taller
    assert ocr._spoken("“북 쪽?”") and ocr._spoken('"어떤?') and ocr._spoken("같 아.\"")
    assert not ocr._spoken("제1장") and not ocr._spoken("“이렇게 긴 말은 글자 폭으로 잰다”") and not ocr._spoken("")


def _read(text, top, x=50.0, height=12.0, width=6.0):
    return ocr.line_from(_items(text.replace(" ", ""), width=width, x=x), text, top, top - height)


def test_lines_without_the_books_script_and_with_program_signs_are_a_listing():
    # ADR-091: a picture of a page does not say which face a line is set in
    lines = [_read("이 문단은 시험을 위해 지어낸 글이다", 700, width=9.0),
             _read("func main() {", 660), _read("x := 10", 645, x=70.0), _read("// 값을 찍는다", 645, x=160.0),
             _read('fmt.Println("값", x)', 630, x=70.0), _read("}", 615),
             _read("Kubernetes Horizontal Pod Autoscaler", 560),  # a line of a sentence: no signs
             _read("그리고 본문이 이어진다", 545, width=9.0)]
    out = ocr.mark_code(lines)
    code = [ln for ln in out if ln.chars[0].fixed]
    assert len(code) == 4
    assert "// 값을 찍는다" in code[1].raw and code[1].raw.startswith("x := 10  ")  # one row, the gap kept
    assert all(c.fixed for ln in code for c in ln.chars)
    assert not any(c.fixed for ln in out if ln not in code for c in ln.chars) and len(out) == 7


def test_one_line_with_signs_among_sentences_is_not_a_listing():
    lines = [_read("이 문단은 시험을 위해 지어낸 글이다", 700, width=9.0), _read("(a)", 685), _read("https://example.com/a_b?c=d", 670),
             _read("example.com/2024/10/21/a_b_c/, 2024.10.21", 655), _read("그 사이의 글이다", 640, width=9.0), _read("(evasion attack)", 625),
             _read("이어지는 글이다", 610, width=9.0), _read("Compliance):", 595), _read("또 이어지는 글이다", 580, width=9.0),
             _read("그리고 본문이 이어진다", 565, width=9.0)]
    assert not any(c.fixed for ln in ocr.mark_code(lines) for c in ln.chars)


def test_speech_in_quotation_marks_and_numbers_are_not_a_listing():
    # ADR-091: a novel read by OCR came out with 276 listings of its dialogue
    lines = [_read("그는 고개를 들고 말했다", 700, width=9.0), _read("“흠, 이건 무엇인가?”", 685, width=9.0), _read('"아아, 그건 보리입니다."', 670, width=9.0),
             _read("“……?!”", 655), _read("1,200 3,400 5,600", 640), _read("7,800 9,100 2,300", 625), _read("그리고 본문이 이어진다", 610, width=9.0)]
    assert not any(c.fixed for ln in ocr.mark_code(lines) for c in ln.chars)


def test_a_mark_and_its_line_read_as_two_pieces_are_one_line():
    # ADR-091: the number of a footnote, read apart from its text and a little lower
    mark = ocr.line_from(_items("5", width=5.0, x=50.0), "5", 109.0, 101.0)
    text = _read("각주의 글은 번호 바로 옆에서 시작한다", 111.0, x=60.0, width=9.0)
    far = _read("다른 단의 글", 111.0, x=500.0, width=9.0)
    above = _read("본문의 마지막 줄이다", 200.0, width=9.0)
    out = ocr.join_pieces([text, far, mark, above])
    assert [ln.text for ln in out] == ["본문의 마지막 줄이다", "5 각주의 글은 번호 바로 옆에서 시작한다", "다른 단의 글"]
    assert len({c.size for c in out[1].chars}) == 1


def test_a_long_thin_run_of_ink_is_a_rule_and_a_dotted_one_down_the_page_too():
    # ADR-097: a scan has no drawn paths; the grid of a table is ink like its text
    np = pytest.importorskip("numpy")
    gray = np.full((400, 600), 255, dtype=np.uint8)
    gray[50:52, 100:500] = 0             # across
    gray[50:152, 100:102] = 0            # down
    gray[60:150:3, 300] = 150            # a dotted rule down, grey
    gray[200:260, 200:300] = 0           # a blob: too thick
    gray[320, 100:130] = 0               # a dash: too short
    for k in range(300):                 # a rule of a scan that lies a little askew
        gray[350 + k // 100, 100 + k] = 0
    h, v = ocr.rules(gray, 2.0)
    assert sorted(h) == [(100, 50, 500, 52), (100, 350, 400, 353)]
    assert sorted((b[0], b[1] // 10, b[3] // 10) for b in v) == [(100, 5, 15), (300, 6, 15)]


def test_a_tint_or_a_band_is_a_filled_box_whatever_is_written_on_it():
    # ADR-097: the head row of a table, the tint behind a column or a listing
    np = pytest.importorskip("numpy")
    gray = np.full((600, 800), 255, dtype=np.uint8)
    gray[100:160, 100:500] = 240         # a tint ...
    gray[120:140, 130:400:7] = 30        # ... with text on it
    gray[158:160, 100:700] = 235         # ... and a faint rule along its foot that runs on
    gray[300:340, 100:500] = 90          # a dark band ...
    gray[310:330, 200:400:9] = 255       # ... with white text
    gray[450:453, 100:500] = 0           # a rule is not a fill
    boxes = sorted(ocr.fills(gray, 2.0), key=lambda b: b[1])
    assert len(boxes) == 2
    assert [abs(a - b) <= 4 for a, b in zip(boxes[0], (100, 100, 500, 160))] == [True] * 4
    assert [abs(a - b) <= 4 for a, b in zip(boxes[1], (100, 300, 500, 340))] == [True] * 4


def _rule(y, left=45.0, right=545.0):
    return (left, y - 0.3, right, y + 0.3)


def test_lines_close_between_two_rules_are_a_listing_and_text_between_two_boxes_is_not():
    # ADR-097: the output of a program in the book's language reads like the book; the box tells it
    box = [_read("안녕하세요", 688), _read("합계는 30입니다", 673)]
    prose = [_read("상자 아래의 본문은 줄에서 한 줄 넘게 떨어져 있다", 640, width=9.0), _read("그리고 다음 상자의 줄 앞에서 끝난다", 625, width=9.0)]
    rows = [_read("이름과 나이", 580), _read("철수와 영희", 562)]
    h = [_rule(692), _rule(657), _rule(600), _rule(584), _rule(566), _rule(548)]
    closed, loose, cut = ocr.listing_boxes(box + prose + rows, h)
    assert len(closed) == 1 and closed[0][1] < 673 - 12 and closed[0][3] > 688  # not the text, not the rows of the table
    out = ocr.mark_code(box + prose + rows, closed, loose, cut)
    assert [ln.text for ln in out if ln.chars[0].fixed] == ["안녕하세요", "합계는 30입니다"]


def test_a_note_set_between_two_rules_is_not_a_listing():
    # its lines fill the measure
    note = [_read("알아 두기 상자의 글은 단을 가득 채우는 줄로 이루어져 있고 마지막 줄만", 688, x=47.0, width=16.0), _read("짧게 끝난다", 673, x=47.0, width=16.0)]
    assert ocr.listing_boxes(note, [_rule(692), _rule(657)])[0] == []


def test_a_title_or_a_table_between_two_rules_is_not_taken_for_a_listing_by_its_box_alone():
    # a guide without one line of code came out with 116 listings: section titles and tables ruled over and under
    body = [_read("본문은 줄에서 떨어진 곳에 있고 여러 줄로 이어진다", 600 - 15 * k, width=9.0) for k in range(4)]
    title = [_read("제1장 개요", 673)]
    assert ocr.listing_boxes(title + body, [_rule(692), _rule(657)])[0] == []
    rows = [_read("항목과 내용", 688), _read("이름과 나이", 673)]
    assert ocr.listing_boxes(rows + body, [_rule(692), _rule(657)])[0] != []
    closed, loose, _ = ocr.listing_boxes(rows + body, [_rule(692), _rule(657)], [(45, 666, 300, 680)])  # a tinted cell
    assert closed == [] and loose != []
    assert not any(ln.chars[0].fixed for ln in ocr.mark_code(rows + body, closed, loose))


def test_a_filled_box_is_a_listing_when_its_rows_read_as_one():
    code = [_read("for i := 0; i < n; i++ {", 688), _read("// 합계를 구한다", 673, x=70.0), _read("    sum += i", 658), _read("}", 643)]
    note = [_read("상자 안의 설명은 코드가 아니다", 560, width=9.0), _read("두 줄짜리 글이다", 545, width=9.0)]
    out = ocr.mark_code(code + note, fills=[(45, 625, 545, 695), (45, 525, 545, 568)])
    assert [ln.chars[0].fixed for ln in out] == [True, True, True, True, False, False]
    assert not any(ln.chars[0].fixed for ln in ocr.mark_code([_read("// 합계를 구한다", 673)] + note))  # without the box: text


def test_a_listing_cut_by_the_page_end_runs_from_its_rule_without_the_head_of_the_page():
    # ADR-097: one rule is half the evidence, so the rows must read as a listing
    head = _read("5장 서비스", 760, width=9.0)
    code = [_read("func main() {", 720), _read("// 값을 찍는다", 705, x=70.0), _read('fmt.Println("값", x)', 675, x=70.0), _read("결과를 돌려준다", 660, x=70.0, width=9.0)]
    prose = [_read("줄 아래의 본문은 코드가 아니다", 610, width=9.0), _read("그리고 본문이 이어진다", 595, width=9.0)]
    closed, loose, cut = ocr.listing_boxes([head] + code + prose, [_rule(640)])
    assert closed == [] and [up for _, up in cut] == [True]  # under the rule the text lies too far off
    out = ocr.mark_code([head] + code + prose, closed, loose, cut)
    assert [ln.chars[0].fixed for ln in out] == [False, True, True, True, True, False, False]


def _scan(path, pages=1):
    """An image-only PDF: grey bars where the lines of text would be."""
    imgs = []
    for _ in range(pages):
        im = Image.new("RGB", (600, 800), "white")
        d = ImageDraw.Draw(im)
        for k in range(6):
            d.rectangle([60, 80 + 40 * k, 540, 100 + 40 * k], fill=(40, 40, 40))
        imgs.append(im)
    imgs[0].save(path, "PDF", resolution=100, save_all=True, append_images=imgs[1:])
    return path


def _fake_reader(monkeypatch, lines_text, score=0.95, pictures=()):
    def page_lines(page, crop, lang):
        lines = []
        for k, text in enumerate(lines_text):
            top = crop[3] - 60 - 30 * k
            lines.append(ocr.line_from(_items(text.replace(" ", ""), width=9.0, x=crop[0] + 45), text, top, top - 12))
        return lines, {"lines": len(lines), "chars": sum(len(ln.chars) for ln in lines), "mean_score": score,
                       "low_lines": 0 if score >= ocr.LOW_SCORE else len(lines), "pictures": list(pictures)}
    monkeypatch.setattr(ocr, "page_lines", page_lines)
    monkeypatch.setattr(ocr, "available", lambda: True)


TEXT = ["이 문단은 시험을 위해 지어낸 글이다", "스캔한 쪽에서 읽어 낸 줄이 문단으로 나오는지", "그리고 쪽 전체가 그림으로 남지 않는지 본다", "네 번째 줄까지 있어야 글자 수가 넉넉하다"]


def test_a_scanned_page_becomes_text_only_when_asked(tmp_path, monkeypatch):
    pdf = _scan(tmp_path / "scan.pdf")
    _fake_reader(monkeypatch, TEXT)
    plain = native.extract(pdf)
    assert [b["kind"] for b in plain["ir"]["blocks"]] == ["figure"] and plain["ocr_pages"] == []
    read = native.extract(pdf, ocr_lang="ko")
    kinds = [b["kind"] for b in read["ir"]["blocks"]]
    assert "figure" not in kinds and "paragraph" in kinds
    assert all("ocr" in b["provenance"]["transforms"] for b in read["ir"]["blocks"])
    assert read["ocr_pages"] == [{"lines": 4, "chars": sum(len(t.replace(" ", "")) for t in TEXT), "mean_score": 0.95, "low_lines": 0, "page_index": 0}]
    text = " ".join(b["content"]["text"] for b in read["ir"]["blocks"] if b["kind"] == "paragraph")
    assert "지어낸 글이다" in text and "문단으로" in text


def test_a_page_that_was_read_is_measured_by_itself_and_its_listing_is_code(tmp_path, monkeypatch):
    # ADR-091: the sizes read off a picture are not the sizes of the book's text layer
    pdf = _scan(tmp_path / "scan.pdf")

    def page_lines(page, crop, lang):
        top = crop[3] - 60
        lines = [_read(t, top - 30 * k, x=crop[0] + 45, width=9.0) for k, t in enumerate(TEXT)]
        lines += [_read(t, top - 150 - 15 * k, x=crop[0] + 45) for k, t in enumerate(["func main() {", "    x := 10", "}"])]
        lines = ocr.mark_code(ocr.join_pieces(lines))
        return lines, {"lines": len(lines), "chars": sum(len(ln.chars) for ln in lines), "mean_score": 0.95, "low_lines": 0, "pictures": []}

    monkeypatch.setattr(ocr, "page_lines", page_lines)
    monkeypatch.setattr(ocr, "available", lambda: True)
    read = native.extract(pdf, body_hint=14.0, ocr_lang="ko")  # a text layer elsewhere in the book set larger
    kinds = [b["kind"] for b in read["ir"]["blocks"]]
    assert kinds.count("code") == 1 and "paragraph" in kinds and "footnote" not in kinds
    code = next(b for b in read["ir"]["blocks"] if b["kind"] == "code")
    assert "x := 10" in code["content"]["observed_text"] and code["content"]["line_count"] == 3


def _ruled_page(monkeypatch, cells, widths, ys, extra_v=()):
    """A page read off a scan: ``cells`` are rows of cell texts set in columns ``widths``
    wide between rules across at ``ys`` (points from the top), seen in the page picture."""
    def page_lines(page, crop, lang):
        left, top = crop[0] + 60, crop[3]
        xs = [left]
        for w in widths:
            xs.append(xs[-1] + w)
        lines = [_read(t, top - 40 - 30 * k, x=crop[0] + 45, width=9.0) for k, t in enumerate(TEXT)]
        for r, row in enumerate(cells):
            lines += [_read(t, top - ys[r] - 6, x=xs[c] + 6, width=8.0) for c, t in enumerate(row) if t]
        h = [(xs[0], top - y - 0.3, xs[-1], top - y + 0.3) for y in ys]
        v = [(x - 0.3, top - ys[1], x + 0.3, top - ys[0]) for x in xs[1:-1]] + list(extra_v)  # the column edges show in the head row only
        return lines, {"lines": len(lines), "chars": sum(len(ln.chars) for ln in lines), "mean_score": 0.95, "low_lines": 0, "pictures": [], "rules": (h, v)}

    monkeypatch.setattr(ocr, "page_lines", page_lines)
    monkeypatch.setattr(ocr, "available", lambda: True)


def test_rules_seen_on_a_scan_make_a_table_whose_columns_show_in_the_head_row_only(tmp_path, monkeypatch):
    # ADR-097: ruled across, open at the sides, the columns marked by the filled head row
    pdf = _scan(tmp_path / "scan.pdf")
    _ruled_page(monkeypatch, [["항목", "소유", "임대"], ["초기투자", "높음", "낮음"], ["조달기간", "수개월", "수분"]], [120, 110, 110], [200, 224, 248, 272])
    read = native.extract(pdf, ocr_lang="ko")
    tables = [b for b in read["ir"]["blocks"] if b["kind"] == "table"]
    assert len(tables) == 1 and (tables[0]["content"]["n_rows"], tables[0]["content"]["n_cols"]) == (3, 3)
    assert [c["text"] for c in tables[0]["content"]["cells"]] == ["항목", "소유", "임대", "초기투자", "높음", "낮음", "조달기간", "수개월", "수분"]
    assert "paragraph" in [b["kind"] for b in read["ir"]["blocks"]]


def test_a_grid_seen_on_a_scan_with_rows_that_hold_no_text_is_not_a_table(tmp_path, monkeypatch):
    # ADR-097: the boxes and arrows of a diagram make a grid too
    pdf = _scan(tmp_path / "scan.pdf")
    _ruled_page(monkeypatch, [["입력", "", ""], ["", "", ""], ["", "", "출력"]], [120, 110, 110], [200, 224, 248, 272])
    read = native.extract(pdf, ocr_lang="ko")
    assert "table" not in [b["kind"] for b in read["ir"]["blocks"]]


def test_a_column_edge_is_not_carried_down_through_a_line_of_text():
    lines = [_read("이 줄은 열 경계가 될 뻔한 자리를 가로질러 놓여 있다", 250, x=70.0, width=9.0)]
    h = [(60, y - 0.3, 400, y + 0.3) for y in (300, 276, 240, 200)]
    v = [(179.7, 276, 180.3, 300), (299.7, 276, 300.3, 300)]
    added = native._columns_down(h, v, lines)
    assert lines[0].box[0] < 180 < lines[0].box[2] < 300
    xs = {round((s[0] + s[2]) / 2) for s in added}
    assert 180 not in xs and 300 in xs  # the line lies across the first
    assert {60, 400} <= xs              # rules of one length get their two sides


def test_text_low_on_a_page_that_was_read_is_not_small_print_by_the_layers_measure(tmp_path, monkeypatch):
    # ADR-091: with the body size of a text layer (14) these lines, read at 9, were footnotes
    pdf = _scan(tmp_path / "scan.pdf")

    def page_lines(page, crop, lang):
        lines = [_read("알아 두기 상자의 글은 본문보다 조금 크게 찍혀서 글자 층의 본문 크기와 같다", crop[3] - 60, x=crop[0] + 20, height=18.0, width=11.0)]
        lines += [_read(t, crop[1] + 170 - 30 * k, x=crop[0] + 45, width=9.0) for k, t in enumerate(TEXT)]
        return lines, {"lines": len(lines), "chars": sum(len(ln.chars) for ln in lines), "mean_score": 0.95, "low_lines": 0, "pictures": []}

    monkeypatch.setattr(ocr, "page_lines", page_lines)
    monkeypatch.setattr(ocr, "available", lambda: True)
    read = native.extract(pdf, body_hint=14.0, ocr_lang="ko")
    kinds = [b["kind"] for b in read["ir"]["blocks"]]
    assert "paragraph" in kinds and "footnote" not in kinds


def test_a_page_with_a_few_words_stays_a_picture(tmp_path, monkeypatch):
    pdf = _scan(tmp_path / "scan.pdf")
    _fake_reader(monkeypatch, ["표지 그림"])
    read = native.extract(pdf, ocr_lang="ko")
    assert [b["kind"] for b in read["ir"]["blocks"]] == ["figure"] and read["ocr_pages"] == []


def test_a_picture_on_a_scanned_page_is_kept_as_a_figure(tmp_path, monkeypatch):
    pdf = _scan(tmp_path / "scan.pdf")
    _fake_reader(monkeypatch, TEXT, pictures=[(100.0, 60.0, 330.0, 260.0)])
    read = native.extract(pdf, ocr_lang="ko")
    figures = [b for b in read["ir"]["blocks"] if b["kind"] == "figure"]
    assert len(figures) == 1 and "paragraph" in [b["kind"] for b in read["ir"]["blocks"]]


def test_the_conversion_records_what_was_read(tmp_path, monkeypatch):
    pdf = _scan(tmp_path / "scan.pdf", pages=2)
    _fake_reader(monkeypatch, TEXT, score=0.7)
    out = tmp_path / "out"
    convert(pdf, out, tables="native", epubcheck=False, ocr="ko", force=True)
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert schemas.errors("qa-report", qa) == []
    assert qa["ocr"]["engine"] == "rapidocr" and qa["ocr"]["language"] == "ko" and qa["ocr"]["model"] == "korean_PP-OCRv5_rec_mobile"
    assert [p["page_index"] for p in qa["ocr"]["pages"]] == [0, 1] and qa["build"]["ocr"] == "ko"
    assert [i["page_index"] for i in qa["issues"] if i["rule"] == "ocr.low_confidence"] == [0, 1]
    assert qa["counts"].get("paragraph", 0) >= 2 and qa["roundtrip"]["status"] == "PASS"


def test_without_the_reader_the_pages_stay_pictures_and_the_report_says_so(tmp_path, monkeypatch):
    pdf = _scan(tmp_path / "scan.pdf", pages=2)
    monkeypatch.setattr(ocr, "available", lambda: False)
    out = tmp_path / "out"
    convert(pdf, out, tables="native", epubcheck=False, ocr="ko", force=True)
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert "ocr" not in qa and [i["rule"] for i in qa["issues"] if i["rule"].startswith("ocr.")] == ["ocr.unavailable"]
    assert qa["counts"] == {"figure": 2}


def test_ocr_is_off_unless_asked_for(tmp_path, monkeypatch):
    pdf = _scan(tmp_path / "scan.pdf", pages=2)
    monkeypatch.setattr(ocr, "page_lines", lambda *a: pytest.fail("the reader was called"))
    out = tmp_path / "out"
    convert(pdf, out, tables="native", epubcheck=False, force=True)
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert "ocr" not in qa and qa["build"]["ocr"] is None


# A text layer that cannot be read back (ADR-088)

GARBLED = "��㐂㑃�䀀䁁 �㒄㓅�઀ઁ䂂� 㔆�㕇㖈䃃�"  # unmapped glyphs and rare Han: no word of any language


def _layer(texts):
    return [ocr.line_from(_items(t.replace(" ", ""), width=9.0, x=45.0), t, 540.0 - 30 * k, 528.0 - 30 * k) for k, t in enumerate(texts)]


def _blank(path):
    import pypdfium2 as pdfium
    doc = pdfium.PdfDocument.new()
    doc.new_page(400, 600)
    doc.save(str(path))
    doc.close()
    return path


def test_a_layer_of_unmapped_and_foreign_letters_is_unreadable_and_real_text_is_not():
    assert native._unreadable_layer(_layer([GARBLED] * 3))
    assert not native._unreadable_layer(_layer(TEXT))
    assert not native._unreadable_layer(_layer([GARBLED[:12]]))  # too little to tell
    thai = "ภาษาไทยเป็นภาษาราชการของประเทศไทยและเป็นภาษาแม่ของชาวไทย"
    assert not native._unreadable_layer(_layer([thai, thai]))  # a script of its own, with nothing unmapped
    few = "지어낸 글의 한 줄이고 깨진 글자는 조금뿐이다 �"
    assert not native._unreadable_layer(_layer([few] * 3))  # 4% unmapped in text that reads


def test_a_page_with_an_unreadable_layer_is_one_picture_and_is_read_when_asked(tmp_path, monkeypatch):
    pdf = _blank(tmp_path / "broken-font.pdf")
    monkeypatch.setattr(native, "_page_lines", lambda tp: _layer([GARBLED] * 4))
    _fake_reader(monkeypatch, TEXT)
    plain = native.extract(pdf)
    assert [b["kind"] for b in plain["ir"]["blocks"]] == ["figure"]  # not paragraphs of signs
    issue = next(i for i in plain["issues"] if i["rule"] == "text.unreadable_layer")
    assert issue["page_index"] == 0 and issue["severity"] == "major" and "--ocr" in issue["message"]
    read = native.extract(pdf, ocr_lang="ko")
    kinds = [b["kind"] for b in read["ir"]["blocks"]]
    assert "paragraph" in kinds and "figure" not in kinds and [p["page_index"] for p in read["ocr_pages"]] == [0]
    text = " ".join(b["content"].get("text", "") for b in read["ir"]["blocks"])
    assert "지어낸 글이다" in text and "�" not in text
    assert "--ocr" not in next(i for i in read["issues"] if i["rule"] == "text.unreadable_layer")["message"]


def test_what_is_drawn_on_a_page_that_was_read_is_not_a_picture_of_its_own(tmp_path, monkeypatch):
    # ADR-090: the page was read off its picture, and its pictures were found there as ink.
    # The frames and backgrounds drawn on it (a table's rules, a tinted box) are not added.
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "drawn.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(400, 600), invariant=1)
    for k in range(8):
        c.rect(60 + 35 * k, 120, 30, 90, stroke=1, fill=0)
    c.save()
    monkeypatch.setattr(native, "_page_lines", lambda tp: _layer([GARBLED] * 4))
    _fake_reader(monkeypatch, TEXT)
    read = native.extract(pdf, ocr_lang="ko")
    kinds = [b["kind"] for b in read["ir"]["blocks"]]
    assert "paragraph" in kinds and "figure" not in kinds


def test_a_readable_layer_is_not_sent_to_the_reader(tmp_path, monkeypatch):
    pdf = _blank(tmp_path / "fine.pdf")
    monkeypatch.setattr(native, "_page_lines", lambda tp: _layer(TEXT))
    monkeypatch.setattr(ocr, "page_lines", lambda *a: pytest.fail("the reader was called"))
    read = native.extract(pdf, ocr_lang="ko")
    assert read["ocr_pages"] == [] and not [i for i in read["issues"] if i["rule"] == "text.unreadable_layer"]
    assert "paragraph" in [b["kind"] for b in read["ir"]["blocks"]]


STACK = [("1장", "숲의 나라", "007"), ("2장", "동굴의 수수께끼", "106"), ("3장", "선장의 결단", "219"), ("후기", None, "390")]


def _stacked_contents(monkeypatch, entries=STACK):
    """The reader for a scan whose taller first page is a table of contents set as a
    stack: every line centred, the page number on a line of its own under the title."""
    def centred(text, top, crop, height=12.0):
        width = 9.0
        x = (crop[0] + crop[2]) / 2 - width * len(text.replace(" ", "")) / 2
        return ocr.line_from(_items(text.replace(" ", ""), width=width, x=x), text, top, top - height)

    def page_lines(page, crop, lang):
        lines = []
        if crop[3] - crop[1] > 590:  # the contents page
            lines.append(centred("CONTENTS", crop[3] - 50, crop, height=20.0))
            top = crop[3] - 120
            for parts in entries:
                for text in parts:
                    if text:
                        lines.append(centred(text, top, crop))
                        top -= 20
                top -= 14
        else:
            for k, text in enumerate(TEXT):
                top = crop[3] - 60 - 30 * k
                lines.append(ocr.line_from(_items(text.replace(" ", ""), width=9.0, x=crop[0] + 45), text, top, top - 12))
        return lines, {"lines": len(lines), "chars": sum(len(ln.chars) for ln in lines), "mean_score": 0.95, "low_lines": 0, "pictures": []}

    monkeypatch.setattr(ocr, "page_lines", page_lines)
    monkeypatch.setattr(ocr, "available", lambda: True)


def test_the_contents_of_a_scan_set_as_a_stack_are_entries_with_their_pages(tmp_path, monkeypatch):
    # ADR-128: a scan has no text layer for the rows of its contents to be read from, and
    # "1장" / "숲의 나라" / "007" came out as one paragraph, "1장숲의 나라007"
    from pubify import frontmatter

    frontmatter._read_again.cache_clear()
    sizes = [(600, 840), (600, 800), (600, 800)]
    imgs = [Image.new("RGB", size, "white") for size in sizes]
    pdf = tmp_path / "scan.pdf"
    imgs[0].save(pdf, "PDF", resolution=100, save_all=True, append_images=imgs[1:])
    _stacked_contents(monkeypatch)
    out = tmp_path / "book"
    convert(pdf, out, tables="native", epubcheck=False, ocr="ko")
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    first = [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == 0]
    assert [(b["kind"], b["content"]["text"]) for b in first] == [
        ("heading", "CONTENTS"), ("list", "1장 숲의 나라"), ("list", "2장 동굴의 수수께끼"), ("list", "3장 선장의 결단"), ("list", "후기")]
    assert [b["content"]["toc"]["label"] for b in first[1:]] == ["007", "106", "219", "390"]
    assert {b["content"]["level"] for b in first[1:]} == {0}  # centred lines start where they happen to: no depth
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["front_matter"]["toc_pages"] == [0] and qa["front_matter"]["toc_entries"] == 4
    # the same scan converted without the reader has no contents to find, and nothing is read
    monkeypatch.setattr(ocr, "page_lines", lambda *a: pytest.fail("the reader was called"))
    assert frontmatter.toc_pages(ir, pdf, []) == set()


def test_two_numbers_under_lines_are_not_a_stack_of_entries():
    from pubify.frontmatter import Row, _stacked

    def row(text, base, left=100.0):
        r = Row(base=base, size=12.0, text=text)
        r.add(left, text, [left, base - 12, left + 9 * len(text), base])
        return r

    rows = [row("들어가며", 100), row("12", 120, 127), row("맺으며", 160), row("48", 180, 118)]
    assert [r.text for r in _stacked(rows)] == ["들어가며", "12", "맺으며", "48"] and all(r.label is None for r in rows)
    rows += [row("찾아보기", 220), row("60", 240, 127)]
    assert [(r.text, r.label) for r in _stacked(rows)] == [("들어가며", "12"), ("맺으며", "48"), ("찾아보기", "60")]
    # "CHAPTER" over a large "03" is the chapter's number, not a page
    rows = [row(t, 100 + 20 * k, 100 if k % 2 == 0 else 122) for k, t in enumerate(["CHAPTER", "03", "CHAPTER", "04", "CHAPTER", "05"])]
    assert [(r.text, r.label) for r in _stacked(rows)] == [(t, None) for t in ["CHAPTER", "03", "CHAPTER", "04", "CHAPTER", "05"]]
    # and where the entries carry their pages beside them, a number under a line is left alone
    rows = [row(t, 100 + 20 * k, 100 if k % 2 == 0 else 127) for k, t in enumerate(["들어가며", "12", "맺으며", "48", "찾아보기", "60"])]
    beside = row("제1절 권한", 240)
    beside.label = "63"
    assert [(r.text, r.label) for r in _stacked(rows + [beside])][:2] == [("들어가며", None), ("12", None)]
