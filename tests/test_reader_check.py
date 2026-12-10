"""The layout check of an EPUB in a browser at phone sizes (ADR-087)."""
from __future__ import annotations

import importlib.util
import json
import zipfile
from pathlib import Path

import pytest

from techbook import cli, exitcodes, externals, reader, schemas

CONTAINER = ('<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
             '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
OPF = ('<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0"><manifest>'
       '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/><item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>'
       '<item id="i" href="pic.png" media-type="image/png"/></manifest><spine><itemref idref="b"/><itemref idref="a"/></spine></package>')
A = """<html xmlns="http://www.w3.org/1999/xhtml"><head><title>a</title>
<style>body { margin: 1em; } .keep { break-inside: avoid; } .box { overflow-x: auto; }</style></head><body>
<p id="p1-b1">text <a href="#nowhere">1</a> <a href="b.xhtml#p2-b1">2</a> <a href="b.xhtml#missing">3</a> <a href="c.xhtml">4</a>
<a href="https://example.com/x#y">5</a> <a href="pic.png">6</a> <a href="#p1-b3">7</a></p>
<table id="p1-b2" style="width: 600px"><tr><td>wide</td></tr></table>
<p id="p1-b3">Averyveryveryveryveryveryveryveryveryveryveryveryveryveryveryveryveryveryveryverylongwordwithoutanybreaks</p>
<figure id="p1-b4"><img src="none.png" alt=""/></figure>
<pre id="p1-b5" class="keep">""" + "line\n" * 80 + """</pre>
<div class="box"><table id="p1-b6" style="width: 700px"><tr><td>in a scroll box</td></tr></table></div>
<p id="p1-b7">a paragraph that fits</p>
</body></html>"""
B = '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>b</title></head><body><p id="p2-b1">fits</p></body></html>'


def _layout():
    spec = importlib.util.spec_from_file_location("epub_layout", reader.LAYOUT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def book(tmp_path) -> Path:
    out = tmp_path / "book"
    out.mkdir()
    with zipfile.ZipFile(out / "book.epub", "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", OPF)
        z.writestr("OEBPS/a.xhtml", A)
        z.writestr("OEBPS/b.xhtml", B)
        z.writestr("OEBPS/pic.png", b"png")
    return out


def test_links_to_a_missing_document_or_id_are_listed_and_the_rest_are_not(book, tmp_path):
    layout = _layout()
    root = tmp_path / "unzipped"
    with zipfile.ZipFile(book / "book.epub") as z:
        z.extractall(root)
    docs = layout.spine(root)
    assert [d.name for d in docs] == ["b.xhtml", "a.xhtml"]  # the order of the spine, not of the manifest
    found = layout.broken_links(docs)
    assert [(f["document"], f["block_id"], f["href"]) for f in found] == [
        ("a.xhtml", "p1-b1", "#nowhere"), ("a.xhtml", "p1-b1", "b.xhtml#missing"), ("a.xhtml", "p1-b1", "c.xhtml")]
    assert {f["rule"] for f in found} == {"broken_link"}


def test_the_report_schema_takes_a_report_and_rejects_an_unknown_rule():
    report = {"schema": "techbook.reader-check", "schema_version": "0.1", "epub_sha256": "a" * 64,
              "engine": {"name": "chromium", "version": "1"}, "screens": [{"width": 390, "height": 844, "font_scale": 1.5}],
              "documents": 2, "counts": {"overflow": 1, "broken_link": 1},
              "findings": [{"document": "a.xhtml", "width": 390, "font_scale": 1.5, "rule": "overflow", "block_id": "p1-b2",
                            "tag": "table", "cls": None, "amount": 226},
                           {"document": "a.xhtml", "rule": "broken_link", "block_id": None, "tag": "a", "cls": None, "href": "#x"}]}
    assert schemas.errors("reader-check", report) == []
    report["findings"][0]["rule"] = "ugly"
    assert schemas.errors("reader-check", report)


def test_without_playwright_or_a_book_the_command_says_so(book, tmp_path, monkeypatch, capsys):
    assert cli.main(["reader-check", str(tmp_path)]) == exitcodes.INPUT_FAILURE
    assert "no EPUB" in capsys.readouterr().err
    monkeypatch.setattr(externals, "playwright_python", lambda: None)
    assert cli.main(["reader-check", str(book)]) == exitcodes.INPUT_FAILURE
    assert "TECHBOOK_PLAYWRIGHT_PY" in capsys.readouterr().err
    assert not (book / "reader-check.json").exists()


@pytest.mark.skipif(not externals.is_file(externals.playwright_python()), reason="needs a Python with Playwright")
def test_what_does_not_fit_a_phone_is_found_and_what_fits_is_not(book, capsys):
    status = book / "run-status.json"
    status.write_text('{"reader": {"status": "NOT_TESTED"}}', encoding="utf-8")
    assert cli.main(["reader-check", str(book), "--width", "390", "--font-scale", "1", "--font-scale", "2"]) == exitcodes.OK
    report = json.loads((book / "reader-check.json").read_text(encoding="utf-8"))
    assert schemas.errors("reader-check", report) == []
    assert report["documents"] == 2 and [s["font_scale"] for s in report["screens"]] == [1.0, 2.0]
    at_1 = {(f["rule"], f["block_id"]) for f in report["findings"] if f.get("font_scale", 1.0) == 1.0}
    assert at_1 == {("broken_link", "p1-b1"), ("overflow", "p1-b2"), ("overflow", "p1-b3"), ("broken_image", "p1-b4"),
                    ("taller_than_screen", "p1-b5"), ("scrolls", "p1-b6")}
    wide = next(f for f in report["findings"] if f["block_id"] == "p1-b2")
    assert wide["tag"] == "table" and 200 < wide["amount"] < 260  # 600 px in a 390 px screen with a margin
    taller = [f["amount"] for f in report["findings"] if f["rule"] == "taller_than_screen"]
    assert taller[1] > taller[0]  # a larger text size makes the block taller
    assert report["counts"]["broken_link"] == 3 and "overflow 4" in capsys.readouterr().err
    assert json.loads(status.read_text(encoding="utf-8")) == {"reader": {"status": "NOT_TESTED"}}  # not a reading test


def test_the_engine_is_passed_on_and_its_report_kept_apart(book, monkeypatch, capsys):
    """ADR-095: WebKit's report does not replace Chromium's; a browser not downloaded is said so."""
    import subprocess
    import sys
    from types import SimpleNamespace

    monkeypatch.setattr(externals, "playwright_python", lambda: Path(sys.executable))
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        engine = cmd[cmd.index("--engine") + 1]
        Path(cmd[3]).write_text(json.dumps({"schema": "techbook.reader-check", "schema_version": "0.1", "engine": {"name": engine, "version": "1"},
                                            "screens": [{"width": 390, "height": 844, "font_scale": 1.0}], "documents": 2,
                                            "counts": {}, "findings": []}), encoding="utf-8")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert cli.main(["reader-check", str(book)]) == exitcodes.OK
    assert cli.main(["reader-check", str(book), "--engine", "webkit"]) == exitcodes.OK
    assert [c[c.index("--engine") + 1] for c in seen] == ["chromium", "webkit"]
    assert json.loads((book / "reader-check.json").read_text(encoding="utf-8"))["engine"]["name"] == "chromium"
    assert json.loads((book / "reader-check.webkit.json").read_text(encoding="utf-8"))["engine"]["name"] == "webkit"
    capsys.readouterr()
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: SimpleNamespace(
        returncode=1, stderr="Executable doesn't exist\nPlease run the following command:\n    playwright install\n"))
    assert cli.main(["reader-check", str(book), "--engine", "webkit"]) == exitcodes.INPUT_FAILURE
    assert "-m playwright install webkit" in capsys.readouterr().err
    assert schemas.errors("reader-check", {"schema": "techbook.reader-check", "schema_version": "0.1", "epub_sha256": "a" * 64,
                                           "engine": {"name": "gecko", "version": "1"}, "screens": [], "documents": 0, "counts": {}, "findings": []})
