"""Text in another language than the book's is marked (ADR-087)."""
from __future__ import annotations

import re

import pytest

from techbook.publish import xhtml

SPAN = re.compile(r'<span lang="([^"]+)" xml:lang="\1">([^<]*)</span>')


@pytest.fixture
def korean_book():
    token = xhtml._BOOK_LANG.set("ko")
    yield
    xhtml._BOOK_LANG.reset(token)


def test_a_japanese_phrase_in_a_korean_book(korean_book):
    out = xhtml._marked("인사말은 ありがとう(감사)이고 東京の夜、라고 쓴다")
    assert SPAN.findall(out) == [("ja", "ありがとう"), ("ja", "東京の夜、")]
    assert re.sub(r"<[^>]+>", "", out) == "인사말은 ありがとう(감사)이고 東京の夜、라고 쓴다"  # the text itself is unchanged


def test_hanja_alone_is_korean(korean_book):
    assert "<span" not in xhtml._marked("대한민국(大韓民國)의 한자 漢字")


def test_one_letter_and_signs_of_the_kana_block_are_not_marked(korean_book):
    assert "<span" not in xhtml._marked("항목 ・ 하나 ー 둘, 조사 の 하나, 글머리 о 하나")


def test_rare_han_characters_beside_kana_are_a_broken_font_not_japanese(korean_book):
    assert "<span" not in xhtml._marked("깨진 글자 䞴ぅ 䯜ヸ 뒤의 글")


def test_cyrillic_is_ukrainian_or_russian_by_its_letters_else_only_the_script(korean_book):
    out = xhtml._marked("수도 Київ, 인사 Привет, мир 그리고 это, 이름 Иван")
    assert SPAN.findall(out) == [("uk", "Київ"), ("und-Cyrl", "Привет, мир"), ("ru", "это"), ("und-Cyrl", "Иван")]


def test_korean_in_a_japanese_book_and_nothing_in_the_books_own_language():
    token = xhtml._BOOK_LANG.set("ja")
    try:
        out = xhtml._marked("韓国語では 감사합니다 と言います。ありがとう")
        assert SPAN.findall(out) == [("ko", "감사합니다")]
    finally:
        xhtml._BOOK_LANG.reset(token)


def test_text_is_escaped_inside_and_outside_a_mark(korean_book):
    assert xhtml._marked("a < b & ひらがな") == 'a &lt; b &amp; <span lang="ja" xml:lang="ja">ひらがな</span>'


def test_without_a_book_language_nothing_is_marked():
    assert xhtml._marked("ありがとう & 감사") == "ありがとう &amp; 감사"


def test_marks_go_around_links_and_scripts(korean_book):
    refs = [{"offset": 9, "length": 1, "kind": "sup"}]
    out = xhtml._with_refs("일본어 こんにちは2 다음", refs)
    assert out == '일본어 <span lang="ja" xml:lang="ja">こんにちは</span><sup>2</sup> 다음'


def test_render_sets_the_book_language_and_puts_it_back(monkeypatch):
    monkeypatch.setattr(xhtml, "_render", lambda *a: xhtml._marked("일본어 こんにちは"))
    assert xhtml.render({}, None, lang="ko") == '일본어 <span lang="ja" xml:lang="ja">こんにちは</span>'
    assert "<span" not in xhtml._marked("일본어 こんにちは")  # as before the call: a later test or book is not marked by it
    monkeypatch.setattr(xhtml, "_render", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        xhtml.render({}, None, lang="ko")
    assert xhtml._BOOK_LANG.get() is None
