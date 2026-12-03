"""Validate bench/selection.json (contract AC-02).

Checks: schema validity, file hashes match target/, page ranges inside the
document, dev and holdout never overlap, and per-role page budgets.

    uv run python -m bench.check_selection bench/selection.json [--corpus target]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pypdfium2 as pdfium

from techbook import schemas
from techbook.preflight import sha256_file

# Page budgets per corpus. Corpora without a budget only need both splits to be non-empty.
BUDGETS = {"target6-m0b-2026-11-25": {"technical": {"dev": 4, "holdout": 2}, "general_prose": {"dev": 2, "holdout": 1}}}


def pages_of(ranges, split):
    out = set()
    for r in ranges:
        if r["split"] == split:
            out |= set(range(r["first_page_index"], r["last_page_index"] + 1))
    return out


def check(selection: dict, corpus: Path) -> list[str]:
    errs = [f"schema: {e}" for e in schemas.errors("benchmark-selection", selection)]
    if errs:
        return errs
    seen = set()
    for book in selection["books"]:
        bid = book["book_id"]
        if bid in seen:
            errs.append(f"{bid}: duplicate book_id")
        seen.add(bid)
        path = corpus / book["file_name"]
        if not path.is_file():
            errs.append(f"{bid}: missing file {book['file_name']}")
            continue
        if sha256_file(path) != book["sha256"]:
            errs.append(f"{bid}: sha256 mismatch (selection refers to a different file version)")
        pdf = pdfium.PdfDocument(str(path))
        n = len(pdf)
        pdf.close()
        for r in book["ranges"]:
            if not 0 <= r["first_page_index"] <= r["last_page_index"] < n:
                errs.append(f"{bid}: range {r['first_page_index']}-{r['last_page_index']} outside 0..{n - 1}")
        dev, hold = pages_of(book["ranges"], "dev"), pages_of(book["ranges"], "holdout")
        if dev & hold:
            errs.append(f"{bid}: dev and holdout overlap on pages {sorted(dev & hold)}")
        budget = BUDGETS.get(selection["corpus_id"], {}).get(book["role"])
        if budget and (len(dev) != budget["dev"] or len(hold) != budget["holdout"]):
            errs.append(f"{bid}: expected dev={budget['dev']} holdout={budget['holdout']} pages, got dev={len(dev)} holdout={len(hold)}")
        if not budget and (not dev or not hold):
            errs.append(f"{bid}: both dev and holdout pages are required")
    return errs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("selection", type=Path)
    ap.add_argument("--corpus", type=Path, default=Path("target"))
    ns = ap.parse_args(argv)
    sel = json.loads(ns.selection.read_text(encoding="utf-8"))
    errs = check(sel, ns.corpus)
    for e in errs:
        print("FAIL", e)
    if not errs:
        total = sum(len(pages_of(b["ranges"], s)) for b in sel["books"] for s in ("dev", "holdout"))
        print(f"OK {len(sel['books'])} books, {total} pages, corpus_id={sel['corpus_id']}")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
