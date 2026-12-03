"""Fidelity metrics shared by `techbook convert --golden` and the benchmark (bench/evaluate.py).

Every ratio is returned with its denominator so "0 of 0" is never shown as 100 %.
"""
from __future__ import annotations

import difflib
import unicodedata
from collections import Counter


def _norm(s: str) -> str:
    return "".join(unicodedata.normalize("NFKC", s).split())


def char_metrics(source_text: str, out_text: str) -> dict:
    src, out = Counter(_norm(source_text)), Counter(_norm(out_text))
    total = sum(src.values())
    hit = sum(min(n, out[c]) for c, n in src.items())
    excess = sum(max(0, n - src[c]) for c, n in out.items())
    return {"source_chars": total, "char_recall": round(hit / total, 4) if total else None, "char_excess": round(excess / total, 4) if total else None}


def _code_lines(s: str) -> list[str]:
    lines = [ln.rstrip() for ln in s.replace("\r\n", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return lines


def match_code(golden_blocks: list[dict], engine_blocks: list[str]) -> dict[int, int]:
    """Greedy one-to-one match: golden index -> engine index (similarity >= 0.6).

    Image-only golden blocks are matched too, so a recovered (OCR'd) block counts.
    """
    used: set[int] = set()
    out: dict[int, int] = {}
    for gi, g in enumerate(golden_blocks):
        g_flat = _norm(g["text"])
        best, best_i = 0.0, None
        for i, e in enumerate(engine_blocks):
            if i in used:
                continue
            r = difflib.SequenceMatcher(None, g_flat, _norm(e), autojunk=False).ratio()
            if r > best:
                best, best_i = r, i
        if best_i is not None and best >= 0.6:
            used.add(best_i)
            out[gi] = best_i
    return out


def code_metrics(golden_blocks: list[dict], engine_blocks: list[str]) -> dict:
    text_gold = [g for g in golden_blocks if not g.get("image_only")]
    image_gold = [g for g in golden_blocks if g.get("image_only")]
    detected = exact = lines_total = lines_exact = indent_ok = 0
    matches = match_code(text_gold, engine_blocks)
    for gi, g in enumerate(text_gold):
        g_lines = _code_lines(g["text"])
        lines_total += len(g_lines)
        best_i = matches.get(gi)
        if best_i is None:
            continue
        detected += 1
        e_lines = _code_lines(engine_blocks[best_i])
        if e_lines == g_lines:
            exact += 1
        sm = difflib.SequenceMatcher(None, g_lines, e_lines, autojunk=False)
        matched = sum(bl.size for bl in sm.get_matching_blocks())
        lines_exact += matched
        g_sig = [len(x) - len(x.lstrip(" ")) for x in g_lines]
        e_sig = [len(x) - len(x.lstrip(" ")) for x in e_lines]
        indent_ok += int(g_sig == e_sig)
    recovered = 0
    for g in image_gold:
        g_flat = _norm(g["text"])
        if any(difflib.SequenceMatcher(None, g_flat, _norm(e), autojunk=False).ratio() >= 0.6 for e in engine_blocks):
            recovered += 1
    return {
        "code_gold_blocks": len(text_gold),
        "code_detected": detected,
        "code_exact": exact,
        "code_gold_lines": lines_total,
        "code_lines_exact": lines_exact,
        "code_indent_signature_ok": indent_ok,
        "code_engine_blocks": len(engine_blocks),
        "code_in_image_gold": len(image_gold),
        "code_in_image_recovered": recovered,
    }


def table_metrics(golden_tables: list[dict], engine_tables: list[list[list[str]]]) -> dict:
    text_gold = [t for t in golden_tables if not t.get("image_only")]
    detected = cells_total = cells_ok = 0
    used: set[int] = set()
    for g in text_gold:
        g_cells = [_norm(c) for row in g["rows"] for c in row if _norm(c)]  # empty (merged/blank) cells are not scored
        cells_total += len(g_cells)
        best, best_i = 0.0, None
        for i, e in enumerate(engine_tables):
            if i in used:
                continue
            e_cells = Counter(_norm(c) for row in e for c in row)
            hit = sum(1 for c in g_cells if e_cells[c] > 0)
            r = hit / len(g_cells) if g_cells else 0
            if r > best:
                best, best_i = r, i
        if best_i is None or best < 0.5:
            continue
        used.add(best_i)
        detected += 1
        e = engine_tables[best_i]
        for r, row in enumerate(g["rows"]):
            for c, cell in enumerate(row):
                if _norm(cell) and r < len(e) and c < len(e[r]) and _norm(e[r][c]) == _norm(cell):
                    cells_ok += 1
    return {
        "table_gold": len(text_gold), "table_detected": detected, "table_gold_cells": cells_total, "table_cells_ok": cells_ok,
        "table_in_image_gold": len(golden_tables) - len(text_gold), "table_engine": len(engine_tables),
    }


def figure_metrics(golden_figures: list[dict], engine_count: int) -> dict:
    n = len(golden_figures)
    return {"figure_gold": n, "figure_engine": engine_count, "figure_recall_count": round(min(n, engine_count) / n, 4) if n else None}


def order_metrics(anchors: list[str], out_text: str) -> dict:
    flat = _norm(out_text)
    positions = []
    for a in anchors:
        p = flat.find(_norm(a))
        positions.append(p if p >= 0 else None)
    found = [p for p in positions if p is not None]
    pairs = [(a, b) for a, b in zip(positions, positions[1:]) if a is not None and b is not None]
    in_order = sum(1 for a, b in pairs if b > a)
    return {
        "anchors": len(anchors), "anchors_found": len(found),
        "anchor_recall": round(len(found) / len(anchors), 4) if anchors else None,
        "order_pairs": len(pairs), "order_score": round(in_order / len(pairs), 4) if pairs else None,
    }
