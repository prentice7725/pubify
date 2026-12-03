"""Model review of a converted book: source page next to the phone rendering (experiment).

A reviewer model compares each source page with what the EPUB shows at phone width
and writes corrections. This module builds what the reviewer sees, turns its
corrections into a review overrides file (schemas/overrides.schema.json) and
rebuilds. For the experiment it also plants known defects in a clean conversion
and scores a reviewer's rebuild against the clean one.

    uv run python -m bench.model_review bundle BOOK_DIR PDF OUT [--pages 14,15 | --auto 12]
    uv run python -m bench.model_review seed CLEAN_DIR PDF OUT
    uv run python -m bench.model_review apply BOOK_DIR PDF CORRECTIONS --out NEW_DIR [--base OVERRIDES]
    uv run python -m bench.model_review score CLEAN_DIR KEY BOOK_DIR

Corrections (what the reviewer writes) name blocks by id and say what to do in
terms a reader sees; ``apply`` checks them against the book and translates them:

* ``set_kind`` {block_id, kind}: heading, paragraph, list, code, caption, footnote,
  page_artifact (not shown). Figures and tables are changed with ``set_region``.
* ``merge_next`` {block_id}: join with the next text block.
* ``split`` {block_id, before_text}: cut so the second part starts with before_text.
* ``drop`` {block_id}: remove.
* ``set_region`` {block_ids, region_kind}: the blocks become one figure, table or code
  block covering their boxes (all on one page).

Text is never rewritten: a reviewer reports misread text under ``unresolved``.
``drop`` and ``set_kind page_artifact`` hide text, so they are refused for blocks
longer than ``HIDE_MAX`` characters.

Bundles and builds contain book content: keep them under output/ (git-ignored).
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

import pypdfium2 as pdfium
from PIL import ImageDraw, ImageFont

from bench.side_by_side import PLAYWRIGHT_PY, compose, lint_ids, stack_parts
from techbook.convert import OverrideError, convert, epub_path
from techbook.engines import native
from techbook.geometry import bbox_to_canonical, crop_box, user_to_canonical

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CACHE = ROOT / "output" / ".cache" / "model-review"
KINDS = ("heading", "paragraph", "list", "code", "caption", "footnote", "page_artifact")
HIDE_MAX = 80
BOX = {"paragraph": "#1f6feb", "heading": "#8250df", "code": "#1a7f37", "caption": "#bf8700", "figure": "#cf222e",
       "table": "#cf222e", "list": "#0a7ea4", "footnote": "#6e7781", "page_artifact": "#999999"}
READER_NOTE = (
    "cmp_<page>.png: the source PDF page (left, every block boxed and labelled with its id) next to the EPUB at "
    "390 px phone width (right, each block's id in small red type above it). epub_<page>_large.png: the same "
    "EPUB region with the reader's text size at 150 %, unlabelled. pdf_<page>.png: the source page at full "
    "resolution. Blocks of kind page_artifact are not shown in the EPUB. A block's \"hints\" are what the "
    "engine suspects from the source page and its own checks: confirm each one on the images, they can be wrong.")


def _load(book: Path) -> tuple[dict, dict]:
    ir = json.loads((book / "content.json").read_text(encoding="utf-8"))["ir"]
    qa = json.loads((book / "qa-report.json").read_text(encoding="utf-8"))
    return ir, qa


def _text(b: dict) -> str:
    c = b["content"]
    return c.get("logical_text") if b["kind"] == "code" else c.get("text", c.get("alt", "")) or ""


def _page(b: dict) -> int:
    return b["source_spans"][0]["page_index"]


# ----------------------------------------------------------------------------- bundle


def _spread(pool: list[int], k: int) -> list[int]:
    if k <= 0:
        return []
    if len(pool) <= k:
        return list(pool)
    step = len(pool) / k
    return [pool[int(i * step)] for i in range(k)]


def pick_pages(ir: dict, qa: dict, n: int) -> list[int]:
    """Pages worth a look, at most ``n``.

    Up to half are body pages with the most flags: preservation findings (two points
    each) and blocks the engine's cheap hints mark (lint, a paragraph that is the page
    number; one point each). The cover and the printed contents take at most one page:
    their flags are mostly contents links, and a reviewer finds little to correct there
    (KO-GO: six of twelve picks). The rest are body pages with figures,
    code, tables or lists spread over the book, then plain body pages spread out."""
    fm = qa.get("front_matter") or {}
    front = set(fm.get("toc_pages") or []) | ({fm["cover_page"]} if fm.get("cover_page") is not None else set())
    page_of = {b["id"]: _page(b) for b in ir["blocks"]}
    score: dict[int, int] = {}
    for f in qa.get("preservation", {}).get("findings", []):
        if f.get("page_index") is not None:
            score[f["page_index"]] = score.get(f["page_index"], 0) + 2
    for bid in source_hints(None, ir, []):
        score[page_of[bid]] = score.get(page_of[bid], 0) + 1
    ranked = sorted(score, key=lambda p: (-score[p], p))
    picked = [p for p in ranked if p not in front][: max(n // 2, 1)]
    picked += [p for p in ranked if p in front][:1]
    kinds: dict[int, set] = {}
    for b in ir["blocks"]:
        kinds.setdefault(_page(b), set()).add(b["kind"])
    body = [p for p in sorted(kinds) if p not in front]
    rich = [p for p in body if kinds[p] & {"figure", "code", "table", "list"}]
    for pool in (rich, body):
        free = [p for p in pool if p not in picked]
        picked += _spread(free, max(0, n - len(picked)))
    return sorted(picked[:n])


LINT_HINTS = {
    "tiny_paragraph": "1~3글자뿐인 문단이다(쪽번호, 머리글, 잘린 조각일 수 있다).",
    "page_cut": "문장 중간에서 끝났는데 다음 쪽 문단과 이어지지 않았다.",
    "glued_word": "한글 바로 뒤에 영문이 붙어 있다(원본에는 띄어쓰기가 있었을 수 있다).",
    "code_fragment": "한두 줄짜리 코드 블록이 다른 코드 블록 옆에 있다(예제 하나가 쪼개졌을 수 있다).",
    "text_over_figure": "그림 영역과 30% 이상 겹치는 글 블록이다(그림 속 글자일 수 있다).",
}
_SENTENCE_END = re.compile(r"[.!?:。]['\"”’)]*$")


def _source_lines(page) -> list[tuple[list[float], "native.Line"]]:
    """Text lines of a source page with their canonical boxes."""
    tp = page.get_textpage()
    try:
        lines = native._page_lines(tp)
    finally:
        tp.close()
    m = user_to_canonical(crop_box(page), page.get_rotation())
    return [(bbox_to_canonical(m, ln.box), ln) for ln in lines if ln.text]


def _paragraph_hints(text: str, lines: list[tuple[list[float], "native.Line"]]) -> list[str]:
    """What the source lines of one paragraph block suggest: monospaced type, or a line
    that starts a new paragraph (indented first line, or a wider gap above it)."""
    out = []
    if len(lines) >= 2 and sum(native._is_mono(ln) for _, ln in lines) >= 0.8 * len(lines):
        return ["원본 줄이 고정폭 글꼴이다(코드나 출력 예제일 수 있다)."]
    if len(lines) < 3:
        return out
    left = min(bx[0] for bx, _ in lines)
    size = statistics.median(ln.size for _, ln in lines)
    gaps = [lines[i][0][1] - lines[i - 1][0][3] for i in range(1, len(lines))]
    # pieces of one visual line (split by a superscript, say) are not line spacing
    usual = statistics.median([g for g in gaps if g > -0.3 * size] or [0.0])
    flat = " ".join(text.split())
    for i in range(1, len(lines)):
        (bx, ln), (pbx, pln) = lines[i], lines[i - 1]
        if bx[1] < pbx[3] - 0.3 * size or not _SENTENCE_END.search(pln.text):
            continue  # same visual line, or the previous line does not end a sentence
        indent, gap = bx[0] - left, gaps[i - 1]
        why = "첫 줄 들여쓰기" if 0.8 * size <= indent <= 4 * size else "위 줄과 간격이 넓음" if gap > usual + 0.35 * size else None
        if why is None:
            continue
        start = " ".join(ln.text.split())[:30]
        cut = start if flat.count(start) == 1 and flat.find(start) > 0 else None
        out.append(f"원본에서 문단 중간 줄이 새 문단처럼 시작한다({why})"
                   + (f': split before_text 후보 "{cut}"' if cut else f': "{start}"'))
    return out


def source_hints(doc: pdfium.PdfDocument, ir: dict, pages: list[int]) -> dict[str, list[str]]:
    """Engine suspicions per block, for the reviewer to confirm on the images (not verdicts)."""
    hints: dict[str, list[str]] = {}
    for rule, ids in lint_ids(ir).items():
        for i in ids:
            hints.setdefault(i, []).append(LINT_HINTS[rule])
    labels = {p["page_index"]: p.get("printed_page_label") for p in ir["pages"]}
    for b in ir["blocks"]:
        if b["kind"] != "page_artifact" and labels.get(_page(b)) and _text(b).strip() == labels[_page(b)]:
            hints.setdefault(b["id"], []).append("이 쪽의 인쇄 쪽번호와 글자가 같다.")
    for p in pages:
        lines = _source_lines(doc[p])
        for b in ir["blocks"]:
            if b["kind"] not in ("paragraph", "list"):
                continue
            # all source regions of the block on this page together: a join shows at their seam
            boxes = [s["bbox"] for s in b["source_spans"] if s["page_index"] == p]
            inside = sorted(((bx, ln) for bx, ln in lines
                             if any(x0 - 2 <= (bx[0] + bx[2]) / 2 <= x1 + 2 and y0 - 2 <= (bx[1] + bx[3]) / 2 <= y1 + 2
                                    for x0, y0, x1, y1 in boxes)),
                            key=lambda t: (t[0][1], t[0][0]))
            for h in _paragraph_hints(_text(b), inside):
                if h not in hints.get(b["id"], []):
                    hints.setdefault(b["id"], []).append(h)
    return hints


def _boxed_page(pdf: pdfium.PdfDocument, page: dict, blocks: list[dict], out: Path) -> None:
    img = pdf[page["page_index"]].render(scale=2).to_pil().convert("RGB")
    s = img.width / page["canonical_width"]
    draw, font = ImageDraw.Draw(img), ImageFont.load_default(size=18)
    for b in blocks:
        for span in b["source_spans"]:
            if span["page_index"] != page["page_index"]:
                continue
            x0, y0, x1, y1 = (v * s for v in span["bbox"])
            color = BOX.get(b["kind"], "#000000")
            draw.rectangle((x0, y0, x1, y1), outline=color, width=2)
            label = f"{b['id']} {b['kind']}"
            tw = draw.textlength(label, font=font)
            draw.rectangle((x0, max(0, y0 - 20), x0 + tw + 6, y0), fill=color)
            draw.text((x0 + 3, max(0, y0 - 20)), label, fill="white", font=font)
    img.save(out)


def _shots(epub: Path, out: Path, pages: list[int], *flags: str) -> None:
    subprocess.run([str(PLAYWRIGHT_PY), str(ROOT / "bench" / "epub_page_shots.py"), str(epub), str(out), *map(str, pages), *flags],
                   check=True, capture_output=True, text=True)


def bundle(book: Path, pdf: Path, out: Path, pages: list[int] | None = None, auto: int = 12, with_hints: bool = True) -> dict:
    ir, qa = _load(book)
    pages = pages or pick_pages(ir, qa, auto)
    out.mkdir(parents=True, exist_ok=True)
    meta = {p["page_index"]: p for p in ir["pages"]}
    on_page: dict[int, list[dict]] = {}
    for b in ir["blocks"]:
        for p in sorted({s["page_index"] for s in b["source_spans"]}):
            on_page.setdefault(p, []).append(b)
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for p in pages:
            _boxed_page(doc, meta[p], on_page.get(p, []), out / f"pdf_{p}.png")
        hints = source_hints(doc, ir, pages) if with_hints else {}
    finally:
        doc.close()
    epub = epub_path(book)
    _shots(epub, out, pages, "--label")
    _shots(epub, out, pages, "--font-scale", "1.5", "--suffix", "_large")
    flagged = set(qa.get("preservation", {}).get("pages", []))
    entries = []
    for p in pages:
        stack_parts(out, p)
        stack_parts(out, p, "_large")
        if (out / f"epub_{p}.png").exists():
            compose(out / f"pdf_{p}.png", out / f"epub_{p}.png", out / f"cmp_{p}.png")
        rows = []
        for b in on_page.get(p, []):
            row = {"id": b["id"], "kind": b["kind"], "bbox": [round(v, 1) for v in b["source_spans"][0]["bbox"]], "text": _text(b)}
            if len(b["source_spans"]) > 1:
                row["pages"] = sorted({s["page_index"] for s in b["source_spans"]})
            if b["kind"] == "caption":
                row["caption_of"] = b["content"].get("target_block_id")
            if hints.get(b["id"]):
                row["hints"] = hints[b["id"]]
            rows.append(row)
        entries.append({"page_index": p, "printed_page_label": meta[p].get("printed_page_label"),
                        "preservation_flagged": p in flagged, "images": {k: f"{k}_{p}.png" for k in ("cmp", "pdf")} | {"large": f"epub_{p}_large.png"},
                        "blocks": rows})
    manifest = {"book": ir["document"].get("title"), "note": READER_NOTE, "pages": entries}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"pages": pages, "out": str(out)}


# ----------------------------------------------------------------------------- corrections -> overrides


def translate(ir: dict, corrections: list[dict], author: str, start: int = 1) -> tuple[list[dict], list[dict]]:
    """Reviewer corrections -> override entries. Returns (overrides, rejected)."""
    blocks = ir["blocks"]
    by_id = {b["id"]: b for b in blocks}
    out, rejected = [], []
    for n, c in enumerate(corrections, start):
        action, bid = c.get("action"), c.get("block_id")
        ov = {"id": f"m-{n}", "action": action, "reason": c.get("reason") or "model review", "author": author}

        def refuse(why: str) -> None:
            rejected.append({**c, "rejected": why})

        b = by_id.get(bid)
        if action != "set_region" and b is None:
            refuse(f"unknown block {bid}")
            continue
        if action == "set_kind":
            kind = c.get("kind")
            if kind not in KINDS:
                refuse(f"kind must be one of {', '.join(KINDS)}")
                continue
            if b["kind"] in ("figure", "table"):
                refuse("figures and tables change only with set_region")
                continue
            if kind == b["kind"]:
                refuse("block already has this kind")
                continue
            if kind == "page_artifact" and len(_text(b)) > HIDE_MAX:
                refuse(f"would hide {len(_text(b))} characters of text")
                continue
            ov.update(block_id=bid, kind=kind)
        elif action == "merge_next":
            k = blocks.index(b)
            nxt = next((x for x in blocks[k + 1:] if x["kind"] != "page_artifact"), None)
            if "text" not in b["content"] or nxt is None or "text" not in nxt["content"]:
                refuse("merge_next joins two text blocks (not code, figures or tables)")
                continue
            ov.update(block_id=bid)
        elif action == "split":
            text, cut = b["content"].get("text"), c.get("before_text") or ""
            if text is None:
                refuse("only text blocks can be split")
                continue
            at = text.find(cut) if cut else -1
            if at <= 0 or text.count(cut) != 1:
                refuse("before_text must occur exactly once, after the start of the block")
                continue
            ov.update(block_id=bid, at=at)
        elif action == "drop":
            if len(_text(b)) > HIDE_MAX:
                refuse(f"would remove {len(_text(b))} characters of text")
                continue
            ov.update(block_id=bid)
        elif action == "set_region":
            ids = c.get("block_ids") or []
            members = [by_id.get(i) for i in ids]
            if not ids or None in members or len({_page(m) for m in members}) != 1:
                refuse("block_ids must name known blocks on one page")
                continue
            if c.get("region_kind") not in ("figure", "table", "code"):
                refuse("region_kind must be figure, table or code")
                continue
            boxes = [m["source_spans"][0]["bbox"] for m in members]
            ov.update(page_index=_page(members[0]), region_kind=c["region_kind"],
                      bbox=[min(x[0] for x in boxes), min(x[1] for x in boxes), max(x[2] for x in boxes), max(x[3] for x in boxes)])
        else:
            refuse(f"action {action!r} is not available to a reviewer")
            continue
        out.append(ov)
    return out, rejected


def _touches(a, b, pad: float = 8.0) -> bool:
    return a[0] - pad < b[2] and b[0] - pad < a[2] and a[1] - pad < b[3] and b[1] - pad < a[3]


def grow_regions(ir: dict, entries: list[dict], pdf: Path) -> None:
    """A figure region named by its label blocks covers only the labels: grow it over the
    drawn shapes and images it touches that no figure, table or code block shows yet
    (the drawings of the preservation check), so arrows and box edges are not cut off."""
    wanted = [e for e in entries if e["action"] == "set_region" and e["region_kind"] == "figure"]
    if not wanted:
        return
    from techbook.qa import preservation

    geo = {p["page_index"]: p for p in ir["pages"]}
    doc = pdfium.PdfDocument(str(pdf))
    try:
        for e in wanted:
            pi = e["page_index"]
            box, grown = list(e["bbox"]), True

            def inside(bx, area):  # half or more of bx lies in area
                return preservation._inter(bx, area) >= 0.5 * max(preservation._area(bx), 1e-6)

            # what already shows a drawing, apart from the blocks this region takes (code
            # pieces of a diagram cover its lines but are about to become the figure)
            covers = [b["source_spans"][0]["bbox"] for b in ir["blocks"] if b["kind"] in ("figure", "table", "code")
                      and _page(b) == pi and not inside(b["source_spans"][0]["bbox"], box)]
            page = doc[pi]
            m = user_to_canonical(crop_box(page), page.get_rotation())
            drawings = [f["bbox"] for f in preservation._graphics(page, pi, m, geo[pi], covers)]

            on_page = [b["source_spans"][0]["bbox"] for b in ir["blocks"] if _page(b) == pi and b["kind"] != "page_artifact"]
            members = [bx for bx in on_page if inside(bx, box)]
            others = [bx for bx in on_page if bx not in members]
            while grown:
                grown = False
                for d in drawings:
                    if _touches(box, d) and not (box[0] <= d[0] and box[1] <= d[1] and d[2] <= box[2] and d[3] <= box[3]):
                        new = [min(box[0], d[0]), min(box[1], d[1]), max(box[2], d[2]), max(box[3], d[3])]
                        if any(inside(bx, new) for bx in others):
                            continue  # a frame around body text (a sidebar box), not the diagram's own lines
                        box, grown = new, True
            e["bbox"] = [round(v, 2) for v in box]
    finally:
        doc.close()


def _rebuild(pdf: Path, out: Path, pages: list[int], entries: list[dict], sha: str, cache: Path) -> dict:
    path = out.with_name(out.name + ".overrides.json")
    path.write_text(json.dumps({"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": sha, "overrides": entries},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    code = convert(pdf, out, pages, overrides=path if entries else None, tables="native", tier=1, cache_dir=cache)
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    return {"exit_code": code, "overrides": str(path), "epubcheck": qa["epubcheck"]["status"], "roundtrip": qa["roundtrip"]["status"]}


def apply(book: Path, pdf: Path, corrections: Path, out: Path, base: Path | None = None, cache: Path = DEFAULT_CACHE) -> dict:
    ir, qa = _load(book)
    doc = json.loads(corrections.read_text(encoding="utf-8"))
    prior = json.loads(base.read_text(encoding="utf-8"))["overrides"] if base else []
    entries, rejected = translate(ir, doc.get("corrections", []), doc.get("reviewer") or "model", start=1)
    grow_regions(ir, entries, pdf)
    while True:
        # A correction the engine refuses (a region over a block another correction
        # changed, say) is set aside with the engine's reason; the others still apply.
        try:
            build = _rebuild(pdf, out, qa["pages"], prior + entries, ir["document"]["source_sha256"], cache)
            break
        except OverrideError as exc:
            hit = re.search(r"override (m-\d+)", str(exc))
            bad = next((e for e in entries if hit and e["id"] == hit.group(1)), None)
            if bad is None:
                raise
            entries.remove(bad)
            rejected.append({**bad, "rejected": f"engine: {exc}"})
    report = {"accepted": entries, "rejected": rejected, "unresolved": doc.get("unresolved", []), "build": build}
    (out / "model-review.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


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
    build = _rebuild(pdf, out / "seeded", qa["pages"], [s["override"] for s in seeds], ir["document"]["source_sha256"], cache)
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
