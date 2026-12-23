"""Ruled tables drawn cell by cell, and open at the sides (ADR-041)."""
from __future__ import annotations

from pubify.engines import native

XS = [105.0, 189.0, 273.0, 357.0, 441.0]  # column edges
YS = [287.0, 268.0, 248.0, 229.0, 210.0]  # row edges, top down


def _h(y, a, b):
    return (a, y - 0.4, b, y + 0.4)


def _v(x, a, b):
    return (x - 0.3, a, x + 0.3, b)


def _cells_rules(outer_sides=False):
    """Rules drawn cell by cell, as KO-GO 384쪽 draws its availability table."""
    h = [_h(y, XS[i], XS[i + 1]) for y in YS for i in range(len(XS) - 1)]
    inner = XS[1:-1] if not outer_sides else XS
    v = [_v(x, YS[j + 1], YS[j]) for x in inner for j in range(len(YS) - 1)]
    return h, v


def test_rules_drawn_cell_by_cell_make_a_table_open_at_the_sides():
    h, v = _cells_rules()
    tables = native._tables(h, v)
    assert len(tables) == 1
    assert tables[0]["cols"] == [105.0, 189.0, 273.0, 357.0, 441.0]  # the rule ends bound the outer columns
    assert tables[0]["rows"] == YS


def test_cell_by_cell_rules_with_sides_are_a_table():
    h, v = _cells_rules(outer_sides=True)
    tables = native._tables(h, v)
    assert len(tables) == 1 and tables[0]["cols"] == XS


def test_boxes_side_by_side_among_other_parts_are_a_chart():
    """Element boxes of a periodic table touch each other, so their edges join into
    rules that cross the group; the next group of boxes 8 pt away makes it a chart."""
    h, v = _cells_rules(outer_sides=True)
    next_group = [_v(449.0, 210.0, 287.0)]
    assert native._tables(h, v + next_group) == []


def test_cells_drawn_around_icons_are_a_picture():
    h, v = _cells_rules(outer_sides=True)
    icons = [(370 + k, 215, 380 + k, 225) for k in range(40)]
    assert native._tables(h, v, icons) == []
    assert native._tables(h, v, [], [(360, 212, 430, 245)]) == []  # a photo in a cell


def test_one_rule_drawn_twice_is_one_rule():
    """The lower rule drawn twice used to count as the two outer rules a table needs."""
    h = [_h(210.0, 105.0, 441.0), _h(210.0, 105.0, 441.0), _h(248.0, 105.0, 189.0), _h(248.0, 273.0, 441.0)]
    v = [_v(x, 210.0, 287.0) for x in (189.0, 273.0, 357.0)]
    assert native._tables(h, v) == []


def test_rules_broken_at_merged_cells_still_mark_a_table_page():
    """PHP 229쪽: the rules of a table with merged cells stop at the spans, and the
    lowest is drawn twice. Counted by position, from the length of their pieces, the
    page has three rules over 40% of its width and goes to Docling."""
    from pubify.engines import hybrid

    h = [_h(443.7, 98.9, 525.3), _h(443.7, 98.9, 525.3), _h(464.07, 98.9, 220.2), _h(464.07, 297.6, 525.3),
         _h(484.35, 152.1, 220.2), _h(484.35, 418.1, 525.3), _h(504.7, 98.9, 298.3), _h(504.7, 418.1, 525.3)]
    assert hybrid._ruled_rows(h, 624.0) == 3
    assert sum(1 for ln in h if ln[2] - ln[0] >= 0.4 * 624.0) == 2  # the old count, by single segments


def test_one_ruled_row_is_a_tail_only_when_asked():
    """The last row of a table that began on the page before: verticals with a rule under
    them and none over (the page break cut it). Only ``one_row`` gives it, marked tail (ADR-144)."""
    h = [(77, 707, 535, 708)]
    v = [(x, 707, x + 1, 727) for x in (77, 231, 278, 409, 534)]
    assert native._tables(h, v) == []
    (tb,) = native._tables(h, v, one_row=True)
    assert tb["tail"] and len(tb["rows"]) == 2 and len(tb["cols"]) == 5
    assert native._tables(h, v[:3], one_row=True) == []  # two columns: a box, not a row of a table
