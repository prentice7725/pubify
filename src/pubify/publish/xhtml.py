"""Book IR -> semantic XHTML for EPUB 3 (M0c REQ-01).

One content document per conversion (chapter-level spine is M1, R-13). Every
element carries the IR block id, so the EPUB can be checked against the IR
block by block. Rules:

* code: ``logical_text`` verbatim in ``<pre><code>``; a circled callout is shown at
  the end of its line by the style sheet (ADR-110), line numbers are dropped (they
  are not content);
* figures: the original page region is rendered and cropped; a table is written
  as a semantic ``<table>`` alone, without its crop (ADR-124);
* a figure without extracted text that covers most of a page is flagged as
  text-in-image (O-09 interim policy: image fallback + review);
* every source page starts with a ``doc-pagebreak`` marker (R-13).
"""
from __future__ import annotations

import html
import io
import re
import unicodedata
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

# The style sheet of the default profile (FR-022: other profiles in pubify.publish.profile)
from pubify.publish.profile import DEFAULT as _DEFAULT_PROFILE, css as _profile_css  # noqa: E402

CSS = _profile_css(_DEFAULT_PROFILE)
WIDE_TABLE_COLUMNS = 5
# A list item that carries its printed number ("1.", "(a)", "①") keeps it as text, so a
# copy matches the book; the item then shows no bullet of its own.
_NUMBERED_ITEM = re.compile(r"\s*(?:\(?(?:\d{1,3}|[A-Za-z])[.)]|[①-⑳])\s")
_BARE_NUMBER = re.compile(r"\s*(\d{1,2})\s+\D")
_BULLETS = "・•●○◆◇■□▪‣-– ￭∙·"


def _counted(blocks: list[dict]) -> set[str]:
    """The list items numbered with a bare figure ("1 Open the console"): a figure alone
    says little, so only where the item before or after it carries the next one."""
    out, prev = set(), None
    for b in blocks:
        m = _BARE_NUMBER.match(b["content"]["text"].lstrip(_BULLETS)) if b["kind"] == "list" and "toc" not in b["content"] else None
        if m and prev is not None and int(m.group(1)) == prev[1] + 1:
            out |= {prev[0], b["id"]}
        if b["kind"] != "page_artifact":
            prev = (b["id"], int(m.group(1))) if m else None
    return out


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


# Text in another language than the book's (ADR-087). A reader picks the typeface, the
# line breaking and the voice of a screen reader from the language: without a mark the
# Han characters of a Japanese phrase in a Korean book are drawn in the Korean face
# beside kana in a Japanese one, and the phrase is read out as Korean.
_BOOK_LANG: ContextVar[str | None] = ContextVar("pubify_book_lang", default=None)
# kana letters tell Japanese; the middle dot and the long mark of the kana block are also
# a bullet and a dash in Korean books, so they only go along inside a run
# Han characters of the rare extension block beside kana are a font whose glyphs map to
# the wrong characters (one book of the 31), not Japanese: they end a run
_KANA, _HAN, _JA_SIGNS = "ぁ-ゖァ-ヺㇰ-ㇿｦ-ﾟ", "一-鿿々〆", "、。「」『』・ー〜…！？"
_CYR = "Ѐ-ӿ"
_JA_ANY = f"[{_KANA}{_HAN}{_JA_SIGNS} ]"
_FOREIGN = re.compile(
    # Japanese: kana, with the Han characters and signs set with them (Han alone is Hanja in a Korean book)
    f"(?P<ja>[{_KANA}{_HAN}「『](?:{_JA_ANY}*[{_KANA}{_HAN}{_JA_SIGNS}])?)"
    "|(?P<ko>[가-힣](?:[가-힣 ]*[가-힣])?)"
    f"|(?P<cyr>[{_CYR}](?:[{_CYR} ,.’'-]*[{_CYR}])?)")
_HAS_KANA = re.compile(f"[{_KANA}]")
_UKRAINIAN, _RUSSIAN = re.compile("[іїєґІЇЄҐ]"), re.compile("[ыэъёЫЭЪЁ]")


def _marked(s: str) -> str:
    """Escaped text, with a run in another language than the book's in a ``span`` that
    names the language: Japanese (told by its kana), Korean, and Cyrillic text (Ukrainian
    or Russian by their own letters, else only the script). Latin text is not marked:
    which language it is cannot be told from the letters."""
    book = _BOOK_LANG.get()
    if not book or not s:
        return _esc(s)
    out, at = [], 0
    for m in _FOREIGN.finditer(s):
        lang, run = m.lastgroup, m.group()
        if len(run) < 2 or (lang == "ja" and not _HAS_KANA.search(run)):
            continue  # one letter is a sign as often as a word ("о" for a bullet), and gets its glyph anyway
        if lang == "cyr":
            lang = "uk" if _UKRAINIAN.search(run) else "ru" if _RUSSIAN.search(run) else "und-Cyrl"
        if lang == book:
            continue
        out.append(_esc(s[at:m.start()]))
        out.append(f'<span lang="{lang}" xml:lang="{lang}">{_esc(m.group())}</span>')
        at = m.end()
    out.append(_esc(s[at:]))
    return "".join(out)


def _with_refs(text: str, refs: list[dict] | None, shift: int = 0) -> str:
    """Escaped text with its footnote references as links (``note_refs``, offsets into
    the block text; ``shift`` characters were cut from its start). The number stays the
    text of the link, so the element's text is the block's text."""
    out, at = [], 0
    for r in sorted(refs or [], key=lambda r: r["offset"]):
        a, e = r["offset"] - shift, r["offset"] - shift + r["length"]
        if a < at or e > len(text) or a < 0:
            continue
        out.append(_marked(text[at:a]))
        if "kind" in r:  # an exponent or an index (ADR-085)
            out.append(f'<{r["kind"]}>{_esc(text[a:e])}</{r["kind"]}>')
            at = e
            continue
        if "id" not in r:  # a reference to a chapter or a numbered section (ADR-083)
            out.append(f'<a class="xref" href="#{_xml_id(r["target_block_id"])}">{_marked(text[a:e])}</a>')
            at = e
            continue
        out.append(f'<a epub:type="noteref" role="doc-noteref" class="noteref" id="{r["id"]}" '
                   f'href="#{_xml_id(r["target_block_id"])}">{_esc(text[a:e])}</a>')
        at = e
    out.append(_marked(text[at:]))
    return "".join(out)


def _refs(c: dict) -> list[dict]:
    """The links in a block's text: footnote references and references to a chapter or section."""
    return (c.get("note_refs") or []) + (c.get("xrefs") or []) + (c.get("scripts") or [])


def _footnote(c: dict, bid: str, src: str) -> str:
    """A footnote; one that a reference links to is an EPUB footnote whose printed
    number links back to the reference."""
    from pubify.notes import footnote_label

    text = c["text"]
    m = footnote_label(text) if c.get("note_ref_id") else None
    if m is None:
        return f'<p class="footnote" id="{bid}" {src}>{_with_refs(text, (c.get("xrefs") or []) + (c.get("scripts") or []))}</p>'
    a, e = m.start(1), m.end(1)
    back = f'<a class="note-back" role="doc-backlink" href="#{c["note_ref_id"]}">{_esc(text[a:e])}</a>'
    return (f'<aside epub:type="footnote" role="doc-footnote" class="footnote" id="{bid}" {src}>'
            f'<p>{_marked(text[:a])}{back}{_with_refs(text[e:], (c.get("xrefs") or []) + (c.get("scripts") or []), e)}</p></aside>')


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


LEAF_TEXT = 200  # characters: a page of the front matter with no more than this is a leaf


def front_leaves(ir: dict) -> set[int]:
    """Pages of the front matter that stand alone in the book: a half title, a title
    page, a dedication. They hold a few words (or a picture) on a page of their own, and
    run together with the next page's text they read as its first lines (ADR-120).

    A leaf is a page before the first section that holds no more than LEAF_TEXT
    characters, all of them the front matter's: a page the first section begins on is
    none, nor one that text runs on to or from, nor one with code, a table or a list (a
    printed table of contents runs on). The cover
    has its own rule (ADR-109)."""
    sections = ir.get("sections", [])
    front = next((s for s in sections if s["id"] == "sec-front"), None)
    if front is None or len(sections) < 2:
        return set()  # a book that is all front matter has no front matter to tell apart
    ours = set(front["block_ids"])
    letters: dict[int, int] = {}
    for b in ir["blocks"]:
        if b["kind"] == "page_artifact":
            continue
        pages = {s["page_index"] for s in b["source_spans"]}
        plain = (b["id"] in ours and len(pages) == 1 and b["kind"] not in ("code", "table", "list")
                 and "cover_page" not in b["provenance"]["transforms"])
        n = len("".join((b["content"].get("text") or "").split())) if plain else LEAF_TEXT + 1
        for pi in pages:
            letters[pi] = letters.get(pi, 0) + n
    first = min((b["source_spans"][0]["page_index"] for b in ir["blocks"] if b["id"] not in ours and b["kind"] != "page_artifact"),
                default=None)
    return {pi for pi, n in letters.items() if n <= LEAF_TEXT and (first is None or pi < first)}


def render(ir: dict, pdf_path: Path, page_offset: dict[int, int] | None = None, blocks: list[dict] | None = None,
           emitted_pages: set[int] | None = None, cropper: "_Cropper | None" = None,
           heading_levels: dict[str, int] | None = None, lang: str | None = None) -> Rendered:
    """Render IR blocks (in reading order) to an XHTML body fragment plus assets.
    With ``lang`` (the book's language) text in another language is marked (``_marked``).

    ``blocks`` limits rendering to one spine document; ``emitted_pages`` is shared
    across documents so each source page gets exactly one pagebreak marker;
    ``cropper`` can be shared so page renders are reused; ``heading_levels`` maps heading
    block ids to their h1-h6 level (``structure.heading_levels``, default h2).
    """
    token = _BOOK_LANG.set(lang)
    try:
        return _render(ir, pdf_path, page_offset, blocks, emitted_pages, cropper, heading_levels)
    finally:
        _BOOK_LANG.reset(token)  # a later call without a language marks nothing


def _render(ir: dict, pdf_path: Path, page_offset: dict[int, int] | None, blocks: list[dict] | None,
            emitted_pages: set[int] | None, cropper: "_Cropper | None", heading_levels: dict[str, int] | None) -> Rendered:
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

    leaves = front_leaves(ir)
    in_leaf = False
    # the pages of a printed table of contents are held together, the title with the entries:
    # they start a page and what follows starts the next (ADR-128)
    toc_pages = {b["source_spans"][0]["page_index"] for b in blocks if "printed_toc" in b["provenance"]["transforms"]}
    in_toc = False
    in_aside: str | None = None  # the drawn box the blocks being written stand in (ADR-122)
    out = Rendered(body="")
    parts: list[str] = []
    own_cropper = cropper is None
    cropper = cropper or _Cropper(pdf_path, page_offset or {})
    emitted_pages = set() if emitted_pages is None else emitted_pages
    current_page = None
    counted = _counted(blocks)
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
                if in_aside:
                    parts.append("</aside>")
                    in_aside = None
                if in_leaf:
                    parts.append("</div>")
                    in_leaf = False
                if in_toc and current_page not in toc_pages:
                    # before the next page's marker: a link to that page opens it, not the contents
                    parts.append("</div>")
                    in_toc = False
                if current_page in toc_pages and not in_toc:
                    parts.append('<div class="toc-pages">')
                    in_toc = True
                if current_page in leaves:
                    # the page marker goes inside: it turns the page with the leaf
                    parts.append('<div class="leaf">')
                    in_leaf = True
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
            aside = c.get("aside") if kind in ("paragraph", "list", "heading") else None
            if aside != in_aside:
                if in_list:
                    parts.append("</ul>")
                    in_list = False
                if in_aside:
                    parts.append("</aside>")
                if aside:
                    parts.append('<aside class="boxed">')
                in_aside = aside
            if b["qa"]["status"] in ("REVIEW_REQUIRED", "FAIL"):
                out.review_blocks.append(b["id"])
            src = f'data-source-page="{span["page_index"]}"'
            if kind == "heading":
                h = (heading_levels or {}).get(b["id"], 2)
                parts.append(f'<h{h} id="{bid}" {src}>{_with_refs(c["text"], _refs(c))}</h{h}>')
                out.toc.append((bid, c["text"]))
            elif kind == "list" and "toc" in c:
                if not in_list:
                    parts.append('<ul class="printed-toc">')
                    in_list, in_list_cls = True, list_cls
                t = c["toc"]
                text = _marked(c["text"])
                # resolved to "<doc>#page-N" (or unlinked) by the caller, which knows the spine
                inner = f'<a href="#page-{t["target_page"]}">{text}</a>' if t.get("target_page") is not None else text
                label = f' <span class="toc-page">{_esc(t["label"])}</span>' if t.get("label") else ""
                parts.append(f'<li id="{bid}" class="toc-entry lv{c.get("level", 0)}" {src}>{inner}{label}</li>')
            elif kind == "list":
                if not in_list:
                    parts.append("<ul>")
                    in_list, in_list_cls = True, list_cls
                text = c["text"].lstrip(_BULLETS)
                names = (["numbered"] if _NUMBERED_ITEM.match(text) or b["id"] in counted else []) + ([f"sub{min(c['level'], 2)}"] if c.get("level") else [])
                numbered = f' class="{" ".join(names)}"' if names else ""
                parts.append(f'<li id="{bid}"{numbered} {src}>{_with_refs(text, _refs(c), len(c["text"]) - len(text))}</li>')
            elif kind == "code":
                cap = captions_for.get(b["id"])
                if cap:
                    parts.append(f'<p class="code-caption" id="{_xml_id(cap["id"])}" data-source-page="{cap["source_spans"][0]["page_index"]}">{_with_refs(cap["content"]["text"], _refs(cap["content"]))}</p>')
                hl = {a["line"] for a in c.get("annotations", []) if a["kind"] == "highlight"}
                cls = "code long" if code_rows(c["logical_text"]) > LONG_CODE_ROWS else "code"
                marks: dict[int, str] = {}
                for a in c.get("annotations", []):
                    if a["kind"] == "callout":
                        marks[a["line"]] = marks.get(a["line"], "") + a["text"]
                lang = f' data-lang="{_esc(c["language"])}"' if c.get("language") else ""
                parts.append(f'<pre class="{cls}" id="{bid}"{lang} {src}><code>{code_lines_html(c["logical_text"], hl, marks)}</code></pre>')
            elif kind == "table":
                # the table alone: its crop beside it read as the table printed twice (ADR-124)
                parts.append(_table(b, bid, src, captions_for.get(b["id"])))
            elif kind == "figure":
                photo = c.get("origin") in ("raster", "mixed")
                data = cropper.crop(span["page_index"], span["bbox"], photo=photo, without_text=bool(c.get("without_text")))
                png = data.startswith(b"\x89PNG")
                name = f"img/{b['id']}.{'png' if png else 'jpg'}"
                out.assets.append(Asset(name, data, "image/png" if png else "image/jpeg"))
                cap = captions_for.get(b["id"])
                x0, y0, x1, y1 = span["bbox"]
                text_in_image = not c.get("alt") and (x1 - x0) * (y1 - y0) > 0.6 * page_area.get(span["page_index"], 1)
                if text_in_image:
                    out.review_blocks.append(b["id"])
                alt = c.get("alt") or (cap["content"]["text"] if cap else "figure")
                figcap = (f'<figcaption id="{_xml_id(cap["id"])}">{_with_refs(cap["content"]["text"], _refs(cap["content"]))}</figcaption>'
                          if cap else "")
                cls = ' class="text-in-image"' if text_in_image else ""
                if "cover_page" in b["provenance"]["transforms"]:
                    cls = ' class="cover"'
                elif "leaf_page" in b["provenance"]["transforms"]:
                    cls = ' class="page"'
                cuts = [x for x in c.get("split_x", ()) if x0 + 10 < x < x1 - 10]
                if cuts and not cls:
                    # drawings joined side by side (ADR-140): a picture for each, in a row on a
                    # wide screen and one over the other on a narrow one
                    edges = [x0, *sorted(cuts), x1]
                    imgs = []
                    for k, (a_, b_) in enumerate(zip(edges, edges[1:])):
                        pdata = cropper.crop(span["page_index"], [a_, y0, b_, y1], pad=0.0, photo=photo, without_text=bool(c.get("without_text")))
                        ppng = pdata.startswith(b"\x89PNG")
                        pname = f"img/{b['id']}-{k + 1}.{'png' if ppng else 'jpg'}"
                        out.assets.append(Asset(pname, pdata, "image/png" if ppng else "image/jpeg"))
                        share = 96.0 * (b_ - a_) / (x1 - x0)
                        imgs.append(f'<img src="{pname}" alt="{_esc(alt) if k == 0 else ""}" style="width: {share:.1f}%"/>')
                    out.assets.remove(next(a_ for a_ in out.assets if a_.name == name))
                    parts.append(f'<figure id="{bid}" class="panels" {src}>{"".join(imgs)}{figcap}</figure>')
                else:
                    parts.append(f'<figure id="{bid}"{cls} {src}><img src="{name}" alt="{_esc(alt)}"/>{figcap}</figure>')
            elif kind == "footnote":
                parts.append(_footnote(c, bid, src))
            else:
                cls = ' class="indent"' if kind == "paragraph" and c.get("level") else ""
                parts.append(f'<p id="{bid}"{cls} {src}>{_with_refs(c.get("text", ""), _refs(c))}</p>')
        if in_list:
            parts.append("</ul>")
        if in_aside:
            parts.append("</aside>")
        if in_leaf:
            parts.append("</div>")
        if in_toc:
            parts.append("</div>")
    finally:
        if own_cropper:
            cropper.close()
    out.body = "\n".join(parts)
    out.ids = re.findall(r'\sid="([^"]+)"', out.body)
    return out


MAX_INDENT_CLASS = 40
# A listing of more rows than this may be cut between pages (ADR-096): kept whole it
# leaves the rest of a page empty and is cut all the same once it is taller than a screen.
LONG_CODE_ROWS = 20
PHONE_CODE_COLUMNS = 40  # cells of a code row on a phone at the book's own text size


def code_rows(text: str) -> int:
    """The rows a listing takes on a phone: a line longer than the screen is wrapped, a
    Hangul or CJK character takes two cells."""
    rows = 0
    for line in text.rstrip("\n").split("\n"):
        cells = sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in line)
        rows += max(1, -(-cells // PHONE_CODE_COLUMNS))
    return rows


def code_lines_html(text: str, highlight: set[int] | None = None, callouts: dict[int, str] | None = None) -> str:
    """Code written one line per block (ADR-027): each logical line is a span that the
    style sheet shows as a block with a hanging indent (class ``iN`` = N leading spaces),
    so the wrapped part of a long line continues inside the line's own indentation. The
    spaces and the newline stay inside the span: the text of the element, what a reader
    copies and the IR logical_text are the same (newlines between the spans would add an
    empty line after every line). A line's callout marks are in ``data-co`` and drawn
    after the line by the style sheet, so they are seen where the book prints them but
    are not part of the code (ADR-110)."""
    lines = text.split("\n")
    trailing = lines[-1] == ""
    if trailing:
        lines = lines[:-1]
    out = []
    for i, t in enumerate(lines):
        indent = min(len(t) - len(t.lstrip(" ")), MAX_INDENT_CLASS)
        cls = f"cl i{indent}" + (" hl" if highlight and i in highlight and t else "")
        nl = "\n" if (i < len(lines) - 1 or trailing) else ""
        co = f' data-co="{_esc(callouts[i])}"' if callouts and i in callouts else ""
        out.append(f'<span class="{cls}"{co}>{_esc(t)}{nl}</span>')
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
            cells.append(f"<{tag}{span}{scope}>{_marked(cell['text'])}</{tag}>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    caption = f'<caption id="{_xml_id(cap["id"])}">{_with_refs(cap["content"]["text"], _refs(cap["content"]))}</caption>' if cap else ""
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
        items = "".join(f"<dt>{_esc(names.get(x['col']) or str(x['col'] + 1))}</dt><dd>{_marked(x['text'])}</dd>"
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
