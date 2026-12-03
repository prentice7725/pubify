"""Metrics for one engine on one run unit (book x split).

Golden-free (review v0.2 R-01):
  * char_recall  - share of source text-layer characters (multiset, NFKC, no
                   whitespace) that appear in the engine output
  * char_excess  - output characters not accounted for by the source, relative
                   to source size (duplication, invented text)

Golden-based (draft golden until a human marks it verified):
  * code_*       - per golden code block that exists in the text layer
  * code_in_image_recovered - golden code that is only an image in the PDF
  * table_*      - detection and cell accuracy
  * figure_recall_count - min(found, expected) / expected  (count-based, weak)
  * anchor_recall / order_score - reading order from ordered text anchors

Every ratio carries its denominator so "0 of 0" is never shown as 100 %.
"""
from __future__ import annotations

from techbook.qa.metrics import (  # noqa: F401  (re-exported for bench users)
    _code_lines,
    _norm,
    char_metrics,
    code_metrics,
    figure_metrics,
    match_code,
    order_metrics,
    table_metrics,
)


def _find_anchors(anchors: list[str], flat: str) -> list[int | None]:
    """Positions of anchors in order; each search starts after the previous hit so
    repeated phrases resolve to the right occurrence."""
    out, start = [], 0
    for a in anchors:
        p = flat.find(_norm(a), start)
        if p < 0:
            p = flat.find(_norm(a))  # out of order: still record where it is
        out.append(p if p >= 0 else None)
        if p is not None and p >= 0:
            start = max(start, p + 1)
    return out


def placement_metrics(golden_units: list[dict], view: dict) -> dict:
    """Is each golden figure / code block shown between the prose around it?

    The golden ``sequence`` interleaves text anchors (aN), code (cN) and figures
    (fN). For every figure or code item, the nearest preceding and following
    anchors that the engine output contains bound a window in ``view["flow"]``;
    the item is placed if the matching marker lies inside that window.
    """
    from bench.views import CODE, FIG, code_marker

    flow = view.get("flow")
    if flow is None:
        return {}
    flat = _norm(flow)
    items: list[tuple[str, object]] = []  # ("a", text) | ("f", fig) | ("c", code)
    for u in golden_units:
        seq = u.get("sequence") or ([f"a{i}" for i in range(len(u["anchors"]))] + [f"c{i}" for i in range(len(u["code"]))] + [f"f{i}" for i in range(len(u["figures"]))])
        for tok in seq:
            kind, idx = tok[0], int(tok[1:])
            items.append((kind, u["anchors"][idx] if kind == "a" else u["code"][idx] if kind == "c" else u["figures"][idx]))
    anchor_idx = [i for i, (k, _) in enumerate(items) if k == "a"]
    pos = dict(zip(anchor_idx, _find_anchors([items[i][1] for i in anchor_idx], flat)))

    text_codes = [x for k, x in items if k == "c" and not x.get("image_only")]
    matches = match_code(text_codes, view["code_blocks"])
    code_seen = 0
    res = {"figure_placed": 0, "code_placed": 0, "code_in_image_placed": 0}
    def own_caption(j: int, fig: dict) -> bool:
        cap = fig.get("caption")
        return bool(cap) and _norm(cap).startswith(_norm(items[j][1]))

    for i, (kind, item) in enumerate(items):
        if kind == "a":
            continue
        # A figure's own caption may sit above or below it; it is not used as a bound,
        # so only the surrounding prose decides whether the figure is in place.
        usable = [j for j in anchor_idx if pos.get(j) is not None and not (kind == "f" and own_caption(j, item))]
        lo = next((pos[j] + len(_norm(items[j][1])) for j in reversed(usable) if j < i), 0)
        hi = next((pos[j] for j in usable if j > i), len(flat))
        window = flat[lo:hi] if hi >= lo else ""
        if kind == "f":
            res["figure_placed"] += int(FIG in window)
        elif item.get("image_only"):
            res["code_in_image_placed"] += int(FIG in window or CODE in window)
        else:
            m = matches.get(code_seen)
            code_seen += 1
            res["code_placed"] += int(m is not None and _norm(code_marker(m)) in window)
    return res


def evaluate(view: dict, source_text: str, golden_units: list[dict] | None) -> dict:
    row = char_metrics(source_text, view["text"])
    if golden_units is None:
        return row
    code_g = [c for u in golden_units for c in u.get("code", [])]
    tables_g = [t for u in golden_units for t in u.get("tables", [])]
    figs_g = [f for u in golden_units for f in u.get("figures", [])]
    anchors = [a for u in golden_units for a in u.get("anchors", [])]
    row.update(code_metrics(code_g, view["code_blocks"]))
    row.update(table_metrics(tables_g, view["tables"]))
    row.update(figure_metrics(figs_g, view["figures"]))
    row.update(order_metrics(anchors, view["text"]))
    row.update(placement_metrics(golden_units, view))
    return row
