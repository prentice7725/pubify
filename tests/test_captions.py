"""A caption and its figure on two pages (ADR-049)."""
from __future__ import annotations

from techbook import cleanup


def _blk(bid, kind, page, text="", y=100):
    content = {"text": text} if kind != "figure" else {"asset_id": f"{bid}-img", "origin": "raster", "alt": ""}
    return {"id": bid, "kind": kind, "source_spans": [{"page_index": page, "bbox": [50, y, 400, y + 20], "order": 0}],
            "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []},
            "provenance": {"engine": "native", "engine_version": "t", "transforms": []}, "content": content}


def test_a_caption_closing_a_page_captions_the_figure_opening_the_next():
    ir = {"blocks": [_blk("p0-b1", "paragraph", 0, "次の画像は"), _blk("p0-b2", "caption", 0, "図1: OGPアプリケーションの例", 700),
                     _blk("p0-b3", "page_artifact", 0, "12", 800), _blk("p1-d01", "figure", 1, y=60), _blk("p1-b1", "paragraph", 1, "本文")]}
    assert cleanup.captions_across_pages(ir) == 1
    assert ir["blocks"][1]["content"]["target_block_id"] == "p1-d01"


def test_a_caption_opening_a_page_captions_the_table_closing_the_one_before():
    ir = {"blocks": [_blk("p0-t01", "table", 0, y=600), _blk("p1-b1", "caption", 1, "Table 4. core.editor", 50),
                     _blk("p1-b2", "paragraph", 1, "If you have")]}
    ir["blocks"][0]["content"] = {"n_rows": 1, "n_cols": 1, "cells": [{"row": 0, "col": 0, "text": "x"}], "crop_asset_id": "c"}
    assert cleanup.captions_across_pages(ir) == 1 and ir["blocks"][1]["content"]["target_block_id"] == "p0-t01"


def test_a_captioned_figure_or_a_caption_mid_page_is_left_alone():
    ir = {"blocks": [_blk("p0-b2", "caption", 0, "図1", 700), _blk("p1-d01", "figure", 1, y=60), _blk("p1-b9", "caption", 1, "図2", 90)]}
    ir["blocks"][2]["content"]["target_block_id"] = "p1-d01"
    assert cleanup.captions_across_pages(ir) == 0
    ir = {"blocks": [_blk("p0-b2", "caption", 0, "図1", 300), _blk("p0-b3", "paragraph", 0, "本文", 400), _blk("p1-d01", "figure", 1, y=60)]}
    assert cleanup.captions_across_pages(ir) == 0


def test_an_admonition_icon_marks_the_text_after_it():
    """Pro Git: the Font Awesome "ℹ" beside a note, read as a heading of its own, goes in
    front of the note's text."""
    ir = {"blocks": [_blk("p0-b1", "heading", 0, "ℹ", 300), _blk("p0-b2", "page_artifact", 0, "20", 800),
                     _blk("p0-b3", "paragraph", 0, "Users of RHEL will have to enable the EPEL repository", 300)]}
    assert cleanup.icon_marks(ir) == 1
    assert [b["id"] for b in ir["blocks"]] == ["p0-b2", "p0-b3"]
    assert ir["blocks"][1]["content"]["text"].startswith("ℹ Users of RHEL")


def test_font_awesome_icons_read_as_their_symbols():
    from techbook.engines.native import _ICON_FONT, _ICON_GLYPHS

    assert _ICON_GLYPHS[""] == "ℹ" and _ICON_GLYPHS[""] == "⚠"
    assert _ICON_FONT.search("342f3b+FontAwesome5Free-Solid") and not _ICON_FONT.search("NotoSerif")


def test_text_from_a_broken_font_map_shows_as_the_printed_area():
    """KO-UKRAINE 171쪽: a broken character map gives "[푾�않핂빦…]"; the block shows as a
    picture of the page there, and a figure's alt text in that map goes."""
    garbled = "[푾�않핂빦 짊혿훊픦핞삶(OUN)] 삶풞슲픎 [짊혿픦] 샎픦펞"
    ir = {"blocks": [_blk("p0-b1", "heading", 0, garbled), _blk("p0-d01", "figure", 0),
                     _blk("p0-b2", "paragraph", 0, "1942년 10월 리브네(Rivne)에서 찍은 사진")]}
    ir["blocks"][1]["content"]["alt"] = "칺삶 �쩢킫펞컪 얺퐎"
    assert cleanup.garbled_text(ir) == {"garbled_text_as_image": 1, "garbled_alt_cleaned": 1}
    assert ir["blocks"][0]["kind"] == "figure" and ir["blocks"][0]["content"]["asset_id"] == "p0-b1-img"
    assert ir["blocks"][1]["content"]["alt"] == "" and ir["blocks"][2]["kind"] == "paragraph"
