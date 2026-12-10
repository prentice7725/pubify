"""A hyphen at a line or page break: one word split, or a hyphenated word (ADR-034)."""
from __future__ import annotations

from techbook import cleanup
from techbook.engines import native
from techbook.engines.native import Char, Line


def _line(text, base, raw=None):
    chars, x = [], 50.0
    for ch in text:
        if ch != " ":
            chars.append(Char(ch, (x, base, x + 6, base + 10), x, base, 10.0, "F", False, space_before=False))
        x += 6
    return Line(chars, raw if raw is not None else text)


def _ir(texts):
    blocks = [{"id": f"p0-b{k}", "kind": "paragraph", "source_spans": [{"page_index": 0, "bbox": [0, 0, 1, 1], "order": 0}],
               "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
               "provenance": {"engine": "native", "engine_version": "t", "transforms": []}, "content": {"text": t}}
              for k, t in enumerate(texts)]
    return {"blocks": blocks}


def test_a_line_ending_in_a_hyphen_joins_with_a_mark():
    text = native._text_of([_line("a regular expres-", 100), _line("sion matches", 86)])
    assert text == "a regular expres" + native.BREAK_HYPHEN + "sion matches"


def test_a_url_broken_at_the_line_end_is_joined_without_a_space():
    """A URL that runs over the line end is one address (ADR-080): the space the join
    put in ("https://aws. amazon.com/") gave a link that does not open. A URL that
    ends its line before ordinary words keeps the space."""
    join = lambda a, b, raw=None: native._text_of([_line(a, 100, raw=raw), _line(b, 86)])  # noqa: E731
    assert join("솔루션 사이트(https://aws.", "amazon.com/ko/solutions/)를 참조한다.") == "솔루션 사이트(https://aws.amazon.com/ko/solutions/)를 참조한다."
    assert join("https://github.com/x/blob/maste", "r/src/a.ts", raw="https://github.com/x/blob/maste ") == "https://github.com/x/blob/master/src/a.ts"
    assert join("https://martinfowler.com/bliki/", "SyntheticMonitoring.html을 참고하라.") == "https://martinfowler.com/bliki/SyntheticMonitoring.html을 참고하라."
    assert join("see https://example.com/docs", "for details.") == "see https://example.com/docs for details."
    assert join("read https://example.com.", "Next comes the rest.") == "read https://example.com. Next comes the rest."
    assert join("https://github.com/a/one", "https://github.com/b/two") == "https://github.com/a/one https://github.com/b/two"
    assert join("https://example.com/tree/", "main is the branch") == "https://example.com/tree/ main is the branch"


def test_a_hyphen_before_a_space_or_a_capital_is_left_alone():
    assert native._text_of([_line("pre-", 100, raw="pre- "), _line("and post-processing", 86)]) == "pre- and post-processing"
    assert native._text_of([_line("see the Hg-", 100), _line("Git bridge", 86)]) == "see the Hg- Git bridge"


def test_the_book_decides_whether_the_hyphen_stays():
    m = native.BREAK_HYPHEN
    ir = _ir([f"an expres{m}sion and a fast{m}forward and docker{m}compose", "every expression; a fast-forward merge; run docker",
              "the stan" + m + "dard way"])
    stats = cleanup.resolve_break_hyphens(ir)
    texts = [b["content"]["text"] for b in ir["blocks"]]
    assert texts[0] == "an expression and a fast-forward and docker-compose"  # "docker" is a word of the book: kept
    assert texts[2] == "the standard way"  # English prose: neither piece is a word of the book
    assert stats == {"break_hyphens_dropped": 2, "break_hyphens_kept": 2}


def test_pieces_of_identifiers_stay_hyphenated_in_a_korean_book():
    ir = _ir(["설정은 nc" + native.BREAK_HYPHEN + "sa 라이선스를 따르는 한국어 본문입니다"])
    cleanup.resolve_break_hyphens(ir)
    assert ir["blocks"][0]["content"]["text"] == "설정은 nc-sa 라이선스를 따르는 한국어 본문입니다"


def test_a_word_broken_at_the_page_end_joins_too():
    ir = _ir(["the regular expres-", "sion engine"])
    ir["blocks"][1]["source_spans"][0]["page_index"] = 1
    for b in ir["blocks"]:
        b["source_spans"][0]["bbox"] = [50, 50, 500, 700]
    assert cleanup.join_across_pages(ir) == 1
    assert ir["blocks"][0]["content"]["text"] == "the regular expres" + native.BREAK_HYPHEN + "sion engine"


def test_inflections_and_prefixes_of_english_words_join():
    """Eloquent: words the book spells out whole only once, split at a syllable, join;
    compounds keep their hyphen."""
    m = native.BREAK_HYPHEN
    broken = ["thick", "ness", "Maintain", "ing", "relation", "ships", "re", "lationships", "De", "cember",
              "in", "terests", "mis", "behaves", "old", "fashioned", "privacy", "invading", "in", "memory"]
    pairs = [broken[k] + m + broken[k + 1] for k in range(0, len(broken), 2)]
    words = ("the thick line, to maintain it, a relation between them, in it, it behaves, the old way, "
             "your privacy, in memory and the memory of a good thing " * 3)
    ir = _ir([" ".join(pairs), words])
    cleanup.resolve_break_hyphens(ir)
    assert ir["blocks"][0]["content"]["text"].split() == [
        "thickness", "Maintaining", "relationships", "relationships", "December", "interests", "misbehaves",
        "old-fashioned", "privacy-invading", "in-memory"]
