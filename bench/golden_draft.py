"""Draft golden annotations and page renders for human review (M0b REQ-02).

Writes, per book, ``tests/golden_private/<BOOK>.draft.json`` (git-ignored) seeded
from the native engine, plus page renders under ``output/golden_review/``.
The draft is NOT a golden: a reviewer edits it into ``<BOOK>.json`` after
comparing every item with the rendered page, and only a human may set
``"verified": true``.

    uv run python -m bench.golden_draft [--books JA-AWS,...]
"""
from __future__ import annotations

import argparse
import json
import unicodedata
from pathlib import Path

import pypdfium2 as pdfium

from techbook.engines.native import extract

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "golden_private"
RENDERS = ROOT / "output" / "golden_review"
ANCHOR_LEN = 14


def anchor(text: str) -> str:
    s = "".join(unicodedata.normalize("NFKC", text).split())
    return s[:ANCHOR_LEN]


def draft_book(book: dict) -> dict:
    pages = sorted({p for r in book["ranges"] for p in range(r["first_page_index"], r["last_page_index"] + 1)})
    src = ROOT / "target" / book["file_name"]
    ir = extract(src, pages)["ir"]
    units: dict[str, dict] = {str(p): {"anchors": [], "code": [], "tables": [], "figures": [], "notes": []} for p in pages}
    by_id = {b["id"]: b for b in ir["blocks"]}
    for b in ir["blocks"]:
        u = units[str(b["source_spans"][0]["page_index"])]
        c = b["content"]
        if b["kind"] in ("heading", "paragraph", "list", "caption", "footnote") and len(anchor(c["text"])) >= 6:
            u["anchors"].append(anchor(c["text"]))
        elif b["kind"] == "code":
            u["code"].append({"text": c["logical_text"], "image_only": False, "basis": "native_draft"})
        elif b["kind"] == "table":
            grid: dict[int, dict[int, str]] = {}
            for cell in c["cells"]:
                grid.setdefault(cell["row"], {})[cell["col"]] = cell["text"]
            u["tables"].append({"rows": [[grid[r].get(k, "") for k in range(max(grid[r]) + 1)] for r in sorted(grid)], "image_only": False, "basis": "native_draft"})
        elif b["kind"] == "figure":
            cap = next((x["content"]["text"] for x in by_id.values() if x["kind"] == "caption" and x["content"].get("target_block_id") == b["id"]), None)
            u["figures"].append({"caption": cap, "origin": c["origin"], "basis": "native_draft"})
    return {"book_id": book["book_id"], "file_sha256": book["sha256"], "verified": False, "author": "claude-draft", "reviewed_by": None, "units": units}


def render(book: dict) -> None:
    pages = sorted({p for r in book["ranges"] for p in range(r["first_page_index"], r["last_page_index"] + 1)})
    pdf = pdfium.PdfDocument(str(ROOT / "target" / book["file_name"]))
    d = RENDERS / book["book_id"]
    d.mkdir(parents=True, exist_ok=True)
    for p in pages:
        out = d / f"p{p}.png"
        if not out.exists():
            pdf[p].render(scale=2.0).to_pil().save(out)
    pdf.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--books")
    ns = ap.parse_args(argv)
    sel = json.loads((ROOT / "bench" / "selection.json").read_text(encoding="utf-8"))
    GOLDEN.mkdir(parents=True, exist_ok=True)
    for book in sel["books"]:
        if ns.books and book["book_id"] not in ns.books.split(","):
            continue
        (GOLDEN / f"{book['book_id']}.draft.json").write_text(json.dumps(draft_book(book), ensure_ascii=False, indent=1), encoding="utf-8")
        render(book)
        print("drafted", book["book_id"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
