"""Benchmark harness pieces: metrics, EPUB view, Docling adapter (M0b REQ-04/05)."""
from __future__ import annotations

import json
import zipfile

import pytest

from bench.evaluate import char_metrics, code_metrics, order_metrics, table_metrics
from bench.views import view_from_epub, view_from_ir
from techbook import schemas
from techbook.engines.docling_adapter import to_ir


def test_code_metrics_exact_vs_flattened():
    gold = [{"text": "a:\n  b: 1\n  c: 2\n"}, {"text": "img code\n", "image_only": True}]
    exact = code_metrics(gold, ["a:\n  b: 1\n  c: 2\n"])
    assert (exact["code_gold_blocks"], exact["code_exact"], exact["code_lines_exact"], exact["code_indent_signature_ok"]) == (1, 1, 3, 1)
    assert exact["code_in_image_gold"] == 1 and exact["code_in_image_recovered"] == 0
    flat = code_metrics(gold, ["a: b: 1 c: 2"])  # same characters, newlines and indentation lost
    assert flat["code_detected"] == 1 and flat["code_exact"] == 0 and flat["code_lines_exact"] == 0


def test_char_metrics_counts_loss_and_excess():
    m = char_metrics("abc def", "abcdefxx")
    assert m["source_chars"] == 6 and m["char_recall"] == 1.0 and m["char_excess"] == round(2 / 6, 4)
    assert char_metrics("", "x")["char_recall"] is None  # never "100 %" of nothing


def test_order_and_table_metrics():
    o = order_metrics(["first", "second", "third"], "first ... third ... second")
    assert o["anchors_found"] == 3 and o["order_pairs"] == 2 and o["order_score"] == 0.5
    t = table_metrics([{"rows": [["k", "v"], ["a", "1"]]}], [[["k", "v"], ["a", "2"]]])
    assert t["table_detected"] == 1 and t["table_cells_ok"] == 3 and t["table_gold_cells"] == 4


def _epub(tmp_path, body: str):
    p = tmp_path / "t.epub"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                   '<rootfile full-path="OEBPS/c.opf"/></rootfiles></container>')
        z.writestr("OEBPS/c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="a" href="a.xhtml"/></manifest>'
                   '<spine><itemref idref="a"/></spine></package>')
        z.writestr("OEBPS/a.xhtml", f"<html><head><title>x</title></head><body>{body}</body></html>")
    return p


def test_epub_view(tmp_path):
    v = view_from_epub(_epub(tmp_path, "<p>Hello</p><pre><code>a:\n  b: 1</code></pre><table><tr><th>k</th><td>v</td></tr></table><img src='x.png'/>"))
    assert v["code_blocks"] == ["a:\n  b: 1\n"]
    assert v["tables"] == [[["k", "v"]]]
    assert v["figures"] == 1
    assert "Hello" in v["text"] and "x</title>" not in v["text"]


def test_docling_adapter_maps_to_valid_ir():
    doc = {
        "pages": {"1": {"size": {"width": 600, "height": 800}, "page_no": 1}},
        "body": {"children": [{"$ref": "#/texts/0"}, {"$ref": "#/groups/0"}, {"$ref": "#/tables/0"}, {"$ref": "#/pictures/0"}]},
        "furniture": {"children": [{"$ref": "#/texts/2"}]},
        "groups": [{"children": [{"$ref": "#/texts/1"}]}],
        "texts": [
            {"self_ref": "#/texts/0", "label": "section_header", "text": "Title", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 790, "r": 100, "b": 770, "coord_origin": "BOTTOMLEFT"}}]},
            {"self_ref": "#/texts/1", "label": "code", "text": "a: b: 1", "code_language": "yaml", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 700, "r": 100, "b": 650, "coord_origin": "BOTTOMLEFT"}}]},
            {"self_ref": "#/texts/2", "label": "page_footer", "text": "12", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 20, "r": 20, "b": 10, "coord_origin": "BOTTOMLEFT"}}]},
        ],
        "tables": [{"self_ref": "#/tables/0", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 600, "r": 300, "b": 500, "coord_origin": "BOTTOMLEFT"}}],
                    "data": {"num_rows": 1, "num_cols": 2, "table_cells": [
                        {"text": "k", "start_row_offset_idx": 0, "end_row_offset_idx": 1, "start_col_offset_idx": 0, "end_col_offset_idx": 1, "column_header": True},
                        {"text": "v", "start_row_offset_idx": 0, "end_row_offset_idx": 1, "start_col_offset_idx": 1, "end_col_offset_idx": 2}]}}],
        "pictures": [{"self_ref": "#/pictures/0", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 400, "r": 300, "b": 200, "coord_origin": "BOTTOMLEFT"}}]}],
    }
    ir = to_ir(doc, "0" * 64, [41], 100, "test")
    assert schemas.errors("book-ir", ir) == []
    kinds = [b["kind"] for b in ir["blocks"]]
    assert kinds == ["heading", "code", "table", "figure", "page_artifact"]
    head = ir["blocks"][0]
    assert head["source_spans"][0] == {"page_index": 41, "bbox": [10, 10, 100, 30], "order": 0}  # top-left canonical
    code = ir["blocks"][1]
    assert code["content"]["logical_text"] == "a: b: 1\n" and code["qa"]["status"] == "REVIEW_REQUIRED"
    view = view_from_ir(ir)
    assert view["tables"] == [[["k", "v"]]] and view["figures"] == 1 and "12" not in view["text"]


def test_selection_file_is_valid():
    from bench.check_selection import check
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    if not (root / "target").is_dir() or not (root / "bench" / "selection.json").is_file():
        pytest.skip("private corpus not present")
    sel = json.loads((root / "bench" / "selection.json").read_text(encoding="utf-8"))
    assert check(sel, root / "target") == []


def _unit():
    return [{
        "anchors": ["first paragraph here", "second paragraph here", "third paragraph here"],
        "code": [{"text": "a:\n  b: 1\n"}, {"text": "img code\n", "image_only": True}],
        "figures": [{"caption": "Fig 1"}],
        "sequence": ["a0", "f0", "a1", "c0", "a2", "c1"],
    }]


def test_placement_rewards_figures_and_code_in_place():
    from bench.evaluate import placement_metrics
    from bench.views import FIG, code_marker

    good = {"flow": f"first paragraph here {FIG} second paragraph here {code_marker(0)}a:\n  b: 1\n third paragraph here {FIG}",
            "code_blocks": ["a:\n  b: 1\n"]}
    assert placement_metrics(_unit(), good) == {"figure_placed": 1, "code_placed": 1, "code_in_image_placed": 1}


def test_placement_penalises_figures_moved_to_the_end():
    from bench.evaluate import placement_metrics
    from bench.views import FIG, code_marker

    moved = {"flow": f"first paragraph here second paragraph here third paragraph here {code_marker(0)}a:\n  b: 1\n {FIG}",
             "code_blocks": ["a:\n  b: 1\n"]}
    m = placement_metrics(_unit(), moved)
    assert m["figure_placed"] == 0 and m["code_placed"] == 0
    assert m["code_in_image_placed"] == 1  # the trailing window after the last anchor does contain a figure


def test_views_carry_position_markers(tmp_path):
    from bench.views import FIG, code_marker, strip_markers

    v = view_from_epub(_epub(tmp_path, "<p>Intro</p><img src='a.png'/><pre>x = 1</pre><p>Outro</p>"))
    assert v["flow"].index(FIG) < v["flow"].index(code_marker(0)) < v["flow"].index("Outro")
    assert FIG not in v["text"] and strip_markers(v["flow"]) == v["text"]


def test_docling_adapter_keeps_nested_captions_and_labels():
    doc = {
        "pages": {"1": {"size": {"width": 600, "height": 800}, "page_no": 1}},
        "body": {"children": [{"$ref": "#/texts/0"}, {"$ref": "#/pictures/0"}, {"$ref": "#/texts/3"}]},
        "groups": [],
        "texts": [
            {"self_ref": "#/texts/0", "label": "text", "text": "Before", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 790, "r": 100, "b": 770}}]},
            {"self_ref": "#/texts/1", "label": "caption", "text": "Figure 1. Flow", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 500, "r": 100, "b": 490}}]},
            {"self_ref": "#/texts/2", "label": "text", "text": "Client", "prov": [{"page_no": 1, "bbox": {"l": 20, "t": 600, "r": 60, "b": 590}}]},
            {"self_ref": "#/texts/3", "label": "text", "text": "After", "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 400, "r": 100, "b": 390}}]},
        ],
        "tables": [],
        "pictures": [{"self_ref": "#/pictures/0", "children": [{"$ref": "#/texts/1"}, {"$ref": "#/texts/2"}],
                      "prov": [{"page_no": 1, "bbox": {"l": 10, "t": 700, "r": 300, "b": 510}}]}],
    }
    ir = to_ir(doc, "0" * 64, [0], 1, "test")
    assert schemas.errors("book-ir", ir) == []
    assert [b["kind"] for b in ir["blocks"]] == ["paragraph", "figure", "caption", "paragraph"]
    assert ir["blocks"][1]["content"]["alt"] == "Client"
    assert ir["blocks"][2]["content"]["text"] == "Figure 1. Flow"


def test_figure_on_either_side_of_its_caption_is_in_place():
    from bench.evaluate import placement_metrics
    from bench.views import FIG

    unit = [{"anchors": ["before the figure", "Figure 1 caption", "after the figure"], "code": [],
             "figures": [{"caption": "Figure 1 caption text"}], "sequence": ["a0", "a1", "f0", "a2"]}]
    swapped = {"flow": f"before the figure {FIG} Figure 1 caption text after the figure", "code_blocks": []}
    elsewhere = {"flow": f"{FIG} before the figure Figure 1 caption text after the figure", "code_blocks": []}
    assert placement_metrics(unit, swapped)["figure_placed"] == 1
    assert placement_metrics(unit, elsewhere)["figure_placed"] == 0
