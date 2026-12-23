"""M1: structure, table hybrid, wide tables, cache/resume, batch, reader axis, golden fidelity."""
from __future__ import annotations

import json
import zipfile

import pytest

from pubify import exitcodes, schemas
from pubify.cache import StageCache
from pubify.convert import convert, convert_batch
from pubify.engines import hybrid
from pubify.engines.native import extract
from pubify.publish.epub import _nested_ol
from pubify.publish.xhtml import render
from pubify.qa.checks import epubcheck_available
from pubify.qa.fidelity import evaluate as fidelity
from pubify.structure import build_sections, chapters
from pubify.convert import epub_path

needs_epubcheck = pytest.mark.skipif(not epubcheck_available(), reason="EPUBCheck not installed")


def _ir(synthetic_dir, pages=None):
    return extract(synthetic_dir / "text_mixed.pdf", pages)["ir"]


# ------------------------------------------------------------------ structure


def test_sections_follow_the_outline(synthetic_dir):
    ir = _ir(synthetic_dir)
    items = [{"level": 0, "title": "1장 합성 문서", "page_index": 0}, {"level": 0, "title": "第2章 合成の表", "page_index": 1},
             {"level": 0, "title": "Chapter 3 Vector Diagram", "page_index": 2}, {"level": 1, "title": "Not a heading on the page", "page_index": 2}]
    secs = build_sections(ir, items)
    assert [s["title"] for s in secs] == [i["title"] for i in items]
    assert secs[3]["parent_id"] == secs[2]["id"]
    assert secs[2]["block_ids"] == []  # same anchor as its first child
    docs = chapters(ir)
    assert len(docs) == 3 and docs[2]["section_ids"] == [secs[2]["id"], secs[3]["id"]]
    every = [b for c in docs for b in c["block_ids"]]
    assert every == [b["id"] for b in ir["blocks"]]  # nothing lost, nothing duplicated
    assert schemas.errors("book-ir", ir) == []


def test_front_matter_before_first_outline_item(synthetic_dir):
    ir = _ir(synthetic_dir)
    secs = build_sections(ir, [{"level": 0, "title": "Chapter 3 Vector Diagram", "page_index": 2}])
    assert secs[0]["id"] == "sec-front" and secs[0]["block_ids"][0].startswith("p0-")


def test_a_bookmark_with_a_dot_after_its_number_starts_at_its_heading():
    """The bookmark "1.1.2. 자율성" points at the top of the page; the section starts at the
    heading "1.1.2 자율성" lower on it, not at the tail of the section before."""
    def blk(bid, kind, text):
        return {"id": bid, "kind": kind, "source_spans": [{"page_index": 0, "bbox": [0, 0, 1, 1], "order": 0}], "content": {"text": text}}

    ir = {"pages": [{"page_index": 0}],
          "blocks": [blk("p0-b1", "paragraph", "앞 절의 마지막 문단"), blk("p0-b2", "heading", "1.1.2 자율성"),
                     blk("p0-b3", "paragraph", "1.1.20 같은 번호로 시작하는 문단"), blk("p0-b4", "heading", "1.2 혜택")]}
    secs = build_sections(ir, [{"level": 0, "title": "1.1.2. 자율성", "page_index": 0},
                               {"level": 0, "title": "1.2. 혜택", "page_index": 0}])
    assert [s["block_ids"] for s in secs] == [["p0-b1"], ["p0-b2", "p0-b3"], ["p0-b4"]]


def test_nested_nav_never_skips_levels():
    html = _nested_ol([(0, "A", "a"), (2, "A.1", "b"), (1, "A.2", "c"), (0, "B", "d")])
    assert html.count("<ol>") == html.count("</ol>") == 2
    assert html.startswith("<ol><li><a href=\"a\">A</a><ol><li>")


# ------------------------------------------------------------------ tables


def _fake_docling(page_height=841.89):
    cells = [{"text": t, "start_row_offset_idx": r, "end_row_offset_idx": r + 1, "start_col_offset_idx": c, "end_col_offset_idx": c + 1,
              "column_header": r == 0} for r, row in enumerate([["項目", "値", "説明"], ["replicas", "3", "Pod の数"], ["image", "web:1.0", "コンテナ"]])
             for c, t in enumerate(row)]
    return {"pages": {"1": {"size": {"width": 595.28, "height": page_height}, "page_no": 1}}, "body": {"children": [{"$ref": "#/tables/0"}]},
            "groups": [], "texts": [], "pictures": [],
            "tables": [{"self_ref": "#/tables/0", "prov": [{"page_no": 1, "bbox": {"l": 70, "t": 702, "r": 494, "b": 632, "coord_origin": "BOTTOMLEFT"}}],
                        "data": {"num_rows": 3, "num_cols": 3, "table_cells": cells}}]}


def test_hybrid_merge_replaces_covered_blocks(synthetic_dir):
    ir = _ir(synthetic_dir)
    native_tables = [b for b in ir["blocks"] if b["kind"] == "table"]
    assert native_tables
    stats = hybrid.merge(ir, _fake_docling(), [1])
    assert stats["docling_tables"] == 1 and stats["replaced_blocks"] >= 1
    tables = [b for b in ir["blocks"] if b["kind"] == "table"]
    assert len(tables) == 1 and tables[0]["id"] == "p1-t01" and tables[0]["provenance"]["engine"] == "docling"
    assert tables[0]["qa"]["status"] == "REVIEW_REQUIRED"
    assert schemas.errors("book-ir", ir) == []


def test_unconfirmed_native_table_becomes_figure(synthetic_dir):
    ir = _ir(synthetic_dir)
    empty = {"pages": {"1": {"size": {"width": 595.28, "height": 841.89}, "page_no": 1}}, "body": {"children": []}, "groups": [], "texts": [], "pictures": [], "tables": []}
    stats = hybrid.merge(ir, empty, [1])
    assert stats["native_tables_demoted"] == 1
    assert not [b for b in ir["blocks"] if b["kind"] == "table"]
    demoted = [b for b in ir["blocks"] if b["kind"] == "figure" and any(c["rule"] == "table.not_confirmed_by_docling" for c in b["qa"]["checks"])]
    assert demoted and "replicas" in demoted[0]["content"]["alt"]


def test_hybrid_candidates_include_native_table_pages(synthetic_dir):
    assert 1 in hybrid.candidates(synthetic_dir / "text_mixed.pdf", _ir(synthetic_dir))


def test_wide_table_gets_row_cards(synthetic_dir):
    ir = _ir(synthetic_dir, [1])
    t = next(b for b in ir["blocks"] if b["kind"] == "table")
    t["content"]["cells"] += [{"row": r, "col": c, "text": f"x{r}{c}"} for r in range(3) for c in (3, 4)]
    t["content"]["n_cols"] = 5
    body = render(ir, synthetic_dir / "text_mixed.pdf").body
    assert '<div class="table-scroll"><table' in body and body.count('<dl class="row-card">') == 2
    assert "<dt>項目</dt><dd>replicas</dd>" in body


def test_a_table_is_written_alone_without_a_picture_of_itself(synthetic_dir):
    ir = _ir(synthetic_dir, [1])
    t = next(b for b in ir["blocks"] if b["kind"] == "table")
    out = render(ir, synthetic_dir / "text_mixed.pdf")
    assert f'<table id="{t["id"]}"' in out.body and "table-original" not in out.body
    assert not [a for a in out.assets if t["id"] in a.name]


# ------------------------------------------------------------------ cache, batch


def test_stage_cache_round_trip(tmp_path):
    c = StageCache(tmp_path)
    k = StageCache.key(a=1, b=[2, 3])
    assert c.get("s", k) is None
    c.put("s", k, {"v": 1})
    assert c.get("s", k) == {"v": 1} and (c.hits, c.misses) == (1, 1)
    assert StageCache.key(a=1, b=[2, 3]) == k != StageCache.key(a=1, b=[3, 2])


def test_batch_isolates_failures_and_resumes(synthetic_dir, tmp_path):
    out = tmp_path / "books"
    pdfs = [synthetic_dir / "text_mixed.pdf", synthetic_dir / "not_a_pdf.pdf", synthetic_dir / "mixed.pdf"]
    code = convert_batch(pdfs, out, tables="native", epubcheck=False, cache_dir=tmp_path / "cache")
    status = json.loads((out / "batch-status.json").read_text(encoding="utf-8"))
    by_name = {b["file_name"]: b for b in status["books"]}
    assert by_name["not_a_pdf.pdf"]["exit_code"] == exitcodes.INPUT_FAILURE
    assert by_name["text_mixed.pdf"]["status"] == by_name["mixed.pdf"]["status"] == "done"
    assert code == exitcodes.INPUT_FAILURE  # worst book decides the batch exit code
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False, cache_dir=tmp_path / "cache")
    again = {b["file_name"]: b for b in json.loads((out / "batch-status.json").read_text(encoding="utf-8"))["books"]}
    assert again["text_mixed.pdf"]["status"] == "skipped" and again["mixed.pdf"]["status"] == "skipped"


def test_parallel_batch_matches_serial(synthetic_dir, tmp_path):
    """Books converted in worker processes give the same IR and exit codes as a serial
    batch, the status keeps the input order, and a bad input still fails alone (REQ-04)."""
    pdfs = [synthetic_dir / "text_mixed.pdf", synthetic_dir / "not_a_pdf.pdf", synthetic_dir / "mixed.pdf"]
    serial, parallel = tmp_path / "s", tmp_path / "p"
    code_s = convert_batch(pdfs, serial, tables="native", epubcheck=False)
    code_p = convert_batch(pdfs, parallel, jobs=3, tables="native", epubcheck=False)
    s = json.loads((serial / "batch-status.json").read_text(encoding="utf-8"))["books"]
    p = json.loads((parallel / "batch-status.json").read_text(encoding="utf-8"))["books"]
    assert code_s == code_p == exitcodes.INPUT_FAILURE
    assert [b["file_name"] for b in p] == [pdf.name for pdf in pdfs]
    assert [(b["status"], b["exit_code"]) for b in p] == [(b["status"], b["exit_code"]) for b in s]
    for b in s:
        if b["status"] == "done":
            ir = lambda root: json.loads((root / b["output"] / "content.json").read_text(encoding="utf-8"))["ir"]  # noqa: E731
            assert ir(parallel) == ir(serial)


def test_native_page_cache_is_reused(synthetic_dir, tmp_path):
    out1, out2 = tmp_path / "a", tmp_path / "b"
    convert(synthetic_dir / "text_mixed.pdf", out1, epubcheck=False, tables="native", cache_dir=tmp_path / "c")
    convert(synthetic_dir / "text_mixed.pdf", out2, epubcheck=False, tables="native", cache_dir=tmp_path / "c")
    q1 = json.loads((out1 / "qa-report.json").read_text(encoding="utf-8"))
    q2 = json.loads((out2 / "qa-report.json").read_text(encoding="utf-8"))
    assert q1["cache"] == {"hits": 0, "misses": 3} and q2["cache"] == {"hits": 3, "misses": 0}
    assert (epub_path(out1)).read_bytes() == (epub_path(out2)).read_bytes()


@pytest.mark.slow
@pytest.mark.skipif(not hybrid.available(), reason="Docling not installed")
@needs_epubcheck
def test_convert_with_real_docling_hybrid(synthetic_dir, tmp_path):
    out = tmp_path / "h"
    convert(synthetic_dir / "text_mixed.pdf", out, cache_dir=tmp_path / "c")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["tables_hybrid"]["docling_tables"] >= 1 and qa["tables_hybrid"]["docling"]["network_suspected"] is False
    assert qa["epubcheck"]["status"] == "PASS" and qa["roundtrip"]["status"] == "PASS"


# ------------------------------------------------------------------ fidelity


def test_fidelity_axis_from_golden(synthetic_dir):
    from tests.fixtures.synthetic.make_fixtures import YAML_LINES

    ir = _ir(synthetic_dir)
    sha = ir["document"]["source_sha256"]
    good = {"file_sha256": sha, "verified": True, "units": {"0": {"code": [{"text": "\n".join(YAML_LINES) + "\n"}], "tables": [], "figures": []}}}
    r = fidelity(ir, [good])
    assert r["status"] == "PASS" and r["scope"]["pages"] == [0] and r["scope"]["golden_coverage"] == round(1 / 3, 4)
    bad = {"file_sha256": sha, "verified": True, "units": {"0": {"code": [{"text": "apiVersion: apps/v1\nkind: Deployment\n  wrong: indent\n"}], "tables": [], "figures": []}}}
    assert fidelity(ir, [bad])["status"] == "FAIL"
    unverified = dict(good, verified=False)
    assert fidelity(ir, [unverified])["status"] == "REVIEW_REQUIRED"


@needs_epubcheck
def test_epub_has_chapter_documents_and_page_list(mixed_book):
    out = mixed_book[0]
    with zipfile.ZipFile(epub_path(out)) as z:
        names = [n for n in z.namelist() if n.endswith(".xhtml")]
        nav = z.read("EPUB/nav.xhtml").decode("utf-8")
    assert len(names) >= 3 and 'epub:type="page-list"' in nav and nav.count("<li>") >= 6


def _docling_with_cell_boxes(table_box_top_left, rows, garbled=True, page_height=841.89):
    """Fake Docling output whose cells carry TOPLEFT boxes; text is deliberately wrong."""
    (x0, y0), cw, rh = table_box_top_left, 140, 22
    cells = [{"text": "ఠ੉ؘ" if garbled else t, "start_row_offset_idx": r, "end_row_offset_idx": r + 1, "start_col_offset_idx": c,
              "end_col_offset_idx": c + 1, "column_header": r == 0,
              "bbox": {"l": x0 + c * cw, "t": y0 + r * rh, "r": x0 + (c + 1) * cw, "b": y0 + (r + 1) * rh, "coord_origin": "TOPLEFT"}}
             for r, row in enumerate(rows) for c, t in enumerate(row)]
    top, bottom = page_height - y0, page_height - (y0 + rh * len(rows))
    return {"pages": {"1": {"size": {"width": 595.28, "height": page_height}, "page_no": 1}}, "body": {"children": [{"$ref": "#/tables/0"}]},
            "groups": [], "texts": [], "pictures": [],
            "tables": [{"self_ref": "#/tables/0", "prov": [{"page_no": 1, "bbox": {"l": x0, "t": top, "r": x0 + cw * len(rows[0]), "b": bottom, "coord_origin": "BOTTOMLEFT"}}],
                        "data": {"num_rows": len(rows), "num_cols": len(rows[0]), "table_cells": cells}}]}


def test_hybrid_cell_text_comes_from_native_glyphs(synthetic_dir):
    ir = _ir(synthetic_dir)
    rows = [["項目", "値", "説明"], ["replicas", "3", "Pod の数"], ["image", "web:1.0", "コンテナ"]]
    stats = hybrid.merge(ir, _docling_with_cell_boxes((72, 841.89 - 700), rows), [1], synthetic_dir / "text_mixed.pdf")
    t = next(b for b in ir["blocks"] if b["kind"] == "table")
    got = {(c["row"], c["col"]): c["text"] for c in t["content"]["cells"]}
    assert got[(0, 0)] == "項目" and got[(1, 0)] == "replicas" and got[(2, 1)] == "web:1.0"
    assert stats["cells_text_from_native"] == 9 and stats["cells_where_docling_text_differed"] == 9


def test_hybrid_never_replaces_code(synthetic_dir):
    ir = _ir(synthetic_dir, [0])
    code_before = [b["id"] for b in ir["blocks"] if b["kind"] == "code"]
    fake = _docling_with_cell_boxes((80, 841.89 - 712), [["apiVersion", "x", "y"]] * 6, garbled=False)
    stats = hybrid.merge(ir, fake, [0], synthetic_dir / "text_mixed.pdf")
    assert stats["rejected_over_code"] == 1
    assert [b["id"] for b in ir["blocks"] if b["kind"] == "code"] == code_before
    assert not [b for b in ir["blocks"] if b["kind"] == "table"]


def test_hybrid_table_inside_a_picture_keeps_the_picture(synthetic_dir):
    """A Docling grid in a native picture over twice its area (a rating card) is part of
    the picture: the picture is neither replaced nor deleted. A grid about the size of
    the "picture" is a table drawn as paths and replaces it (O-13)."""
    ir = _ir(synthetic_dir, [2])
    fig = next(b for b in ir["blocks"] if b["kind"] == "figure")
    x0, y0 = fig["source_spans"][0]["bbox"][:2]
    small = _docling_with_cell_boxes((x0 + 10, y0 + 4), [["a", "b"]], garbled=False)
    stats = hybrid.merge(ir, small, [2], synthetic_dir / "text_mixed.pdf")
    assert stats["rejected_inside_figure"] == 1
    assert fig in ir["blocks"] and not [b for b in ir["blocks"] if b["kind"] == "table"]

    ir = _ir(synthetic_dir, [2])
    whole = _docling_with_cell_boxes((x0 + 5, y0 + 4), [["a", "b", "c"], ["d", "e", "f"]], garbled=False)
    stats = hybrid.merge(ir, whole, [2], synthetic_dir / "text_mixed.pdf")
    assert stats["rejected_inside_figure"] == 0 and stats["replaced_blocks"] >= 1
    assert not [b for b in ir["blocks"] if b["kind"] == "figure"] and [b for b in ir["blocks"] if b["kind"] == "table"]


def test_extra_captions_are_kept_as_paragraphs(synthetic_dir):
    ir = _ir(synthetic_dir, [2])
    fig = next(b for b in ir["blocks"] if b["kind"] == "figure")
    para = next(b for b in ir["blocks"] if b["kind"] == "paragraph")
    para["kind"] = "caption"  # a sentence mistaken for a second caption of the same figure
    para["content"]["target_block_id"] = fig["id"]
    body = render(ir, synthetic_dir / "text_mixed.pdf").body
    assert para["content"]["text"] in body and f'id="{para["id"]}"' in body


@needs_epubcheck
def test_roundtrip_flags_lost_text(synthetic_dir, tmp_path):
    from pubify.qa.checks import roundtrip

    out = tmp_path / "rt"
    convert(synthetic_dir / "text_mixed.pdf", out, tables="native", epubcheck=False)
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    ir["blocks"].append({"id": "p2-b9999", "kind": "paragraph", "source_spans": [{"page_index": 2, "bbox": [0, 0, 1, 1]}],
                         "provenance": {"engine": "native", "engine_version": "x", "transforms": []}, "content": {"text": "Text that never reached the EPUB"},
                         "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []}})
    rt = roundtrip(ir, epub_path(out))
    assert rt["status"] == "FAIL" and any(i["rule"] == "roundtrip.text_missing" for i in rt["issues"])


def test_unusable_pdf_info_is_not_used_as_title_or_author(tmp_path):
    from pubify.convert import book_metadata, usable_metadata
    assert not usable_metadata("<C7D9BDC9B8B820B9E8>")  # undecoded hex string
    assert not usable_metadata("\u00bf\u00ec\u00c5\u00a9\u00b6\u00f3\u00c0\u00cc\u00b3\u00aa - draft.PDF")  # EUC-KR read as Latin-1
    assert not usable_metadata("layout-final.hwp")
    assert usable_metadata("Practical Cloud Services") and usable_metadata("AWS\u5165\u9580")
    pdf = tmp_path / "My Book.pdf"
    assert book_metadata(pdf, {"Title": "<ABCD>", "Author": "printer"}, None, None) == ("My Book", [])
    assert book_metadata(pdf, {"Title": "Real", "Author": "A & B"}, None, None) == ("Real", ["A", "B"])
    assert book_metadata(pdf, {"Title": "Real", "Author": "A"}, "T", ["Me"]) == ("T", ["Me"])


@needs_epubcheck
def test_epub_carries_creator_cover_and_ncx(mixed_book):
    out, code = mixed_book  # converted with authors=["Writer"]
    epub = epub_path(out)
    assert epub.name == "text_mixed.epub" and code != 4
    with zipfile.ZipFile(epub) as z:
        opf = z.read("EPUB/package.opf").decode("utf-8")
        names = z.namelist()
    assert "<dc:creator>Writer</dc:creator>" in opf
    assert 'properties="cover-image"' in opf and '<meta name="cover" content="cover-image"/>' in opf
    assert 'spine toc="ncx"' in opf and "EPUB/toc.ncx" in names and "EPUB/cover.jpg" in names
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["epubcheck"]["errors"] == 0 and qa["epubcheck"]["warnings"] == 0


def _front_matter_pdf(path):
    """Cover (big picture + title), a printed 'Contents' page with leaders, page numbers
    and one link-only row, then five content pages with outline entries."""
    import io

    from PIL import Image
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=(420, 595))
    buf = io.BytesIO()
    Image.effect_noise((300, 300), 60).convert("RGB").save(buf, "PNG")
    c.setFont("Helvetica-Bold", 30)
    c.drawString(40, 540, "Great Book")
    c.drawImage(ImageReader(io.BytesIO(buf.getvalue())), 20, 40, 380, 460)
    c.showPage()
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, 540, "Contents")
    rows = [(40, "Chapter 1 Intro", "3"), (60, "1.1 Basics", "4"), (60, "1.2 More things", "5"), (40, "Chapter 2 Next", "6"), (60, "2.1 Deep", "7")]
    c.setFont("Helvetica", 11)
    y = 500
    for x, text, num in rows:
        c.drawString(x, y, text + " " + "." * 30)
        c.drawRightString(380, y, num)
        y -= 24
    c.drawString(40, y, "Appendix")  # no number: reachable only through its link
    c.linkAbsolute("", "appendix", (38, y - 3, 200, y + 11))
    c.showPage()
    titles = {2: "Chapter 1 Intro", 3: "1.1 Basics", 4: "1.2 More things", 5: "Chapter 2 Next", 6: "2.1 Deep"}
    for pi in range(2, 8):
        c.setFont("Helvetica", 11)
        if pi in titles:
            c.bookmarkPage(f"p{pi}")
            c.addOutlineEntry(titles[pi], f"p{pi}", level=0)
            c.drawString(40, 540, titles[pi])
        else:
            c.bookmarkPage("appendix")
            c.drawString(40, 540, "Appendix text")
        c.drawString(40, 500, f"Body text of page {pi}.")
        c.drawString(200, 30, str(pi + 1))
        c.showPage()
    c.save()


@needs_epubcheck
def test_cover_and_printed_toc(tmp_path):
    pdf = tmp_path / "front.pdf"
    _front_matter_pdf(pdf)
    out = tmp_path / "f"
    convert(pdf, out, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["front_matter"]["cover_page"] == 0 and qa["front_matter"]["toc_pages"] == [1]
    assert qa["epubcheck"]["errors"] == 0 and qa["roundtrip"]["status"] == "PASS"
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    page0 = [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == 0 and b["kind"] != "page_artifact"]
    assert [b["id"] for b in page0] == ["p0-cover"] and "Great Book" in page0[0]["content"]["alt"]
    entries = {b["content"]["text"]: b["content"] for b in ir["blocks"] if "toc" in b["content"]}
    assert entries["Chapter 1 Intro"]["toc"] == {"label": "3", "target_page": 2}
    assert entries["2.1 Deep"]["toc"]["target_page"] == 6 and entries["2.1 Deep"]["level"] == 1
    assert entries["Appendix"]["toc"] == {"label": None, "target_page": 7}
    with zipfile.ZipFile(epub_path(out)) as z:
        html = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.endswith(".xhtml"))
    assert 'class="printed-toc"' in html and "#page-2" in html and "....." not in html


def test_printed_toc_in_columns_gives_chapters_without_bookmarks(tmp_path):
    """A PDF without bookmarks or page labels: the printed TOC, set in two columns with a
    part title that has no page number, becomes the chapters and the navigation; its
    page numbers are resolved through the folios printed on every page (F-33)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "recipes.pdf"
    c = canvas.Canvas(str(pdf), pagesize=A4)
    titles = {2: "Prologue", 3: "Basics", 4: "Fried egg", 5: "Toast", 6: "Soup", 7: "Rice"}
    for pi in range(8):
        if pi == 1:
            c.setFont("Helvetica", 14)
            c.drawString(60, 760, "Contents")
            c.setFont("Helvetica", 10)
            left = ["Prologue · 002", "Basics · 003"]
            right = ["Quick dishes", "Fried egg · 004", "Toast · 005", "Soup · 006", "Rice · 007"]
            for k, t in enumerate(left):
                c.drawString(60, 700 - 15 * k, t)
            for k, t in enumerate(right):
                c.drawString(300, 700.6 - 15 * k, t)  # the right column sits a little higher
        else:
            c.setFont("Helvetica", 16)
            c.drawString(60, 760, titles.get(pi, "Simple Recipes"))
            c.setFont("Helvetica", 10)
            for k in range(6):
                c.drawString(60, 720 - 14 * k, f"Line {k} of the text on page {pi}, long enough to read as body text.")
        c.setFont("Helvetica", 8)
        c.drawString(290, 30, f"{pi:03d}")
        c.showPage()
    c.save()
    out = tmp_path / "r"
    convert(pdf, out, tables="native")
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["epubcheck"]["errors"] == 0 and qa["roundtrip"]["status"] == "PASS"
    assert qa["front_matter"]["toc_pages"] == [1] and qa["front_matter"]["outline_from_toc"] == 7
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    entries = {b["content"]["text"]: b["content"] for b in ir["blocks"] if "toc" in b["content"]}
    assert entries["Prologue"]["toc"] == {"label": "002", "target_page": 2} and entries["Prologue"]["level"] == 0
    assert entries["Quick dishes"]["toc"]["target_page"] == 4 and entries["Quick dishes"]["level"] == 0
    assert entries["Fried egg"]["toc"]["target_page"] == 4 and entries["Fried egg"]["level"] == 1
    secs = {s["title"]: s for s in ir["sections"]}
    assert secs["Quick dishes"]["level"] == 0 and secs["Toast"]["level"] == 1 and secs["Toast"]["parent_id"] == secs["Quick dishes"]["id"]


def test_a_toc_that_sets_an_underscore_before_its_page_numbers(tmp_path):
    """"Prologue _002": the underscore separates the page number, which is no part of the
    title (KO-HARNESS)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "underscore.pdf"
    c = canvas.Canvas(str(pdf), pagesize=A4)
    titles = {2: "Prologue", 3: "Basics", 4: "Fried egg", 5: "Toast"}
    for pi in range(6):
        if pi == 1:
            c.setFont("Helvetica", 14)
            c.drawString(60, 760, "Contents")
            c.setFont("Helvetica", 10)
            for k, (p, t) in enumerate(sorted(titles.items())):
                c.drawString(60, 700 - 15 * k, f"{t} _{p:03d}")
        else:
            c.setFont("Helvetica", 16)
            c.drawString(60, 760, titles.get(pi, "Simple Recipes"))
            c.setFont("Helvetica", 10)
            for k in range(6):
                c.drawString(60, 720 - 14 * k, f"Line {k} of the text on page {pi}, long enough to read as body text.")
        c.setFont("Helvetica", 8)
        c.drawString(290, 30, f"{pi:03d}")
        c.showPage()
    c.save()
    out = tmp_path / "u"
    convert(pdf, out, tables="native", epubcheck=False)
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    entries = {b["content"]["text"]: b["content"] for b in ir["blocks"] if "toc" in b["content"]}
    assert entries["Prologue"]["toc"] == {"label": "002", "target_page": 2}
    assert entries["Fried egg"]["toc"] == {"label": "004", "target_page": 4}
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert not [f for f in qa["preservation"]["findings"] if f["rule"] == "preserve.link_target"]


def test_toc_columns_versus_deep_indent():
    """Two columns are read one at a time; sections indented deep under long chapter
    titles stay in book order (KO-GO, KO-PHP)."""
    from pubify.frontmatter import Row, _column_order

    def row(x0, x1, base, text):
        r = Row(base=base, size=10.0, text=text)
        r.box = [x0, base - 10, x1, base]
        return r

    indented = [row(50, 400, 100, "1 Long chapter title"), row(110, 300, 115, "1.1 Section"),
                row(50, 400, 130, "2 Another long chapter"), row(110, 300, 145, "2.1 Section")]
    assert [r.text for r in _column_order(indented)] == [r.text for r in indented]
    columns = [row(50, 150, 100, "A1"), row(210, 300, 100, "B1"), row(50, 150, 115, "A2"), row(210, 300, 115, "B2")]
    assert [r.text for r in _column_order(columns)] == ["A1", "A2", "B1", "B2"]


def _blk(bid, kind, page, bbox, **content):
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": page, "bbox": bbox, "order": 0}], "links": {},
            "qa": {"status": "NOT_EVALUATED", "checks": []}, "provenance": {"engine": "native", "engine_version": "0", "transforms": []},
            "content": content}


def test_overlapping_figures_merge_and_absorb_labels():
    from pubify.cleanup import merge_figures
    ir = {"blocks": [
        _blk("p0-b1", "figure", 0, [100, 190, 380, 280], asset_id="a", origin="vector", alt="left"),
        _blk("p0-b2", "figure", 0, [350, 200, 500, 360], asset_id="b", origin="vector", alt="right"),
        _blk("p0-b3", "paragraph", 0, [104, 282, 168, 290], text="④ label"),
        _blk("p0-b4", "caption", 0, [200, 370, 390, 380], text="[그림 1-1] x", target_block_id="p0-b2"),
        _blk("p0-b5", "paragraph", 0, [99, 400, 520, 460], text="body text below the figure that must stay as it is"),
    ]}
    st = merge_figures(ir)
    ids = [b["id"] for b in ir["blocks"]]
    assert st == {"figures_merged": 1, "labels_absorbed": 1, "code_in_figures": 0, "code_frames_dropped": 0} and ids == ["p0-b1", "p0-b4", "p0-b5"]
    fig = ir["blocks"][0]
    assert fig["source_spans"][0]["bbox"] == [100, 190, 500, 360] and "④ label" in fig["content"]["alt"]
    assert ir["blocks"][1]["content"]["target_block_id"] == "p0-b1"


def test_text_read_off_a_photo_is_not_absorbed_back_as_labels():
    """Short lines set over a photo that native read as text (an ingredient list over the
    dish) stay text; the same lines inside an ordinary figure would be its labels
    (TR-M1B-PHOTOTEXT)."""
    from pubify.cleanup import merge_figures

    def page(without_text):
        extra = {"without_text": True} if without_text else {}
        return {"blocks": [
            _blk("p0-b1", "figure", 0, [0, 0, 500, 650], asset_id="a", origin="mixed", alt="", **extra),
            _blk("p0-b2", "paragraph", 0, [330, 60, 420, 70], text="달걀 3개"),
            _blk("p0-b3", "paragraph", 0, [330, 75, 420, 85], text="우유 1큰술"),
        ]}

    ir = page(True)
    st = merge_figures(ir)
    assert st["labels_absorbed"] == 0 and [b["id"] for b in ir["blocks"]] == ["p0-b1", "p0-b2", "p0-b3"]
    ir = page(False)
    assert merge_figures(ir)["labels_absorbed"] == 2


def test_page_break_joins_skip_bylines_and_section_openers():
    """A paragraph cut by a page break still joins the next page's first paragraph, but a
    short standalone line (a byline) does not, nor does any paragraph before a section
    opener ("CHAPTER", "A.1 ...") (TR-M1B-FRONT REQ-02)."""
    from pubify.cleanup import join_across_pages

    body = "본문 문단은 쪽의 본문 폭을 꽉 채우는 긴 문장으로 이어지며 쪽 끝에서 끊겨 다음 쪽으로 넘어가는"

    def ir(last, first):
        return {"blocks": [
            _blk("p0-b1", "paragraph", 0, [60, 100, 460, 300], text=body + " 내용이다. " + body + "."),
            _blk("p0-b2", "paragraph", 0, last[1], text=last[0]),
            _blk("p1-b1", "paragraph", 1, [60, 60, 460, 200], text=first),
        ]}

    cut = ir((body, [60, 600, 460, 700]), "경우가 많다. 이어지는 문장.")
    assert join_across_pages(cut) == 1 and cut["blocks"][1]["content"]["text"].endswith("경우가 많다. 이어지는 문장.")
    byline = ir(("김하나 지음", [200, 600, 240, 610]), "요리를 시작하며 쓰는 긴 머리말의 첫 문장이다.")
    assert join_across_pages(byline) == 0
    opener = ir((body, [60, 600, 460, 700]), "CHAPTER")
    assert join_across_pages(opener) == 0
    appendix = ir((body, [60, 600, 460, 700]), "A.1 워크플로 템플릿 가져오기")
    assert join_across_pages(appendix) == 0


def test_touching_photos_stay_apart_and_keep_their_captions():
    """A dish photo and the step photos laid against its foot are separate pictures,
    and the short step caption under a photo is text, not a label (F-32)."""
    from pubify.cleanup import merge_figures
    ir = {"blocks": [
        _blk("p0-b1", "figure", 0, [23, 37, 297, 362], asset_id="a", origin="raster", alt="dish"),
        _blk("p0-b2", "figure", 0, [40, 362, 117, 470], asset_id="b", origin="raster", alt=""),
        _blk("p0-b3", "paragraph", 0, [40, 472, 117, 490], text="② 양송이버섯 3개는 4등분한다."),
    ]}
    st = merge_figures(ir)
    assert st["figures_merged"] == 0 and st["labels_absorbed"] == 0 and len(ir["blocks"]) == 3


def test_running_footer_repeated_on_pages_becomes_artifact():
    from pubify.cleanup import running_furniture
    pages = [{"page_index": i, "canonical_width": 600, "canonical_height": 800} for i in range(4)]
    blocks = [_blk(f"p{i}-b1", "footnote", i, [90, 760, 240, 770], text=f"{i + 10} Book Title") for i in range(4)]
    blocks.append(_blk("p0-b2", "footnote", 0, [90, 700, 500, 720], text="1 a real footnote on one page"))
    ir = {"pages": pages, "blocks": blocks}
    assert running_furniture(ir) == 4
    assert [b["kind"] for b in ir["blocks"]] == ["page_artifact"] * 4 + ["footnote"]


def test_highlighted_code_lines_stay_in_their_block(tmp_path):
    """A filled strip behind some lines of a code box marks emphasis (F-22); those
    lines stay in the box's code block instead of becoming blocks of their own."""
    from reportlab.pdfgen import canvas

    pdf = tmp_path / "hl.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(420, 595))
    c.setFont("Helvetica", 11)
    c.drawString(40, 560, "The listing below adds two lines.")
    code = ["<?php", "$a = 1;", "$b = 2;", "echo $a + $b;", "?>", "<br>"]
    top = 520
    c.setFillColorRGB(0.75, 0.85, 1.0)
    c.rect(42, top - 3 * 16 - 4, 336, 2 * 16, stroke=0, fill=1)  # behind lines 3-4
    c.setFillColorRGB(0, 0, 0)
    c.rect(40, top - len(code) * 16 - 6, 340, len(code) * 16 + 18, stroke=1, fill=0)
    c.setFont("Courier", 10)
    for i, line in enumerate(code):
        c.drawString(50, top - i * 16, line)
    c.showPage()
    c.save()
    ir = extract(pdf)["ir"]
    codes = [b for b in ir["blocks"] if b["kind"] == "code"]
    assert len(codes) == 1 and codes[0]["content"]["logical_text"].splitlines() == code
    assert sorted(a["line"] for a in codes[0]["content"]["annotations"] if a["kind"] == "highlight") == [2, 3]


def test_code_panels_inside_a_diagram_belong_to_the_figure():
    from pubify.cleanup import merge_figures
    ir = {"blocks": [
        _blk("p0-b1", "paragraph", 0, [160, 357, 480, 373], text="a.php 실행 결과로 얻어진"),
        _blk("p0-b2", "figure", 0, [114, 379, 509, 610], asset_id="a", origin="vector", alt="PHP 엔진"),
        _blk("p0-b3", "code", 0, [122, 388, 227, 600], logical_text="<html>\n"),
        _blk("p0-b4", "code", 0, [395, 388, 501, 600], logical_text="<html>\n7\n"),
        _blk("p0-b5", "caption", 0, [255, 623, 369, 632], text="[그림 2-1] x", target_block_id="p0-b3"),
        _blk("p1-b1", "figure", 1, [100, 100, 400, 300], asset_id="b", origin="vector", alt=""),
        _blk("p1-b2", "code", 1, [105, 105, 395, 295], logical_text="real listing\n"),
    ]}
    st = merge_figures(ir)
    assert [b["id"] for b in ir["blocks"]] == ["p0-b2", "p0-b5", "p1-b2"]  # p1-b1: uncaptioned frame around code
    assert st["code_in_figures"] == 2 and st["code_frames_dropped"] == 1 and "a.php" in ir["blocks"][0]["content"]["alt"]
    assert ir["blocks"][1]["content"]["target_block_id"] == "p0-b2"


def test_label_running_past_the_figure_widens_the_crop():
    from pubify.cleanup import merge_figures
    ir = {"blocks": [
        _blk("p0-b1", "figure", 0, [134, 232, 357, 384], asset_id="a", origin="vector", alt="htdocs"),
        _blk("p0-b2", "paragraph", 0, [304, 286, 418, 293], text="d.php => http://localhost/exam/d.php"),
        _blk("p0-b3", "paragraph", 0, [257, 342, 481, 387], text="c.php => http://localhost/book/ch02/c.php b.php => x"),
        _blk("p0-b4", "caption", 0, [206, 406, 418, 415], text="[그림 2-3] y"),
        _blk("p0-b5", "paragraph", 0, [99, 430, 524, 500], text="body text after the figure"),
    ]}
    merge_figures(ir)
    assert [b["id"] for b in ir["blocks"]] == ["p0-b1", "p0-b4", "p0-b5"]
    assert ir["blocks"][0]["source_spans"][0]["bbox"] == [134, 232, 481, 387]


def test_paragraph_cut_by_a_page_break_is_joined():
    from pubify.cleanup import join_across_pages
    ir = {"blocks": [
        _blk("p0-b1", "paragraph", 0, [99, 500, 524, 640], text="저장 위치와 이름은 /b.txt로 정한다. 즉, 브라우"),
        _blk("p0-b2", "page_artifact", 0, [99, 660, 300, 670], text="36 Book"),
        _blk("p1-b1", "paragraph", 1, [99, 66, 524, 200], text="저의 주소창에 입력한다."),
        _blk("p1-b2", "paragraph", 1, [99, 220, 524, 260], text="Next paragraph ends the page."),
        _blk("p2-b1", "paragraph", 2, [99, 66, 524, 100], text="A new paragraph on the next page."),
        _blk("p2-b2", "paragraph", 2, [99, 120, 524, 160], text="Words cut between "),
        _blk("p3-b1", "paragraph", 3, [99, 66, 524, 100], text="pages."),
    ]}
    assert join_across_pages(ir) == 2
    texts = [b["content"]["text"] for b in ir["blocks"] if b["kind"] == "paragraph"]
    assert texts == ["저장 위치와 이름은 /b.txt로 정한다. 즉, 브라우저의 주소창에 입력한다.", "Next paragraph ends the page.",
                     "A new paragraph on the next page.", "Words cut between pages."]
    assert [s["page_index"] for s in ir["blocks"][0]["source_spans"]] == [0, 1]


def test_footnotes_continue_across_pages():
    from pubify.cleanup import join_footnotes_across_pages
    ir = {"blocks": [
        _blk("p0-b1", "footnote", 0, [85, 500, 400, 520], text="48) First note ends here."),
        _blk("p0-b2", "footnote", 0, [85, 530, 400, 560], text="49) Second note runs on to"),
        _blk("p1-b1", "paragraph", 1, [85, 60, 400, 300], text="Body."),
        _blk("p1-b2", "footnote", 1, [100, 500, 400, 510], text="the next page."),
        _blk("p1-b3", "footnote", 1, [85, 520, 400, 560], text="50) Third note, cut in the mid"),
        _blk("p2-b1", "footnote", 2, [100, 500, 400, 510], text="dle of a word."),
    ]}
    assert join_footnotes_across_pages(ir) == 2
    notes = [b["content"]["text"] for b in ir["blocks"] if b["kind"] == "footnote"]
    assert notes == ["48) First note ends here.", "49) Second note runs on to the next page.", "50) Third note, cut in the mid dle of a word."]


def test_paragraph_running_over_three_pages_is_joined_twice():
    from pubify.cleanup import join_across_pages
    ir = {"blocks": [
        _blk("p0-b1", "paragraph", 0, [99, 500, 524, 640], text="one "),
        _blk("p0-b2", "footnote", 0, [99, 600, 524, 620], text="1) note"),
        _blk("p1-b1", "paragraph", 1, [99, 66, 524, 640], text="two "),
        _blk("p1-b2", "footnote", 1, [99, 600, 524, 620], text="2) note"),
        _blk("p2-b1", "paragraph", 2, [99, 66, 524, 100], text="three."),
    ]}
    assert join_across_pages(ir) == 2
    assert ir["blocks"][0]["content"]["text"] == "one two three."


def test_author_from_copyright_page_when_pdf_info_has_none(tmp_path):
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfgen import canvas

    from pubify.convert import authors_from_text, book_metadata

    pdfmetrics.registerFont(UnicodeCIDFont("HYSMyeongJo-Medium"))
    pdf = tmp_path / "책.pdf"
    c = canvas.Canvas(str(pdf), pagesize=(420, 595))
    c.setFont("HYSMyeongJo-Medium", 12)
    c.drawString(40, 500, "홍길동 지음")
    c.drawString(40, 480, "김철수 옮김")
    c.showPage()
    c.setFont("HYSMyeongJo-Medium", 10)
    c.drawString(40, 500, "지은이·옮긴이 소개")
    c.drawString(40, 480, "지은이 홍길동(Gildong Hong)")
    c.showPage()
    c.save()
    assert authors_from_text(pdf) == ["홍길동"]
    assert book_metadata(pdf, {"Title": "", "Author": ""}, None, None)[1] == ["홍길동"]
    assert book_metadata(pdf, {"Title": "T", "Author": "Real Author"}, None, None)[1] == ["Real Author"]

    # ads for other books repeat "X 지음"; the labelled copyright line wins, co-authors split
    pdf2 = tmp_path / "책2.pdf"
    c = canvas.Canvas(str(pdf2), pagesize=(420, 595))
    for page in range(2):
        c.setFont("HYSMyeongJo-Medium", 10)
        c.drawString(40, 500, "이하늘, 최도윤 지음")
        c.drawString(40, 480, "다나카 하루, 사토 미오 지음 / 한누리 옮김")
        if page == 1:
            c.drawString(40, 460, "저 자 김가온 ․ 박나린")
            c.drawString(40, 440, "저자 일동")
        c.showPage()
    c.save()
    assert authors_from_text(pdf2) == ["김가온", "박나린"]


def test_sidecar_metadata_names_the_author(synthetic_dir, tmp_path):
    import shutil

    pdf = tmp_path / "book.pdf"
    shutil.copy(synthetic_dir / "text_mixed.pdf", pdf)
    pdf.with_suffix(".meta.json").write_text(json.dumps({"authors": ["김하나"]}, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "o"
    convert(pdf, out, tables="native", epubcheck=False)
    with zipfile.ZipFile(epub_path(out)) as z:
        assert "<dc:creator>김하나</dc:creator>" in z.read("EPUB/package.opf").decode("utf-8")


def test_sidecar_char_map_replaces_private_use_characters():
    from pubify.cleanup import apply_char_map
    ir = {"blocks": [_blk("p0-b1", "paragraph", 0, [0, 0, 10, 10], text="\U000f0854역사\U000f0855에 따르면")]}
    assert apply_char_map(ir, {"\U000f0854": "『", "\U000f0855": "』"}) == 2
    assert ir["blocks"][0]["content"]["text"] == "『역사』에 따르면"


def test_quickcheck_snapshot_and_diff(synthetic_dir, tmp_path, capsys):
    """The quick check stores the finished IR's blocks without writing an EPUB, and its
    diff names the books and pages that changed (REQ-04)."""
    from pubify.tools import quickcheck

    pdfs = [str(synthetic_dir / "text_mixed.pdf"), str(synthetic_dir / "mixed.pdf")]
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    assert quickcheck.main(["snap", str(a), *pdfs, "--tables", "native", "--jobs", "2"]) == 0
    snap = json.loads(a.read_text(encoding="utf-8"))
    code = snap.pop(quickcheck.CODE)
    assert set(code) == set(snap) and all(set(c) == set(quickcheck.CODE_COUNTS) for c in code.values())
    assert sum(c["dropped_chars"] for c in code.values()) == 0
    assert set(snap) == {"text_mixed.pdf", "mixed.pdf"} and all(snap.values())
    edited = dict(snap, **{"mixed.pdf": snap["mixed.pdf"][1:]})
    b.write_text(json.dumps(edited, ensure_ascii=False), encoding="utf-8")
    capsys.readouterr()
    quickcheck.main(["diff", str(a), str(b)])
    out = capsys.readouterr().out
    assert "mixed.pdf:" in out and "text_mixed.pdf:" not in out and "1 of 2 books changed" in out

    # a change past the first 50 characters (or inside a table) shows only in the hash
    row = next(r for r in snap["text_mixed.pdf"] if r[1] == "paragraph")
    page, deep = row[0], [list(r) for r in snap["text_mixed.pdf"]]
    deep[snap["text_mixed.pdf"].index(row)][3] = "0" * 16
    b.write_text(json.dumps(dict(snap, **{"text_mixed.pdf": deep}), ensure_ascii=False), encoding="utf-8")
    quickcheck.main(["diff", str(a), str(b)])
    out = capsys.readouterr().out
    assert f"text_mixed.pdf: same counts pages [{page}]; text only past the first 50 characters or in a table: [{page}]" in out
    # a snapshot from before the hashes is compared by what it holds
    old = tmp_path / "old.json"
    old.write_text(json.dumps({k: [r[:3] for r in v] for k, v in snap.items()}, ensure_ascii=False), encoding="utf-8")
    quickcheck.main(["diff", str(old), str(b)])
    assert "0 of 2 books changed" in capsys.readouterr().out

    # the counts of what the rules did to the code: what changed, and the one change that fails
    a.write_text(json.dumps({**snap, quickcheck.CODE: code}, ensure_ascii=False), encoding="utf-8")
    moved = {**code, "mixed.pdf": dict(code["mixed.pdf"], joined=code["mixed.pdf"]["joined"] + 2, seams=3)}
    b.write_text(json.dumps({**snap, quickcheck.CODE: moved}, ensure_ascii=False), encoding="utf-8")
    capsys.readouterr()
    assert quickcheck.main(["diff", str(a), str(b)]) == 0
    out = capsys.readouterr().out
    assert f"mixed.pdf: code joined {code['mixed.pdf']['joined']} -> {code['mixed.pdf']['joined'] + 2}, seams {code['mixed.pdf']['seams']} -> 3" in out
    assert "code of 2 books" in out and "+2" in out and "FAIL" not in out
    lost = {**code, "mixed.pdf": dict(code["mixed.pdf"], dropped_blocks=1, dropped_chars=6)}
    b.write_text(json.dumps({**snap, quickcheck.CODE: lost}, ensure_ascii=False), encoding="utf-8")
    assert quickcheck.main(["diff", str(a), str(b)]) == 1
    assert "FAIL mixed.pdf: more characters of code are read and not shown (0 -> 6)" in capsys.readouterr().out


def test_toc_entries_run_in_on_one_line_are_split():
    """KO-AGENTOPS 7쪽: "3.1.1 LangChain 45 / 3.1.2 LlamaIndex 46" holds two entries,
    each with its own page number and stretch of the line."""
    from pubify.engines.native import Char, Line
    from pubify.frontmatter import Row, _run_in_pieces, _split_columns

    text = "3.1.1 LangChain 45 / 3.1.2 LlamaIndex 46"
    chars, x = [], 100.0
    for ch in text:
        if ch != " ":
            chars.append(Char(ch, (x, 500, x + 5, 510), x, 500, 9.0, "F", False))
        x += 5
    pieces = _run_in_pieces(Line(chars, text))
    assert [t for t, _ in pieces] == ["3.1.1 LangChain 45", "3.1.2 LlamaIndex 46"]
    assert pieces[0][1][1] <= pieces[1][1][0]  # the first ends where the slash starts
    assert [t for t, _ in _run_in_pieces(Line(chars[:5], "TCP/IP 3"))] == ["TCP/IP 3"]  # no section number after it
    row = Row(base=500, size=9.0)
    for t, (a, b) in pieces:
        row.add(a, t, [a, 290, b, 300])
    assert [" ".join(t for _, t in r.parts) for r in _split_columns(row)] == ["3.1.1 LangChain 45", "3.1.2 LlamaIndex 46"]


def test_a_toc_with_described_entries_and_page_numbers_far_right():
    """KO-SCP 차례: each entry ("SCP-049 … 138") has a smaller line of tags under it; the
    tags read on in the entry, and the far page number is the entry's, not an entry
    of its own."""
    from pubify.frontmatter import Row, _is_toc, _merge_wrapped, _split_columns

    rows = []
    for k, (name, page) in enumerate([("케찰코아틀", "018"), ("형천", "022"), ("두억시니", "026"), ("키키모라", "032")]):
        e = Row(base=100 + 60 * k, size=25.0, label=page, text=name)
        e.box = [150, 80 + 60 * k, 430, 100 + 60 * k]
        t = Row(base=118 + 60 * k, size=16.0, text="▲최고신 △생명창조")
        t.box = [150, 104 + 60 * k, 360, 118 + 60 * k]
        rows += [e, t]
    head = Row(base=60, size=34.0, text="신급")
    merged = _merge_wrapped([head] + rows)
    assert [r.text for r in merged][1] == "케찰코아틀 ▲최고신 △생명창조" and len(merged) == 5
    assert _is_toc(merged)
    row = Row(base=262, size=25.0)
    row.add(153, "SCP-049", [153, 245, 240, 262])
    row.add(397, "138", [397, 245, 429, 262])
    assert len(_split_columns(row)) == 1


def test_running_foot_without_a_digit_read_as_a_footnote_becomes_artifact():
    # ADR-081: a chapter title under the text is small print, so the engine reads it as a footnote
    from pubify.cleanup import running_furniture
    pages = [{"page_index": i, "canonical_width": 600, "canonical_height": 800} for i in range(3)]
    blocks = [_blk(f"p{i}-b1", "footnote", i, [300, 760, 480, 770], text="Chapter title in the foot") for i in range(3)]
    blocks.append(_blk("p0-b2", "footnote", 0, [90, 740, 500, 752], text="1 a real footnote on one page"))
    blocks.append(_blk("p1-b2", "footnote", 1, [90, 740, 500, 752], text="1 a real footnote on one page"))
    ir = {"pages": pages, "blocks": blocks}
    assert running_furniture(ir) == 3
    assert [b["kind"] for b in ir["blocks"]] == ["page_artifact"] * 3 + ["footnote"] * 2


def test_small_print_on_pages_without_a_note_is_not_joined():
    # ADR-081: labels under a figure are no footnote cut by the page end
    from pubify.cleanup import join_footnotes_across_pages
    ir = {"blocks": [
        _blk("p0-b1", "footnote", 0, [85, 500, 400, 520], text="a label under a figure"),
        _blk("p1-b1", "footnote", 1, [85, 500, 400, 520], text="another label on the next page"),
    ]}
    assert join_footnotes_across_pages(ir) == 0 and len(ir["blocks"]) == 2


def test_a_paragraph_goes_on_over_the_page_in_its_own_type():
    """Body text cut at the foot of a page goes on in body text: the note in small type
    beside the picture that opens the next page is passed over, and so is a page of nothing
    but pictures. A paragraph in another type than the body is not joined to body text
    (a chapter title in display type before its first paragraph)."""
    from pubify.cleanup import join_across_pages

    body = "본문 문단은 쪽의 본문 폭을 꽉 채우는 긴 문장으로 이어지며 쪽 끝에서 끊겨 다음 쪽으로 넘어가는"

    def para(bid, page, box, text, size):
        b = _blk(bid, "paragraph", page, box, text=text)
        b["content"]["type_size"] = size
        return b

    first = [para("p0-b1", 0, [60, 100, 460, 300], body + " 내용이다. " + body + ".", 11.4),
             para("p0-b2", 0, [60, 600, 460, 700], body + " 그런", 11.4)]
    note = para("p1-b2", 1, [80, 348, 362, 379], "1580년대의 전형적인 생산장 발효 중인 식물이 섞여 있다", 8.1)
    rest = para("p1-b3", 1, [60, 410, 460, 500], "데 산맥과 가까운 곳에서는 사정이 달랐습니다.", 11.4)
    ir = {"blocks": first + [_blk("p1-b1", "figure", 1, [27, 61, 392, 340]), note, rest]}
    assert join_across_pages(ir) == 1
    assert [b["id"] for b in ir["blocks"]] == ["p0-b1", "p0-b2", "p1-b1", "p1-b2"]
    assert ir["blocks"][1]["content"]["text"].endswith("그런데 산맥과 가까운 곳에서는 사정이 달랐습니다.")
    # a page of pictures between
    first = [para("p0-b1", 0, [60, 100, 460, 300], body + " 내용이다. " + body + ".", 11.4),
             para("p0-b2", 0, [60, 600, 460, 700], body + " 바꾸었습", 11.4)]
    ir = {"blocks": first + [_blk("p1-b1", "figure", 1, [80, 84, 363, 491]), para("p1-b2", 1, [80, 498, 139, 505], "방적기와 역직기", 8.1),
                             para("p2-b1", 2, [57, 62, 77, 72], "니다.", 11.4)]}
    assert join_across_pages(ir) == 1 and ir["blocks"][1]["content"]["text"].endswith("바꾸었습니다.")
    # little of the page between was read: its text is not in what we have, and nothing goes on over it
    first = [para("p0-b1", 0, [60, 100, 460, 300], body + " 내용이다. " + body + ".", 11.4),
             para("p0-b2", 0, [60, 600, 460, 700], body + " 이 상태만으로는 호", 11.4)]
    ir = {"pages": [{"page_index": n, "mediabox": [0, 0, 480, 680]} for n in range(3)],
          "blocks": first + [_blk("p1-b1", "figure", 1, [187, 338, 306, 442]), para("p2-b1", 2, [58, 57, 164, 67], "예시라고 할 수 있습니다.", 11.4)]}
    assert join_across_pages(ir) == 0
    # a title in display type and the paragraph after it
    ir = {"blocks": [para("p0-b1", 0, [60, 100, 460, 300], body + " 내용이다. " + body + ".", 11.4),
                     para("p0-b2", 0, [60, 600, 460, 700], "세상에서 제일 차가운 노벨상을 받은 사람들의 이야기를 여기에 적는다 그리고", 79.4),
                     para("p1-b1", 1, [60, 60, 460, 200], "1911년 4월 8일. 네 명이 모였다.", 11.4)]}
    assert join_across_pages(ir) == 0


def test_an_index_entry_is_not_joined_over_the_page():
    """A narrow entry that ends in page numbers is an index entry: the next page starts
    another. Body text that ends in a number, set full width, still goes on (ADR-143)."""
    from pubify.cleanup import join_across_pages

    body = "본문 문단은 쪽의 본문 폭을 꽉 채우는 긴 문장으로 이어지며 쪽 끝에서 끊겨 다음 쪽으로 넘어가는"
    wide = [_blk("p0-b1", "paragraph", 0, [60, 100, 460, 300], text=body + " 내용이다. " + body + ".")]
    entry = "지속 가능한 데이터 형식과 그 쓰임새를 다루는 곳 23, 39, 51, 52, 53, 61, 212, 213, 255, 265"
    ir = {"blocks": wide + [_blk("p0-b2", "paragraph", 0, [60, 600, 190, 700], text=entry),
                            _blk("p1-b1", "paragraph", 1, [60, 60, 190, 200], text="봉건적 반동 23, 39")]}
    assert join_across_pages(ir) == 0
    # its page numbers go on over the page
    ir = {"blocks": wide + [_blk("p0-b2", "paragraph", 0, [60, 600, 190, 700], text=entry + ","),
                            _blk("p1-b1", "paragraph", 1, [60, 60, 190, 200], text="266, 277, 279")]}
    assert join_across_pages(ir) == 1
    ir = {"blocks": wide + [_blk("p0-b2", "paragraph", 0, [60, 600, 460, 700], text=body + " 버전 3"),
                            _blk("p1-b1", "paragraph", 1, [60, 60, 460, 200], text="에서 달라진 점을 살펴본다.")]}
    assert join_across_pages(ir) == 1
