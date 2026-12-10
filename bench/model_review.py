"""Model review experiment: plant known defects in a clean conversion and score a
reviewer's rebuild against it. Building what the reviewer sees and applying its
corrections live in the package (``techbook.review.model``, ``techbook model-review``);
this module keeps the commands under their old names for the experiment.

    uv run python -m bench.model_review bundle BOOK_DIR PDF OUT [--pages 14,15 | --auto 12]
    uv run python -m bench.model_review seed CLEAN_DIR PDF OUT
    uv run python -m bench.model_review apply BOOK_DIR PDF CORRECTIONS --out NEW_DIR [--base OVERRIDES]
    uv run python -m bench.model_review score CLEAN_DIR KEY BOOK_DIR

Bundles and builds contain book content: keep them under output/ (git-ignored).
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

from techbook.review.model import (HIDE_MAX, KINDS, _load, _page, _paragraph_hints, _rebuild, _text, apply, bundle,  # noqa: F401
                                   grow_regions, pick_pages, source_hints, translate)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / "output" / ".cache" / "model-review"


# ----------------------------------------------------------------------------- experiment: plant and score


def plan_seeds(ir: dict, per_type: int = 2) -> list[dict]:
    """Known defects to plant, spread over the book; neighbours of a planted block stay clean."""
    blocks = ir["blocks"]
    nxt = {}
    for i, b in enumerate(blocks):
        nxt[b["id"]] = next((x for x in blocks[i + 1:] if x["kind"] != "page_artifact"), None)
    cand = {
        "code_as_paragraph": [(b, None) for b in blocks if b["kind"] == "code" and b["content"]["logical_text"].count("\n") >= 3],
        "merged_paragraphs": [(b, nxt[b["id"]]) for b in blocks if b["kind"] == "paragraph" and len(_text(b)) >= 60
                              and b["content"]["text"].rstrip()[-1:] in ".:!?" and nxt[b["id"]] is not None
                              and nxt[b["id"]]["kind"] == "paragraph" and _page(nxt[b["id"]]) == _page(b) and len(_text(nxt[b["id"]])) >= 60],
        "caption_as_paragraph": [(b, None) for b in blocks if b["kind"] == "caption"],
        "heading_as_paragraph": [(b, None) for b in blocks if b["kind"] == "heading"],
        "page_number_in_text": [(b, None) for b in blocks if b["kind"] == "page_artifact" and _text(b).strip().isdecimal()],
    }
    index = {b["id"]: i for i, b in enumerate(blocks)}
    used: set[int] = set()
    seeds = []
    for kind, items in sorted(cand.items(), key=lambda kv: len(kv[1])):
        taken = 0
        step = max(1, len(items) // per_type)
        for b, partner in items[::step] + items:
            if taken == per_type:
                break
            span = {index[b["id"]]} | ({index[partner["id"]]} if partner else set())
            if any(i + d in used for i in span for d in (-1, 0, 1)):
                continue
            used |= span
            taken += 1
            ids = [b["id"]] + ([partner["id"]] if partner else [])
            ov = {"block_id": b["id"], "action": "merge_next"} if kind == "merged_paragraphs" else {"block_id": b["id"], "action": "set_kind", "kind": "paragraph"}
            seeds.append({"type": kind, "block_ids": ids, "page_index": _page(b), "override": ov})
    for n, s in enumerate(seeds, 1):
        s["id"] = f"base-{n}"
        s["override"] = {"id": s["id"], **s["override"], "reason": "base", "author": "base"}
    return seeds


def seed(clean: Path, pdf: Path, out: Path, cache: Path = DEFAULT_CACHE) -> dict:
    ir, qa = _load(clean)
    seeds = plan_seeds(ir)
    out.mkdir(parents=True, exist_ok=True)
    build = _rebuild(pdf, out / "seeded", [s["override"] for s in seeds], ir["document"]["source_sha256"], cache,
                     {"pages": qa["pages"], "tables": "native", "tier": 1})
    key = {"clean": str(clean), "seeded": str(out / "seeded"), "overrides": build["overrides"], "seeds": seeds, "build": build}
    (out / "key.json").write_text(json.dumps(key, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"seeds": len(seeds), "types": sorted({s["type"] for s in seeds}), "build": build}


def _sequence(ir: dict) -> list[tuple[tuple, str]]:
    """What a reader gets, block by block: kind and visible content (code exactly).
    Page artifacts stay in as ``hidden`` so a page number shown as text is a change."""
    seq = []
    for b in ir["blocks"]:
        c = b["content"]
        if b["kind"] == "page_artifact":
            seq.append((("hidden", _text(b).strip(), None), b["id"]))
            continue
        if b["kind"] == "code":
            key = c["logical_text"].rstrip("\n")
        elif b["kind"] in ("figure", "table"):
            key = f"{_page(b)}:{[round(v) for v in b['source_spans'][0]['bbox']]}"
        else:
            key = " ".join(c.get("text", "").split())
        seq.append(((b["kind"], key, c.get("target_block_id") if b["kind"] == "caption" else None), b["id"]))
    return seq


def score(clean: Path, key_path: Path, book: Path) -> dict:
    key = json.loads(key_path.read_text(encoding="utf-8"))
    report = compare(_load(clean)[0], _load(book)[0], key["seeds"])
    review = book / "model-review.json"
    if review.exists():
        r = json.loads(review.read_text(encoding="utf-8"))
        report.update(accepted=len(r["accepted"]), rejected=r["rejected"], unresolved=r["unresolved"], build=r["build"])
    return report


def compare(clean: dict, book: dict, seeds: list[dict]) -> dict:
    """Which planted defects a rebuilt book no longer shows, and which clean blocks it changed."""
    a, b = _sequence(clean), _sequence(book)
    changed, unexpected = set(), []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [x[0] for x in a], [x[0] for x in b], autojunk=False).get_opcodes():
        if op == "equal":
            continue
        shown = [x for x in b[j1:j2] if x[0][0] != "hidden"]
        for x in a[i1:i2]:
            # a hidden block that is now gone was dropped, which a reader cannot tell apart
            if x[0][0] != "hidden" or any(y[0][1] == x[0][1] for y in shown):
                changed.add(x[1])
        unexpected += [{"id": x[1], "kind": x[0][0], "text": x[0][1][:120]} for x in shown]
    seeded = {i for s in seeds for i in s["block_ids"]}
    per_seed = [{"id": s["id"], "type": s["type"], "page_index": s["page_index"], "fixed": not (set(s["block_ids"]) & changed)} for s in seeds]
    return {"seeds_total": len(per_seed), "seeds_fixed": sum(s["fixed"] for s in per_seed), "per_seed": per_seed,
            "clean_blocks_changed": sorted(changed - seeded), "blocks_not_in_clean": unexpected}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("bundle")
    p.add_argument("book", type=Path)
    p.add_argument("pdf", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--pages")
    p.add_argument("--auto", type=int, default=12)
    p.add_argument("--no-hints", action="store_true", help="leave out the engine's per-block hints")
    p = sub.add_parser("seed")
    p.add_argument("clean", type=Path)
    p.add_argument("pdf", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    p = sub.add_parser("apply")
    p.add_argument("book", type=Path)
    p.add_argument("pdf", type=Path)
    p.add_argument("corrections", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--base", type=Path)
    p.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE)
    p = sub.add_parser("score")
    p.add_argument("clean", type=Path)
    p.add_argument("key", type=Path)
    p.add_argument("book", type=Path)
    ns = ap.parse_args(argv)
    if ns.cmd == "bundle":
        res = bundle(ns.book, ns.pdf, ns.out, [int(x) for x in ns.pages.split(",")] if ns.pages else None, ns.auto, not ns.no_hints)
    elif ns.cmd == "seed":
        res = seed(ns.clean, ns.pdf, ns.out, ns.cache_dir)
    elif ns.cmd == "apply":
        res = apply(ns.book, ns.pdf, ns.corrections, ns.out, ns.base, ns.cache_dir)
        res = {"accepted": len(res["accepted"]), "rejected": len(res["rejected"]), "unresolved": len(res["unresolved"]), "build": res["build"]}
    else:
        res = score(ns.clean, ns.key, ns.book)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
