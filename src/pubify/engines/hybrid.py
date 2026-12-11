"""Table hybrid (O-11): Docling tables on table-candidate pages, native everywhere else.

M0c showed native finds code best and Docling finds tables best. Docling is
slow and heavy, so it only runs on candidate pages:

* pages where native found a ruled table,
* pages with a table caption ("표 2-1", "表6.1", "Table 3"),
* pages with at least three horizontal rules spanning 40 % of the page width.

Docling runs isolated and offline (ADR-015) on a subset PDF of those pages; its
raw output is cached. Each Docling table replaces the native blocks it covers.
A native ruled "table" that Docling does not confirm becomes a figure (ruled
diagrams were the native false positives). Every hybrid table starts as
REVIEW_REQUIRED and keeps its original crop (D3).
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
import tempfile
from pathlib import Path

import pypdfium2 as pdfium

from pubify import externals
from pubify.cache import StageCache
from pubify.engines.docling_adapter import to_ir as docling_to_ir
from pubify.engines.native import _page_paths
from pubify.geometry import bbox_to_canonical
from pubify.isolation import build_env, run

DOCLING_EXE = externals.docling()  # None when Docling is not installed: tables stay native
DOCLING_MODELS = externals.docling_models()
DOCLING_VERSION = "docling 2.115.0"
RULES_VERSION = "table-hybrid-v1"
THREADS = 8      # for Docling's models, at most the processors
PAGE_BATCH = 8   # pages Docling takes at a time
CODE_FRAME = 14.0  # points between a listing and the rule that frames it
_CAPTION = re.compile(r"^\s*(\[?표\s*[0-9]+[-.][0-9]+|表\s*[0-9]+[.\-][0-9]+|Table\s+[0-9]+)")


def available() -> bool:
    return externals.is_file(DOCLING_EXE)


def candidates(pdf_path: Path, ir: dict, toc: set[int] = frozenset()) -> list[int]:
    """Pages to give Docling: native tables, captions, and pages ruled like a table
    (not the printed contents, whose rules divide chapters, and not counting the rules
    over and under a listing: a table Docling finds over code is refused anyway, and
    a book of framed listings would send half its pages for nothing; ADR-104)."""
    pages = {p["page_index"]: p for p in ir["pages"]}
    out = set()
    code: dict[int, list] = {}
    for b in ir["blocks"]:
        pi = b["source_spans"][0]["page_index"]
        if b["kind"] == "code":
            code.setdefault(pi, []).extend(s["bbox"] for s in b["source_spans"] if s["page_index"] == pi)
        if b["kind"] == "table":
            out.add(pi)
        elif b["kind"] in ("caption", "paragraph", "heading") and _CAPTION.match(b["content"].get("text", "")):
            out.add(pi)
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for pi, geo in pages.items():
            if pi in out or pi in toc:
                continue
            page = pdf[pi]
            try:
                h, _, _, _ = _page_paths(page)
                width = geo["cropbox"][2] - geo["cropbox"][0]
                if code.get(pi):
                    h = [ln for ln in h if not _frames_code(bbox_to_canonical(geo["user_to_canonical"], ln), code[pi])]
                if sum(1 for ln in h if ln[2] - ln[0] >= 0.4 * width) >= 3 or _ruled_rows(h, width) >= 3:
                    out.add(pi)
            finally:
                page.close()
    finally:
        pdf.close()
    return sorted(out)


def _frames_code(rule: list[float], boxes: list) -> bool:
    """A rule (canonical box) over, under or through one of the listings."""
    y = (rule[1] + rule[3]) / 2
    return any(c[1] - CODE_FRAME <= y <= c[3] + CODE_FRAME and rule[0] < c[2] and rule[2] > c[0] for c in boxes)


def run_docling(pdf_path: Path, source_sha: str, pages: list[int], cache: StageCache, timeout: float = 3600) -> tuple[dict | None, dict]:
    """Return (DoclingDocument dict or None, run record)."""
    key = StageCache.key(source=source_sha, pages=pages, engine=DOCLING_VERSION, rules=RULES_VERSION)
    cached = cache.get("docling-tables", key)
    if cached is not None:
        return cached, {"cached": True}
    with tempfile.TemporaryDirectory(prefix="pubify-hybrid-") as td:
        work = Path(td)
        subset = work / "subset.pdf"
        src = pdfium.PdfDocument(str(pdf_path))
        new = pdfium.PdfDocument.new()
        new.import_pages(src, pages)
        new.save(str(subset))
        new.close()
        src.close()
        # Docling's own default is 4 threads and 4 pages a batch whatever the machine has:
        # with 8 and 8 the same tables come out sooner (ADR-108).
        threads = str(max(1, min(THREADS, os.cpu_count() or 1)))
        device = externals.docling_device()
        env = build_env([DOCLING_EXE.parent], {"DOCLING_ARTIFACTS_PATH": str(DOCLING_MODELS), "OMP_NUM_THREADS": threads})

        def attempt(on: str):
            out = work / f"out-{on}"
            cmd = [str(DOCLING_EXE), "convert", str(subset), "--to", "json", "--image-export-mode", "placeholder", "--tables", "--table-mode", "accurate",
                   "--device", on, "--num-threads", threads, "--page-batch-size", str(PAGE_BATCH),
                   "--no-ocr", "--artifacts-path", str(DOCLING_MODELS), "--output", str(out)]
            res = run(cmd, work, env, timeout)
            return res, (list(out.glob("*.json")) if out.exists() else [])

        res, js = attempt(device)
        fell_back = False
        if (res.returncode != 0 or not js) and device != "cpu":
            # the graphics card may be busy or out of memory: the processor reads the same tables
            res, js = attempt("cpu")
            fell_back = True
        record = {"cached": False, "device": "cpu" if fell_back else device, **({"device_asked": device} if fell_back else {}),
                  **{k: v for k, v in res.to_dict().items() if k not in ("stdout_tail",)}}
        if res.returncode != 0 or not js:
            return None, record
        doc = json.loads(js[0].read_text(encoding="utf-8"))
    cache.put("docling-tables", key, doc)
    return doc, record


def _center_in(box, inner, pad=2.0) -> bool:
    cx, cy = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
    return box[0] - pad <= cx <= box[2] + pad and box[1] - pad <= cy <= box[3] + pad


def _area(b) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _inside(outer, inner, pad=4.0) -> bool:
    return outer[0] - pad <= inner[0] and outer[1] - pad <= inner[1] and outer[2] + pad >= inner[2] and outer[3] + pad >= inner[3]


def _native_cell_text(page_glyphs: list, bbox: list[float]) -> str:
    """Text of the native (pdfium) glyphs whose centre lies in a canonical cell box."""
    inside = [g for g in page_glyphs if bbox[0] - 1 <= g[1] <= bbox[2] + 1 and bbox[1] - 1 <= g[2] <= bbox[3] + 1]
    inside.sort(key=lambda g: (round(g[4] / 2), g[1]))  # by line (baseline), then x
    out, prev = "", None
    for ch, cx, cy, size, base, x0, x1, space_before in inside:
        if prev is not None:
            # Spaces come from the text layer, not from glyph gaps: glyph boxes are
            # unreliable for non-embedded and CJK fonts. A wrapped cell line also
            # becomes a space, except between two CJK characters.
            new_line = abs(base - prev[4]) > 0.6 * size
            wide = unicodedata.east_asian_width(ch) in ("W", "F") and unicodedata.east_asian_width(prev[0]) in ("W", "F")
            if space_before or (new_line and not wide):
                out += " "
        out += ch
        prev = (ch, cx, cy, size, base, x0, x1)
    return out.strip()


def _page_glyphs(pdf_path: Path, ir: dict, pages: set[int]) -> dict[int, list]:
    """Native glyphs per page in canonical space: (char, cx, cy, size, baseline, x0, x1, space_before)."""
    from pubify.engines.native import _page_lines
    from pubify.geometry import apply, user_to_canonical

    geo = {p["page_index"]: p for p in ir["pages"]}
    out: dict[int, list] = {}
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        for pi in pages:
            m = user_to_canonical(geo[pi]["cropbox"], geo[pi]["rotation"])
            page = pdf[pi]
            tp = page.get_textpage()
            try:
                glyphs = []
                for ln in _page_lines(tp):
                    for c in ln.chars:
                        x0, y1 = apply(m, c.box[0], c.box[1])
                        x1, y0 = apply(m, c.box[2], c.box[3])
                        _, base = apply(m, c.ox, c.oy)
                        glyphs.append((c.ch, (x0 + x1) / 2, (y0 + y1) / 2, c.size, base, min(x0, x1), max(x0, x1), c.space_before))
                out[pi] = glyphs
            finally:
                tp.close()
                page.close()
    finally:
        pdf.close()
    return out


def merge(ir: dict, doc: dict, pages: list[int], pdf_path: Path | None = None) -> dict:
    """Put Docling tables into the native IR; return stats.

    Docling supplies the table *structure* (rows, columns, spans, cell boxes).
    Cell *text* comes from the native glyphs inside each cell box when the source
    PDF is given: Docling's own text was garbled for some CID fonts in M1 while
    pdfium read them correctly. A Docling table over a native code block is
    rejected; native code is never replaced.
    """
    dl = docling_to_ir(doc, ir["document"]["source_sha256"], pages, ir["document"]["source_page_count"], DOCLING_VERSION)
    tables = [b for b in dl["blocks"] if b["kind"] == "table" and any(c["text"] for c in b["content"]["cells"])]
    rotated = {p["page_index"] for p in ir["pages"] if p["rotation"]}
    blocks = ir["blocks"]
    stats = {"candidate_pages": len(pages), "docling_tables": len(tables), "replaced_blocks": 0, "native_tables_demoted": 0,
             "rejected_over_code": 0, "rejected_inside_figure": 0, "cells_text_from_native": 0, "cells_where_docling_text_differed": 0}
    glyphs = _page_glyphs(pdf_path, ir, {t["source_spans"][0]["page_index"] for t in tables} - rotated) if pdf_path else {}
    per_page_count: dict[int, int] = {}
    replaced_ids: dict[str, str] = {}
    for t in tables:
        span = t["source_spans"][0]
        pi, box = span["page_index"], span["bbox"]
        if pi in rotated:
            continue  # Docling boxes are not rotation-aware here
        on_page = [b for b in blocks if b["source_spans"][0]["page_index"] == pi]
        # A table drawn as paths is a native "figure" about its own size, which the table
        # replaces. A picture over twice its area (a rating card holding a star grid) is
        # more than the table: the grid is part of the picture and the picture stays.
        if any(b["kind"] == "figure" and _inside(b["source_spans"][0]["bbox"], box) and _area(b["source_spans"][0]["bbox"]) > 2 * _area(box)
               for b in on_page):
            stats["rejected_inside_figure"] += 1
            continue
        covered = [i for i, b in enumerate(blocks) if b["source_spans"][0]["page_index"] == pi and b["kind"] not in ("caption", "page_artifact")
                   and _center_in(box, b["source_spans"][0]["bbox"])
                   and (b["kind"] != "figure" or _area(b["source_spans"][0]["bbox"]) <= 2 * _area(box))]
        if any(blocks[i]["kind"] == "code" for i in covered):
            stats["rejected_over_code"] += 1
            continue
        if pi in glyphs:
            for cell in t["content"]["cells"]:
                if "bbox" not in cell:
                    continue
                native_text = _native_cell_text(glyphs[pi], cell["bbox"])
                if "".join(native_text.split()) != "".join(cell["text"].split()):
                    stats["cells_where_docling_text_differed"] += 1
                cell["text"] = native_text
                stats["cells_text_from_native"] += 1
        per_page_count[pi] = per_page_count.get(pi, 0) + 1
        tid = f"p{pi}-t{per_page_count[pi]:02d}"
        t["id"] = tid
        t["content"]["crop_asset_id"] = f"{tid}-crop"
        t["provenance"]["transforms"] = ["table_hybrid"]
        t["qa"] = {"status": "REVIEW_REQUIRED", "checks": [{"rule": "table.hybrid_docling", "status": "REVIEW_REQUIRED", "detail": "structure from Docling, cell text from native glyphs; check against the crop"}]}
        if covered:
            at = covered[0]
            for i in covered:
                replaced_ids[blocks[i]["id"]] = tid
            stats["replaced_blocks"] += len(covered)
            blocks = [b for i, b in enumerate(blocks) if i not in set(covered)]
            blocks.insert(at - sum(1 for i in covered if i < at), t)
        else:  # nothing to replace: insert by vertical position on its page
            idx = next((i for i, b in enumerate(blocks) if b["source_spans"][0]["page_index"] == pi and b["source_spans"][0]["bbox"][1] > box[1]),
                       next((i for i, b in enumerate(blocks) if b["source_spans"][0]["page_index"] > pi), len(blocks)))
            blocks.insert(idx, t)
    confirmed = {b["source_spans"][0]["page_index"] for b in blocks if b["kind"] == "table" and b["provenance"]["engine"] == "docling"}
    for b in blocks:
        pi = b["source_spans"][0]["page_index"]
        if b["kind"] == "table" and b["provenance"]["engine"] == "native" and pi in set(pages) and pi not in confirmed:
            text = " ".join(c["text"] for c in b["content"]["cells"] if c["text"])
            b["kind"] = "figure"
            b["content"] = {"asset_id": f"{b['id']}-img", "origin": "vector", "alt": text}
            b["qa"] = {"status": "REVIEW_REQUIRED", "checks": [{"rule": "table.not_confirmed_by_docling", "status": "REVIEW_REQUIRED"}]}
            stats["native_tables_demoted"] += 1
    hybrid = [b for b in blocks if b["kind"] == "table" and b["provenance"]["engine"] == "docling"]
    for b in blocks:
        if b["kind"] != "caption":
            continue
        if b["content"].get("target_block_id") in replaced_ids:
            b["content"]["target_block_id"] = replaced_ids[b["content"]["target_block_id"]]
        elif not b["content"].get("target_block_id") and _CAPTION.match(b["content"].get("text", "")):
            pi, cb = b["source_spans"][0]["page_index"], b["source_spans"][0]["bbox"]
            near = [t for t in hybrid if t["source_spans"][0]["page_index"] == pi]
            if near:
                t = min(near, key=lambda t: min(abs(t["source_spans"][0]["bbox"][1] - cb[3]), abs(cb[1] - t["source_spans"][0]["bbox"][3])))
                tb = t["source_spans"][0]["bbox"]
                if min(abs(tb[1] - cb[3]), abs(cb[1] - tb[3])) <= 80:
                    b["content"]["target_block_id"] = t["id"]
    ir["blocks"] = blocks
    return stats


def _ruled_rows(h: list[tuple], width: float) -> int:
    """Horizontal rules covering 40% of the page width, counted by position: a rule
    drawn cell by cell (a table with merged cells breaks its rules at the spans)
    counts once, from the length of its pieces."""
    rows, last = 0, None
    for y in sorted((ln[1] + ln[3]) / 2 for ln in h):
        if last is not None and y - last <= 1.5:
            continue  # the same rule, or its pieces a little apart
        last = y
        if sum(ln[2] - ln[0] for ln in h if 0 <= (ln[1] + ln[3]) / 2 - y <= 1.5) >= 0.4 * width:
            rows += 1
    return rows
