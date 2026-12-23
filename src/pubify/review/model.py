"""Model review of a converted book: the source page next to the phone rendering.

A reviewer model compares each source page with what the EPUB shows at phone width
and writes corrections; this module builds what it sees and turns its corrections
into a review overrides file (schemas/overrides.schema.json) for a rebuild
(ADR-065). ``review_book`` is the whole review (ADR-089); the converter app and
``pubify model-review run`` call it. The steps are also commands:

    pubify model-review run BOOK_DIR PDF [--pages 14,15 | --auto 12]
    pubify model-review bundle BOOK_DIR PDF OUT [--pages 14,15 | --auto 12]
    pubify model-review apply BOOK_DIR PDF CORRECTIONS --out NEW_DIR [--cache-dir D]

Corrections (what the reviewer writes) name blocks by id and say what to do in
terms a reader sees; ``apply`` checks them against the book and translates them:

* ``set_kind`` {block_id, kind}: heading, paragraph, list, code, caption, footnote,
  page_artifact (not shown). Figures and tables are changed with ``set_region``.
* ``merge_next`` {block_id}: join with the next text block; a code block, with the
  code block after it (a listing cut by the page end, ADR-112).
* ``split`` {block_id, before_text}: cut so the second part starts with before_text.
* ``drop`` {block_id}: remove.
* ``set_region`` {block_ids, region_kind}: the blocks become one figure, table or code
  block covering their boxes (all on one page).
* ``reorder`` {block_ids}: blocks of one page in reading order (ADR-064).
* ``fix_code`` {block_id, text}: the characters of a listing read by OCR, as printed
  (ADR-099). Only its characters change: the lines and the indentation stay.

No other text is rewritten: a reviewer reports misread text under ``unresolved``.
``drop`` and ``set_kind page_artifact`` hide text, so they are refused for blocks
longer than ``HIDE_MAX`` characters and for figures and tables. Bundles and builds contain book content.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import time
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont

from pubify import externals
from pubify.cleanup import _BETWEEN, _SENTENCE_END as _CLEAN_SENTENCE_END, _overlap_ratio
from pubify.convert import OverrideError, block_target, convert, epub_path, rebuild_options
from pubify.engines import native
from pubify.geometry import bbox_to_canonical, crop_box, user_to_canonical

SHOTS = Path(__file__).with_name("epub_shots.py")  # run with a Playwright Python
_GLUED = re.compile(r"[가-힣][A-Za-z]")


class ModelReviewError(RuntimeError):
    """Something the review cannot go on without (a missing tool, an unconverted book)."""


class ReviewCancelled(ModelReviewError):
    """The person stopped the review (ADR-092)."""


KINDS = ("heading", "paragraph", "list", "code", "caption", "footnote", "page_artifact")
HIDE_MAX = 80
# fix_code (ADR-099): a reading that differs from the block by more than this is another
# block or a rewrite, not the correction of misread characters
FIX_FEW, FIX_SHARE, FIX_RUN = 3, 0.15, 16
CODE_ZOOM, CODE_PAD = 4, 6.0
BOX = {"paragraph": "#1f6feb", "heading": "#8250df", "code": "#1a7f37", "caption": "#bf8700", "figure": "#cf222e",
       "table": "#cf222e", "list": "#0a7ea4", "footnote": "#6e7781", "page_artifact": "#999999"}
READER_NOTE = (
    "cmp_<page>.png: the source PDF page (left, every block boxed and labelled with its id) next to the EPUB at "
    "390 px phone width (right, each block's id in small red type above it). epub_<page>_large.png: the same "
    "EPUB region with the reader's text size at 150 %, unlabelled. pdf_<page>.png: the source page at full "
    "resolution. Blocks of kind page_artifact are not shown in the EPUB. A block's \"hints\" are what the "
    "engine suspects from the source page and its own checks: confirm each one on the images, they can be wrong. "
    "A code block with \"ocr\": true was read off the page picture by OCR, which misreads characters; its "
    "\"image\" is that listing alone, enlarged.")


def _load(book: Path) -> tuple[dict, dict]:
    ir = json.loads((book / "content.json").read_text(encoding="utf-8"))["ir"]
    qa = json.loads((book / "qa-report.json").read_text(encoding="utf-8"))
    return ir, qa


def _text(b: dict) -> str:
    c = b["content"]
    return c.get("logical_text") if b["kind"] == "code" else c.get("text", c.get("alt", "")) or ""


def _page(b: dict) -> int:
    return b["source_spans"][0]["page_index"]


def _read_by_ocr(b: dict) -> bool:
    return b["kind"] == "code" and "ocr" in b["provenance"].get("transforms", [])


def fixed_code(old: str, new: str) -> tuple[str, int] | None:
    """``old`` with the characters of ``new`` (a reviewer's reading of the same listing)
    and its own lines and spaces, and how many characters changed; None when the two
    differ by more than misread characters. Spaces are not compared: a reader of the
    picture cannot count them, and the engine set the indentation from the page."""
    keep = [k for k, ch in enumerate(old) if not ch.isspace()]
    a, b = "".join(old[k] for k in keep), re.sub(r"\s+", "", new)
    ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    sizes = [max(i2 - i1, j2 - j1) for _, i1, i2, j1, j2 in ops]
    if sum(sizes) > max(FIX_FEW, FIX_SHARE * len(a)) or any(n > FIX_RUN for n in sizes):
        return None
    out = old
    for _, i1, i2, j1, j2 in reversed(ops):
        if i2 > i1:
            start, end = keep[i1], keep[i2 - 1] + 1
            if "\n" in old[start:end]:
                return None  # would join two lines
        else:  # characters the block lacks: after the character before them
            start = end = keep[i1 - 1] + 1 if i1 else (keep[0] if keep else 0)
        out = out[:start] + b[j1:j2] + out[end:]
    return out, sum(sizes)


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
    for b in ir["blocks"]:
        if _read_by_ocr(b):  # its characters are worth a look (ADR-099)
            score[_page(b)] = score.get(_page(b), 0) + 1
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
    from pubify import cleanup

    for first, second in cleanup.listing_seams(ir):
        hints.setdefault(first, []).append(f"쪽 끝의 코드다. 다음 쪽 첫 코드 블록({second})과 한 목록일 수 있다: 원본에서 이어지는 코드면 merge_next.")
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
            ax, ay, bx, by = (v * s for v in span["bbox"])
            # a box may reach over the page edge or be given upside down: the picture takes neither
            x0, x1, y0, y1 = min(ax, bx), max(ax, bx), min(ay, by), max(ay, by)
            color = BOX.get(b["kind"], "#000000")
            draw.rectangle((x0, y0, x1, y1), outline=color, width=2)
            label = f"{b['id']} {b['kind']}"
            tw = draw.textlength(label, font=font)
            top = max(0, y0 - 20)
            draw.rectangle((x0, top, x0 + tw + 6, top + 20), fill=color)
            draw.text((x0 + 3, top), label, fill="white", font=font)
    img.save(out)


def _code_crops(pdf: pdfium.PdfDocument, page: dict, blocks: list[dict], out: Path) -> None:
    """``code_<id>.png``: each of ``blocks`` alone, enlarged, without boxes or labels. On
    the page picture of the bundle a listing's characters are some eight pixels high."""
    if not blocks:
        return
    img = pdf[page["page_index"]].render(scale=CODE_ZOOM).to_pil().convert("RGB")
    s = img.width / page["canonical_width"]
    for b in blocks:
        x0, y0, x1, y1 = b["source_spans"][0]["bbox"]
        img.crop((max(0, int((x0 - CODE_PAD) * s)), max(0, int((y0 - CODE_PAD) * s)),
                  min(img.width, int((x1 + CODE_PAD) * s)), min(img.height, int((y1 + CODE_PAD) * s)))).save(out / f"code_{b['id']}.png")


def _shots(epub: Path, out: Path, pages: list[int], *flags: str) -> None:
    py = externals.playwright_python()
    if not externals.is_file(py):
        raise ModelReviewError("the phone screenshots need a Python with Playwright and Chromium: set TECHBOOK_PLAYWRIGHT_PY "
                               "(or \"playwright_python\" in ~/.techbook/config.json) to its python executable")
    try:
        subprocess.run([str(py), str(SHOTS), str(epub), str(out), *map(str, pages), *flags], check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        # a browser that did not start, a page that did not load: the review stops with the reason, not a traceback
        tail = " ".join((exc.stderr or exc.stdout or "").split())[-300:]
        raise ModelReviewError(f"the phone screenshots failed (exit {exc.returncode}): {tail or 'no message'}") from exc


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
            _code_crops(doc, meta[p], [b for b in on_page.get(p, []) if _read_by_ocr(b) and _page(b) == p], out)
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
            if _read_by_ocr(b) and _page(b) == p:
                row.update(ocr=True, image=f"code_{b['id']}.png")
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
        if b is not None and action != "set_region":
            ov["target"] = block_target(b)  # applied only to this block (ADR-075)
        if action == "reorder":
            ids = c.get("block_ids") or []
            members = [by_id.get(i) for i in ids]
            if len(ids) < 2 or len(set(ids)) != len(ids) or None in members or len({_page(m) for m in members}) != 1:
                refuse("block_ids must name two or more known blocks on one page, each once")
                continue
            if [i for i in (x["id"] for x in blocks) if i in set(ids)] == ids:
                refuse("the blocks are already in this order")
                continue
            ov.update(block_ids=ids)
            out.append(ov)
            continue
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
            if b["kind"] == "code":
                # one listing in two blocks: the code after it, past page furniture and footnotes (ADR-112)
                nxt = next((x for x in blocks[k + 1:] if x["kind"] not in ("page_artifact", "footnote")), None)
                if nxt is None or nxt["kind"] != "code" or _page(nxt) - b["source_spans"][-1]["page_index"] not in (0, 1):
                    refuse("merge_next on code joins it with the code block right after it, on the same or the next page")
                    continue
            else:
                nxt = next((x for x in blocks[k + 1:] if x["kind"] != "page_artifact"), None)
                if "text" not in b["content"] or nxt is None or "text" not in nxt["content"]:
                    refuse("merge_next joins two text blocks, or two code blocks (not figures or tables)")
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
            # what the two parts are, when they are not what the block was: a title run into
            # the text under it is cut off and made a heading in one correction. The second
            # part has no id yet; the split gives it "<id>s1".
            parts = (("first_kind", bid, text[:at]), ("second_kind", f"{bid}s1", text[at:]))
            wrong = next((f"{field} must be one of {', '.join(KINDS)}" for field, _i, _t in parts
                          if c.get(field) is not None and c[field] not in KINDS), None)
            wrong = wrong or next((f"{field} would hide {len(t.strip())} characters of text" for field, _i, t in parts
                                   if c.get(field) == "page_artifact" and len(t.strip()) > HIDE_MAX), None)
            if wrong or b["kind"] in ("figure", "table", "code"):
                refuse(wrong or "only text blocks can be split")
                continue
            ov.update(block_id=bid, at=at)
            out.append(ov)
            for letter, (field, part_id, _t) in zip("ab", parts):
                if c.get(field) and c[field] != b["kind"]:
                    kind_ov = {"id": f"m-{n}{letter}", "action": "set_kind", "block_id": part_id, "kind": c[field],
                               "reason": ov["reason"], "author": author}
                    if part_id == bid:
                        kind_ov["target"] = ov["target"]
                    out.append(kind_ov)
            continue
        elif action == "add_space":
            # a word space lost where the source broke the line ("기업에" / "일임"): the reviewer marks
            # the place with "|" in a few characters copied from the block. Nothing but spaces is added.
            text, marks = b["content"].get("text"), c.get("at")
            marks = [marks] if isinstance(marks, str) else marks or []
            new = text if text is not None and b["kind"] != "code" else None
            for m in marks if new is not None else []:
                left, _, right = m.partition("|") if isinstance(m, str) else ("", "", "")
                if not left.strip() or not right.strip() or "|" in right or left[-1].isspace() or right[0].isspace() or new.count(left + right) != 1:
                    new = None
                    break
                new = new.replace(left + right, f"{left} {right}")
            if new is None or not marks:
                refuse('at must list places as "…before|after…", each copied from the text of a text block and found there once')
                continue
            ov.update(action="replace_text", block_id=bid, text=new)
        elif action == "drop":
            if b["kind"] in ("figure", "table"):
                # their content is not in ``_text`` (cells, a picture): the length check below would let them go
                refuse("figures and tables are not removed by a reviewer; report it under unresolved")
                continue
            if len(_text(b)) > HIDE_MAX:
                refuse(f"would remove {len(_text(b))} characters of text")
                continue
            ov.update(block_id=bid)
        elif action == "fix_code":
            if not _read_by_ocr(b):
                refuse("fix_code is for code blocks read by OCR; report other misread text under unresolved")
                continue
            got = fixed_code(b["content"]["logical_text"], c.get("text") or "")
            if got is None:
                refuse("the text differs from the block by more than misread characters; report it under unresolved")
                continue
            if not got[1]:
                refuse("the text has the block's characters already")
                continue
            # the engine's own action for a corrected listing, at the grade of an unreviewed one
            ov.update(action="replace_code", block_id=bid, logical_text=got[0], grade="logical_unreviewed")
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
    from pubify.qa import preservation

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


def _rebuild(pdf: Path, out: Path, entries: list[dict], sha: str, cache: Path | None, opts: dict) -> dict:
    """Convert with ``entries`` as overrides; ``opts`` are the other ``convert`` arguments."""
    path = out.with_name(out.name + ".overrides.json")
    path.write_text(json.dumps({"schema": "techbook.overrides", "schema_version": "0.2", "source_sha256": sha, "overrides": entries},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    code = convert(pdf, out, overrides=path if entries else None, cache_dir=cache, **opts)
    qa = json.loads((out / "qa-report.json").read_text(encoding="utf-8"))
    return {"exit_code": code, "overrides": str(path), "epubcheck": qa["epubcheck"]["status"], "roundtrip": qa["roundtrip"]["status"],
            "held": qa.get("overrides_held", [])}


def apply(book: Path, pdf: Path, corrections: Path, out: Path, base: Path | None = None, cache: Path | None = None) -> dict:
    """Check the reviewer's corrections against the draft, rebuild it with them as
    overrides and write ``out/model-review.json``. The rebuild is asked for what the
    draft was (``convert.rebuild_options``: its pages, table mode and tier, so the
    blocks the corrections name are the same, and its title, authors and profile). A
    correction the engine refuses is set aside with its reason and the rest are
    rebuilt again."""
    ir, _ = _load(book)
    opts = rebuild_options(book)
    doc = json.loads(corrections.read_text(encoding="utf-8"))
    prior = json.loads(base.read_text(encoding="utf-8"))["overrides"] if base else []
    # new ids go on after the base's, so each correction of the file has its own
    taken = [int(m.group(1)) for m in (re.fullmatch(r"m-(\d+)", o["id"]) for o in prior) if m]
    entries, rejected = translate(ir, doc.get("corrections", []), doc.get("reviewer") or "model", start=max(taken, default=0) + 1)
    grow_regions(ir, entries, pdf)
    while True:
        # A correction the engine refuses (a region over a block another correction
        # changed, say) is set aside with the engine's reason; the others still apply.
        try:
            build = _rebuild(pdf, out, prior + entries, ir["document"]["source_sha256"], cache, opts)
            break
        except OverrideError as exc:
            hit = re.search(r"override (m-\d+)", str(exc))
            bad = next((e for e in entries if hit and e["id"] == hit.group(1)), None)
            if bad is None:
                raise
            entries.remove(bad)
            rejected.append({**bad, "rejected": f"engine: {exc}"})
    held = {h["override_id"]: h["reason"] for h in build.get("held", [])}
    for e in [e for e in entries if e["id"] in held]:  # the block changed under an earlier correction or the engine
        entries.remove(e)
        rejected.append({**e, "rejected": f"engine: {held[e['id']]}"})
    report = {"accepted": entries, "rejected": rejected, "unresolved": doc.get("unresolved", []), "build": build}
    (out / "model-review.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


# ----------------------------------------------------------------------------- the reviewer, run from here

REVIEWER_TOOLS = ("Read", "Write", "Glob")
REVIEWER_TIMEOUT = 1800.0


def reviewer_prompt(bundle_dir: Path, corrections: Path) -> str:
    """The reviewer's instructions (``reviewer.md``)
    and the two paths it works with."""
    return (Path(__file__).with_name("reviewer.md").read_text(encoding="utf-8")
            + f"\n\n## 이번 요청\n\n- 검수 묶음 폴더: {bundle_dir}\n- 교정안을 쓸 경로: {corrections}\n")


def reviewer_command(claude: Path, model: str = "sonnet") -> list[str]:
    """Claude Code without a person (ADR-084): the prompt on stdin, the file tools only
    and only inside the working folder (``--restricted`` also leaves the user's and the
    project's settings and hooks out), no MCP server, nothing kept of the session."""
    return [str(claude), "-p", "--restricted", "--strict-mcp-config", "--no-session-persistence", "--model", model,
            "--tools", *REVIEWER_TOOLS, "--permission-mode", "acceptEdits"]


def _stop_process(proc) -> None:
    """End a reviewer and what it started: Claude Code is a launcher with a child."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=20)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
        proc.communicate(timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass


def run_reviewer(work: Path, bundle_dir: Path, corrections: Path, claude: Path | None = None, model: str = "sonnet",
                 timeout: float = REVIEWER_TIMEOUT, prompt: str | None = None, key: str = "corrections", cancel=None) -> dict:
    """Run the reviewer model over a bundle; it writes ``corrections``. ``work`` is the
    only folder it can read or write, so the bundle and the corrections lie in it.
    Returns the corrections document. With ``prompt`` the model gets those instructions
    instead (the check of applied corrections) and its document has the list ``key``.
    ``cancel`` is a ``threading.Event``: once set the model is ended and
    ``ReviewCancelled`` raised."""
    claude = claude or externals.claude()
    if claude is None:
        raise ModelReviewError("Claude Code is not installed (the `claude` command); see `pubify doctor`")
    work, bundle_dir, corrections = work.resolve(), bundle_dir.resolve(), corrections.resolve()
    if work not in bundle_dir.parents or work not in corrections.parents:
        raise ModelReviewError("the bundle and the corrections must lie in the reviewer's working folder")
    corrections.unlink(missing_ok=True)
    if cancel is not None and cancel.is_set():
        raise ReviewCancelled("the review was cancelled")
    try:
        proc = subprocess.Popen(reviewer_command(claude, model), cwd=work, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", **({} if os.name == "nt" else {"start_new_session": True}))
    except OSError as exc:
        raise ModelReviewError(f"Claude Code could not be started: {exc}") from None
    text, deadline = prompt or reviewer_prompt(bundle_dir, corrections), time.monotonic() + timeout
    while True:  # wait in short steps, to hear of a cancel
        try:
            out, err = proc.communicate(input=text, timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            text = None  # sent with the first call
            if cancel is not None and cancel.is_set():
                _stop_process(proc)
                raise ReviewCancelled("the review was cancelled") from None
            if time.monotonic() > deadline:
                _stop_process(proc)
                raise ModelReviewError(f"the reviewer did not finish in {int(timeout / 60)} minutes") from None
    said = ((err or "").strip() or (out or "").strip())[-400:]
    if proc.returncode != 0:
        raise ModelReviewError(f"the reviewer stopped with an error: {said or proc.returncode}")
    try:
        doc = json.loads(corrections.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get(key, []), list):
            raise ValueError(f"no list of {key} in it")
    except (OSError, ValueError) as exc:
        raise ModelReviewError(f"the reviewer left no corrections file that can be read ({exc}); it said: {said}") from None
    return doc


# ----------------------------------------------------------------------------- a whole review

BATCH = 15  # pages in one bundle: what the reviewer reads well in one run
MAX_PAGES = 60
REVIEWERS_AT_ONCE = 3
_BLOCK_PAGE = re.compile(r"\bp(\d+)-[a-z]+\d+")


def parse_pages(text: str) -> list[int]:
    """"33, 365-369" (counted from 1, as a PDF viewer does) -> page indices from 0."""
    out: set[int] = set()
    for part in filter(None, (t.strip() for t in text.split(","))):
        m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not m or int(m.group(1)) < 1 or (m.group(2) and int(m.group(2)) < int(m.group(1))):
            raise ModelReviewError(f"pages are written like 33, 365-369 (counted from 1): {part!r}")
        out.update(range(int(m.group(1)) - 1, int(m.group(2) or m.group(1))))
    if not out:
        raise ModelReviewError("no page named")
    return sorted(out)


def _entry_pages(entry: dict) -> list[int]:
    """Pages an override entry touches, from the block ids and page numbers in it."""
    found = {int(n) for n in _BLOCK_PAGE.findall(json.dumps(entry))}

    def walk(v) -> None:
        if isinstance(v, dict):
            if isinstance(v.get("page_index"), int):
                found.add(v["page_index"])
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(entry)
    return sorted(found)


def _in_batches(book: Path, pdf: Path, work: Path, name: str, pages: list[int], prompt_of, result_name: str, key: str,
                run=None, bundled=None, cancel=None) -> list[dict]:
    """Bundle ``pages`` in batches of ``BATCH`` under ``work`` and run a model over each,
    a few at once. ``prompt_of(bundle_dir, result)`` gives a batch's instructions (None:
    the reviewer's own); ``bundled()`` is called when the models start. Returns the documents the models wrote, in page order."""
    from concurrent.futures import ThreadPoolExecutor

    run = run or run_reviewer
    jobs = []
    for k in range(0, len(pages), BATCH):
        n = k // BATCH + 1
        bdir, result = work / f"{name}-{n}", work / f"{result_name}-{n}.json"
        shutil.rmtree(bdir, ignore_errors=True)
        if cancel is not None and cancel.is_set():
            raise ReviewCancelled("the review was cancelled")
        bundle(book, pdf, bdir, pages=pages[k:k + BATCH])
        jobs.append((bdir, result))
    if bundled:
        bundled()
    more = {"cancel": cancel} if cancel is not None else {}
    with ThreadPoolExecutor(REVIEWERS_AT_ONCE) as pool:
        futures = [pool.submit(run, work, bdir, result, **({"prompt": prompt_of(bdir, result), "key": key} if prompt_of else {}), **more)
                   for bdir, result in jobs]
        for f in futures:
            f.result()  # a run that stopped stops the review
    return [json.loads(result.read_text(encoding="utf-8")) for _, result in jobs]


def _recheck(book: Path, pdf: Path, work: Path, report: dict, touched: list[int], sha: str, cache: Path | None, run, cancel=None) -> None:
    """Show the corrected pages to a second run; rebuild without the corrections it
    calls wrong and move them to ``report["withdrawn"]``."""
    applied = work / "applied.json"
    applied.write_text(json.dumps([{**e, "pages": _entry_pages(e)} for e in report["accepted"]], ensure_ascii=False, indent=1), encoding="utf-8")
    text = Path(__file__).with_name("recheck.md").read_text(encoding="utf-8")
    verdicts = _in_batches(book, pdf, work, "recheck", touched, lambda bdir, result: (
        text + f"\n\n## 이번 요청\n\n- 묶음 폴더: {bdir}\n- 교정 목록: {applied}\n- 판정을 쓸 경로: {result}\n"), "verdicts", "wrong", run=run, cancel=cancel)
    ids = {e["id"] for e in report["accepted"]}
    wrong = {w["id"]: str(w.get("reason") or "") for v in verdicts for w in v.get("wrong", []) if isinstance(w, dict) and w.get("id") in ids}
    report["rechecked"] = touched
    if not wrong:
        return
    path = book.with_name(book.name + ".overrides.json")
    before = path.read_bytes()
    kept = [o for o in json.loads(before.decode("utf-8"))["overrides"] if o["id"] not in wrong]
    try:
        report["build"] = _rebuild(pdf, book, kept, sha, cache, rebuild_options(book))
    except OverrideError:
        path.write_bytes(before)  # another correction stood on one of them: the book keeps them all
        raise
    report["withdrawn"] = [{**e, "withdrawn": wrong[e["id"]]} for e in report["accepted"] if e["id"] in wrong]
    report["accepted"] = [e for e in report["accepted"] if e["id"] not in wrong]


def review_book(book: Path, pdf: Path, work: Path, pages: list[int] | None = None, auto: int = 12, recheck: bool = True,
                base: Path | None = None, cache: Path | None = None, progress=None, run=None, cancel=None) -> dict:
    """The whole model review of a converted book, in place (ADR-089): pick or take the
    pages, show them to the reviewer in bundles of ``BATCH``, apply its corrections, then
    show the corrected pages to a second run that names the corrections that made the
    book differ from the source, and rebuild without those. ``progress(phase, pages)``
    is told "bundle", "model", "apply", "recheck". Returns the report
    (``model-review.json``), with ``pages``, ``rechecked`` and ``withdrawn`` added.

    ``cancel`` (a ``threading.Event``) stops it (ADR-092): before the corrections are
    applied ``ReviewCancelled`` is raised and the book is as it was; once they are in
    the book they stay, and only the second look is left out (``recheck_error``)."""
    progress = progress or (lambda phase, n: None)
    ir, qa = _load(book)
    known = {p["page_index"] for p in ir["pages"]}
    if pages is not None:
        missing = [p + 1 for p in pages if p not in known]
        if missing:
            raise ModelReviewError("not pages of this book: " + ", ".join(map(str, missing[:8])))
    else:
        pages = pick_pages(ir, qa, auto)
    if len(pages) > MAX_PAGES:
        raise ModelReviewError(f"{len(pages)} pages asked for; one review takes at most {MAX_PAGES}")
    work.mkdir(parents=True, exist_ok=True)
    progress("bundle", len(pages))
    docs = _in_batches(book, pdf, work, "bundle", pages, None, "corrections", "corrections",
                       run=run, bundled=lambda: progress("model", len(pages)), cancel=cancel)
    if cancel is not None and cancel.is_set():
        raise ReviewCancelled("the review was cancelled")
    merged = {"reviewer": next((d.get("reviewer") for d in docs if d.get("reviewer")), None),
              "corrections": [c for d in docs for c in d.get("corrections", [])],
              "unresolved": [u for d in docs for u in d.get("unresolved", [])]}
    corrections = work / "corrections.json"
    corrections.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding="utf-8")
    progress("apply", len(pages))
    report = apply(book, pdf, corrections, book, base=base, cache=cache)
    report.update(pages=pages, rechecked=[], withdrawn=[])
    # the second look is at structure: the characters of a listing are not its business
    touched = sorted({p for e in report["accepted"] if e["action"] != "replace_code" for p in _entry_pages(e) if p in known})
    if recheck and report["accepted"] and touched:
        progress("recheck", len(touched))
        try:
            _recheck(book, pdf, work, report, touched, ir["document"]["source_sha256"], cache, run, cancel)
        except (ModelReviewError, OverrideError) as exc:
            # the corrections are in the book and stay: only their second look is missing
            report["recheck_error"] = str(exc)
    (book / "model-review.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def whole_file(book: Path) -> Path:
    """Where a review of the whole book keeps what it has done: beside the book's folder,
    which a rebuild replaces as a whole."""
    return book.with_name(book.name + ".whole-review.json")


def whole_state(book: Path) -> dict | None:
    """How far a review of the whole book is: ``{"total", "done", "complete", "stopped"}``,
    or None when none was started (or its file cannot be read)."""
    try:
        r = json.loads(whole_file(book).read_text(encoding="utf-8"))
        w = r["whole"]
        return {"total": int(w["total"]), "done": len(r["pages"]), "complete": bool(w.get("complete")), "stopped": w.get("stopped")}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def review_whole(book: Path, pdf: Path, work: Path, recheck: bool = True, cache: Path | None = None, progress=None, run=None,
                 cancel=None, restart: bool = False) -> dict:
    """Review every page of a converted book, ``MAX_PAGES`` at a time (ADR-103). Each
    part is a ``review_book`` of its own: its corrections are in the book before the
    next part starts. A part that is cancelled or fails stops the review there; the
    book and its corrections file are as the last finished part left them, and the next
    call goes on with the pages not yet reviewed (``restart`` reviews them all again;
    so does a finished review, or one of another source PDF).

    ``progress(phase, pages, at)`` is told as in ``review_book``, with ``at`` =
    ``{"part", "parts", "done", "total"}``. Returns the report of all parts so far
    (also ``model-review.json``): the lists of the parts joined, and ``whole`` =
    ``{"total", "complete", "stopped"}`` (``stopped``: "cancelled" or why it failed).
    The caller holds the book (``busy.hold``) for the whole call."""
    progress = progress or (lambda phase, n, at: None)
    ir, _ = _load(book)
    every = sorted(p["page_index"] for p in ir["pages"])
    sha = ir["document"]["source_sha256"]
    saved, state = book.with_name(book.name + ".overrides.json"), whole_file(book)
    report = None
    if not restart:
        try:
            prev = json.loads(state.read_text(encoding="utf-8"))
            if prev["whole"]["source_sha256"] == sha and not prev["whole"].get("complete"):
                report = prev
        except (OSError, ValueError, KeyError, TypeError):
            pass
    if report is None:
        report = {"accepted": [], "rejected": [], "unresolved": [], "withdrawn": [], "pages": [], "rechecked": [], "build": None}
    report["whole"] = {"source_sha256": sha, "total": len(every), "complete": False}
    report.pop("recheck_error", None)

    def save() -> None:
        text = json.dumps(report, ensure_ascii=False, indent=1)
        state.write_text(text, encoding="utf-8")
        (book / "model-review.json").write_text(text, encoding="utf-8")

    seen = set(report["pages"])
    left = [p for p in every if p not in seen]
    parts = [left[k:k + MAX_PAGES] for k in range(0, len(left), MAX_PAGES)]
    for n, part in enumerate(parts, 1):
        at = {"part": n, "parts": len(parts), "done": len(report["pages"]), "total": len(every)}
        before = saved.read_bytes() if saved.is_file() else None
        try:
            if cancel is not None and cancel.is_set():
                raise ReviewCancelled("the review was cancelled")
            r = review_book(book, pdf, work / f"part-{n}", pages=part, recheck=recheck, base=saved if before is not None else None,
                            cache=cache, progress=lambda phase, k: progress(phase, k, at), run=run, cancel=cancel)
        except BaseException as exc:
            # this part changed nothing that stays: the corrections file is put back
            if before is None:
                saved.unlink(missing_ok=True)
            else:
                saved.write_bytes(before)
            if not isinstance(exc, (ModelReviewError, OverrideError)):
                raise
            report["whole"]["stopped"] = "cancelled" if isinstance(exc, ReviewCancelled) else str(exc)
            save()
            return report
        for key in ("accepted", "rejected", "unresolved", "withdrawn", "rechecked"):
            report[key] += r.get(key, [])
        report["pages"] = sorted(set(report["pages"]) | set(part))
        report["build"] = r.get("build")
        if r.get("recheck_error"):
            report["recheck_error"] = r["recheck_error"]
            if cancel is not None and cancel.is_set():  # cancelled during the second look of this part
                report["whole"]["stopped"] = "cancelled"
                save()
                return report
        save()
    report["whole"]["complete"] = True
    save()
    return report


# ----------------------------------------------------------------------------- side by side


def lint_ids(ir: dict) -> dict[str, list[str]]:
    """Every block id each lint rule flags (``lint`` keeps counts and five examples)."""
    blocks = ir["blocks"]
    out: dict[str, list] = {"page_cut": [], "tiny_paragraph": [], "text_over_figure": [], "code_fragment": [], "glued_word": []}
    pages = [b["source_spans"][-1]["page_index"] for b in blocks]
    for i, b in enumerate(blocks):
        t = b["content"].get("text", "")
        if b["kind"] == "paragraph" and 0 < len(t.strip()) <= 3:
            out["tiny_paragraph"].append(b["id"])
        if b["kind"] == "paragraph" and t.strip() and not _CLEAN_SENTENCE_END.search(t):
            j = i + 1
            while j < len(blocks) and blocks[j]["kind"] in _BETWEEN:
                j += 1
            if j < len(blocks) and pages[j] == pages[i] + 1 and blocks[j]["kind"] == "paragraph" and all(
                    pages[k] in (pages[i], pages[i] + 1) for k in range(i + 1, j)):
                out["page_cut"].append(b["id"])
        if b["kind"] == "paragraph" and _GLUED.search(t):
            out["glued_word"].append(b["id"])
        if b["kind"] == "code" and b["content"]["logical_text"].count("\n") <= 1:
            nb = [blocks[k] for k in (i - 1, i + 1) if 0 <= k < len(blocks)]
            if any(n["kind"] == "code" and n["source_spans"][0]["page_index"] == b["source_spans"][0]["page_index"] for n in nb):
                out["code_fragment"].append(b["id"])
    figs: dict[int, list] = {}
    for b in blocks:
        if b["kind"] == "figure":
            figs.setdefault(b["source_spans"][0]["page_index"], []).append(b["source_spans"][0]["bbox"])
    for b in blocks:
        if b["kind"] in ("paragraph", "heading", "list"):
            pi = b["source_spans"][0]["page_index"]
            if any(_overlap_ratio(f, b["source_spans"][0]["bbox"]) >= 0.3 for f in figs.get(pi, [])):
                out["text_over_figure"].append(b["id"])
    return out


def stack_parts(out: Path, page: int, suffix: str = "") -> None:
    """Join epub_<page>-1.png ... (later documents holding the page) under epub_<page>.png."""
    first = out / f"epub_{page}{suffix}.png"
    parts = sorted(out.glob(f"epub_{page}{suffix}-*.png"), key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    if not first.exists() or not parts:
        return
    imgs = [Image.open(p).convert("RGB") for p in [first, *parts]]
    canvas = Image.new("RGB", (max(i.width for i in imgs), sum(i.height for i in imgs) + 12 * len(parts)), "white")
    y = 0
    for k, img in enumerate(imgs):
        if k:
            canvas.paste((150, 150, 150), (0, y + 5, canvas.width, y + 7))  # document boundary
            y += 12
        canvas.paste(img, (0, y))
        y += img.height
    for img in imgs:
        img.close()
    canvas.save(first)
    for p in parts:
        p.unlink()


def compose(pdf_png: Path, epub_png: Path, out: Path, height: int = 1100) -> None:
    a, b = Image.open(pdf_png).convert("RGB"), Image.open(epub_png).convert("RGB")
    a = a.resize((int(a.width * height / a.height), height))
    if b.height > 2 * height:
        b = b.crop((0, 0, b.width, 2 * height))
    canvas = Image.new("RGB", (a.width + b.width + 20, max(a.height, b.height)), "white")
    canvas.paste(a, (0, 0))
    canvas.paste(b, (a.width + 20, 0))
    canvas.save(out)
