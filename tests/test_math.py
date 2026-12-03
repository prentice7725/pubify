"""Formulas set on their own in math fonts are cut out as pictures (ADR-040)."""
from __future__ import annotations

from techbook.engines import native
from techbook.engines.native import Char, Line

PAGE = 450.0 * 650.0


def _line(text, x, base, size=10.0, font="STIXTwoText-Italic"):
    chars = []
    for ch in text:
        if ch != " ":
            chars.append(Char(ch, (x, base, x + 0.6 * size, base + size), x, base, size, font, False))
        x += 0.6 * size
    return Line(chars, text)


def _prose(base):
    return _line("각 부품의 성능이 모두 같다고 보면 아래 식처럼 더 간단하게 쓸 수 있습니다", 60, base, 8.5, "YDVYGOStd12")


def test_a_formula_with_its_limits_is_one_picture_and_takes_in_the_drawing_it_labels():
    formula = _line("As = �Ai", 210, 300, 14.7)
    upper, lower = _line("N", 240, 316, 9.8), _line("1", 242, 290, 9.8)
    labels = _line("A1   A2", 214, 500, 14.6, "STIXGeneral-Italic")
    boxes = [(205, 495, 235, 515), (240, 495, 270, 515), (185, 504, 205, 505), (270, 504, 290, 505)]
    lines = [_prose(400), formula, upper, lower, _prose(260), labels, _prose(550), _prose(450), _prose(350)]
    found = native._display_math(lines, boxes, PAGE)
    assert sorted(len(m) for _, m in found) == [1, 3]
    drawing = next(box for box, m in found if m == [labels])
    assert drawing[0] < 185 and drawing[2] > 290  # the boxes and the rules out of them


def test_a_formula_inside_running_text_stays_text():
    inline = _line("Ai", 60, 400, 10.9)
    rest = _line("가 모두 같다고 보면 아래처럼 더 간단히 정리됩니다", 75, 400, 8.5, "YDVYGOStd12")
    assert native._display_math([inline, rest, _prose(380), _prose(360)], [], PAGE) == []


def test_a_page_set_in_a_math_face_has_no_formulas():
    body = [_line("The availability of a system of parts in a row is the product", 60, 600 - 14 * k, 10.0, "STIXTwoText")
            for k in range(10)]
    assert native._display_math(body, [], PAGE) == []


def _mixed(parts, x, base, size=12.2):
    """A line from (text, font) parts."""
    chars = []
    for text, font in parts:
        for ch in text:
            if ch != " ":
                chars.append(Char(ch, (x, base, x + 0.6 * size, base + size), x, base, size, font, False))
            x += 0.6 * size
    return Line(chars, "".join(t for t, _ in parts))


def test_a_formula_in_the_text_face_is_cut_out_too():
    """KO-CALCULUS 74쪽: "f'(a)=lim f(a+h)−f(a)" over "h→0" and the denominator "h", in Minion
    italic (upright "lim"), not in a math face."""
    it, up = "MinionPro-MediumIt", "MinionPro-Medium"
    top = _mixed([("f", it), ("'(", up), ("a", it), (")=lim ", up), ("f", it), ("(", up), ("a", it), ("+", up), ("h", it),
                  (")−", up), ("f", it), ("(", up), ("a", it), (")", up)], 53, 500)
    lim = _mixed([("h→0", it)], 79, 488, 8.0)
    den = _mixed([("h", it)], 113, 486)
    body = [_line("함수의 x=a에서 기울기는 아래 식으로 구합니다", 51, 540 + 14 * k, 9.0, "SDGothicNeoa-dRg") for k in range(6)]
    found = native._display_math([top, lim, den] + body, [], PAGE)
    assert len(found) == 1 and len(found[0][1]) == 3
    assert native._italic_formula(top) and not native._italic_formula(body[0])


def test_an_italic_line_without_an_operator_is_no_formula():
    words = _mixed([("The Go Programming Language", "MinionPro-It")], 60, 500)
    body = [_line("본문입니다 " * 6, 60, 540 + 14 * k, 9.0, "SDGothicNeoa-dRg") for k in range(6)]
    assert native._display_math([words] + body, [], PAGE) == []
