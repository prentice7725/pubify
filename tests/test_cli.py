"""The command line is easy to start with (ADR-058): no --out needed, pages counted
from 1, exit 0 when no check failed, and pubify doctor."""
from __future__ import annotations

import argparse
import shutil

import pytest

from pubify import externals
from pubify.cli import _pages, main


def test_pages_count_from_one_as_a_pdf_viewer_does():
    assert _pages("1-3,8") == [0, 1, 2, 7]
    assert _pages(" 5 ") == [4]
    for bad in ("0-2", "4-2", "a", "1-"):
        with pytest.raises(argparse.ArgumentTypeError):
            _pages(bad)


def test_convert_without_out_writes_the_epub_here(synthetic_dir, tmp_path, monkeypatch, capsys):
    shutil.copy(synthetic_dir / "text_mixed.pdf", tmp_path / "book.pdf")
    monkeypatch.chdir(tmp_path)
    assert main(["convert", "book.pdf", "--pages", "1-2", "--tables", "native", "--no-epubcheck"]) == 0
    assert (tmp_path / "book.epub").is_file() and (tmp_path / "book.techbook" / "run-status.json").is_file()
    assert "wrote book.epub (EPUBCheck not run" in capsys.readouterr().err
    # converting again replaces its own EPUB; --strict keeps the old exit code
    assert main(["convert", "book.pdf", "--pages", "1", "--tables", "native", "--no-epubcheck", "--strict"]) == 2


def test_convert_without_out_does_not_overwrite_an_epub_it_did_not_make(synthetic_dir, tmp_path, monkeypatch):
    shutil.copy(synthetic_dir / "text_mixed.pdf", tmp_path / "book.pdf")
    (tmp_path / "book.epub").write_bytes(b"a bought book")
    monkeypatch.chdir(tmp_path)
    assert main(["convert", "book.pdf", "--tables", "native", "--no-epubcheck"]) == 3
    assert (tmp_path / "book.epub").read_bytes() == b"a bought book" and not (tmp_path / "book.techbook").exists()


def test_doctor_says_what_is_missing_and_how_to_get_it(tmp_path, monkeypatch, capsys):
    for env in ("TECHBOOK_DOCLING", "TECHBOOK_EPUBCHECK_JAR", "TECHBOOK_EPUBCHECK", "TECHBOOK_JAVA", "TECHBOOK_ENGINES_DIR"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("TECHBOOK_CONFIG", str(tmp_path / "none.json"))
    monkeypatch.setenv("PATH", str(tmp_path))
    externals.config.cache_clear()
    try:
        tools = {t["tool"]: t for t in externals.report()}
        assert not any(t["found"] for t in tools.values())
        assert "NOT_RUN" in tools["EPUBCheck"]["without"] and tools["Docling"]["install"] and "Pandoc" not in tools
        assert main(["doctor"]) == 0
        out = capsys.readouterr().out
        assert "missing  EPUBCheck" in out and "(none; optional)" in out
    finally:
        externals.config.cache_clear()
