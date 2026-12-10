"""The round trip compares what each block says, not only that its element is there."""
from __future__ import annotations

import json
import re
import zipfile

from techbook.qa.checks import roundtrip
from tests.test_review import book  # noqa: F401 - fixture


def _changed(epub, out, change):
    with zipfile.ZipFile(epub) as zi, zipfile.ZipFile(out, "w") as zo:
        for item in zi.infolist():
            data = zi.read(item)
            if item.filename.endswith(".xhtml"):
                data = change(data.decode("utf-8")).encode("utf-8")
            zo.writestr(item, data)
    return out


def test_a_block_that_kept_its_id_and_lost_its_text_fails_the_round_trip(book, tmp_path):  # noqa: F811
    # every paragraph of an EPUB could be replaced and the check still passed
    out, _ = book
    ir = json.loads((out / "content.json").read_text(encoding="utf-8"))["ir"]
    epub = next(out.glob("*.epub"))
    assert roundtrip(ir, epub)["status"] == "PASS"
    first = {k: next((b for b in ir["blocks"] if b["kind"] == k), None) for k in ("paragraph", "list", "table", "figure")}

    def element(block, tag):
        return re.compile(r'(<%s\b[^>]*\bid="%s"[^>]*>)(.*?)(</%s>)' % (tag, re.escape(block["id"]), tag), re.S)

    para = first["paragraph"]
    r = roundtrip(ir, _changed(epub, tmp_path / "p.epub", lambda t: element(para, "p").sub(r"\1other words\3", t)))
    assert [(i["rule"], i["block_id"]) for i in r["issues"]] == [("roundtrip.text_changed", para["id"])] and r["status"] == "FAIL"
    if first["list"]:  # written without its marker: fewer characters pass, added ones do not
        item = first["list"]
        r = roundtrip(ir, _changed(epub, tmp_path / "l.epub", lambda t: element(item, "li").sub(r"\1\2 and more\3", t)))
        assert [(i["rule"], i["block_id"]) for i in r["issues"]] == [("roundtrip.text_changed", item["id"])]
    if first["table"] and any(c["text"].strip() for c in first["table"]["content"]["cells"]):
        table = first["table"]
        r = roundtrip(ir, _changed(epub, tmp_path / "t.epub", lambda t: element(table, "table").sub(
            lambda m: m.group(1) + re.sub(r"(<t[dh]\b[^>]*>)[^<]+", r"\1", m.group(2), count=1) + m.group(3), t)))
        assert [(i["rule"], i["block_id"]) for i in r["issues"]] == [("roundtrip.table_cell_missing", table["id"])]
    if first["figure"]:
        fig = first["figure"]
        r = roundtrip(ir, _changed(epub, tmp_path / "f.epub", lambda t: element(fig, "figure").sub(
            lambda m: m.group(1) + re.sub(r"<img\b[^>]*/>", "", m.group(2)) + m.group(3), t)))
        assert ("roundtrip.figure_without_image", fig["id"]) in [(i["rule"], i["block_id"]) for i in r["issues"]]
