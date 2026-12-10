"""Book tiers (ADR-027): 1 IT, 2 general, 3 keep as PDF.

The tier is suggested from the native extraction and can be overridden by a person:
``--tier`` first, then the tiers file beside the PDFs (``techbook-tiers.json``,
schemas/tiers.schema.json: file name -> tier), then the suggestion.

Suggestion (measured on 17 books, ADR-027): a book with almost no text layer (scanned,
under 20 characters per page) -> 3 until OCR exists (FR-023); a book whose pages are mostly pictures
(share of page area under figures >= 0.25, or share of pages more than half covered by
figures >= 0.15, or no code and >= 2 figures per page) reads better as the PDF -> 3;
a book with code (>= 1 code line per page) -> 1; anything else -> 2. IT books without
code (certification guides, management) are suggested 2 and declared 1 in the file. A PDF
of fewer than 30 pages (a sample, a bench excerpt) is never suggested 3.
"""
from __future__ import annotations

import json
from pathlib import Path

from techbook import schemas

TIERS_FILE = "techbook-tiers.json"
MIN_PAGES = 30  # a tier is a property of a whole book: a few sample pages are never suggested 3
NAMES = {1: "IT", 2: "general", 3: "keep as PDF"}
AREA_SHARE, HEAVY_SHARE, FIGURES_PER_PAGE, CODE_LINES_PER_PAGE, TEXT_CHARS_PER_PAGE = 0.25, 0.15, 2.0, 1.0, 20.0


class TierError(ValueError):
    pass


def features(ir: dict) -> dict:
    """Numbers the suggestion uses, from a (native) Book IR."""
    pages = {p["page_index"]: p["canonical_width"] * p["canonical_height"] for p in ir["pages"]}
    n = max(1, len(pages))
    area: dict[int, float] = {}
    figures = code_lines = text_chars = 0
    for b in ir["blocks"]:
        if b["kind"] == "figure":
            figures += 1
            for s in b["source_spans"]:
                x0, y0, x1, y1 = s["bbox"]
                area[s["page_index"]] = area.get(s["page_index"], 0.0) + max(0.0, x1 - x0) * max(0.0, y1 - y0)
        elif b["kind"] == "code":
            code_lines += b["content"].get("line_count", 0)
            text_chars += len(b["content"].get("logical_text", ""))
        elif b["kind"] != "page_artifact":
            text_chars += len(b["content"].get("text", ""))
    share = sum(min(1.0, area.get(p, 0.0) / a) for p, a in pages.items() if a) / n
    heavy = sum(1 for p, a in pages.items() if a and area.get(p, 0.0) / a >= 0.5) / n
    return {"pages": len(pages), "figure_area_share": round(share, 3), "figure_heavy_pages": round(heavy, 3),
            "figures_per_page": round(figures / n, 3), "code_lines_per_page": round(code_lines / n, 2),
            "text_chars_per_page": round(text_chars / n, 1)}


def suggest(f: dict) -> tuple[int, str]:
    tier, reason = _suggest(f)
    if tier == 3 and f["pages"] < MIN_PAGES:
        fallback = 1 if f["code_lines_per_page"] >= CODE_LINES_PER_PAGE else 2
        return fallback, f"only {f['pages']} pages, too few to call it a picture book ({reason})"
    return tier, reason


def _suggest(f: dict) -> tuple[int, str]:
    if f["text_chars_per_page"] < TEXT_CHARS_PER_PAGE:
        return 3, f"{f['text_chars_per_page']:.0f} characters of text per page: scanned pages without a text layer (convert with --ocr to read them, ADR-086)"
    if f["figure_area_share"] >= AREA_SHARE:
        return 3, f"figures cover {f['figure_area_share']:.0%} of the page area (>= {AREA_SHARE:.0%})"
    if f["figure_heavy_pages"] >= HEAVY_SHARE:
        return 3, f"{f['figure_heavy_pages']:.0%} of the pages are more than half pictures (>= {HEAVY_SHARE:.0%})"
    if f["code_lines_per_page"] < CODE_LINES_PER_PAGE and f["figures_per_page"] >= FIGURES_PER_PAGE:
        return 3, f"{f['figures_per_page']:.1f} pictures per page and no code (>= {FIGURES_PER_PAGE:.0f})"
    if f["code_lines_per_page"] >= CODE_LINES_PER_PAGE:
        return 1, f"{f['code_lines_per_page']:.1f} code lines per page (>= {CODE_LINES_PER_PAGE:.0f})"
    return 2, "text book without code"


def declared(pdf: Path, tiers_file: Path | None = None) -> tuple[int | None, str | None]:
    """The tier a person wrote for this PDF, and where (None when there is none)."""
    path = Path(tiers_file) if tiers_file else Path(pdf).parent / TIERS_FILE
    if not path.exists():
        if tiers_file:
            raise TierError(f"tiers file not found: {path}")
        return None, None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise TierError(f"{path.name} is not JSON: {exc}") from exc
    problems = schemas.errors("tiers", doc)
    if problems:
        raise TierError(f"{path.name}: " + "; ".join(problems[:3]))
    tier = doc["books"].get(Path(pdf).name)
    return (tier, str(path)) if tier is not None else (None, None)


def decide(ir: dict, pdf: Path, tier: int | None = None, tiers_file: Path | None = None) -> dict:
    """The tier record kept in the QA report and kept-pdf.json."""
    f = features(ir)
    suggested, reason = suggest(f)
    by_file, source = declared(pdf, tiers_file)
    if tier is not None:
        applied, how = tier, "--tier"
    elif by_file is not None:
        applied, how = by_file, source
    else:
        applied, how = suggested, "suggestion"
    return {"applied": applied, "name": NAMES[applied], "decided_by": how, "suggested": suggested, "reason": reason,
            "declared": by_file if by_file is not None else tier, "features": f}
