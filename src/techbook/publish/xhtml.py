"""Book IR -> semantic XHTML for EPUB 3 (M0c REQ-01).

One content document per conversion (chapter-level spine is M1, R-13). Every
element carries the IR block id, so the EPUB can be checked against the IR
block by block. Rules:

* code: ``logical_text`` verbatim in ``<pre><code>``; circled callouts are
  listed under the block, line numbers are dropped (they are not content);
* figures and tables: the original page region is rendered and cropped; tables
  get a semantic ``<table>`` *and* the original crop (ARCHITECTURE D3);
* a figure without extracted text that covers most of a page is flagged as
  text-in-image (O-09 interim policy: image fallback + review);
* every source page starts with a ``doc-pagebreak`` marker (R-13).
"""
from __future__ import annotations

import html
import io
import re
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

# The style sheet of the default profile (FR-022: other profiles in techbook.publish.profile)
from techbook.publish.profile import DEFAULT as _DEFAULT_PROFILE, css as _profile_css  # noqa: E402

CSS = _profile_css(_DEFAULT_PROFILE)
WIDE_TABLE_COLUMNS = 5
# A list item that carries its printed number ("1.", "(a)", "①") keeps it as text, so a
# copy matches the book; the item then shows no bullet of its own.
_NUMBERED_ITEM = re.compile(r"\s*(?:\(?(?:\d{1,3}|[A-Za-z])[.)]|[①-⑳])\s")


@dataclass
class Asset:
    name: str
    data: bytes
    media_type: str = "image/png"


@dataclass
class Rendered:
    body: str
    assets: list[Asset] = field(default_factory=list)
    toc: list[tuple[str, str]] = field(default_factory=list)  # (id, text)
    pagebreaks: list[tuple[str, str]] = field(default_factory=list)  # (id, label)
    review_blocks: list[str] = field(default_factory=list)
    ids: list[str] = field(default_factory=list)  # element ids actually written, in order


def _esc(s: str) -> str:
    return html.escape(s, quote=True)


def _with_refs(text: str, refs: list[dict] | None, shift: int = 0) -> str:
    """Escaped text with its footnote references as links (``note_refs``, offsets into
    the block text; ``shift`` characters were cut from its start). The number stays the
    text of the link, so the element's text is the block's text."""
    out, at = [], 0
    for r in sorted(refs or [], key=lambda r: r["offset"]):
        a, e = r["offset"] - shift, r["offset"] - shift + r["length"]
        if a < at or e > len(text) or a < 0:
            continue
        out.append(_esc(text[at:a]))
        out.append(f'<a epub:type="noteref" role="doc-noteref" class="noteref" id="{r["id"]}" '
                   f'href="#{_xml_id(r["target_block_id"])}">{_esc(text[a:e])}</a>')
        at = e
    out.append(_esc(text[at:]))
    return "".join(out)


def _footnote(c: dict, bid: str, src: str) -> str:
    """A footnote; one that a reference links to is an EPUB footnote whose printed
    number links back to the reference."""
    from techbook.notes import footnote_label

    text = c["text"]
    m = footnote_label(text) if c.get("note_ref_id") else None
    if m is None:
        return f'<p class="footnote" id="{bid}" {src}>{_esc(text)}</p>'
    a, e = m.start(1), m.end(1)
    back = f'<a class="note-back" role="doc-backlink" href="#{c["note_ref_id"]}">{_esc(text[a:e])}</a>'
    return (f'<aside epub:type="footnote" role="doc-footnote" class="footnote" id="{bid}" {src}>'
            f'<p>{_esc(text[:a])}{back}{_esc(text[e:])}</p></aside>')


def _xml_id(block_id: str) -> str:
    return block_id if block_id[:1].isalpha() else f"b-{block_id}"


class _Cropper:
    def __init__(self, pdf_path: Path, page_offset: dict[int, int], profile=None):
        self.profile = profile or _DEFAULT_PROFILE
        self.pdf = pdfium.PdfDocument(str(pdf_path))
        self.page_offset = page_offset  # IR page_index -> index in this PDF
        self.cache: dict[int, object] = {}

    def crop(self, page_index: int, bbox: list[float], pad: float = 2.0, photo: bool = False, without_text: bool = False) -> bytes:
        """PNG for line art and tables (sharp text); JPEG for raster photos/screenshots,
        whose long side is capped, to keep whole-book EPUBs a practical size. With
        ``without_text`` the page is rendered with its text objects removed (in memory
        only), for a photo whose text was read as text blocks."""
        idx = self.page_offset.get(page_index, page_index)
        key = (idx, without_text)
        if key not in self.cache:
            if len(self.cache) > 8:  # whole books: keep only a few page renders in memory
                self.cache.pop(next(iter(self.cache)))
            page = self.pdf[idx]
            if without_text:
                for obj in [o for o in page.get_objects(max_depth=1) if o.type == pdfium_c.FPDF_PAGEOBJ_TEXT]:
                    page.remove_obj(obj)
            self.cache[key] = page.render(scale=self.profile.dpi / 72).to_pil().convert("RGB")
            if without_text:
                page.close()  # a later page access reloads it with its text
        img = self.cache[key]
        k = self.profile.dpi / 72
        x0, y0, x1, y1 = bbox
        left = min(max(0, int((x0 - pad) * k)), img.width - 1)
        top = min(max(0, int((y0 - pad) * k)), img.height - 1)
        box = (left, top, max(left + 1, min(img.width, int((x1 + pad) * k) + 1)),
               max(top + 1, min(img.height, int((y1 + pad) * k) + 1)))
        part = img.crop(box)
        buf = io.BytesIO()
        if photo:
            part.thumbnail((self.profile.max_photo_side, self.profile.max_photo_side))
            # A raster in a technical book can be a diagram with small labels.
            # Sample original pixel values so antialiasing does not invent colors.
            from PIL.Image import Resampling
            sample = part.resize((64, 64), Resampling.NEAREST)
            colors = sorted(sample.getcolors(64 * 64), reverse=True)
            flat_art = sum(count for count, _ in colors[:8]) >= 0.80 * 64 * 64
            if not flat_art:
                part.save(buf, "JPEG", quality=self.profile.jpeg_quality, optimize=True)
                return buf.getvalue()
        part.save(buf, "PNG", optimize=True)
        return buf.getvalue()

    def close(self):
        self.pdf.close()


def render(ir: dict, pdf_path: Path, page_offset: dict[int, int] | None = None, blocks: list[dict] | None = None,
           emitted_pages: set[int] | None = None, cropper: "_Cropper | None" = None,
           heading_levels: dict[str, int] | None = None) -> Rendered:
    """Render IR blocks (in reading order) to an XHTML body fragment plus assets.

    ``blocks`` limits rendering to one spine document; ``emitted_pages`` is shared
    across documents so each source page gets exactly one pagebreak marker;
    ``cropper`` can be shared so page renders are reused; ``heading_levels`` maps heading
    block ids to their h1-h6 level (``structure.heading_levels``, default h2).
    """
    all_blocks = ir["blocks"]
    blocks = all_blocks if blocks is None else blocks
    by_id = {b["id"]: b for b in all_blocks}
    # A figure, table or code block shows at most one caption: the nearest one that
    # points at it. Every other caption (several candidates, or a target that does not
    # render captions) is written as an ordinary paragraph, so no text is ever lost.
    captions_for: dict[str, dict] = {}
    for b in all_blocks:
        tgt = b["content"].get("target_block_id") if b["kind"] == "caption" else None
        if tgt not in by_id or by_id[tgt]["kind"] not in ("figure", "table", "code"):
            continue
        tb, cb = by_id[tgt]["source_spans"][0]["bbox"], b["source_spans"][0]["bbox"]
        dist = min(abs(tb[1] - cb[3]), abs(cb[1] - tb[3]))
        if tgt not in captions_for or dist < captions_for[tgt][0]:
            captions_for[tgt] = (dist, b)
    captions_for = {k: v[1] for k, v in captions_for.items()}
    attached = {b["id"] for b in captions_for.values()}
    labels = {p["page_index"]: p.get("printed_page_label") for p in ir["pages"]}
    page_area = {p["page_index"]: p["canonical_width"] * p["canonical_height"] for p in ir["pages"]}

    out = Rendered(body="")
    parts: list[str] = []
    own_cropper = cropper is None
    cropper = cropper or _Cropper(pdf_path, page_offset or {})
    emitted_pages = set() if emitted_pages is None else emitted_pages
    current_page = None
    in_list = False
    in_list_cls: str | None = None
    try:
        for b in blocks:
            span = b["source_spans"][0]
            if span["page_index"] != current_page:
                current_page = span["page_index"]
                if in_list:
                    parts.append("</ul>")
                    in_list = False
                if current_page not in emitted_pages:
                    emitted_pages.add(current_page)
                    pid = f"page-{current_page}"
                    label = labels.get(current_page) or str(current_page + 1)
                    parts.append(f'<span epub:type="pagebreak" role="doc-pagebreak" id="{pid}" aria-label="{_esc(label)}"></span>')
                    out.pagebreaks.append((pid, label))
            kind, c, bid = b["kind"], b["content"], _xml_id(b["id"])
            if kind == "page_artifact" or b["id"] in attached:
                continue
            list_cls = ("printed-toc" if "toc" in c else "") if kind == "list" else None
            if in_list and list_cls != in_list_cls:
                parts.append("</ul>")
                in_list = False
            if b["qa"]["status"] in ("REVIEW_REQUIRED", "FAIL"):
                out.review_blocks.append(b["id"])
            src = f'data-source-page="{span["page_index"]}"'
            if kind == "heading":
                h = (heading_levels or {}).get(b["id"], 2)
                parts.append(f'<h{h} id="{bid}" {src}>{_with_refs(c["text"], c.get("note_refs"))}</h{h}>')
                out.toc.append((bid, c["text"]))
            elif kind == "list" and "toc" in c:
                if not in_list:
                    parts.append('<ul class="printed-toc">')
                    in_list, in_list_cls = True, list_cls
                t = c["toc"]
                text = _esc(c["text"])
                # resolved to "<doc>#page-N" (or unlinked) by the caller, which knows the spine
                inner = f'<a href="#page-{t["target_page"]}">{text}</a>' if t.get("target_page") is not None else text
                label = f' <span class="toc-page">{_esc(t["label"])}</span>' if t.get("label") else ""
                parts.append(f'<li id="{bid}" class="toc-entry lv{c.get("level", 0)}" {src}>{inner}{label}</li>')
            elif kind == "list":
                if not in_list:
                    parts.append("<ul>")
                    in_list, in_list_cls = True, list_cls
                text = c["text"].lstrip("・•●○◆◇■□▪‣-– ￭∙·")
                numbered = ' class="numbered"' if _NUMBERED_ITEM.match(text) else ""
                parts.append(f'<li id="{bid}"{numbered} {src}>{_with_refs(text, c.get("note_refs"), len(c["text"]) - len(text))}</li>')
            elif kind == "code":
                cap = captions_for.get(b["id"])
                if cap:
                    parts.append(f'<p class="code-caption" id="{_xml_id(cap["id"])}">{_with_refs(cap["content"]["text"], cap["content"].get("note_refs"))}</p>')
                hl = {a["line"] for a in c.get("annotations", []) if a["kind"] == "highlight"}
                parts.append(f'<pre class="code" id="{bid}" {src}><code>{code_lines_html(c["logical_text"], hl)}</code></pre>')
                callouts = [a for a in c.get("annotations", []) if a["kind"] == "callout"]
                if callouts:
                    parts.append('<ol class="callouts">' + "".join(f"<li>{_esc(a['text'])} (line {a['line'] + 1})</li>" for a in callouts) + "</ol>")
            elif kind in ("figure", "table"):
                photo = kind == "figure" and c.get("origin") in ("raster", "mixed")
                data = cropper.crop(span["page_index"], span["bbox"], photo=photo, without_text=bool(c.get("without_text")))
                png = data.startswith(b"\x89PNG")
                name = f"img/{b['id']}.{'png' if png else 'jpg'}"
                out.assets.append(Asset(name, data, "image/png" if png else "image/jpeg"))
                cap = captions_for.get(b["id"])
                if kind == "figure":
                    x0, y0, x1, y1 = span["bbox"]
                    text_in_image = not c.get("alt") and (x1 - x0) * (y1 - y0) > 0.6 * page_area.get(span["page_index"], 1)
                    if text_in_image:
                        out.review_blocks.append(b["id"])
                    alt = c.get("alt") or (cap["content"]["text"] if cap else "figure")
                    figcap = (f'<figcaption id="{_xml_id(cap["id"])}">{_with_refs(cap["content"]["text"], cap["content"].get("note_refs"))}</figcaption>'
                              if cap else "")
                    cls = ' class="text-in-image"' if text_in_image else ""
                    if "cover_page" in b["provenance"]["transforms"]:
                        cls = ' class="cover"'
                    parts.append(f'<figure id="{bid}"{cls} {src}><img src="{name}" alt="{_esc(alt)}"/>{figcap}</figure>')
                else:
                    parts.append(_table(b, bid, src, cap))
                    parts.append(f'<figure class="table-original"><img src="{name}" alt="original table image"/></figure>')
            elif kind == "footnote":
                parts.append(_footnote(c, bid, src))
            else:
                cls = ' class="indent"' if kind == "paragraph" and c.get("level") else ""
                parts.append(f'<p id="{bid}"{cls} {src}>{_with_refs(c.get("text", ""), c.get("note_refs"))}</p>')
        if in_list:
            parts.append("</ul>")
    finally:
        if own_cropper:
            cropper.close()
    out.body = "\n".join(parts)
    out.ids = re.findall(r'\sid="([^"]+)"', out.body)
    return out


MAX_INDENT_CLASS = 40


def code_lines_html(text: str, highlight: set[int] | None = None) -> str:
    """Code written one line per block (ADR-027): each logical line is a span that the
    style sheet shows as a block with a hanging indent (class ``iN`` = N leading spaces),
    so the wrapped part of a long line continues inside the line's own indentation. The
    spaces and the newline stay inside the span: the text of the element, what a reader
    copies and the IR logical_text are the same (newlines between the spans would add an
    empty line after every line)."""
    lines = text.split("\n")
    trailing = lines[-1] == ""
    if trailing:
        lines = lines[:-1]
    out = []
    for i, t in enumerate(lines):
        indent = min(len(t) - len(t.lstrip(" ")), MAX_INDENT_CLASS)
        cls = f"cl i{indent}" + (" hl" if highlight and i in highlight and t else "")
        nl = "\n" if (i < len(lines) - 1 or trailing) else ""
        out.append(f'<span class="{cls}">{_esc(t)}{nl}</span>')
    return "".join(out)


def _table(b: dict, bid: str, src: str, cap: dict | None) -> str:
    c = b["content"]
    grid: dict[int, list[dict]] = {}
    for cell in c["cells"]:
        grid.setdefault(cell["row"], []).append(cell)
    rows = []
    for r in sorted(grid):
        cells = []
        for cell in sorted(grid[r], key=lambda x: x["col"]):
            tag = "th" if cell.get("is_header") else "td"
            span = "".join(f' {k}="{cell[k]}"' for k in ("rowspan", "colspan") if cell.get(k, 1) > 1)
            scope = ' scope="col"' if tag == "th" else ""
            cells.append(f"<{tag}{span}{scope}>{_esc(cell['text'])}</{tag}>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    caption = f'<caption id="{_xml_id(cap["id"])}">{_with_refs(cap["content"]["text"], cap["content"].get("note_refs"))}</caption>' if cap else ""
    table = f'<table id="{bid}" {src}>{caption}' + "".join(rows) + "</table>"
    if c["n_cols"] < WIDE_TABLE_COLUMNS:
        return table
    # Wide table (R-08, D3): the semantic table sits in a scroll box, and every body row
    # is repeated as a card that names its column headers, so a phone can read it.
    first = min(grid) if grid else 0
    names = {x["col"]: x["text"] for x in grid.get(first, [])}
    cards = []
    for r in sorted(grid):
        if r == first:
            continue
        items = "".join(f"<dt>{_esc(names.get(x['col']) or str(x['col'] + 1))}</dt><dd>{_esc(x['text'])}</dd>"
                        for x in sorted(grid[r], key=lambda x: x["col"]))
        cards.append(f'<dl class="row-card">{items}</dl>')
    return f'<div class="table-scroll">{table}</div><div class="row-cards">{"".join(cards)}</div>'


def document(title: str, lang: str, body: str, css_href: str = "style.css") -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" lang="{_esc(lang)}" xml:lang="{_esc(lang)}">\n'
        f'<head><meta charset="UTF-8"/><title>{_esc(title)}</title><link rel="stylesheet" type="text/css" href="{css_href}"/></head>\n'
        f"<body>\n{body}\n</body>\n</html>\n"
    )
