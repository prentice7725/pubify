"""Quick regression check for layout rules: the finished IR of many books, without EPUB.

    uv run python -m pubify.tools.quickcheck snap SNAPSHOT.json PDF... [--cache-dir D] [--jobs N] [--tables hybrid|native]
    uv run python -m pubify.tools.quickcheck diff BEFORE.json AFTER.json

``snap`` runs the real conversion pipeline up to the finished IR (native, the table
hybrid with its cached Docling results, cleanup, front matter, sections) for every
book in parallel and stores one line per block: page, kind, the first 50
characters and a hash of the whole text (a table's cells, a figure's alternative
text). ``diff`` prints, per book, the change in block counts by kind and the pages
whose blocks changed; pages where only text past the first 50 characters or inside
a table changed are listed apart. A snapshot from before the hashes is compared
without them. Rendering, EPUBCheck and the round trip are left to the
full batch run before a commit. Snapshots hold book text: keep them out of git.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


def _blocks(pdf: str, cache_dir: str | None, tables: str) -> tuple[str, list | str]:
    from pubify.convert import block_target, convert

    with tempfile.TemporaryDirectory(prefix="pubify-quick-") as tmp:
        out = Path(tmp) / "book"
        code = convert(Path(pdf), out, epubcheck=False, cache_dir=Path(cache_dir) if cache_dir else None, tables=tables, stop_after_ir=True)
        if not (out / "ir.json").exists():
            return Path(pdf).name, f"failed with exit {code}"
        ir = json.loads((out / "ir.json").read_text(encoding="utf-8"))
    rows = [[b["source_spans"][0]["page_index"], b["kind"],
             (b["content"].get("text") or b["content"].get("logical_text") or b["content"].get("alt") or "")[:50],
             block_target(b)["sha256"][:16]] for b in ir["blocks"]]
    return Path(pdf).name, rows


def snap(out: Path, pdfs: list[str], cache_dir: str | None, jobs: int, tables: str) -> int:
    # the books already take the processors: each worker reads its pages itself (ADR-107)
    from pubify.convert import _batch_worker

    with ProcessPoolExecutor(max_workers=max(1, min(jobs, len(pdfs))), initializer=_batch_worker) as pool:
        results = dict(pool.map(_blocks, pdfs, [cache_dir] * len(pdfs), [tables] * len(pdfs)))
    failed = {k: v for k, v in results.items() if isinstance(v, str)}
    for name, why in failed.items():
        print(f"{name}: {why}", file=sys.stderr)
    out.write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")
    print(f"{len(results) - len(failed)} books -> {out}")
    return 1 if failed else 0


def diff(before: Path, after: Path) -> int:
    a = json.loads(before.read_text(encoding="utf-8"))
    b = json.loads(after.read_text(encoding="utf-8"))
    changed_books = 0
    for name in sorted(set(a) | set(b)):
        ra, rb = a.get(name), b.get(name)
        if not isinstance(ra, list) or not isinstance(rb, list):
            print(f"{name}: missing or failed in one snapshot")
            changed_books += 1
            continue
        if any(len(r) < 4 for r in ra + rb):  # a snapshot from before the hashes: compare what both hold
            ra, rb = [r[:3] for r in ra], [r[:3] for r in rb]
        if ra == rb:
            continue
        changed_books += 1
        ca, cb = collections.Counter(r[1] for r in ra), collections.Counter(r[1] for r in rb)
        delta = {k: cb[k] - ca[k] for k in sorted(set(ca) | set(cb)) if cb[k] != ca[k]}
        pages_a, pages_b = collections.defaultdict(list), collections.defaultdict(list)
        for row in ra:
            pages_a[row[0]].append(row)
        for row in rb:
            pages_b[row[0]].append(row)
        pages = sorted(p for p in set(pages_a) | set(pages_b) if pages_a[p] != pages_b[p])
        # pages that look the same by kind and first characters: the change is further in the text
        deep = [p for p in pages if [r[:3] for r in pages_a[p]] == [r[:3] for r in pages_b[p]]]
        more = " ..." if len(pages) > 40 else ""
        tail = f"; text only past the first 50 characters or in a table: {deep[:40]}{' ...' if len(deep) > 40 else ''}" if deep else ""
        print(f"{name}: {delta or 'same counts'} pages {pages[:40]}{more}{tail}")
    print(f"{changed_books} of {len(set(a) | set(b))} books changed")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m pubify.tools.quickcheck", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("snap")
    ps.add_argument("snapshot")
    ps.add_argument("pdfs", nargs="+")
    ps.add_argument("--cache-dir")
    ps.add_argument("--jobs", type=int, default=4)
    ps.add_argument("--tables", choices=["hybrid", "native"], default="hybrid")
    pd = sub.add_parser("diff")
    pd.add_argument("before")
    pd.add_argument("after")
    ns = p.parse_args(argv)
    if ns.cmd == "snap":
        return snap(Path(ns.snapshot), ns.pdfs, ns.cache_dir, ns.jobs, ns.tables)
    return diff(Path(ns.before), Path(ns.after))


if __name__ == "__main__":
    raise SystemExit(main())
