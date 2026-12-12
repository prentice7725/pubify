"""Tier 1 output (TR-M3-T1OUT, ADR-027): code lines as blocks, heading levels, smaller documents."""
from __future__ import annotations

import json
import re
import zipfile

from pubify.convert import convert
from pubify.publish import profile as P
from pubify.publish.xhtml import code_lines_html
from pubify.structure import chapters, documents, heading_levels


def _strip(html: str) -> str:
    return re.sub(r"</?span[^>]*>", "", html).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").replace("&quot;", '"')


def test_code_lines_keep_the_text_and_mark_each_line():
    text = "func main() {\n    if x {\n        log.Fatal(\"<err>\")\n\n    }\n}\n"
    html = code_lines_html(text, {1})
    assert _strip(html) == text  # what a reader copies is the source, byte for byte
    spans = re.findall(r'<span class="([^"]+)">', html)
    assert spans == ["cl i0", "cl i4 hl", "cl i8", "cl i0", "cl i4", "cl i0"]
    assert "</span>\n<span" not in html and "\n</span>" in html  # the newline sits inside the line
    assert _strip(code_lines_html("a\nb")) == "a\nb"  # no newline at the end stays so
    assert 'class="cl i40"' in code_lines_html(" " * 60 + "deep\n")


def test_code_style_sheet_gives_a_hanging_indent():
    css = P.css(P.DEFAULT)
    assert "pre.code span.cl { display: block; }" in css
    assert "pre.code span.i0 { padding-left: 2ch; text-indent: -2ch; }" in css
    assert "pre.code span.i4 { padding-left: 6ch; text-indent: -6ch; }" in css
    assert "pre.code span.i40 {" in css and "pre.code span.i41 {" not in css


def test_code_in_the_epub_equals_the_ir(synthetic_dir, tmp_path):
    out = tmp_path / "b"
    convert(synthetic_dir / "text_mixed.pdf", out, tables="native", epubcheck=False)
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    code = [b for b in ir["blocks"] if b["kind"] == "code"]
    assert code and qa["roundtrip"]["code_exact_by_id"] == len(code)
    with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
        body = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
    pres = re.findall(r'<pre class="code" id="([^"]+)"[^>]*><code>(.*?)</code></pre>', body, re.S)
    assert {i: _strip(h) for i, h in pres} == {b["id"]: b["content"]["logical_text"] for b in code}


def _blk(bid, kind="paragraph", n=10):
    return {"id": bid, "kind": kind, "content": {"text": "x" * n}, "source_spans": [{"page_index": 0, "bbox": [0, 0, 1, 1]}]}


def _ir(sections, blocks):
    return {"sections": sections, "blocks": blocks}


def _on(bid, page, kind="paragraph", n=10, pages=None, transforms=()):
    spans = [{"page_index": pi, "bbox": [0, 0, 1, 1]} for pi in (pages or [page])]
    return {"id": bid, "kind": kind, "content": {"text": "x" * n}, "source_spans": spans,
            "provenance": {"transforms": list(transforms)}, "qa": {"status": "PASS"}}


def test_a_leaf_of_the_front_matter_has_its_page_to_itself(synthetic_dir):
    """ADR-120: the half title ran on into the copyright page under it. A page before the
    first section that holds a few words of its own starts a page and ends one."""
    from pubify.publish import xhtml

    blocks = [_on("cover", 0, "figure", 0, transforms=["cover_page"]),
              _on("half", 1, n=30),                                  # a half title: a leaf
              _on("rights", 2, n=900),                               # the copyright page: text to read
              _on("title", 3, "heading", 30), _on("art", 3, "figure", 0),  # the title page with its ornament: a leaf
              _on("pre1", 4, n=600, pages=[4, 5]), _on("pre2", 5, n=40),   # a preface that ends on a short page: no leaf
              _on("toc", 6, "list", 60),                             # the end of a printed table of contents: no leaf
              _on("motto", 7, n=80), _on("ch", 7, "heading", 20),    # the page the first chapter begins on: no leaf
              _on("body", 8, n=50)]                                  # a short page of the body: no leaf
    secs = [{"id": "sec-front", "level": 0, "title": "", "block_ids": [b["id"] for b in blocks[:9]]},
            {"id": "s1", "level": 1, "title": "One", "block_ids": ["ch", "body"]}]
    ir = {"sections": secs, "blocks": blocks,
          "pages": [{"page_index": i, "printed_page_label": None, "canonical_width": 400, "canonical_height": 600} for i in range(9)]}
    assert xhtml.front_leaves(ir) == {1, 3}
    assert xhtml.front_leaves({**ir, "sections": secs[:1]}) == set()  # a book with no sections: nothing to tell apart
    front = [b for b in blocks if b["kind"] != "figure"][:7]
    body = xhtml.render(ir, synthetic_dir / "text_mixed.pdf", blocks=front).body  # no pictures: the PDF is not read
    leaves = re.findall(r'<div class="leaf">(.*?)</div>', body, re.S)
    assert len(leaves) == 2 and 'id="page-1"' in leaves[0] and 'id="half"' in leaves[0]  # the page marker turns with the leaf
    assert 'id="title"' in leaves[1] and 'id="rights"' not in "".join(leaves)
    assert body.count("<div") == body.count("</div>")
    css = P.css(P.DEFAULT)
    assert "div.leaf { break-before: page; page-break-before: always; break-after: page; page-break-after: always; }" in css


def test_heading_levels_follow_the_outline():
    blocks = [_blk("f1", "heading"), _blk("a", "heading"), _blk("a1"), _blk("a2", "heading"), _blk("b", "heading"), _blk("c", "heading"),
              _blk("c1", "heading"), _blk("d", "heading")]
    secs = [{"id": "sec-front", "level": 0, "title": "", "block_ids": ["f1"]},
            {"id": "s1", "level": 0, "title": "Part", "block_ids": ["a", "a1", "a2"]},
            {"id": "s2", "level": 1, "title": "Chapter", "block_ids": ["b"]},
            {"id": "s3", "level": 2, "title": "Section", "block_ids": ["c", "c1"]},
            {"id": "s4", "level": 7, "title": "Deep", "block_ids": ["d"]},
            {"id": "s5", "level": 1, "title": "Starts with text", "block_ids": []}]
    lv = heading_levels(_ir(secs, blocks))
    assert lv == {"a": 1, "a2": 2, "b": 2, "c": 3, "c1": 4, "d": 6}  # front matter headings are not listed: h2


def test_heading_levels_reach_the_epub(synthetic_dir, tmp_path, monkeypatch):
    from pubify import convert as C

    real = C.heading_levels
    monkeypatch.setattr(C, "heading_levels", lambda ir: {b["id"]: 3 for b in ir["blocks"] if b["kind"] == "heading"} or real(ir))
    out = tmp_path / "b"
    convert(synthetic_dir / "text_mixed.pdf", out, tables="native", epubcheck=False)
    with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
        body = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml") and not n.endswith("nav.xhtml"))
    assert re.search(r"<h3 id=", body) and not re.search(r"<h2 id=", body)


def test_split_documents_at_upper_sections_and_by_size():
    blocks = [_blk("f"), _blk("p1"), _blk("c1"), _blk("s11", n=5000), _blk("s12", n=5000), _blk("s13", n=10), _blk("c2"), _blk("s21")]
    secs = [{"id": "sec-front", "level": 0, "title": "", "block_ids": ["f"]},
            {"id": "P", "level": 0, "title": "Part", "block_ids": ["p1"]},
            {"id": "C1", "level": 1, "title": "Ch1", "block_ids": ["c1"]},
            {"id": "S11", "level": 2, "title": "1.1", "block_ids": ["s11"]},
            {"id": "S12", "level": 2, "title": "1.2", "block_ids": ["s12"]},   # 5,010 + 5,000 > 8,000: a new document
            {"id": "S13", "level": 3, "title": "1.2.1", "block_ids": ["s13"]},  # 5,010: stays
            {"id": "C2", "level": 1, "title": "Ch2", "block_ids": ["c2"]},
            {"id": "S21", "level": 2, "title": "2.1", "block_ids": ["s21"]}]
    ir = _ir(secs, blocks)
    docs = documents(ir)
    assert [d["section_ids"] for d in docs] == [["sec-front"], ["P"], ["C1", "S11"], ["S12", "S13"], ["C2", "S21"]]
    assert [b for d in docs for b in d["block_ids"]] == [b["id"] for b in blocks]  # nothing lost, nothing twice
    assert [d["title"] for d in docs] == ["", "Part", "Ch1", "1.2", "Ch2"]
    long = _ir([{"id": "A", "level": 0, "title": "A", "block_ids": ["x"]}, {"id": "B", "level": 2, "title": "B", "block_ids": ["y"]}],
               [_blk("x", n=20000), _blk("y", n=10)])
    assert [d["section_ids"] for d in documents(long)] == [["A"], ["B"]]  # one long section is a long document, alone
    assert len(chapters(ir)) == 2  # the old grouping (front, one per level-0 section) is unchanged


def test_split_keeps_links_valid(synthetic_dir, tmp_path, monkeypatch):
    """With a tiny split size every section is its own document: navigation and the
    round trip still find every block, and EPUBCheck accepts the package."""
    from pubify import structure

    monkeypatch.setattr(structure, "SPLIT_CHARS", 1)
    monkeypatch.setattr(structure.documents, "__defaults__", (1,))
    out = tmp_path / "b"
    code = convert(synthetic_dir / "text_mixed.pdf", out, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert code == 2 and qa["roundtrip"]["status"] == "PASS" and qa["epubcheck"]["status"] in ("PASS", "NOT_RUN")
    with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
        names = set(z.namelist())
        nav = z.read("EPUB/nav.xhtml").decode("utf-8")
    for href in re.findall(r'href="([^"#]+)#', nav):
        assert f"EPUB/{href}" in names


def test_a_long_listing_may_be_cut_between_pages_and_a_short_one_not():
    """ADR-096: kept whole, a listing taller than the screen leaves a page half empty and is cut all the same."""
    from pubify.publish import profile, xhtml

    assert xhtml.code_rows("a = 1\nb = 2\n") == 2
    assert xhtml.code_rows("x" * 81) == 3                 # a line wrapped twice on a phone
    assert xhtml.code_rows("# " + "가" * 20) == 2          # Hangul takes two cells
    assert xhtml.code_rows("\n".join(["line"] * 20)) == xhtml.LONG_CODE_ROWS
    css = profile.css(profile.DEFAULT)
    assert "pre.code.long { break-inside: auto;" in css and "pre.code.long span.cl { break-inside: avoid;" in css
    assert css.index("break-inside: avoid; page-break-inside: avoid; }\n") < css.index("pre.code.long {")  # the later rule wins
