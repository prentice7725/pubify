"""`pubify convert` / `convert-batch`: PDF -> EPUB 3 with QA evidence (M0c, M1).

Pipeline per book:

    preflight -> native IR (per-page cache) -> table hybrid (Docling on
    candidate pages, cached) -> review overrides -> sections from the PDF
    outline -> chapter XHTML -> EPUB writer -> EPUBCheck -> IR/EPUB round trip
    -> source coverage -> golden fidelity (optional) -> status axes -> review page

Outputs (staged, then the output directory is replaced as a whole):

    <book name>.epub, content.json, qa-report.json, run-status.json, review/index.html

(the EPUB is named after the PDF file name; `epub_path(out_dir)` finds it)

Axes: conformance = EPUBCheck; fidelity = golden pages in scope (else
NOT_EVALUATED); reader = NOT_TESTED until `pubify record-reader`. Exit codes:
2 preview/review, 3 input failure, 4 a structural or fidelity check failed,
0 only when the run is verified.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import html
import json
import os
import re
import shutil
import tempfile
import time
import traceback
from pathlib import Path

import pypdfium2 as pdfium

from pubify import __version__, exitcodes, schemas
from pubify.cache import StageCache, code_version
from pubify import cleanup, conventions, externals, figures, frontmatter, notes, progress, regions, scripts, tiers, xrefs
from pubify.engines import hybrid
from pubify.engines import ocr as ocr_engine
from pubify.engines import native as native_engine
from pubify.preflight import inspect_pdf, sha256_file
from pubify.publish.epub import SpineDoc, identifier, write_direct, write_pandoc
from pubify.publish import profile as style_profile
from pubify.publish.xhtml import _Cropper, _xml_id, render
from pubify.qa import preservation
from pubify.qa.checks import run_epubcheck, roundtrip
from pubify.qa.fidelity import evaluate as golden_fidelity
from pubify.qa.fidelity import load_golden
from pubify.structure import build_sections, documents, heading_levels

DEFAULT_PANDOC = externals.pandoc()  # only for --writer pandoc
NATIVE_VERSION = code_version(Path(native_engine.__file__))
OCR_VERSION = code_version(Path(ocr_engine.__file__))


class OverrideError(ValueError):
    pass


# ----------------------------------------------------------------------------- overrides


def block_target(b: dict) -> dict:
    """What a correction keeps of the block it was written for (ADR-075): its kind and
    a hash of its text (a table's cells, a figure's alternative text)."""
    c = b["content"]
    text = (c["text"] if "text" in c else c["logical_text"] if "logical_text" in c
            else "\n".join(cell.get("text", "") for cell in c["cells"]) if "cells" in c else c.get("alt")) or ""
    return {"kind": b["kind"], "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def apply_overrides(ir: dict, overrides: dict, held: list[dict] | None = None) -> list[dict]:
    """Apply reviewer corrections in place; return the ledger (engine values kept).

    A correction that carries a ``target`` is applied only to the block it was written
    for (ADR-075): block ids count the blocks of a page, so after a change of engine
    rules or table mode an id can name another block. The target must match the block
    as the engine made it or as an earlier correction of this file left it; if not, or
    if the block is gone, the correction is set aside in ``held`` and the rest apply.
    A correction without a target is applied by id alone, as before."""
    held = held if held is not None else []
    problems = schemas.errors("overrides", overrides)
    if problems:
        raise OverrideError("; ".join(problems[:3]))
    if overrides["source_sha256"] != ir["document"]["source_sha256"]:
        raise OverrideError("overrides were written for a different source PDF")
    ledger, drop = [], set()
    states = {b["id"]: [block_target(b)] for b in ir["blocks"]}  # every state a block has had in this run
    for ov in overrides["overrides"]:
        action, target = ov["action"], ov.get("target")
        if action in ("reparse_page", "set_region"):
            continue  # applied before cleanup (apply_reparse) and after the other corrections (regions)
        by_id = {b["id"]: b for b in ir["blocks"]}  # merges and splits change the block list
        if action == "reorder":
            ledger.append(_reorder(ir, ov, by_id, drop))
            continue
        b = by_id.get(ov["block_id"])
        if b is None or b["id"] in drop:
            m = re.match(r"p(\d+)-b", ov["block_id"])
            if m and any(o["action"] == "reparse_page" and o["page_index"] == int(m.group(1)) for o in overrides["overrides"]):
                raise OverrideError(f"override {ov['id']}: block {ov['block_id']} is on page {m.group(1)}, which was re-run with "
                                    "another engine; remove one of the two corrections")
            if target is not None:
                held.append({"override_id": ov["id"], "block_id": ov["block_id"], "action": action,
                             "reason": "the block it was written for is no longer in the book"})
                continue
            raise OverrideError(f"override {ov['id']}: unknown block {ov['block_id']}")
        if target is not None and target not in states[b["id"]]:
            held.append({"override_id": ov["id"], "block_id": b["id"], "action": action,
                         "reason": f"the block with this id is not the one it was written for (a {target['kind']} with other text)"
                         if target["kind"] == b["kind"] else f"the block with this id is now a {b['kind']}, not the {target['kind']} it was written for"})
            continue
        before = {"kind": b["kind"], "content": copy.deepcopy(b["content"])}
        if action == "merge_next":
            k = ir["blocks"].index(b)
            # a listing cut in two (by the page end, most often) is joined with the code after it,
            # past the page number and the footnotes that stand between (ADR-112)
            skipped = ("page_artifact", "footnote") if b["kind"] == "code" else ("page_artifact",)
            nxt = next((x for x in ir["blocks"][k + 1:] if x["id"] not in drop and x["kind"] not in skipped), None)
            if b["kind"] == "code":
                if nxt is None or nxt["kind"] != "code":
                    raise OverrideError(f"override {ov['id']}: code block {b['id']} has no following code block to merge")
                before["merged"] = {"id": nxt["id"], "kind": nxt["kind"], "content": copy.deepcopy(nxt["content"])}
                cleanup.join_listing(b, nxt)
            else:
                if nxt is None or "text" not in b["content"] or "text" not in nxt["content"]:
                    raise OverrideError(f"override {ov['id']}: block {b['id']} has no following text block to merge")
                ta, tb = b["content"]["text"], nxt["content"]["text"]
                wide = native_engine._wide
                b["content"]["text"] = ta + ("" if ta[-1:].isspace() or (wide(ta[-1:]) and wide(tb[:1])) else " ") + tb
                b["source_spans"] = b["source_spans"] + [dict(s, order=len(b["source_spans"]) + i) for i, s in enumerate(nxt["source_spans"])]
                before["merged"] = {"id": nxt["id"], "kind": nxt["kind"], "content": copy.deepcopy(nxt["content"])}
            ir["blocks"] = [x for x in ir["blocks"] if x is not nxt]
        elif action == "split":
            text = b["content"].get("text")
            if text is None or not 0 < ov["at"] < len(text):
                raise OverrideError(f"override {ov['id']}: block {b['id']} cannot be split at {ov['at']}")
            second = copy.deepcopy(b)
            b["content"]["text"], second["content"]["text"] = text[:ov["at"]].rstrip(), text[ov["at"]:].lstrip()
            second["id"] = f"{b['id']}s1"
            if second["id"] in by_id:
                raise OverrideError(f"override {ov['id']}: block {b['id']} was already split")
            second["provenance"]["override_id"] = ov["id"]
            ir["blocks"].insert(ir["blocks"].index(b) + 1, second)
            states[second["id"]] = [block_target(second)]
        if action == "replace_code":
            if b["kind"] != "code":
                raise OverrideError(f"override {ov['id']}: block {b['id']} is not code")
            c = b["content"]
            c["logical_text"] = ov["logical_text"] if ov["logical_text"].endswith("\n") else ov["logical_text"] + "\n"
            c["line_count"] = c["logical_text"].count("\n")
            c["leading_whitespace_signature"] = [len(x) - len(x.lstrip(" ")) for x in c["logical_text"].split("\n")[:-1]]
            c["evidence_grade"] = ov.get("grade", "logical_reviewed")
            if "grade" in ov:  # a reviewer model read the characters off the page picture (ADR-099): no person has
                c["normalization_log"].append({"op": "other", "detail": "characters corrected by a reviewer model against the page picture", "line": None})
                b["provenance"]["transforms"].append("model_fix")
        elif action == "replace_text":
            if "text" not in b["content"]:
                raise OverrideError(f"override {ov['id']}: block {b['id']} has no text")
            b["content"]["text"] = ov["text"]
        elif action == "set_kind":
            text = b["content"].get("text") or b["content"].get("logical_text") or b["content"].get("alt") or ""
            b["kind"] = ov["kind"]
            if ov["kind"] == "code":
                b["content"] = {"language": None, "observed_text": text, "logical_text": text if text.endswith("\n") else text + "\n",
                                "evidence_grade": "logical_reviewed", "line_count": text.count("\n") + 1, "normalization_log": []}
            else:
                b["content"] = {"text": text}
            if ov["kind"] == "caption":
                b["content"]["target_block_id"] = before["content"].get("target_block_id") or _caption_target(ir, b)
        elif action == "drop":
            drop.add(b["id"])
        b["provenance"]["override_id"] = ov["id"]
        b["qa"] = {"status": "PASS", "checks": [{"rule": "human_override", "status": "PASS", "detail": f"{ov['author']}: {ov['reason']}"}]}
        ledger.append({"override_id": ov["id"], "block_id": b["id"], "action": action, "before": before})
        states[b["id"]].append(block_target(b))
    ir["blocks"] = [b for b in ir["blocks"] if b["id"] not in drop]
    return ledger


def _reorder(ir: dict, ov: dict, by_id: dict, drop: set) -> dict:
    """Put the named blocks of one page into the places in reading order they hold, in
    the order given (two index columns read across, ADR-064). Blocks not named stay
    where they are; no text changes."""
    ids = ov["block_ids"]
    named = [by_id.get(i) for i in ids]
    if len(set(ids)) != len(ids) or len(ids) < 2 or any(b is None or b["id"] in drop for b in named):
        raise OverrideError(f"override {ov['id']}: block_ids must name two or more known blocks, each once")
    if len({b["source_spans"][0]["page_index"] for b in named}) != 1:
        raise OverrideError(f"override {ov['id']}: block_ids must all start on one page")
    want = {id(b) for b in named}
    places = [k for k, b in enumerate(ir["blocks"]) if id(b) in want]
    before = [ir["blocks"][k]["id"] for k in places]
    for k, b in zip(places, named):
        ir["blocks"][k] = b
        b["provenance"]["override_id"] = ov["id"]
    return {"override_id": ov["id"], "block_id": ids[0], "action": "reorder", "before": {"order": before}}


def _caption_target(ir: dict, cap: dict) -> str | None:
    """The figure, table or code block nearest above or below a block made a caption."""
    span = cap["source_spans"][0]
    cb, best = span["bbox"], None
    for t in ir["blocks"]:
        ts = t["source_spans"][0]
        if t["kind"] in ("figure", "table", "code") and ts["page_index"] == span["page_index"]:
            tb = ts["bbox"]
            dist = min(abs(tb[1] - cb[3]), abs(cb[1] - tb[3]))
            if best is None or dist < best[0]:
                best = (dist, t["id"])
    return best[1] if best else None


def apply_reparse(ir: dict, overrides: dict, pdf: Path, sha: str, cache: "StageCache") -> list[dict]:
    """Replace the blocks of pages a reviewer chose to re-run with another engine (FR-020).

    Docling runs isolated on just those pages (cached like the table hybrid); its blocks
    take the page's place in reading order with ids ``p<page>-r<n>``. Returns ledger rows.
    """
    wanted = [ov for ov in overrides["overrides"] if ov["action"] == "reparse_page"]
    if not wanted:
        return []
    from pubify.engines import docling_adapter

    if not hybrid.available():
        raise OverrideError("reparse_page needs Docling, which is not installed")
    ledger = []
    for ov in wanted:
        pi = ov["page_index"]
        if pi not in {p["page_index"] for p in ir["pages"]}:
            raise OverrideError(f"override {ov['id']}: page {pi} is not in this conversion")
        doc, rec = hybrid.run_docling(pdf, sha, [pi], cache)
        if doc is None:
            raise OverrideError(f"override {ov['id']}: Docling failed on page {pi}: {(rec.get('stderr_tail') or '')[-200:]}")
        new = docling_adapter.to_ir(doc, sha, [pi], ir["document"]["source_page_count"], hybrid.DOCLING_VERSION)["blocks"]
        for k, blk in enumerate(new, 1):
            blk["id"] = f"p{pi}-r{k:04d}"
            blk["provenance"]["override_id"] = ov["id"]
            blk["qa"] = {"status": "PASS", "checks": [{"rule": "human_override", "status": "PASS", "detail": f"{ov['author']}: {ov['reason']}"}]}
        old = [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] == pi]
        at = ir["blocks"].index(old[0]) if old else next(
            (i for i, b in enumerate(ir["blocks"]) if b["source_spans"][0]["page_index"] > pi), len(ir["blocks"]))
        ir["blocks"] = [b for b in ir["blocks"] if b["source_spans"][0]["page_index"] != pi]
        ir["blocks"][at:at] = new
        ledger.append({"override_id": ov["id"], "block_id": f"page {pi}", "action": "reparse_page",
                       "before": {"blocks": [b["id"] for b in old], "engine": "native"}})
    return ledger


# ----------------------------------------------------------------------------- stages


PAGES_PER_TASK = 12   # pages a worker reads at a time
PARALLEL_FROM = 48    # pages still to read before worker processes pay for their start
WORTH_WORKERS = 6.0   # seconds the rest would take here, before workers are started
PAGE_JOBS_ENV = "TECHBOOK_PAGE_JOBS"


def page_jobs() -> int:
    """Worker processes for reading pages (ADR-107): ``TECHBOOK_PAGE_JOBS``, else one less
    than the processors, at most 8."""
    asked = os.environ.get(PAGE_JOBS_ENV, "")
    if asked.isdigit() and int(asked) >= 1:
        return int(asked)
    return max(1, min(8, (os.cpu_count() or 2) - 1))


def _read_part(pdf: str, part: list[int], body: float | None) -> dict:
    return native_engine.extract(pdf, part, body_hint=body)


def _read_pages(pdf: Path, pages: list[int], body: float | None, ocr_lang: str | None):
    """Yield (pages, extraction result) until every page is read. Pages are read
    independently of each other, so a long book is read by several processes, a dozen
    pages at a time (ADR-107); the text and the kinds are the same as reading them in
    order. A short or quick job, pages read by OCR (its models are loaded once), and a
    machine where the workers cannot start are read here, in this process."""
    jobs = min(page_jobs(), len(pages) // PAGES_PER_TASK)
    if ocr_lang or len(pages) < PARALLEL_FROM or jobs < 2:
        yield pages, native_engine.extract(pdf, pages, body_hint=body, ocr_lang=ocr_lang)
        return
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from concurrent.futures.process import BrokenProcessPool

    # The first dozen pages are read here and timed: a book whose pages take no time
    # (one picture a page) is done sooner than the workers would start.
    first, pages = pages[:PAGES_PER_TASK], pages[PAGES_PER_TASK:]
    t = time.monotonic()
    yield first, native_engine.extract(pdf, first, body_hint=body)
    if (time.monotonic() - t) / len(first) * len(pages) < WORTH_WORKERS:
        yield pages, native_engine.extract(pdf, pages, body_hint=body)
        return
    parts = [pages[k:k + PAGES_PER_TASK] for k in range(0, len(pages), PAGES_PER_TASK)]
    left = {tuple(part) for part in parts}
    done = len(first)
    total = done + len(pages)
    pool = None
    try:
        pool = ProcessPoolExecutor(max_workers=jobs, initializer=_ignore_interrupts)
        futures = {pool.submit(_read_part, str(pdf), part, body): part for part in parts}
        for fut in as_completed(futures):
            part = futures[fut]
            res = fut.result()
            left.discard(tuple(part))
            done += len(part)
            progress.report("native", done, total)
            yield part, res
    except (BrokenProcessPool, OSError):
        pass  # the workers could not run: what is left is read below
    finally:
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
    rest = [p for part in parts if tuple(part) in left for p in part]
    if rest:
        yield rest, native_engine.extract(pdf, rest, body_hint=body, ocr_lang=ocr_lang)


def _native_ir(pdf: Path, sha: str, pages: list[int], cache: StageCache, ocr_lang: str | None = None) -> dict:
    """Native extraction with a per-page cache (key: source hash, page, native code version;
    with OCR also its language and the reader's version)."""
    body = native_engine.book_body_size(pdf)  # book-level body size (F-26); part of the key
    read = {"ocr": f"{ocr_engine.ENGINE} {ocr_engine.version()} {ocr_lang} {OCR_VERSION}"} if ocr_lang else {}
    keys = {p: StageCache.key(source=sha, page=p, stage="native", version=NATIVE_VERSION, body=body, **read) for p in pages}
    cached = {p: cache.get("native", k) for p, k in keys.items()}
    missing = [p for p, v in cached.items() if v is None]
    if missing:
        doc = None
        for part, res in _read_pages(pdf, missing, body, ocr_lang):
            for p in part:
                entry = {"page": next(g for g in res["ir"]["pages"] if g["page_index"] == p),
                         "blocks": [b for b in res["ir"]["blocks"] if b["source_spans"][0]["page_index"] == p],
                         "issues": [i for i in res["issues"] if i.get("page_index") == p],
                         "note_marks": [mk for mk in res["note_marks"] if mk["page_index"] == p],
                         "script_marks": [mk for mk in res["script_marks"] if mk["page_index"] == p],
                         "ocr": next((o for o in res["ocr_pages"] if o["page_index"] == p), None)}
                cached[p] = entry
                if p not in res.get("failed_pages", ()):  # a page that failed is read again by the next run
                    cache.put("native", keys[p], entry)
            doc = doc or res["ir"]["document"]
    else:
        pdfdoc = pdfium.PdfDocument(str(pdf))
        doc = {"source_sha256": sha, "source_page_count": len(pdfdoc), "title": None, "authors": [], "languages": []}
        pdfdoc.close()
    blocks = [b for p in pages for b in cached[p]["blocks"]]
    issues = [i for p in pages for i in cached[p]["issues"]]
    doc = dict(doc)
    doc["languages"] = native_engine._languages(blocks)
    ir = {"schema": "techbook.book-ir", "schema_version": "0.2", "document": doc, "pages": [cached[p]["page"] for p in pages],
          "sections": [], "blocks": blocks}
    return {"ir": ir, "issues": issues, "note_marks": [mk for p in pages for mk in cached[p].get("note_marks", [])],
            "script_marks": [mk for p in pages for mk in cached[p].get("script_marks", [])],
            "ocr_pages": [cached[p]["ocr"] for p in pages if cached[p].get("ocr")]}


def _coverage(pre: dict, ir: dict, issues: list[dict], pages: list[int]) -> dict:
    by_page = {p["geometry"]["page_index"]: p for p in pre["pages"]}
    chars = sum(by_page[p]["text_chars"] for p in pages if p in by_page)
    unassigned = 0
    for i in issues:
        if i["rule"] == "coverage.unassigned_chars":
            m = re.match(r"(\d+) of", i["message"])
            unassigned += int(m.group(1)) if m else 0
    with_blocks = {b["source_spans"][0]["page_index"] for b in ir["blocks"]}
    return {
        "pages_requested": len(pages),
        "pages_in_ir": len(ir["pages"]),
        "missing_pages": [p for p in pages if p not in {g["page_index"] for g in ir["pages"]}],
        "pages_without_blocks": [p for p in pages if p not in with_blocks],
        "text_chars": chars,
        "text_chars_unassigned": unassigned,
        "pages_with_extraction_errors": sorted({i["page_index"] for i in issues if i["rule"] == "page.extraction_error"}),
        "scan_like_pages": [p for p in pages if by_page.get(p, {}).get("page_class") in ("image_only", "ocr_scan")],
    }


def _toc(ir: dict, doc_of_id: dict[str, str]) -> list[tuple[int, str, str]]:
    """Every outline entry gets a toc entry that points at an element really written:
    the first rendered block of the section (or of the sections after it, for a
    chapter title sharing a page with its first section), else the pagebreak marker
    of the section's page. ``doc_of_id`` maps written element ids to documents."""
    secs = [s for s in ir["sections"] if s["id"] != "sec-front"]
    page_of = {b["id"]: b["source_spans"][0]["page_index"] for b in ir["blocks"]}
    toc = []
    for k, s in enumerate(secs):
        target = next((_xml_id(b) for x in secs[k:] for b in x["block_ids"] if _xml_id(b) in doc_of_id), None)
        if target is None:
            first = next((b for x in secs[k:] for b in x["block_ids"]), None)
            pid = f"page-{page_of[first]}" if first else None
            target = pid if pid in doc_of_id else None
        if target is None:
            continue
        toc.append((s["level"], s["title"], f"{doc_of_id[target]}#{target}"))
    return toc


def _review_page(ir: dict, review_ids: list[str], pdf_path: Path, limit: int = 400) -> str:
    flagged = set(review_ids)
    targets = [b for b in ir["blocks"] if b["id"] in flagged] + [b for b in ir["blocks"] if b["id"] not in flagged and b["kind"] in ("code", "table")]
    targets = targets[:limit]
    crop = _Cropper(pdf_path, {})
    rows = []
    try:
        for b in targets:
            span = b["source_spans"][0]
            img = base64.b64encode(crop.crop(span["page_index"], span["bbox"])).decode()
            c = b["content"]
            if b["kind"] == "code":
                result = f"<pre>{html.escape(c['logical_text']).replace(' ', '·')}</pre><div>grade: {c['evidence_grade']}</div>"
            elif b["kind"] == "table":
                result = "<div>" + html.escape(json.dumps([[x["text"] for x in c["cells"] if x["row"] == r] for r in range(c["n_rows"])], ensure_ascii=False)) + "</div>"
            else:
                result = f"<div>{html.escape(c.get('text') or c.get('alt') or '')}</div>"
            flag = "REVIEW" if b["id"] in flagged else b["qa"]["status"]
            template = {"id": f"ov-{b['id']}", "block_id": b["id"], "action": "replace_code" if b["kind"] == "code" else "replace_text", "reason": "", "author": ""}
            rows.append(f'<section><h3>{html.escape(b["id"])} · {b["kind"]} · page {span["page_index"]} · {flag}</h3>'
                        f'<div class="pair"><img src="data:image/png;base64,{img}"/><div>{result}</div></div>'
                        f'<details><summary>override template</summary><pre>{html.escape(json.dumps(template, ensure_ascii=False))}</pre></details></section>')
    finally:
        crop.close()
    style = ("body{font:14px system-ui,sans-serif;margin:16px}section{border:1px solid #ddd;margin:12px 0;padding:8px}"
             ".pair{display:grid;grid-template-columns:1fr 1fr;gap:12px}.pair img{max-width:100%;border:1px solid #eee}"
             "pre{white-space:pre-wrap;background:#f6f6f6;padding:6px;font:12px ui-monospace,Consolas,monospace}")
    head = (f"<p>Source <code>{html.escape(pdf_path.name)}</code>. {len(review_ids)} block(s) flagged; code and tables follow. Spaces in code are shown as ·. "
            "To correct a block, add an entry to an overrides JSON (schemas/overrides.schema.json) and run <code>pubify convert ... --overrides FILE</code>.</p>")
    return f"<!doctype html><meta charset='utf-8'><title>Review</title><style>{style}</style><h1>Review</h1>{head}{''.join(rows)}"


def config_hash(**opts) -> str:
    return hashlib.sha256(json.dumps({"techbook": __version__, "native": NATIVE_VERSION, **opts}, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ----------------------------------------------------------------------------- metadata

_MOJIBAKE = re.compile("[\u00c0-\u00ff]")
_FILE_EXT = re.compile(r"\.(pdf|hwp|hwpx|docx?|indd|qxd)\s*$", re.I)


def usable_metadata(value: str | None) -> bool:
    """False for PDF Info strings that are not a real title/author (F-19).

    Seen in the corpus: a hex string in angle brackets (undecoded EUC-KR), EUC-KR
    bytes read as Latin-1, and a file name of the print job.
    """
    v = (value or "").strip()
    if not v or (v.startswith("<") and v.endswith(">")) or _FILE_EXT.search(v):
        return False
    letters = [c for c in v if c.isalpha()]
    return not letters or sum(1 for c in letters if _MOJIBAKE.match(c)) / len(letters) < 0.3


def book_metadata(pdf: Path, meta: dict, title: str | None, authors: list[str] | None) -> tuple[str, list[str]]:
    """Title and creators. When the PDF Info title is unusable, its author is not trusted either."""
    t_ok = usable_metadata(meta.get("Title"))
    title = title or (meta["Title"].strip() if t_ok else pdf.stem)
    if authors is None:
        a = meta.get("Author", "")
        authors = [x.strip() for x in re.split(r"\s*(?:&|,|、|;)\s*", a) if x.strip()] if (t_ok and usable_metadata(a)) else []
        if not authors:
            authors = authors_from_text(pdf)
    return title, authors


def sidecar_metadata(pdf: Path) -> dict:
    """``<book>.meta.json`` next to the PDF: {"title": str, "authors": [str]} (F-27).

    For what the PDF cannot tell (an author printed only in a cover image). It
    sits with the PDF, outside the repository, and survives batch re-runs; CLI
    options still win.
    """
    path = Path(pdf).with_suffix(".meta.json")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    if isinstance(data.get("title"), str) and data["title"].strip():
        out["title"] = data["title"].strip()
    if isinstance(data.get("authors"), list):
        out["authors"] = [a.strip() for a in data["authors"] if isinstance(a, str) and a.strip()] or None
    if isinstance(data.get("char_map"), dict):
        # {"U+F0854": "『"}: private-use code points a book's fonts map its glyphs to (F-28)
        cm = {}
        for k, v in data["char_map"].items():
            m = re.fullmatch(r"U\+([0-9A-Fa-f]{4,6})", k)
            if m and isinstance(v, str):
                cm[chr(int(m.group(1), 16))] = v
        out["char_map"] = cm
    return out


# "지은이 제인 A. 도", "제인 A. 도 지음", "著者 山田太郎", "山田太郎 著"
# (pattern, weight): a labelled line ("지은이 | 홍길동") is the copyright page and
# outweighs "X 지음" lines, which also appear in ads for other books
_AUTHOR_LINE = [(re.compile(r"^(?:지은이|저\s?자|글)\s*[:：|]?\s*(?P<n>[^:：|]{2,30})$"), 3),
                (re.compile(r"^(?P<n>.{2,30}?)\s*(?:지음|저|著)(?:\s*/\s*.{2,30}\s*옮김)?$"), 1),
                (re.compile(r"^(?:著者|著)\s*[:：]?\s*(?P<n>.{2,30})$"), 3)]
_NOT_A_NAME = re.compile(r"소개|옮긴이|협의|생략|약력|일동|말$|の|について|紹|略歴")


def authors_from_text(pdf: Path, front: int = 25, back: int = 6) -> list[str]:
    """Author named on the cover, title or copyright page (F-27).

    Used only when the PDF Info has no usable author. The most frequent name in
    the first ``front`` and last ``back`` pages wins (labelled lines weigh more); a parenthesised original
    name ("(Matthew A. Titmus)") is dropped. A cover that is only an image has no
    text to read (needs OCR, M3).
    """
    from collections import Counter

    names: Counter[str] = Counter()
    if not Path(pdf).is_file():
        return []
    doc = pdfium.PdfDocument(str(pdf))
    try:
        n = len(doc)
        for pi in sorted(set(range(min(front, n))) | set(range(max(0, n - back), n))):
            page = doc[pi]
            tp = page.get_textpage()
            try:
                text = tp.get_text_range()
            finally:
                tp.close()
                page.close()
            for line in text.splitlines():
                line = line.strip()
                for pat, weight in _AUTHOR_LINE:
                    m = pat.match(line)
                    if m:
                        name = re.sub(r"\s*\(.*?\)\s*", " ", m.group("n")).strip()
                        if 2 <= len(name) <= 30 and not _NOT_A_NAME.search(name):
                            names[name] += weight
                        break
    finally:
        doc.close()
    if not names:
        return []
    # co-authors on one line: "다나카 하루, 사토 미오, 스즈키 렌", "김가온 ․ 박나린"
    return [n.strip() for n in re.split(r"\s*[,，、·․∙]\s*", names.most_common(1)[0][0]) if n.strip()]


def epub_name(pdf: Path) -> str:
    stem = re.sub(r"[^\w.-]+", "_", pdf.stem, flags=re.UNICODE).strip("_.") or "book"
    return f"{stem[:80]}.epub"


def epub_path(out_dir: Path) -> Path:
    """The EPUB of a convert output directory (named after the book)."""
    found = sorted(Path(out_dir).glob("*.epub"))
    return found[0] if found else Path(out_dir) / "book.epub"


def _cover(pdf: Path, page_index: int, quality: int = 85) -> bytes | None:
    """JPEG of the first converted page, long side 1600 px."""
    import io
    doc = pdfium.PdfDocument(str(pdf))
    try:
        page = doc[page_index]
        w, h = page.get_size()
        img = page.render(scale=1600 / max(w, h, 1)).to_pil().convert("RGB")
        page.close()
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=quality, optimize=True)
        return buf.getvalue()
    except Exception:  # a cover is optional; never fail the book for it
        return None
    finally:
        doc.close()


def _resolve_page_links(docs: list[SpineDoc]) -> None:
    """Point "#page-N" links (printed TOC entries) at the spine document holding that
    page; a link to a page that is not in this build is dropped (its text stays)."""
    page_doc = {pid: d.name for d in docs for pid, _ in d.rendered.pagebreaks}
    link = re.compile(r'<a href="#(page-\d+)">(.*?)</a>', re.S)
    for d in docs:
        def fix(m, here=d.name):
            target = page_doc.get(m.group(1))
            if target is None:
                return m.group(2)
            return f'<a href="{"" if target == here else target}#{m.group(1)}">{m.group(2)}</a>'
        d.rendered.body = link.sub(fix, d.rendered.body)


_NOTE_LINK = re.compile(r'(<a [^>]*class="(?:noteref|note-back|xref)"[^>]*href=")#([^"]+)(">)(.*?)</a>', re.S)


def _resolve_note_links(docs: list[SpineDoc]) -> None:
    """Footnote references and their links back may cross a document boundary (a
    chapter that starts on the page of the note): point them at the document holding
    the target; a link whose target is not in this build becomes its text."""
    doc_of = {i: d.name for d in docs for i in d.rendered.ids}
    for d in docs:
        def fix(m, here=d.name):
            target = doc_of.get(m.group(2))
            if target is None:
                return m.group(4)
            return f'{m.group(1)}{"" if target == here else target}#{m.group(2)}{m.group(3)}{m.group(4)}</a>'
        d.rendered.body = _NOTE_LINK.sub(fix, d.rendered.body)


# ----------------------------------------------------------------------------- convert


class RestyleError(ValueError):
    pass


def book_language(pre: dict, ir: dict) -> str:
    """The book's language: the dominant script from preflight, not detection order."""
    shares = pre["classification"]["languages"]
    lang = shares[0]["language"] if shares else (ir["document"]["languages"] or ["und"])[0]
    if lang == "en" and len(shares) > 1 and shares[1]["share"] >= 0.3:
        lang = shares[1]["language"]  # code-heavy CJK books have a lot of Latin text
    return lang


def _profile_spec(profile: str | Path | None) -> str | None:
    """A profile as a later rebuild can load it again: a built-in name or the file's full path."""
    if profile is None:
        return None
    return str(profile) if str(profile) in style_profile.BUILTIN else str(Path(profile).resolve())


def rebuild_options(book_dir: Path) -> dict:
    """The ``convert`` arguments that build a converted book again the way it was built
    (ADR-074), from its QA report: pages, writer, table mode, and the title, authors,
    profile and tier that were asked for. A report from before the ``build`` record
    gives what it holds. ``force`` is set: a rebuild of a converted book never turns
    it back into a kept PDF (a tier 3 book converted with --force)."""
    qa = json.loads((Path(book_dir) / "qa-report.json").read_text(encoding="utf-8"))
    build, tier = qa.get("build") or {}, qa.get("tier") or {}
    if "profile" in build:
        profile = build["profile"]
    else:
        name = (qa.get("profile") or {}).get("name")
        profile = name if name in style_profile.BUILTIN else None
    tiers_file = build.get("tiers_file")
    return {"pages": qa["pages"], "writer": qa.get("writer", "direct"), "tables": (qa.get("tables_hybrid") or {}).get("mode") or "native",
            "title": build.get("title"), "authors": build.get("authors"), "profile": profile,
            "tier": build["tier"] if "tier" in build else tier.get("applied"),
            "tiers_file": Path(tiers_file) if tiers_file and Path(tiers_file).is_file() else None, "force": True,
            "ocr": build.get("ocr")}


def restyle(book_dir: Path, pdf: Path, profile: str | Path | None = None, epubcheck: bool = True, pandoc: Path = DEFAULT_PANDOC,
            title: str | None = None, authors: list[str] | None = None, golden_dirs: list[Path] | None = None) -> int:
    """Build a converted book's EPUB again from its stored IR with another style profile
    (FR-022): no extraction, Docling, cleanup or overrides run, and content.json is kept.
    EPUBCheck and the round trip run as in a conversion; the source PDF must be the book's."""
    book_dir, pdf = Path(book_dir), Path(pdf)
    prof = style_profile.load(profile)
    try:
        stored = json.loads((book_dir / "content.json").read_text(encoding="utf-8"))
        prev = json.loads((book_dir / "qa-report.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RestyleError(f"{book_dir} is not a converted book: {exc.filename} is missing") from exc
    ir, issues = stored["ir"], stored["issues"]
    sha = sha256_file(pdf)
    if sha != ir["document"]["source_sha256"]:
        raise RestyleError(f"{pdf.name} is not the source of {book_dir.name} (hash differs)")
    t0 = time.monotonic()
    pre = inspect_pdf(pdf)
    side = sidecar_metadata(pdf)
    built = dict(prev.get("build") or {})  # the title and authors asked for at conversion stay unless new ones are given
    built.update(title=title or built.get("title"), authors=authors or built.get("authors"), profile=_profile_spec(profile))
    title, authors = book_metadata(pdf, pre["document"]["metadata"], built["title"] or side.get("title"), built["authors"] or side.get("authors"))
    qa_base = {k: prev[k] for k in ("coverage", "front_matter", "cleanup", "tables_hybrid", "overrides_applied")}
    qa_base["build"] = built
    qa_base["overrides_held"] = prev.get("overrides_held")
    qa_base["tier"] = prev.get("tier")
    qa_base["preservation"] = prev.get("preservation")
    qa_base["restyled"] = {"from_config_hash": prev["config_hash"]}
    qa_base["ocr"] = prev.get("ocr")
    qa_base["conventions"] = prev.get("conventions")
    return _emit(ir, issues, pdf, book_dir, sha, prev["pages"], prev["writer"], title, authors, book_language(pre, ir),
                 prev["front_matter"].get("cover_page"), prof, epubcheck, pandoc, golden_dirs, qa_base,
                 {"restyled_from": prev["config_hash"]}, profile is not None, {}, t0, None)


def convert(pdf: Path, out_dir: Path, pages: list[int] | None = None, writer: str = "direct", overrides: Path | None = None,
            title: str | None = None, epubcheck: bool = True, pandoc: Path = DEFAULT_PANDOC, cache_dir: Path | None = None,
            tables: str = "hybrid", golden_dirs: list[Path] | None = None, authors: list[str] | None = None,
            stop_after_ir: bool = False, profile: str | Path | None = None, tier: int | None = None, force: bool = False,
            tiers_file: Path | None = None, ocr: str | None = None) -> int:
    """Convert one PDF. With ``ocr`` ("ko", "ja", "en") pages without a text layer are
    read by the local OCR engine (ADR-086). With ``stop_after_ir`` only the finished IR is written
    (``out_dir/ir.json``): no rendering, EPUB, EPUBCheck or round trip (quick checks).

    After the native extraction the book's tier is decided (``tier``, else the tiers
    file, else the suggestion; ADR-027). A tier 3 book (keep as PDF) is not converted:
    the output folder gets only ``kept-pdf.json`` and the result is 0, unless ``force``.
    Quick checks (``stop_after_ir``) do not look at tiers."""
    pdf, out_dir = Path(pdf), Path(out_dir)
    prof = style_profile.load(profile)  # a bad profile stops before any work
    given_conventions = conventions.load_given(out_dir)  # and so does a bad conventions file
    # what was asked for, kept in the QA report so a rebuild builds the same book (ADR-074)
    build = {"title": title, "authors": list(authors) if authors else None, "profile": _profile_spec(profile), "tier": tier,
             "tiers_file": str(Path(tiers_file).resolve()) if tiers_file else None, "ocr": ocr}
    timings: dict[str, float] = {}
    t0 = time.monotonic()
    progress.report("preflight")
    sha_before = sha256_file(pdf)
    pre = inspect_pdf(pdf)
    timings["preflight"] = round(time.monotonic() - t0, 2)
    if pre["execution"]["exit_code"] == exitcodes.INPUT_FAILURE:
        _write_failure(out_dir, pre)
        return exitcodes.INPUT_FAILURE
    all_pages = list(range(pre["document"]["page_count"]))
    pages = [p for p in (pages or all_pages) if p in set(all_pages)]
    cache = StageCache(cache_dir)

    t = time.monotonic()
    ocr_missing = bool(ocr) and not ocr_engine.available()
    progress.report("native", 0, len(pages))
    result = _native_ir(pdf, sha_before, pages, cache, None if ocr_missing else ocr)
    progress.report("native", len(pages), len(pages))
    timings["native"] = round(time.monotonic() - t, 2)
    ir, issues = result["ir"], list(result["issues"])
    ocr_rec = None
    if ocr_missing:
        issues.append({"severity": "major", "rule": "ocr.unavailable", "block_id": None, "page_index": None, "bbox": None,
                       "message": "RapidOCR is not installed (pip install 'pubify[ocr]'); pages without a text layer stay pictures"})
    elif ocr:
        ocr_rec = {"engine": ocr_engine.ENGINE, "version": ocr_engine.version(), "model": ocr_engine.model(ocr), "language": ocr,
                   "pages": result["ocr_pages"]}
        for o in result["ocr_pages"]:
            if o["low_lines"]:
                issues.append({"severity": "minor", "rule": "ocr.low_confidence", "block_id": None, "page_index": o["page_index"], "bbox": None,
                               "message": f"{o['low_lines']} of {o['lines']} lines read by OCR with a score under {ocr_engine.LOW_SCORE}"})
    tier_rec = None
    if not stop_after_ir:
        tier_rec = tiers.decide(ir, pdf, tier, tiers_file)
        if tier_rec["applied"] == 3 and not force:
            _keep_pdf(out_dir, pdf, sha_before, tier_rec)
            return exitcodes.OK

    hybrid_stats = {"mode": tables}
    if tables == "hybrid":
        t = time.monotonic()
        if not hybrid.available():
            issues.append({"severity": "major", "rule": "table.hybrid_unavailable", "message": "Docling is not installed; native tables only", "block_id": None, "page_index": None, "bbox": None})
            hybrid_stats["available"] = False
        else:
            cand = hybrid.candidates(pdf, ir, frontmatter.toc_pages(ir, pdf, pre["document"]["outline"]["items"]))
            hybrid_stats["candidate_pages"] = cand
            if cand:
                progress.report("tables", None, len(cand))
                doc, rec = hybrid.run_docling(pdf, sha_before, cand, cache)
                hybrid_stats["docling"] = {k: rec.get(k) for k in ("cached", "device", "device_asked", "returncode", "elapsed_seconds", "peak_rss_mb", "timed_out", "network_suspected") if k in rec}
                if doc is None:
                    issues.append({"severity": "major", "rule": "table.hybrid_failed", "message": (rec.get("stderr_tail") or "")[-300:] or "docling failed",
                                   "block_id": None, "page_index": None, "bbox": None})
                else:
                    hybrid_stats.update(hybrid.merge(ir, doc, cand, pdf))
        timings["tables"] = round(time.monotonic() - t, 2)

    ledger: list[dict] = []
    held: list[dict] = []
    override_doc = json.loads(Path(overrides).read_text(encoding="utf-8")) if overrides else None
    if override_doc is not None:
        problems = schemas.errors("overrides", override_doc)
        if problems:
            raise OverrideError("; ".join(problems[:3]))
        if override_doc["source_sha256"] != sha_before:
            raise OverrideError("overrides were written for a different source PDF")
        ledger += apply_reparse(ir, override_doc, pdf, sha_before, cache)

    char_map = sidecar_metadata(pdf).get("char_map") or {}
    mapped_chars = cleanup.apply_char_map(ir, char_map) if char_map else 0
    progress.report("structure")
    t = time.monotonic()
    diagrams = figures.assemble(ir, pdf)  # scattered diagrams become one figure (ADR-030)
    diagrams += figures.under_captions(ir, pdf)  # the drawing under a caption set over it (ADR-123)
    timings["figures"] = round(time.monotonic() - t, 2)
    cleanup_stats = cleanup.merge_figures(ir)
    cleanup_stats["diagrams_assembled"] = diagrams
    cleanup_stats["figure_side_parts"] = figures.attach_side_parts(ir, pdf)
    cleanup_stats["chars_mapped"] = mapped_chars
    cleanup_stats["running_furniture"] = cleanup.running_furniture(ir)
    outline_items = pre["document"]["outline"]["items"]
    # the cover becomes one picture before paragraphs are joined across pages: a line of
    # the cover joined to the next page would take that page's text into the cover (ADR-030)
    cover_pi = frontmatter.cover_page(ir, outline_items, pdf)
    cleanup_stats["joined_across_pages"] = cleanup.join_across_pages(ir)
    cleanup_stats["code_joined_across_pages"] = cleanup.join_code_across_pages(ir)
    # how the book is set is counted before the rules that depend on it run (ADR-113)
    book_conventions = conventions.measure(ir, given_conventions)
    cleanup_stats["listing_badges_lifted"] = cleanup.lift_listing_badges(ir, conventions.badge_words(book_conventions))
    cleanup_stats["listings_joined_across_pages"] = cleanup.join_listings_across_pages(
        ir, framed=book_conventions["listing_rules"]["value"] == "framed", far_room=conventions.far_room(book_conventions))
    cleanup_stats["footnotes_joined_across_pages"] = cleanup.join_footnotes_across_pages(ir)
    cleanup_stats.update(cleanup.resolve_break_hyphens(ir))
    cleanup_stats["captions_across_pages"] = cleanup.captions_across_pages(ir)
    cleanup_stats["icon_marks"] = cleanup.icon_marks(ir)
    cleanup_stats.update(cleanup.garbled_text(ir))
    toc_stats = frontmatter.printed_toc(ir, pdf, outline_items)
    front = {"cover_page": cover_pi, "toc_pages": toc_stats["pages"], "toc_entries": toc_stats["entries"], "toc_entries_linked": toc_stats["linked"]}
    if not any(it.get("page_index") is not None and (it.get("title") or "").strip() for it in outline_items):
        # no bookmarks: chapters and the navigation come from the printed TOC
        outline_items = frontmatter.outline_from_toc(ir)
        front["outline_from_toc"] = len(outline_items)
        if not outline_items:
            # nor a printed TOC that could be read: the headings its chapters open with (ADR-127)
            outline_items = frontmatter.outline_from_openers(ir)
            front["outline_from_openers"] = len(outline_items)

    if override_doc is not None:
        ledger += apply_overrides(ir, override_doc, held)
        try:
            ledger += regions.apply_regions(ir, override_doc, pdf, sha_before, cache)
        except regions.RegionError as exc:
            raise OverrideError(str(exc)) from exc
    build_sections(ir, outline_items)
    front["picture_leaves"] = frontmatter.picture_leaves(ir)  # a title page drawn like the cover (ADR-123)
    cleanup_stats.update(notes.link(ir, result.get("note_marks", [])))  # last: the text no longer changes
    cleanup_stats.update(xrefs.link(ir))
    cleanup_stats.update(scripts.link(ir, result.get("script_marks", [])))
    if stop_after_ir:
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_json(out_dir / "ir.json", ir)
        return exitcodes.OK
    # Book language = the dominant script from preflight (shares), not detection order.
    lang = book_language(pre, ir)
    side = sidecar_metadata(pdf)
    title, authors = book_metadata(pdf, pre["document"]["metadata"], title or side.get("title"), authors or side.get("authors"))

    qa_base = {"coverage": _coverage(pre, ir, issues, pages), "front_matter": front, "cleanup": cleanup_stats, "tables_hybrid": hybrid_stats,
               "overrides_applied": ledger, "tier": tier_rec, "build": build, "overrides_held": held, "ocr": ocr_rec,
               "conventions": book_conventions}
    t = time.monotonic()
    progress.report("preserve")
    qa_base["preservation"] = preservation.check(ir, pdf)  # review hints: what the PDF shows and the book does not (ADR-029)
    timings["preserve"] = round(time.monotonic() - t, 2)
    cfg = dict(pages=pages, writer=writer, tables=tables, overrides=str(overrides) if overrides else None, golden=[str(g) for g in golden_dirs or []],
               **({"ocr": ocr} if ocr else {}),  # in the hash only when asked for, so --resume keeps earlier books
               **({"conventions": given_conventions} if given_conventions else {}))
    return _emit(ir, issues, pdf, out_dir, sha_before, pages, writer, title, authors, lang, cover_pi, prof, epubcheck, pandoc,
                 golden_dirs, qa_base, cfg, profile is not None, timings, t0, cache)


def _emit(ir: dict, issues: list[dict], pdf: Path, out_dir: Path, sha_before: str, pages: list[int], writer: str, title: str,
          authors: list[str], lang: str, cover_pi: int | None, prof: "style_profile.Profile", epubcheck: bool, pandoc: Path,
          golden_dirs: list[Path] | None, qa_base: dict, cfg: dict, profile_given: bool, timings: dict, t0: float, cache) -> int:
    """Render the IR to the EPUB, check it, and write every output of a book (shared by
    convert and restyle). ``qa_base`` holds the QA fields of the stages before rendering."""
    staging = Path(tempfile.mkdtemp(prefix=".techbook-", dir=out_dir.parent if out_dir.parent.exists() else None))
    try:
        t = time.monotonic()
        by_id = {b["id"]: b for b in ir["blocks"]}
        cropper = _Cropper(pdf, {}, profile=prof)
        emitted: set[int] = set()
        docs: list[SpineDoc] = []
        docs_of_block: dict[str, str] = {}
        review_blocks: list[str] = []
        try:
            levels = heading_levels(ir)
            chapters = list(documents(ir))
            for n, ch in enumerate(chapters):
                progress.report("render", n, len(chapters))
                name = "front.xhtml" if ch["id"] == "sec-front" else f"ch{n:03d}.xhtml"
                blocks = [by_id[i] for i in ch["block_ids"] if i in by_id]
                r = render(ir, pdf, blocks=blocks, emitted_pages=emitted, cropper=cropper, heading_levels=levels, lang=lang)
                review_blocks += r.review_blocks
                docs.append(SpineDoc(name, ch["title"] or title, r))
                for element_id in r.ids:  # only ids that were really written
                    docs_of_block.setdefault(element_id, name)
        finally:
            cropper.close()
        progress.report("render", len(docs), len(docs))
        _resolve_page_links(docs)
        _resolve_note_links(docs)
        timings["render"] = round(time.monotonic() - t, 2)

        t = time.monotonic()
        progress.report("write")
        epub = staging / epub_name(pdf)
        if writer == "pandoc":
            res = write_pandoc(epub, docs, title, lang, pandoc, css=style_profile.css(prof))
            if res["returncode"] != 0 or not epub.exists():
                issues.append({"severity": "critical", "rule": "publish.pandoc_failed", "message": res["stderr"][-300:] or "pandoc failed", "block_id": None, "page_index": None, "bbox": None})
        else:
            write_direct(epub, docs, _toc(ir, docs_of_block), title, lang, identifier(sha_before, pages),
                         creators=authors, cover=_cover(pdf, cover_pi if cover_pi is not None else pages[0], prof.jpeg_quality) if pages else None,
                         css=style_profile.css(prof))
        timings["write"] = round(time.monotonic() - t, 2)

        execution = "COMPLETE" if epub.exists() else "FAILED"
        failed_pages = sorted({i["page_index"] for i in issues if i["rule"] == "page.extraction_error"})
        if failed_pages and execution == "COMPLETE":
            execution = "PARTIAL"
        # EPUBCheck is another program and takes seconds. While it runs, this process does
        # what does not wait for its verdict: the round trip and the review page, whose
        # crops of the source take as long (ADR-107).
        t = time.monotonic()
        checking = None
        if epubcheck and epub.exists():
            from concurrent.futures import ThreadPoolExecutor

            def _conformance() -> dict:
                found = run_epubcheck(epub)
                timings["epubcheck"] = round(time.monotonic() - t, 2)
                return found

            progress.report("epubcheck")
            checker = ThreadPoolExecutor(max_workers=1)
            checking = checker.submit(_conformance)
        else:
            timings["epubcheck"] = 0.0
            ec = {"status": "NOT_RUN", "errors": 0, "warnings": 0, "fatal": 0, "messages": [], "reason": "disabled" if not epubcheck else "no EPUB"}
            progress.report("roundtrip")
        try:
            rt = roundtrip(ir, epub) if epub.exists() else {"status": "FAIL", "issues": []}
            issues += rt.get("issues", [])
            fid = golden_fidelity(ir, load_golden(golden_dirs, sha_before)) if golden_dirs else {"status": "NOT_EVALUATED"}
            review_ids = sorted(set(review_blocks) | {b["id"] for b in ir["blocks"] if b["qa"]["status"] in ("REVIEW_REQUIRED", "FAIL")})
            review_html = _review_page(ir, review_ids, pdf)
            timings["review_page"] = round(time.monotonic() - t, 2)
        finally:
            if checking is not None:
                try:
                    ec = checking.result()
                finally:
                    checker.shutdown(wait=True)
                progress.report("roundtrip")

        structural_fail = ec["status"] == "FAIL" or rt["status"] == "FAIL"
        code = (exitcodes.INPUT_FAILURE if execution == "FAILED" else exitcodes.VERIFY_FAILURE if (structural_fail or fid["status"] == "FAIL")
                else exitcodes.REVIEW)
        fidelity_axis = {"status": fid["status"]}
        if fid["status"] != "NOT_EVALUATED":
            fidelity_axis.update(scope=fid["scope"], open_critical_issues=fid["open_critical_issues"])
        status = {
            "schema": "techbook.run-status", "schema_version": "0.2",
            "execution": {"status": execution, **({"failed_pages": failed_pages} if failed_pages else {})},
            "conformance": {"status": ec["status"], **({"tool": {"name": "epubcheck", "version": ec.get("version", "unknown")}, "errors": ec["errors"], "warnings": ec["warnings"]} if ec["status"] != "NOT_RUN" else {})},
            "fidelity": fidelity_axis,
            "reader": {"status": "NOT_TESTED"},
            "verified": False, "exit_code": code, "artifact_label": "preview" if execution != "FAILED" else "none",
        }
        counts: dict[str, int] = {}
        for b in ir["blocks"]:
            counts[b["kind"]] = counts.get(b["kind"], 0) + 1
        timings["total"] = round(time.monotonic() - t0, 2)
        qa = {
            "schema": "techbook.qa-report", "schema_version": "0.2",
            "input": {"file_name": pdf.name, "sha256": sha_before, "unchanged": sha256_file(pdf) == sha_before},
            "writer": writer, "pages": pages, "counts": counts,
            "epubcheck": ec, "roundtrip": {k: v for k, v in rt.items() if k != "issues"},
            "review_required": review_ids, "overrides_applied": qa_base["overrides_applied"], "issues": issues,
            "coverage": qa_base["coverage"], "sections": len(ir["sections"]), "spine_documents": len(docs),
            "front_matter": qa_base["front_matter"], "cleanup": qa_base["cleanup"], "tables_hybrid": qa_base["tables_hybrid"], "fidelity": fid,
            "timings": timings, "cache": {"hits": cache.hits, "misses": cache.misses} if cache is not None else {"hits": 0, "misses": 0},
            # a profile enters the hash only when one was asked for, so --resume keeps earlier books
            "config_hash": config_hash(**cfg, **({"profile": prof.sha256} if profile_given else {})),
        }
        if profile_given:
            qa["profile"] = prof.record()
        if qa_base.get("ocr"):
            qa["ocr"] = qa_base["ocr"]
        if qa_base.get("restyled"):
            qa["restyled"] = qa_base["restyled"]
        if qa_base.get("preservation"):
            qa["preservation"] = qa_base["preservation"]
        if qa_base.get("tier"):
            qa["tier"] = qa_base["tier"]
        if qa_base.get("build"):
            qa["build"] = qa_base["build"]
        if qa_base.get("overrides_held"):
            qa["overrides_held"] = qa_base["overrides_held"]
        if qa_base.get("conventions"):
            qa["conventions"] = qa_base["conventions"]
        for name, schema_name, doc in (("run-status.json", "run-status", status), ("qa-report.json", "qa-report", qa)):
            problems = schemas.errors(schema_name, doc)
            if problems:  # our own output must meet its contract
                status["exit_code"] = code = exitcodes.VERIFY_FAILURE
                (staging / f"{name}.schema-errors.txt").write_text("\n".join(problems), encoding="utf-8")
        if not qa["input"]["unchanged"]:
            status["exit_code"] = code = exitcodes.VERIFY_FAILURE
        (staging / "content.json").write_text(json.dumps({"ir": ir, "issues": issues}, ensure_ascii=False), encoding="utf-8")
        (staging / "qa-report.json").write_text(json.dumps(qa, ensure_ascii=False, indent=1), encoding="utf-8")
        (staging / "run-status.json").write_text(json.dumps(status, ensure_ascii=False, indent=1), encoding="utf-8")
        (staging / "review").mkdir()
        (staging / "review" / "index.html").write_text(review_html, encoding="utf-8")
        for name in KEPT_FILES:  # records of the book that a conversion does not write
            if (out_dir / name).is_file() and not (staging / name).exists():
                shutil.copy2(out_dir / name, staging / name)
        _publish(staging, out_dir)
        return code
    finally:
        shutil.rmtree(staging, ignore_errors=True)


KEPT_FILES = ("model-review.json",)  # the model review's report: what it corrected and could not (ADR-077)


def _publish(staging: Path, out_dir: Path) -> None:
    """Move finished outputs into place; an existing output directory is replaced as a whole."""
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    old = None
    if out_dir.exists():
        old = out_dir.with_name(out_dir.name + ".old")
        if old.exists():
            shutil.rmtree(old)
        try:
            out_dir.rename(old)
        except PermissionError:
            # Windows: a folder open in Explorer or a sync client cannot be renamed.
            # Replace its contents instead (a file that is itself open still fails).
            for child in out_dir.iterdir():
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            _copy_outputs(staging, out_dir)
            return
    _copy_outputs(staging, out_dir)
    if old:
        shutil.rmtree(old, ignore_errors=True)


def _copy_outputs(staging: Path, out_dir: Path) -> None:
    """run-status.json is copied last: a batch stopped half-way through copying leaves a
    folder without it, which --resume converts again (FR-021)."""
    shutil.copytree(staging, out_dir, dirs_exist_ok=True, ignore=lambda d, names: ["run-status.json"] if Path(d) == staging else [])
    if (staging / "run-status.json").exists():
        shutil.copy2(staging / "run-status.json", out_dir / "run-status.json")


def _keep_pdf(out_dir: Path, pdf: Path, sha: str, tier_rec: dict) -> None:
    """A tier 3 book: the output folder is replaced by one holding only kept-pdf.json
    (no run-status.json, so a resumed batch decides again; the native stage is cached)."""
    doc = {"schema": "techbook.kept-pdf", "schema_version": "0.1", "file_name": pdf.name, "source_sha256": sha, "tier": tier_rec,
           "message": f"keep as PDF: {tier_rec['reason']} (decided by {tier_rec['decided_by']}); --force converts it anyway"}
    problems = schemas.errors("kept-pdf", doc)
    if problems:
        raise ValueError("kept-pdf.json does not meet its schema: " + "; ".join(problems[:3]))
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".techbook-", dir=out_dir.parent))
    try:
        (staging / "kept-pdf.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        _publish(staging, out_dir)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _write_failure(out_dir: Path, preflight: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    status = {"schema": "techbook.run-status", "schema_version": "0.2", "execution": {"status": "FAILED"}, "conformance": {"status": "NOT_RUN"},
              "fidelity": {"status": "NOT_EVALUATED"}, "reader": {"status": "NOT_TESTED"}, "verified": False, "exit_code": exitcodes.INPUT_FAILURE, "artifact_label": "none"}
    (out_dir / "run-status.json").write_text(json.dumps(status, indent=1), encoding="utf-8")
    (out_dir / "preflight.json").write_text(json.dumps(preflight, ensure_ascii=False, indent=1), encoding="utf-8")


# ----------------------------------------------------------------------------- batch


def _book_dir(out_root: Path, pdf: Path) -> Path:
    stem = re.sub(r"[^\w.-]+", "_", pdf.stem, flags=re.UNICODE).strip("_") or "book"
    return out_root / f"{stem[:60]}-{sha256_file(pdf)[:8]}"


class BatchInputError(ValueError):
    """A batch input that names no PDF (an empty folder, nothing given)."""


def find_pdfs(inputs: list[Path | str], recursive: bool = False) -> list[Path]:
    """PDF files for a batch (FR-021). A folder stands for the PDFs directly inside it,
    in name order, or with ``recursive`` for those in its subfolders too; a file is taken
    as given. A file named twice is kept once, at its first place."""
    found: list[Path] = []
    seen: set[str] = set()
    for item in map(Path, inputs):
        if item.is_dir():
            walk = item.rglob("*") if recursive else item.iterdir()
            pdfs = sorted((q for q in walk if q.is_file() and q.suffix.lower() == ".pdf"),
                          key=lambda q: [part.casefold() for part in q.relative_to(item).parts])
            if not pdfs:
                raise BatchInputError(f"no PDF in folder {item}" + ("" if recursive else " (--recursive also looks in subfolders)"))
        else:
            pdfs = [item]
        for q in pdfs:
            key = os.path.normcase(str(q.resolve()))
            if key not in seen:
                seen.add(key)
                found.append(q)
    if not found:
        raise BatchInputError("no input PDF")
    return found


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class _BatchStatus:
    """batch-status.json (schemas/batch-status.schema.json), rewritten on every change."""

    STATES = ("pending", "running", "done", "skipped", "kept_pdf", "failed", "cancelled")

    def __init__(self, path: Path, pdfs: list[Path], progress):
        self.path, self.progress = path, progress
        self.books = [{"file_name": pdf.name, "path": str(pdf), "status": "pending"} for pdf in pdfs]
        self.doc = {"schema": "techbook.batch-status", "schema_version": "0.1", "state": "running", "started_at": _now()}
        self.write()

    def write(self) -> None:
        counts = dict.fromkeys(self.STATES, 0)
        for b in self.books:
            counts[b["status"]] += 1
        _write_json(self.path, {**self.doc, "updated_at": _now(), "counts": counts, "books": self.books})

    def _say(self, k: int) -> None:
        if not self.progress:
            return
        b = self.books[k]
        parts = [f"[{k + 1}/{len(self.books)}] {b['file_name']}: {b['status']}"]
        if b["status"] != "running":
            if "seconds" in b:
                parts.append(f"{b['seconds']}s")
            parts.append(f"exit={b.get('exit_code')}")
            if b.get("error"):
                parts.append(b["error"])
        self.progress(" ".join(parts))

    def start(self, k: int) -> None:
        self.books[k].update(status="running", started_at=_now())
        self.write()
        self._say(k)

    def finish(self, k: int, entry: dict) -> None:
        self.books[k].update(entry, finished_at=_now())
        self.write()
        self._say(k)

    def end(self, cancelled: bool) -> None:
        if cancelled:
            for b in self.books:
                if b["status"] in ("pending", "running"):
                    if b["status"] == "running":
                        b["finished_at"] = _now()
                    b.update(status="cancelled", exit_code=exitcodes.CANCELLED)
        self.doc.update(state="cancelled" if cancelled else "finished", finished_at=_now())
        self.write()


def convert_batch(pdfs: list[Path], out_root: Path, resume: bool = False, jobs: int = 1, progress=None, **opts) -> int:
    """Convert several books; one failure never stops the others (US-06).

    ``batch-status.json`` keeps the input order and is rewritten whenever a book starts
    or ends; ``progress`` (e.g. ``print``) gets a line for each. With ``resume`` a book
    whose previous output has the same input hash and configuration is skipped. With
    ``jobs`` > 1 books are converted in that many worker processes; each book's output
    is the same as in a serial run.

    Ctrl+C (KeyboardInterrupt) stops the batch at once (FR-021): books being converted
    are stopped (worker processes are killed with their engine processes), they and
    the books not started are marked ``cancelled``, and the batch returns 130.
    """
    out_root.mkdir(parents=True, exist_ok=True)
    pdfs = [Path(p) for p in pdfs]
    st = _BatchStatus(out_root / "batch-status.json", pdfs, progress)
    cancelled = False
    try:
        if jobs > 1 and len(pdfs) > 1:
            _run_parallel(pdfs, out_root, resume, opts, st, min(jobs, len(pdfs)))
        else:
            for k, pdf in enumerate(pdfs):
                st.start(k)
                st.finish(k, _batch_book(pdf, out_root, resume, opts))
    except KeyboardInterrupt:
        cancelled = True
    finally:
        with _InterruptsHeld():
            st.end(cancelled)
    if cancelled:
        return exitcodes.CANCELLED
    return max([exitcodes.OK] + [b["exit_code"] for b in st.books])


def _run_parallel(pdfs: list[Path], out_root: Path, resume: bool, opts: dict, st: _BatchStatus, workers: int) -> None:
    """At most ``workers`` books in flight, so a book is marked running when a worker
    takes it. On Ctrl+C the workers are killed with their engine processes."""
    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

    pool = ProcessPoolExecutor(max_workers=workers, initializer=_batch_worker)
    try:
        queue = list(enumerate(pdfs))
        running: dict = {}
        while queue or running:
            while queue and len(running) < workers:
                k, pdf = queue.pop(0)
                st.start(k)
                running[pool.submit(_batch_book, pdf, out_root, resume, opts)] = k
            # a short timeout: on Windows a wait without one may not wake for Ctrl+C
            done, _ = wait(running, timeout=0.5, return_when=FIRST_COMPLETED)
            for fut in done:
                k = running.pop(fut)
                try:
                    entry = fut.result()
                except Exception as exc:  # noqa: BLE001 - a worker that died is that book's failure
                    entry = {"status": "failed", "exit_code": exitcodes.INPUT_FAILURE, "error": f"{type(exc).__name__}: {exc}"}
                st.finish(k, entry)
    except BaseException:
        with _InterruptsHeld():
            _kill_workers(pool)
            pool.shutdown(wait=True, cancel_futures=True)
        raise
    pool.shutdown(wait=True)


def _batch_worker() -> None:
    """A worker that converts whole books reads their pages itself: the books already
    take the processors."""
    os.environ[PAGE_JOBS_ENV] = "1"
    _ignore_interrupts()


def _ignore_interrupts() -> None:
    """Worker initializer: Ctrl+C reaches every process on the console; only the main
    process decides, and it kills the workers."""
    import signal

    for name in ("SIGINT", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)


def _kill_workers(pool) -> None:
    import psutil

    for proc in list((getattr(pool, "_processes", None) or {}).values()):
        try:
            tree = psutil.Process(proc.pid)
            for child in tree.children(recursive=True):
                child.kill()
            tree.kill()
        except psutil.Error:
            pass


class _InterruptsHeld:
    """Hold off a second Ctrl+C while the batch cleans up (main thread only)."""

    def __enter__(self):
        import signal
        import threading

        self.saved = None
        if threading.current_thread() is threading.main_thread():
            self.saved = signal.signal(signal.SIGINT, signal.SIG_IGN)
        return self

    def __exit__(self, *exc):
        import signal

        if self.saved is not None:
            signal.signal(signal.SIGINT, self.saved)
        return False


def _batch_book(pdf: Path, out_root: Path, resume: bool, opts: dict) -> dict:
    """Convert one book of a batch; return its status entry. Never raises, except
    KeyboardInterrupt, which cancels the batch."""
    entry: dict = {}
    try:
        out = _book_dir(out_root, pdf)
        entry["output"] = out.name
        want = config_hash(pages=opts.get("pages") or list(range(_page_count(pdf))), writer=opts.get("writer", "direct"), tables=opts.get("tables", "hybrid"),
                           overrides=str(opts["overrides"]) if opts.get("overrides") else None, golden=[str(g) for g in opts.get("golden_dirs") or []],
                           **({"ocr": opts["ocr"]} if opts.get("ocr") else {}),  # as convert() hashes it
                           **({"profile": style_profile.load(opts["profile"]).sha256} if opts.get("profile") is not None else {}))
        prev = out / "qa-report.json"
        finished = out / "run-status.json"  # written last (_copy_outputs): without it the book never finished
        if resume and prev.exists() and finished.exists():
            q = json.loads(prev.read_text(encoding="utf-8"))
            if q.get("input", {}).get("sha256") == sha256_file(pdf) and q.get("config_hash") == want:
                rs = json.loads(finished.read_text(encoding="utf-8"))
                entry.update(status="skipped", exit_code=rs["exit_code"], reason="same input and configuration")
                return entry
        if out.exists():
            finished.unlink(missing_ok=True)  # a conversion stopped from here on must not look finished
        t = time.monotonic()
        code = convert(pdf, out, **opts)
        status = "failed" if code == exitcodes.INPUT_FAILURE else "kept_pdf" if (out / "kept-pdf.json").exists() else "done"
        entry.update(status=status, exit_code=code, seconds=round(time.monotonic() - t, 1))
        if status == "kept_pdf":
            entry["reason"] = json.loads((out / "kept-pdf.json").read_text(encoding="utf-8"))["message"]
    except Exception as exc:  # noqa: BLE001 - isolate the failure, keep going
        entry.update(status="failed", exit_code=exitcodes.INPUT_FAILURE, error=f"{type(exc).__name__}: {exc}", trace=traceback.format_exc()[-1500:])
    return entry


def _page_count(pdf: Path) -> int:
    try:
        d = pdfium.PdfDocument(str(pdf))
        n = len(d)
        d.close()
        return n
    except Exception:  # noqa: BLE001 - unreadable input is reported by convert()
        return 0


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)
