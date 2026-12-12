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

Beside the blocks, ``snap`` counts what the rules did to the code of each book
(``CODE_COUNTS``), and ``diff`` prints the counts that changed and their totals. More
listings joined is not better by itself: the counts say what moved, the pages say
where to look. One count is a failure by itself: characters a code block was read
with and does not show (``preserve.code_dropped``). When it grows, ``diff`` says so
and exits 1.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path


CODE = "__code__"  # in a snapshot: the code counts of every book, beside the books' blocks
CODE_COUNTS = {
    "code_blocks": "code blocks",
    "code_lines": "lines of code",
    "joined": "code blocks joined from parts on several pages",
    "seams": "page breaks between two code blocks left in doubt for the review",
    "labelled": "listings whose language badge was lifted",
    "uncertain": "code blocks read with doubt (off the grid)",
    "dropped_blocks": "code blocks that do not show every character they were read with",
    "dropped_chars": "characters of code read and not shown",
}


def code_counts(ir: dict) -> dict:
    from pubify import cleanup
    from pubify.qa import preservation

    code = [b for b in ir["blocks"] if b["kind"] == "code"]
    dropped = preservation.code_dropped(ir)
    return {"code_blocks": len(code), "code_lines": sum(b["content"].get("line_count", 0) for b in code),
            "joined": sum(1 for b in code if len({s["page_index"] for s in b["source_spans"]}) > 1),
            "seams": len(cleanup.listing_seams(ir)), "labelled": sum(1 for b in code if b["content"].get("language")),
            "uncertain": sum(1 for b in code if b["content"].get("evidence_grade") == "uncertain"),
            "dropped_blocks": len(dropped), "dropped_chars": sum(f["count"] for f in dropped)}


def _blocks(pdf: str, cache_dir: str | None, tables: str) -> tuple[str, list | str, dict | None]:
    from pubify.convert import block_target, convert

    with tempfile.TemporaryDirectory(prefix="pubify-quick-") as tmp:
        out = Path(tmp) / "book"
        code = convert(Path(pdf), out, epubcheck=False, cache_dir=Path(cache_dir) if cache_dir else None, tables=tables, stop_after_ir=True)
        if not (out / "ir.json").exists():
            return Path(pdf).name, f"failed with exit {code}", None
        ir = json.loads((out / "ir.json").read_text(encoding="utf-8"))
    rows = [[b["source_spans"][0]["page_index"], b["kind"],
             (b["content"].get("text") or b["content"].get("logical_text") or b["content"].get("alt") or "")[:50],
             block_target(b)["sha256"][:16]] for b in ir["blocks"]]
    return Path(pdf).name, rows, code_counts(ir)


def snap(out: Path, pdfs: list[str], cache_dir: str | None, jobs: int, tables: str) -> int:
    # the books already take the processors: each worker reads its pages itself (ADR-107)
    from pubify.convert import _batch_worker

    with ProcessPoolExecutor(max_workers=max(1, min(jobs, len(pdfs))), initializer=_batch_worker) as pool:
        done = list(pool.map(_blocks, pdfs, [cache_dir] * len(pdfs), [tables] * len(pdfs)))
    results = {name: rows for name, rows, _ in done}
    failed = {k: v for k, v in results.items() if isinstance(v, str)}
    for name, why in failed.items():
        print(f"{name}: {why}", file=sys.stderr)
    out.write_text(json.dumps({**results, CODE: {name: counts for name, _, counts in done if counts}}, ensure_ascii=False), encoding="utf-8")
    print(f"{len(results) - len(failed)} books -> {out}")
    return 1 if failed else 0


def diff(before: Path, after: Path) -> int:
    a = json.loads(before.read_text(encoding="utf-8"))
    b = json.loads(after.read_text(encoding="utf-8"))
    code_a, code_b = a.pop(CODE, None), b.pop(CODE, None)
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
    if code_a is None or code_b is None:
        return 0  # a snapshot from before the code counts
    return _diff_code(code_a, code_b)


def _diff_code(a: dict, b: dict) -> int:
    """The code counts that changed, per book and in total over the books both hold."""
    both = sorted(set(a) & set(b))
    worse = []
    for name in both:
        delta = {k: (a[name].get(k, 0), b[name].get(k, 0)) for k in CODE_COUNTS if a[name].get(k, 0) != b[name].get(k, 0)}
        if delta:
            print(f"{name}: code " + ", ".join(f"{k} {x} -> {y}" for k, (x, y) in delta.items()))
        if b[name].get("dropped_chars", 0) > a[name].get("dropped_chars", 0):
            worse.append(name)
    print(f"code of {len(both)} books{'':<24}before     after")
    for k, what in CODE_COUNTS.items():
        x, y = sum(a[n].get(k, 0) for n in both), sum(b[n].get(k, 0) for n in both)
        print(f"  {k:<16}{x:>9} {y:>9}  {'' if x == y else f'{y - x:+d}':<7}{what}")
    for name in worse:
        print(f"FAIL {name}: more characters of code are read and not shown ({a[name].get('dropped_chars', 0)} -> {b[name]['dropped_chars']})")
    return 1 if worse else 0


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
