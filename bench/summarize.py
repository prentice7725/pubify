"""Aggregate bench/<date>/matrix.csv into engine x split totals (numbers only).

Ratios are recomputed from summed numerators and denominators, never averaged.

    uv run python -m bench.summarize bench/2026-11-25
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from pathlib import Path

SUMS = [
    "pages", "source_chars", "code_gold_blocks", "code_detected", "code_exact", "code_gold_lines", "code_lines_exact",
    "code_indent_signature_ok", "code_engine_blocks", "code_in_image_gold", "code_in_image_recovered",
    "table_gold", "table_detected", "table_gold_cells", "table_cells_ok", "table_engine",
    "figure_gold", "figure_engine", "anchors", "anchors_found", "order_pairs",
    "figure_placed", "code_placed", "code_in_image_placed",
]
ENGINE_ORDER = ["native", "native_direct", "native_pandoc", "native_hybrid", "docling", "daikeren", "daikeren_wincwd", "pdf2epub"]


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def summarize(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["engine"], r["split"])].append(r)
    out = []
    for (engine, split), rs in sorted(groups.items(), key=lambda kv: (ENGINE_ORDER.index(kv[0][0]) if kv[0][0] in ENGINE_ORDER else 99, kv[0][1])):
        ok = [r for r in rs if r["status"] == "ok"]
        agg = {"engine": engine, "split": split, "units": len(rs), "units_ok": len(ok)}
        for k in SUMS:
            agg[k] = sum(int(_f(r.get(k)) or 0) for r in ok)
        # weighted char metrics
        sc = agg["source_chars"]
        agg["char_recall"] = round(sum((_f(r["char_recall"]) or 0) * int(_f(r["source_chars"]) or 0) for r in ok) / sc, 4) if sc else None
        agg["char_excess"] = round(sum((_f(r["char_excess"]) or 0) * int(_f(r["source_chars"]) or 0) for r in ok) / sc, 4) if sc else None
        in_order = sum(round((_f(r.get("order_score")) or 0) * int(_f(r.get("order_pairs")) or 0)) for r in ok)
        agg["order_score"] = round(in_order / agg["order_pairs"], 4) if agg["order_pairs"] else None
        agg["elapsed_seconds"] = round(sum(_f(r["elapsed_seconds"]) or 0 for r in rs), 1)
        agg["peak_rss_mb_max"] = max((_f(r["peak_rss_mb"]) or 0) for r in rs)
        agg["network_suspected_units"] = sum(1 for r in rs if str(r.get("network_suspected")) == "True")
        out.append(agg)
    return out


def ratio(n, d):
    return f"{n}/{d}" if d else "–"


def markdown(summary: list[dict]) -> str:
    head = "| engine | split | units ok | char recall | char excess | code exact | code lines exact | code indent ok | code in image | tables found | table cells ok | figures found/gold | figures in place | code in place | anchors found | order | time s | peak RSS MB |\n"
    head += "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|\n"
    lines = []
    for a in summary:
        lines.append(
            f"| {a['engine']} | {a['split']} | {a['units_ok']}/{a['units']} | {a['char_recall']} | {a['char_excess']} | "
            f"{ratio(a['code_exact'], a['code_gold_blocks'])} | {ratio(a['code_lines_exact'], a['code_gold_lines'])} | "
            f"{ratio(a['code_indent_signature_ok'], a['code_gold_blocks'])} | {ratio(a['code_in_image_recovered'], a['code_in_image_gold'])} | "
            f"{ratio(a['table_detected'], a['table_gold'])} | {ratio(a['table_cells_ok'], a['table_gold_cells'])} | "
            f"{a['figure_engine']}/{a['figure_gold']} | {ratio(a['figure_placed'], a['figure_gold'])} | {ratio(a['code_placed'], a['code_gold_blocks'])} | {ratio(a['anchors_found'], a['anchors'])} | {a['order_score']} | "
            f"{a['elapsed_seconds']} | {a['peak_rss_mb_max']} |"
        )
    return head + "\n".join(lines) + "\n"


def main(argv=None) -> int:
    d = Path((argv or sys.argv[1:])[0])
    with (d / "matrix.csv").open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    summary = summarize(rows)
    keys = list(summary[0].keys())
    with (d / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(summary)
    md = markdown(summary)
    (d / "summary.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
