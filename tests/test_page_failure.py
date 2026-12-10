"""A page that cannot be read is that page's failure, not the book's."""
from __future__ import annotations

import json

from techbook import exitcodes
from techbook.convert import convert
from techbook.engines import native


def test_a_page_that_raises_is_kept_as_a_picture_and_the_rest_is_converted(synthetic_dir, tmp_path, monkeypatch):
    # one page that raised stopped the whole book, with nothing written
    pdf, out, cache = synthetic_dir / "text_mixed.pdf", tmp_path / "book", tmp_path / "cache"
    real = native._classify_page

    def breaks_on_page_1(page, lines, issues, pi, *args, **kwargs):
        if pi == 1 and lines:
            issues.append({"severity": "major", "rule": "left.behind", "message": "", "block_id": None, "page_index": pi, "bbox": None})
            raise ZeroDivisionError("a page this engine cannot read")
        return real(page, lines, issues, pi, *args, **kwargs)

    monkeypatch.setattr(native, "_classify_page", breaks_on_page_1)
    code = convert(pdf, out, tables="native", epubcheck=False, cache_dir=cache)
    assert code != exitcodes.INPUT_FAILURE and next(out.glob("*.epub")).is_file()
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    by_page = {p: [b["kind"] for b in ir["blocks"] if b["source_spans"][0]["page_index"] == p] for p in (0, 1, 2)}
    assert by_page[1] == ["figure"] and "paragraph" in by_page[0] + by_page[2]
    failed = [i for i in qa["issues"] if i["rule"] == "page.failed"]
    assert [(i["page_index"], i["severity"]) for i in failed] == [(1, "critical")] and "ZeroDivisionError" in failed[0]["message"]
    assert not [i for i in qa["issues"] if i["rule"] == "left.behind"]  # what the page added before it failed is taken back
    status = json.loads((out / "run-status.json").read_text(encoding="utf-8"))
    assert status["verified"] is False and code == exitcodes.REVIEW, (code, status)

    # the failed page was not cached: the next run reads it
    monkeypatch.setattr(native, "_classify_page", real)
    convert(pdf, out, tables="native", epubcheck=False, cache_dir=cache)
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    assert [b["kind"] for b in ir["blocks"] if b["source_spans"][0]["page_index"] == 1] != ["figure"]
    assert not [i for i in json.loads((out / "qa-report.json").read_text(encoding="utf-8"))["issues"] if i["rule"] == "page.failed"]
