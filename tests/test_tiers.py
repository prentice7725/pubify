"""Book tiers (TR-M3-TIERS, ADR-027): suggestion, override, tier 3 kept as PDF, criteria docs."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from techbook import exitcodes, schemas, tiers
from techbook.convert import convert, convert_batch

ROOT = Path(__file__).resolve().parents[1]


def _f(area=0.0, heavy=0.0, figs=0.0, code=0.0, text=500.0):
    return {"pages": 100, "figure_area_share": area, "figure_heavy_pages": heavy, "figures_per_page": figs,
            "code_lines_per_page": code, "text_chars_per_page": text}


@pytest.mark.parametrize("f, tier", [
    # measured on the 17 books (native IR, 2026-11-28): picture books, IT books, general books
    (_f(area=0.44, heavy=0.14, figs=4.1), 3),           # quick cooking
    (_f(area=0.36, heavy=0.23, figs=1.54), 3),          # home cooking
    (_f(area=0.28, heavy=0.33, figs=0.43), 3),          # KO-SCP
    (_f(area=0.15, heavy=0.03, figs=2.10), 3),          # retro game encyclopedia
    (_f(area=0.21, heavy=0.13, figs=1.61, code=10.1), 1),  # KO-PHP: many screenshots, still IT
    (_f(area=0.18, heavy=0.02, figs=1.0, code=2.0), 1),    # KO-GODOT
    (_f(area=0.19, heavy=0.06, figs=0.72), 2),          # AWS guide without code: declared 1 in the file
    (_f(area=0.01, heavy=0.01, figs=0.12), 2),          # history
    (_f(text=0.0, area=1.0), 3),                        # scanned, no text layer
    # just under / at each threshold
    (_f(area=0.249), 2), (_f(area=0.25), 3), (_f(heavy=0.149), 2), (_f(heavy=0.15), 3),
    (_f(figs=2.0, code=0.9), 3), (_f(figs=2.0, code=1.0), 1), (_f(figs=1.99), 2), (_f(text=19.9), 3), (_f(text=20.0), 2),
    # a few sample pages (bench excerpts) are never a picture book
    (dict(_f(area=0.9), pages=29), 2), (dict(_f(area=0.9, code=3.0), pages=29), 1), (dict(_f(area=0.9), pages=30), 3),
])
def test_suggestion(f, tier):
    assert tiers.suggest(f)[0] == tier


def test_features_from_an_ir():
    page = {"page_index": 0, "canonical_width": 100.0, "canonical_height": 100.0}
    blocks = [{"kind": "figure", "source_spans": [{"page_index": 0, "bbox": [0, 0, 100, 60]}], "content": {}},
              {"kind": "code", "source_spans": [{"page_index": 1, "bbox": [0, 0, 1, 1]}], "content": {"line_count": 3, "logical_text": "a\nb\nc\n"}},
              {"kind": "paragraph", "source_spans": [{"page_index": 1, "bbox": [0, 0, 1, 1]}], "content": {"text": "x" * 40}},
              {"kind": "page_artifact", "source_spans": [{"page_index": 1, "bbox": [0, 0, 1, 1]}], "content": {"text": "y" * 99}}]
    f = tiers.features({"pages": [page, dict(page, page_index=1)], "blocks": blocks})
    assert f == {"pages": 2, "figure_area_share": 0.3, "figure_heavy_pages": 0.5, "figures_per_page": 0.5,
                 "code_lines_per_page": 1.5, "text_chars_per_page": 23.0}


def test_declared_tier_overrides_the_suggestion(synthetic_dir, tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    pdf = folder / "book.pdf"
    shutil.copy(synthetic_dir / "text_mixed.pdf", pdf)  # code -> suggested 1
    ir = {"pages": [{"page_index": 0, "canonical_width": 10.0, "canonical_height": 10.0}],
          "blocks": [{"kind": "code", "source_spans": [], "content": {"line_count": 5, "logical_text": "x" * 50}}]}
    assert tiers.decide(ir, pdf)["applied"] == 1 and tiers.decide(ir, pdf)["decided_by"] == "suggestion"
    (folder / tiers.TIERS_FILE).write_text(json.dumps({"schema": "techbook.tiers", "schema_version": "0.1", "books": {"book.pdf": 2}}), encoding="utf-8")
    rec = tiers.decide(ir, pdf)
    assert (rec["applied"], rec["suggested"], rec["declared"]) == (2, 1, 2) and rec["decided_by"].endswith(tiers.TIERS_FILE)
    assert tiers.decide(ir, pdf, tier=3)["applied"] == 3  # --tier wins over the file
    other = tmp_path / "mine.json"
    other.write_text(json.dumps({"schema": "techbook.tiers", "schema_version": "0.1", "books": {"book.pdf": 3}}), encoding="utf-8")
    assert tiers.decide(ir, pdf, tiers_file=other)["applied"] == 3
    other.write_text(json.dumps({"schema": "techbook.tiers", "schema_version": "0.1", "books": {"book.pdf": 4}}), encoding="utf-8")
    with pytest.raises(tiers.TierError):
        tiers.decide(ir, pdf, tiers_file=other)
    with pytest.raises(tiers.TierError):
        tiers.decide(ir, pdf, tiers_file=tmp_path / "missing.json")


def test_kept_tier3_book_is_not_converted(synthetic_dir, tmp_path):
    pdf = synthetic_dir / "text_mixed.pdf"
    out = tmp_path / "book"
    out.mkdir()
    (out / "old.epub").write_bytes(b"from before")  # the folder is replaced as a whole
    assert convert(pdf, out, tables="native", epubcheck=False, tier=3) == exitcodes.OK
    assert sorted(p.name for p in out.iterdir()) == ["kept-pdf.json"]
    kept = json.loads((out / "kept-pdf.json").read_text(encoding="utf-8"))
    assert schemas.errors("kept-pdf", kept) == []
    assert kept["tier"]["applied"] == 3 and kept["tier"]["decided_by"] == "--tier" and "--force" in kept["message"]
    assert convert(pdf, out, tables="native", epubcheck=False, tier=3, force=True) == 2
    assert next(out.glob("*.epub")) and not (out / "kept-pdf.json").exists()


def _picture_book(synthetic_dir, path, copies=10):
    """mixed.pdf (half its page area is pictures) repeated into a book of 40 pages."""
    import pypdfium2 as pdfium

    src = pdfium.PdfDocument(str(synthetic_dir / "mixed.pdf"))
    doc = pdfium.PdfDocument.new()
    for _ in range(copies):
        doc.import_pages(src)
    doc.save(str(path))
    doc.close()
    src.close()


def test_kept_by_suggestion_and_the_cli(synthetic_dir, tmp_path):
    """A picture book in a folder without a tiers file is suggested 3 and kept; the CLI
    says so and exits 0; --force converts it. Its first four pages alone are not kept."""
    from techbook.cli import main

    folder = tmp_path / "in"
    folder.mkdir()
    _picture_book(synthetic_dir, folder / "pictures.pdf")
    shutil.copy(synthetic_dir / "mixed.pdf", folder / "sample.pdf")
    assert main(["convert", str(folder / "sample.pdf"), "--out", str(tmp_path / "s"), "--tables", "native", "--no-epubcheck", "--strict"]) == 2
    out = tmp_path / "book"
    assert main(["convert", str(folder / "pictures.pdf"), "--out", str(out), "--tables", "native", "--no-epubcheck"]) == 0
    assert (out / "kept-pdf.json").exists() and not list(out.glob("*.epub"))
    assert main(["convert", str(folder / "pictures.pdf"), "--out", str(out), "--tables", "native", "--no-epubcheck", "--force"]) == 0
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["tier"]["applied"] == 3 and qa["tier"]["suggested"] == 3
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert main(["convert", str(folder / "pictures.pdf"), "--out", str(out), "--tiers", str(bad)]) == exitcodes.INPUT_FAILURE


def test_kept_in_a_batch(synthetic_dir, tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    _picture_book(synthetic_dir, folder / "pictures.pdf")
    shutil.copy(synthetic_dir / "text_mixed.pdf", folder / "code.pdf")
    out = tmp_path / "books"
    lines = []
    assert convert_batch([folder / "code.pdf", folder / "pictures.pdf"], out, progress=lines.append, tables="native", epubcheck=False) == 2
    st = json.loads((out / "batch-status.json").read_text(encoding="utf-8"))
    assert schemas.errors("batch-status", st) == []
    assert [(b["status"], b["exit_code"]) for b in st["books"]] == [("done", 2), ("kept_pdf", 0)]
    assert st["counts"]["kept_pdf"] == 1 and "keep as PDF" in st["books"][1]["reason"]
    assert any("pictures.pdf: kept_pdf" in ln for ln in lines)
    convert_batch([folder / "code.pdf", folder / "pictures.pdf"], out, resume=True, tables="native", epubcheck=False)
    st = json.loads((out / "batch-status.json").read_text(encoding="utf-8"))
    assert [b["status"] for b in st["books"]] == ["skipped", "kept_pdf"]
    convert_batch([folder / "pictures.pdf"], out, resume=True, force=True, tables="native", epubcheck=False)
    assert json.loads((out / "batch-status.json").read_text(encoding="utf-8"))["books"][0]["status"] == "done"


def test_tiers_one_and_two_convert_as_before(synthetic_dir, tmp_path):
    """Deciding a tier changes nothing in the EPUB of a book that is converted."""
    import re
    import zipfile

    def files(out):
        with zipfile.ZipFile(next(out.glob("*.epub"))) as z:
            return {n: re.sub(rb'<meta property="dcterms:modified">[^<]*</meta>', b"", z.read(n)) for n in z.namelist()}

    pdf = synthetic_dir / "text_mixed.pdf"
    convert(pdf, tmp_path / "a", tables="native", epubcheck=False)
    convert(pdf, tmp_path / "b", tables="native", epubcheck=False, tier=2)
    assert files(tmp_path / "a") == files(tmp_path / "b")
    qa = json.loads((tmp_path / "b" / "qa-report.json").read_text(encoding="utf-8"))
    assert qa["tier"]["applied"] == 2 and qa["tier"]["suggested"] == 1


def test_criteria_are_written_down():
    adr = (ROOT / "docs" / "DECISIONS.md").read_text(encoding="utf-8")
    assert "## ADR-027" in adr
    section = adr.split("## ADR-027", 1)[1].split("\n## ", 1)[0]
    for word in ("techbook-tiers.json", "kept-pdf.json", "0.25", "0.15", "h1", "Yomu", "READER_CHECKLIST.md"):
        assert word in section, word
    checklist = (ROOT / "docs" / "READER_CHECKLIST.md").read_text(encoding="utf-8")
    for word in ("Yomu", "Apple Books", "리디북스", "1등급", "2등급", "record-reader"):
        assert word in checklist, word
