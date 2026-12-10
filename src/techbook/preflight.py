"""Preflight / triage of a source PDF (FR-001).

Reads the PDF without modifying it and reports page geometry, text-layer,
image and vector statistics, fonts, outline, encryption and a document class
(text / mixed / scan) with the reasons behind it. Nothing here interprets
content; that is the job of later stages.
"""
from __future__ import annotations

import ctypes
import hashlib
import importlib.metadata
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from techbook import __version__, exitcodes, schemas
from techbook.geometry import canonical_size, crop_box, media_box, user_to_canonical

DEFAULT_MAX_PAGES = 5000
DEFAULT_TIMEOUT_SECONDS = 600.0

# A page needs at least this many non-space characters of visible text to count as text.
MIN_TEXT_CHARS = 5
# An image covering this share of the CropBox makes a textless page "image_only".
SCAN_IMAGE_COVERAGE = 0.5
# Documents whose scan-like pages are at most this share are still "text".
SCAN_PAGE_TOLERANCE = 0.05
# Documents whose text pages are below this share (and have scan-like pages) are "scan".
TEXT_PAGE_FLOOR = 0.10

_SUBSET_PREFIX = re.compile(r"^[A-Z]{6}\+")
_MONO_NAME = re.compile(
    r"courier|mono|consol|menlo|inconsolata|cod(?:e|ing)|typewriter|fixed|lucida ?console|andale|cousine"
    r"|d2 ?coding|ms ?gothic|ms ?mincho|osaka.?mono",
    re.IGNORECASE,
)
_FIXED_PITCH_FLAG = 1  # PDF font descriptor flag bit 1

_SCRIPTS = {
    "hangul": re.compile(r"[가-힣ᄀ-ᇿ㄰-㆏]"),
    "kana": re.compile(r"[぀-ヿㇰ-ㇿｦ-ﾝ]"),
    "han": re.compile(r"[㐀-䶿一-鿿豈-﫿]"),
    "latin": re.compile(r"[A-Za-zÀ-ɏ]"),
}
_MIN_LANGUAGE_SHARE = 0.02


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _dependencies() -> list[dict]:
    deps = []
    for name, lic in (("pypdfium2", "Apache-2.0 OR BSD-3-Clause"), ("pypdf", "BSD-3-Clause"), ("jsonschema", "MIT")):
        try:
            deps.append({"name": name, "version": importlib.metadata.version(name), "license": lic})
        except importlib.metadata.PackageNotFoundError:
            deps.append({"name": name, "version": "unknown", "license": lic})
    deps.append({"name": "pdfium", "version": str(getattr(pdfium, "PDFIUM_INFO", "unknown")), "license": "BSD-3-Clause"})
    return deps


def _font_name(font) -> tuple[str, bool]:
    n = pdfium_c.FPDFFont_GetBaseFontName(font, None, 0)
    name = ""
    if n > 0:
        buf = ctypes.create_string_buffer(n)
        pdfium_c.FPDFFont_GetBaseFontName(font, buf, n)
        name = buf.value.decode("utf-8", errors="replace")
    name = _SUBSET_PREFIX.sub("", name) or "<unnamed>"
    fixed = bool(pdfium_c.FPDFFont_GetFlags(font) & _FIXED_PITCH_FLAG)
    return name, fixed


def _box(b) -> list[float]:
    return [round(float(v), 4) for v in b]


def _page_report(pdf: pdfium.PdfDocument, index: int, script_counts: Counter, font_pages: Counter, fixed_fonts: set) -> dict:
    page = pdf[index]
    try:
        crop = crop_box(page)
        media = media_box(page)
        rotation = page.get_rotation()
        cw, ch = canonical_size(crop, rotation)
        label = pdf.get_page_label(index) or None
        geometry = {
            "page_index": index,
            "printed_page_label": label,
            "mediabox": _box(media),
            "cropbox": _box(crop),
            "rotation": rotation,
            "canonical_width": round(cw, 4),
            "canonical_height": round(ch, 4),
            "user_to_canonical": [round(v, 6) for v in user_to_canonical(crop, rotation)],
        }

        textpage = page.get_textpage()
        try:
            text = textpage.get_text_range()
        finally:
            textpage.close()
        nonspace = sum(1 for ch_ in text if not ch_.isspace())
        for script, rx in _SCRIPTS.items():
            script_counts[script] += len(rx.findall(text))

        counts = Counter()
        invisible = 0
        max_cov = 0.0
        page_area = max((crop[2] - crop[0]) * (crop[3] - crop[1]), 1e-9)
        fonts: set[str] = set()
        for obj in page.get_objects(max_depth=3):
            t = obj.type
            if t == pdfium_c.FPDF_PAGEOBJ_TEXT:
                counts["text"] += 1
                if pdfium_c.FPDFTextObj_GetTextRenderMode(obj.raw) == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE:
                    invisible += 1
                font = pdfium_c.FPDFTextObj_GetFont(obj.raw)
                if font:
                    name, fixed = _font_name(font)
                    fonts.add(name)
                    if fixed:
                        fixed_fonts.add(name)
            elif t == pdfium_c.FPDF_PAGEOBJ_IMAGE:
                counts["image"] += 1
                l, b, r, tp = obj.get_bounds()
                max_cov = max(max_cov, min(1.0, (r - l) * (tp - b) / page_area))
            elif t == pdfium_c.FPDF_PAGEOBJ_PATH:
                counts["path"] += 1
        for f in fonts:
            font_pages[f] += 1

        visible_text = counts["text"] - invisible > 0 and nonspace >= MIN_TEXT_CHARS
        if counts["text"] > 0 and invisible == counts["text"] and max_cov >= SCAN_IMAGE_COVERAGE:
            page_class = "ocr_scan"
        elif visible_text:
            page_class = "text"
        elif max_cov >= SCAN_IMAGE_COVERAGE:
            page_class = "image_only"
        elif counts["path"] or counts["image"] or counts["text"]:
            page_class = "graphics_only"
        else:
            page_class = "blank"

        return {
            "geometry": geometry,
            "page_class": page_class,
            "text_chars": nonspace,
            "text_objects": counts["text"],
            "invisible_text_objects": invisible,
            "image_objects": counts["image"],
            "path_objects": counts["path"],
            "max_image_coverage": round(max_cov, 4),
            "fonts": sorted(fonts),
        }
    finally:
        page.close()


def _error_page(pdf: pdfium.PdfDocument, index: int, exc: Exception) -> dict:
    # Geometry is still required by the schema; fall back to a minimal, honest record.
    try:
        page = pdf[index]
        crop, media, rot = crop_box(page), media_box(page), page.get_rotation()
        page.close()
    except Exception:  # noqa: BLE001 - page cannot even be loaded
        crop = media = (0.0, 0.0, 1.0, 1.0)
        rot = 0
    cw, ch = canonical_size(crop, rot)
    return {
        "geometry": {
            "page_index": index,
            "printed_page_label": None,
            "mediabox": _box(media),
            "cropbox": _box(crop),
            "rotation": rot,
            "canonical_width": round(cw, 4),
            "canonical_height": round(ch, 4),
            "user_to_canonical": [round(v, 6) for v in user_to_canonical(crop, rot)],
        },
        "page_class": "error",
        "text_chars": 0,
        "text_objects": 0,
        "invisible_text_objects": 0,
        "image_objects": 0,
        "path_objects": 0,
        "max_image_coverage": 0.0,
        "fonts": [],
        "error": f"{type(exc).__name__}: {exc}",
    }


def _languages(script_counts: Counter) -> list[dict]:
    hangul, kana, han, latin = (script_counts[k] for k in ("hangul", "kana", "han", "latin"))
    attributed = Counter()
    attributed["ko"] += hangul
    attributed["ja"] += kana
    attributed["en"] += latin
    # Han characters are attributed only when the surrounding script says which language they belong to.
    if kana and kana >= 0.05 * (kana + han):
        attributed["ja"] += han
    elif hangul:
        attributed["ko"] += han
    total = sum(attributed.values())
    if not total:
        return []
    out = [{"language": k, "share": round(v / total, 4)} for k, v in attributed.items() if v / total >= _MIN_LANGUAGE_SHARE]
    return sorted(out, key=lambda x: -x["share"])


def _declared_language(path: Path) -> str | None:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        if reader.is_encrypted:
            reader.decrypt("")
        lang = reader.trailer["/Root"].get("/Lang")
        return str(lang) if lang is not None else None
    except Exception:  # noqa: BLE001 - optional field
        return None


def _outline(pdf: pdfium.PdfDocument, issues: list[dict]) -> dict:
    items = []
    try:
        for item in pdf.get_toc(max_depth=16):
            dest = item.get_dest()
            pi = dest.get_index() if dest is not None else None
            items.append({"level": int(item.level), "title": item.get_title() or "", "page_index": pi if pi is not None and pi >= 0 else None})
    except Exception as exc:  # noqa: BLE001 - reported, not hidden
        issues.append({"severity": "minor", "rule": "document.outline_unreadable", "message": f"{type(exc).__name__}: {exc}", "block_id": None, "page_index": None, "bbox": None})
        items = []
    depth = max((i["level"] for i in items), default=-1) + 1
    return {"item_count": len(items), "max_depth": depth, "items": items}


def _classify(page_counts: Counter, examined: int) -> tuple[str, list[str]]:
    text = page_counts["text"]
    scanish = page_counts["image_only"] + page_counts["ocr_scan"]
    detail = ", ".join(f"{k}={v}" for k, v in sorted(page_counts.items()))
    if examined == 0:
        return "unknown", ["no pages were examined"]
    if text == 0 and scanish == 0:
        return "unknown", [f"no text or scan-like pages among {examined} examined ({detail})"]
    text_share, scan_share = text / examined, scanish / examined
    if scanish and text_share < TEXT_PAGE_FLOOR:
        return "scan", [
            f"text pages {text}/{examined} ({text_share:.1%}) below {TEXT_PAGE_FLOOR:.0%}",
            f"scan-like pages (image_only + ocr_scan) {scanish}/{examined}",
            "OCR path is out of MVP scope (M3)",
        ]
    if scan_share <= SCAN_PAGE_TOLERANCE:
        reasons = [f"text pages {text}/{examined} ({text_share:.1%})", f"scan-like pages {scanish}/{examined} within tolerance {SCAN_PAGE_TOLERANCE:.0%}"]
        if scanish:
            reasons.append("scan-like pages are treated as full-page figures/covers and listed in issues")
        return "text", reasons
    return "mixed", [
        f"text pages {text}/{examined} ({text_share:.1%})",
        f"scan-like pages {scanish}/{examined} ({scan_share:.1%}) exceed tolerance {SCAN_PAGE_TOLERANCE:.0%}",
    ]


def _failure_report(path: Path, sha_before: str, started: float, rule: str, message: str, limits: dict) -> dict:
    return {
        "execution": {"status": "FAILED", "exit_code": exitcodes.INPUT_FAILURE, "pages_examined": 0, "limits": limits, "elapsed_seconds": round(time.monotonic() - started, 3)},
        "document": {
            "page_count": None,
            "pdf_version": None,
            "encrypted": rule == "input.password_required",
            "security_handler_revision": None,
            "metadata": {},
            "declared_language": None,
            "outline": {"item_count": 0, "max_depth": 0, "items": []},
        },
        "classification": {"kind": "unknown", "reasons": [message], "languages": [], "script_counts": {}},
        "pages": [],
        "summary": {"page_class_counts": {}, "fonts": [], "monospace_font_candidates": []},
        "issues": [{"severity": "critical", "rule": rule, "message": message, "block_id": None, "page_index": None, "bbox": None}],
    }


def inspect_pdf(path: Path | str, max_pages: int = DEFAULT_MAX_PAGES, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS) -> dict:
    """Return a preflight report (dict valid against ``preflight.schema.json``).

    Raises FileNotFoundError when ``path`` does not exist. Every other input
    problem is reported inside the returned report with exit code 3.
    """
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    started = time.monotonic()
    sha_before = sha256_file(path)
    limits = {"max_pages": int(max_pages), "timeout_seconds": float(timeout_seconds), "hit": None}

    try:
        pdf = pdfium.PdfDocument(str(path))
    except pdfium.PdfiumError as exc:
        code = getattr(exc, "err_code", None)
        if code == pdfium_c.FPDF_ERR_PASSWORD:
            body = _failure_report(path, sha_before, started, "input.password_required", "PDF requires a user password; decryption is not attempted", limits)
        else:
            body = _failure_report(path, sha_before, started, "input.unreadable", f"PDF could not be opened: {exc}", limits)
        return _finish(path, sha_before, body)

    issues: list[dict] = []
    try:
        n_pages = len(pdf)
        version = pdf.get_version()
        security_rev = int(pdfium_c.FPDF_GetSecurityHandlerRevision(pdf.raw))
        document = {
            "page_count": n_pages,
            "pdf_version": f"{version // 10}.{version % 10}" if version else None,
            "encrypted": security_rev != -1,
            "security_handler_revision": security_rev if security_rev != -1 else None,
            "metadata": {k: str(v) for k, v in pdf.get_metadata_dict(skip_empty=True).items()},
            "declared_language": _declared_language(path),
            "outline": _outline(pdf, issues),
        }

        script_counts: Counter = Counter()
        font_pages: Counter = Counter()
        fixed_fonts: set[str] = set()
        pages: list[dict] = []
        failed_pages = 0
        for i in range(n_pages):
            if i >= max_pages:
                limits["hit"] = "max_pages"
                break
            if time.monotonic() - started > timeout_seconds:
                limits["hit"] = "timeout"
                break
            try:
                pages.append(_page_report(pdf, i, script_counts, font_pages, fixed_fonts))
            except Exception as exc:  # noqa: BLE001 - one bad page must not hide the others (NFR-006)
                failed_pages += 1
                pages.append(_error_page(pdf, i, exc))
                issues.append({"severity": "major", "rule": "page.extraction_error", "message": f"{type(exc).__name__}: {exc}", "block_id": None, "page_index": i, "bbox": None})
    finally:
        pdf.close()

    page_counts = Counter(p["page_class"] for p in pages)
    kind, reasons = _classify(page_counts, len(pages))
    for p in pages:
        if p["page_class"] in ("image_only", "ocr_scan"):
            issues.append({
                "severity": "minor" if kind == "text" else "major",
                "rule": "page.scan_like",
                "message": f"page has no usable text layer ({p['page_class']}, image coverage {p['max_image_coverage']:.0%})",
                "block_id": None,
                "page_index": p["geometry"]["page_index"],
                "bbox": None,
            })
    unnamed_pages = sum(1 for p in pages if "<unnamed>" in p["fonts"])
    if unnamed_pages:
        issues.append({
            "severity": "info",
            "rule": "fonts.unnamed",
            "message": f"{unnamed_pages} page(s) use fonts without /BaseFont (typically Type3); monospace detection by font name is unavailable, use glyph geometry",
            "block_id": None,
            "page_index": None,
            "bbox": None,
        })
    if limits["hit"]:
        issues.append({"severity": "major", "rule": f"limit.{limits['hit']}", "message": f"stopped after {len(pages)} of {n_pages} pages ({limits['hit']})", "block_id": None, "page_index": None, "bbox": None})

    partial = bool(limits["hit"]) or failed_pages > 0
    status = "PARTIAL" if partial else "COMPLETE"
    exit_code = exitcodes.OK if (not partial and kind == "text") else exitcodes.REVIEW

    monospace = sorted({f for f in font_pages if f in fixed_fonts or _MONO_NAME.search(f)})
    body = {
        "execution": {"status": status, "exit_code": exit_code, "pages_examined": len(pages), "limits": limits, "elapsed_seconds": round(time.monotonic() - started, 3)},
        "document": document,
        "classification": {"kind": kind, "reasons": reasons, "languages": _languages(script_counts), "script_counts": dict(script_counts)},
        "pages": pages,
        "summary": {
            "page_class_counts": dict(page_counts),
            "fonts": [{"name": f, "pages": c} for f, c in font_pages.most_common()],
            "monospace_font_candidates": monospace,
        },
        "issues": issues,
    }
    return _finish(path, sha_before, body)


def _finish(path: Path, sha_before: str, body: dict) -> dict:
    sha_after = sha256_file(path)
    report = {
        "schema": "techbook.preflight",
        "schema_version": "0.2",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tool": {"name": "techbook", "version": __version__, "dependencies": _dependencies()},
        "input": {"file_name": path.name, "size_bytes": path.stat().st_size, "sha256_before": sha_before, "sha256_after": sha_after, "unchanged": sha_before == sha_after},
        **body,
    }
    if not report["input"]["unchanged"]:
        report["issues"].append({"severity": "critical", "rule": "input.modified", "message": "input file hash changed during inspection", "block_id": None, "page_index": None, "bbox": None})
        report["execution"]["exit_code"] = exitcodes.VERIFY_FAILURE
    problems = schemas.errors("preflight", report)
    if problems:
        report["issues"].append({"severity": "critical", "rule": "output.schema_invalid", "message": "; ".join(problems[:5]), "block_id": None, "page_index": None, "bbox": None})
        report["execution"]["exit_code"] = exitcodes.VERIFY_FAILURE
    return report
