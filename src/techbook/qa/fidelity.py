"""Golden fidelity for `techbook convert --golden-dir` (fills the fidelity axis).

Golden files whose ``file_sha256`` matches the source are used; only their pages
that are in the conversion count. The axis is scoped to those pages:

* FAIL            any golden code block (text layer) not reproduced exactly (FR-005)
* REVIEW_REQUIRED code matches, but a table cell, figure or image-only item is
                  not fully reproduced (image fallbacks always need a look)
* PASS            everything in scope matches
"""
from __future__ import annotations

import json
from pathlib import Path

from techbook.qa.metrics import code_metrics, table_metrics


def load_golden(dirs: list[Path], source_sha256: str) -> list[dict]:
    out = []
    for d in dirs:
        for p in sorted(Path(d).glob("*.json")):
            if p.name.endswith(".draft.json"):
                continue
            g = json.loads(p.read_text(encoding="utf-8"))
            if g.get("file_sha256") == source_sha256:
                out.append(g)
    return out


def _ir_tables(blocks: list[dict]) -> list[list[list[str]]]:
    out = []
    for b in blocks:
        grid: dict[int, dict[int, str]] = {}
        for c in b["content"]["cells"]:
            grid.setdefault(c["row"], {})[c["col"]] = c["text"]
        out.append([[grid[r].get(k, "") for k in range(max(grid[r]) + 1)] for r in sorted(grid)])
    return out


def evaluate(ir: dict, goldens: list[dict]) -> dict:
    pages_in_ir = {p["page_index"] for p in ir["pages"]}
    by_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        by_page.setdefault(b["source_spans"][0]["page_index"], []).append(b)
    totals = {"code_gold_blocks": 0, "code_exact": 0, "code_in_image_gold": 0, "table_gold": 0, "table_gold_cells": 0, "table_cells_ok": 0,
              "figure_gold": 0, "figure_found": 0}
    scope_pages, unverified = [], 0
    for g in goldens:
        for page, unit in g["units"].items():
            pi = int(page)
            if pi not in pages_in_ir:
                continue
            scope_pages.append(pi)
            unverified += int(not g.get("verified"))
            blocks = by_page.get(pi, [])
            cm = code_metrics(unit.get("code", []), [b["content"]["logical_text"] for b in blocks if b["kind"] == "code"])
            tm = table_metrics(unit.get("tables", []), _ir_tables([b for b in blocks if b["kind"] == "table"]))
            totals["code_gold_blocks"] += cm["code_gold_blocks"]
            totals["code_exact"] += cm["code_exact"]
            totals["code_in_image_gold"] += cm["code_in_image_gold"]
            totals["table_gold"] += tm["table_gold"]
            totals["table_gold_cells"] += tm["table_gold_cells"]
            totals["table_cells_ok"] += tm["table_cells_ok"]
            totals["figure_gold"] += len(unit.get("figures", []))
            totals["figure_found"] += min(len(unit.get("figures", [])), sum(1 for b in blocks if b["kind"] == "figure"))
    if not scope_pages:
        return {"status": "NOT_EVALUATED", "totals": totals}
    code_misses = totals["code_gold_blocks"] - totals["code_exact"]
    partial = (totals["table_cells_ok"] < totals["table_gold_cells"] or totals["figure_found"] < totals["figure_gold"]
               or totals["code_in_image_gold"] > 0 or unverified > 0)
    status = "FAIL" if code_misses else ("REVIEW_REQUIRED" if partial else "PASS")
    return {
        "status": status,
        "scope": {"pages": sorted(set(scope_pages)), "golden_set_id": "+".join(sorted({g.get("corpus_id", "target6-m0b-2026-11-25") for g in goldens})),
                  "golden_coverage": round(len(set(scope_pages)) / len(pages_in_ir), 4)},
        "open_critical_issues": code_misses,
        "totals": totals,
        "unverified_golden_pages": unverified,
    }
