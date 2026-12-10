"""FR-022 style profiles (TR-M2-PROFILE): settings, CSS, conversion and the CLI."""
from __future__ import annotations

import json
import re
import zipfile

import pytest

from techbook.convert import convert, convert_batch
from techbook.publish import profile as P


def _epub(out):
    return next(out.glob("*.epub"))


def _files(epub):
    with zipfile.ZipFile(epub) as z:
        return {n: re.sub(rb'<meta property="dcterms:modified">[^<]*</meta>', b"", z.read(n)) for n in z.namelist()}


def test_default_profile_changes_nothing(synthetic_dir, tmp_path):
    """No profile and --profile default give the same EPUB, file by file (the
    modification time aside), and the QA report records a profile only when asked."""
    pdf = synthetic_dir / "mixed.pdf"
    convert(pdf, tmp_path / "plain", tables="native", epubcheck=False)
    convert(pdf, tmp_path / "named", tables="native", epubcheck=False, profile="default")
    assert _files(_epub(tmp_path / "plain")) == _files(_epub(tmp_path / "named"))
    plain = json.loads((tmp_path / "plain" / "qa-report.json").read_text(encoding="utf-8"))
    named = json.loads((tmp_path / "named" / "qa-report.json").read_text(encoding="utf-8"))
    assert "profile" not in plain and named["profile"]["name"] == "default"
    assert plain["config_hash"] != named["config_hash"]


def test_compact_profile_makes_smaller_images(synthetic_dir, tmp_path):
    pdf = synthetic_dir / "mixed.pdf"
    convert(pdf, tmp_path / "d", tables="native", epubcheck=False)
    convert(pdf, tmp_path / "c", tables="native", epubcheck=False, profile="compact")
    d, c = _files(_epub(tmp_path / "d")), _files(_epub(tmp_path / "c"))
    images = [n for n in d if n.startswith("EPUB/img/")]
    assert images and sum(len(c[n]) for n in images) < sum(len(d[n]) for n in images)
    assert [n for n in d if n.endswith(".xhtml")] == [n for n in c if n.endswith(".xhtml")]


def test_profile_settings_reach_the_style_sheet(tmp_path):
    f = tmp_path / "reader.json"
    f.write_text(json.dumps({"schema": "techbook.style-profile", "schema_version": "0.1", "name": "big", "base": "compact",
                             "code": {"wrap": False, "font_size_em": 0.9},
                             "body": {"font_size_em": 1.1, "line_height": 1.8, "paragraph_spacing_em": 0.6}}), encoding="utf-8")
    prof = P.load(f)
    css = P.css(prof)
    assert prof.name == "big" and prof.dpi == 150  # images come from the compact base
    assert "font-size: 1.1em; line-height: 1.8;" in css and "p { margin: 0.6em 0; }" in css
    assert "font-size: 0.9em" in css and "white-space: pre; overflow-x: auto;" in css and "pre-wrap" not in css
    assert "white-space: pre-wrap" in P.css(P.DEFAULT) and "font-size: 1.1em" not in P.css(P.DEFAULT)


def test_bad_profiles_are_refused(tmp_path):
    with pytest.raises(P.ProfileError):
        P.load("no-such-profile")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema": "techbook.style-profile", "schema_version": "0.1", "images": {"dpi": 5000}}), encoding="utf-8")
    with pytest.raises(P.ProfileError):
        P.load(bad)
    css_injection = tmp_path / "css.json"
    css_injection.write_text(json.dumps({"schema": "techbook.style-profile", "schema_version": "0.1",
                                         "body": {"line_height": "1; } body { display: none"}}), encoding="utf-8")
    with pytest.raises(P.ProfileError):
        P.load(css_injection)


def test_cli_profile_flags_and_restyle(synthetic_dir, tmp_path):
    from techbook.cli import main

    pdf = synthetic_dir / "mixed.pdf"
    out = tmp_path / "book"
    assert main(["convert", str(pdf), "--out", str(out), "--tables", "native", "--no-epubcheck", "--profile", "nope"]) == 3
    assert not out.exists()
    assert main(["convert", str(pdf), "--out", str(out), "--tables", "native", "--no-epubcheck", "--profile", "compact", "--strict"]) == 2
    assert json.loads((out / "qa-report.json").read_text(encoding="utf-8"))["profile"]["name"] == "compact"
    before = (out / "content.json").read_bytes()
    assert main(["restyle", str(out), "--pdf", str(pdf), "--no-epubcheck"]) == 0  # 2 only with --strict
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    assert "profile" not in qa and qa["restyled"]["from_config_hash"]
    assert (out / "content.json").read_bytes() == before
    other = tmp_path / "other.pdf"
    other.write_bytes(pdf.read_bytes() + b"\n% changed\n")
    assert main(["restyle", str(out), "--pdf", str(other)]) == 3


def test_restyle_keeps_the_title_the_book_was_converted_with(synthetic_dir, tmp_path):
    """Another look is not another title (ADR-074): restyle without --title used to
    fall back to the PDF's own title."""
    from techbook.convert import restyle

    pdf, out = synthetic_dir / "text_mixed.pdf", tmp_path / "book"
    convert(pdf, out, tables="native", epubcheck=False, title="내 제목", profile="compact")
    restyle(out, pdf, epubcheck=False)
    with zipfile.ZipFile(_epub(out)) as z:
        opf = z.read(next(n for n in z.namelist() if n.endswith(".opf"))).decode("utf-8")
    assert re.findall(r"<dc:title[^>]*>([^<]*)<", opf) == ["내 제목"]
    build = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))["build"]
    assert build["title"] == "내 제목" and build["profile"] is None  # restyled with the default look


def test_cli_batch_resume_respects_the_profile(synthetic_dir, tmp_path):
    """--resume skips a book converted with the same profile, and converts it again
    when the profile changes; without a profile the hash is the one from before."""
    pdfs = [synthetic_dir / "text_mixed.pdf"]
    out = tmp_path / "books"
    convert_batch(pdfs, out, tables="native", epubcheck=False)
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False)
    status = lambda: json.loads((out / "batch-status.json").read_text(encoding="utf-8"))["books"][0]["status"]  # noqa: E731
    assert status() == "skipped"
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False, profile="compact")
    assert status() == "done"
    convert_batch(pdfs, out, resume=True, tables="native", epubcheck=False, profile="compact")
    assert status() == "skipped"


def test_profile_style_sheet_goes_into_the_epub(synthetic_dir, tmp_path):
    f = tmp_path / "scroll.json"
    f.write_text(json.dumps({"schema": "techbook.style-profile", "schema_version": "0.1", "code": {"wrap": False}}), encoding="utf-8")
    convert(synthetic_dir / "text_mixed.pdf", tmp_path / "b", tables="native", epubcheck=False, profile=f)
    css = _files(_epub(tmp_path / "b"))["EPUB/style.css"].decode("utf-8")
    assert "white-space: pre; overflow-x: auto;" in css
