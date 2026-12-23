"""Native baseline engine: Book IR straight from the PDF text layer and page objects.

No models, no network. Every block keeps its source bbox in canonical space.
Heuristics are deliberately simple and their limits are reported as issues
instead of being hidden:

* reading order by recursive XY-cut over blocks (stacked text blocks cut as one
  unit); what cannot be cut is read top-to-bottom, then left-to-right;
* tables only when drawn as a ruled grid (horizontal *and* vertical lines);
* merged table cells are not detected;
* figures are raster images, or clusters of vector paths.

Code text is reconstructed from glyph origins on a monospace grid
(``logical_text``) and kept apart from what the text layer says
(``observed_text``), following review v0.2 R-02.
"""
from __future__ import annotations

import bisect
import ctypes
import functools
import math
import re
import statistics
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from pubify import __version__, progress
from pubify.geometry import bbox_to_canonical, canonical_size, crop_box, media_box, user_to_canonical
from pubify.preflight import sha256_file

ENGINE = "native"

_MONO_NAME = re.compile(
    r"courier|mono|consol|menlo|inconsolata|cod(?:e|ing)|typewriter|lucida ?console|andale|cousine|d2 ?coding|osaka.?mono"
    r"|sarasa|[-_ ]fixed|mplus-?[12]mn?(?![a-z])",  # M+ 1m / 1mn / 2m (Pro Git's code face)
    re.IGNORECASE,
)
_BOLD_NAME = re.compile(r"bold|black|heavy|[-_]hv|[-_][a-z]?bd\b|demi|semibold", re.IGNORECASE)
_CIRCLED = re.compile(r"[①-⑳❶-❿➀-➓⓫-⓴]")
_LINE_NO = re.compile(r"^(\d{1,4})[:.]?$")
_CAPTION = re.compile(
    r"^\s*\[?(図|表|リスト|コード|그림|표|코드|예제|리스트|Figure|Fig\.|Table|Listing)\s*[0-9０-９]+([.\-‐_][0-9０-９]+)*",
)
# a sentence about a figure, not its caption: a particle right after the number
# ("그림 9-3은 …을 보여줍니다", "図1-1は")
_CAPTION_IN_TEXT = re.compile(r"[은는이가을를에의와과도로]|[はがをにのでとも]")
# an unnumbered Korean caption in a bold face ("그림 깃허브 메뉴", "표 평가 지표")
_CAPTION_UNNUMBERED = re.compile(r"^\s*(그림|표)\s+[^\s0-9０-９]")
_BULLET = re.compile(r"^\s*[・•●○◆◇■□▪‣\-–￭∙·]\s*")
# Enumerated items ("① ...", "❶ ..."): each starts a new paragraph (F-21)
_SENTENCE_END = re.compile(r"[.!?。！？:：」』)）\"”’]\s*(\d{1,3}\)?)?\s*$")  # a footnote number may follow (F-30)
# A full stop (not a closing bracket, which also ends "(Load Shedding)" mid-sentence)
_FULL_STOP = re.compile(r"[.!?。！？][\"”’」』)）]?\s*(\d{1,3})?\s*$")
BREAK_HYPHEN = "­"  # stands for a hyphen at a line break until cleanup decides on it
BREAK_HYPHEN_END = re.compile(r"[A-Za-z]-$")
# How a code block is set on the page is written twice: as values in the block's
# ``layout`` (what the rules after reading use: ``listing_ruled``, ``listing_box``,
# ``open_box``) and as lines of its normalization log (for a person who reads it). The
# wording of the log decides nothing (ADR-118).
LISTING_RULE = 16.0  # pt between a listing and the rule that opens or closes it
LISTING_RULED = {"over": "rule over the listing", "under": "rule under the listing"}
# a listing set in a drawn box (a tint or a border), with the room the box leaves over
# its first line and under its last, in points (ADR-115)
LISTING_BOXED = "listing in a box"


def listing_ruled(block: dict, side: str) -> bool:
    """Is there a rule right over (or under) the code block?"""
    return bool((block["content"].get("layout") or {}).get(f"rule_{side}"))


def listing_box(block: dict) -> tuple[float, float] | None:
    """The room over and under a code block in its box, or None for one not in a box."""
    box = (block["content"].get("layout") or {}).get("box")
    return (box["over"], box["under"]) if box else None


def open_box(block: dict, side: str) -> bool:
    """Is the block a command box cut by the page end on that side ("bottom": it runs on
    past the page end, "top": it continues from the previous page; ADR-071)?"""
    return side in ((block["content"].get("layout") or {}).get("open") or ())


def _code_layout(rg) -> dict:
    """How a code block is set, as values the rules after reading can use (not as text
    of the log). The type size of its first line beside the lines under it: a badge
    over a listing is set in another size than the code, a first line of code is not
    (ADR-117). The rules right over and under it, the room its drawn box leaves, and
    the side on which the page end cut a command box (ADR-118)."""
    out: dict = {}
    if len(rg.lines) >= 2:
        rest = statistics.median(ln.size for ln in rg.lines[1:])
        if rest > 0:
            out["first_line_size"] = round(rg.lines[0].size / rest, 3)
    for side in rg.extra.get("ruled", ()):
        out[f"rule_{side}"] = True
    if rg.extra.get("boxed"):
        out["box"] = {"over": round(rg.extra["boxed"][0], 1), "under": round(rg.extra["boxed"][1], 1)}
    if rg.extra.get("open"):
        out["open"] = [rg.extra["open"]]
    return {"layout": out} if out else {}


OPEN_BOX = {"bottom": "command box runs on past the page end", "top": "command box continues from the previous page"}
_NOTE_REF_KINDS = ("paragraph", "list", "heading", "callout", "reference", "caption")  # text that may carry a footnote reference
NOTE_SYMBOLS = "◆◇*†‡※"  # a reference printed as a mark, not a number ("빙정석◆", "철반석◆◆"; ADR-082)
_FOOTNOTE_START = re.compile(r"^\s*(\d{1,3}\)\s*\S|\d{1,3}\.?\s+\S|[*†‡]\s*\S)")
_SECTION_HEAD = re.compile(r"^\d{1,2}(\.\d{1,2}){1,3}[\s　]+\S")
_STATEMENT_END = re.compile(r"(。|다\.)\s*$")
# Korean "제4장 ..." needs a break after 장, or "제4장에서 ..." (a sentence) would match
_CHAPTER_TITLE = re.compile(r"^\s*(第\s*\d+\s*[章部]|Chapter\s*\d+|Part\s*\d+|제?\s*\d+\s*[장부](?=[\s:.|]))\s*\S", re.I)
_FOLIO_ONLY = re.compile(r"^\s*(\d+|[ivxlcdm]+|chapter\s*\d+|part\s*\d+)\s*$", re.I)
_ENUM = re.compile(r"^\s*[①-⑳❶-❿➀-➓]\s*\S")


@dataclass
class Char:
    ch: str
    box: tuple[float, float, float, float]  # user space l, b, r, t
    ox: float
    oy: float
    size: float
    font: str
    fixed: bool
    space_before: bool = False  # the text layer had a space (or a generated space) before this glyph
    rotated: bool = False  # set at an angle (a vertical side tab)


@dataclass
class Line:
    chars: list[Char]
    raw: str  # text-layer string incl. spaces

    @property
    def text(self) -> str:
        return self.raw.strip()

    @property
    def box(self) -> tuple[float, float, float, float]:
        return (min(c.box[0] for c in self.chars), min(c.box[1] for c in self.chars), max(c.box[2] for c in self.chars), max(c.box[3] for c in self.chars))

    @property
    def x0(self) -> float:
        return min(c.ox for c in self.chars)

    @functools.cached_property
    def _main(self) -> list[Char]:
        """The line's own characters: a small raised gloss or footnote number set in it
        does not move its baseline ("신인성^Dependability⁵" sits on the body baseline,
        though most of its characters are the gloss's)."""
        sizes = sorted(c.size for c in self.chars)
        ref = sizes[int(0.8 * (len(sizes) - 1))]
        base = statistics.median(c.oy for c in self.chars if c.size >= 0.8 * ref)
        main = [c for c in self.chars if not (c.size < 0.8 * ref and c.oy - base > 0.2 * ref and c.ch.isalnum())]
        # a large section number beside its title ("1.1" over "유니티로") is not the text
        return main if any(c.ch.isalpha() for c in main) else self.chars

    @property
    def baseline(self) -> float:
        return statistics.median(c.oy for c in self._main)

    @property
    def size(self) -> float:
        return statistics.median(c.size for c in self.chars) or 10.0


@dataclass
class Region:
    kind: str
    box: tuple[float, float, float, float]
    lines: list[Line] = field(default_factory=list)
    extra: dict = field(default_factory=dict)


def _wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


# --------------------------------------------------------------------------- chars


def _font_info(textpage, i: int) -> tuple[str, bool]:
    flags = ctypes.c_int(0)
    n = pdfium_c.FPDFText_GetFontInfo(textpage, i, None, 0, ctypes.byref(flags))
    name = ""
    if n > 0:
        buf = ctypes.create_string_buffer(n)
        pdfium_c.FPDFText_GetFontInfo(textpage, i, buf, n, ctypes.byref(flags))
        name = buf.value.decode("utf-8", errors="replace")
    name = re.sub(r"^[A-Z]{6}\+", "", name)
    return name, bool(flags.value & 1)


def _decode_char(raw, i: int, n: int) -> tuple[str, bool]:
    """Return (character, consumed_next_index).

    pdfium reports characters outside the BMP as two UTF-16 code units at
    consecutive indices; they are combined here. A lone surrogate becomes U+FFFD.
    """
    u = pdfium_c.FPDFText_GetUnicode(raw, i)
    if 0xD800 <= u <= 0xDBFF and i + 1 < n:
        lo = pdfium_c.FPDFText_GetUnicode(raw, i + 1)
        if 0xDC00 <= lo <= 0xDFFF:
            return chr(0x10000 + ((u - 0xD800) << 10) + (lo - 0xDC00)), True
    if 0xD800 <= u <= 0xDFFF:
        return chr(0xFFFD), False
    if u == 0x02:  # pdfium's mark for a hyphen at the end of a line (F-29)
        return "-", False
    if (u < 0x20 and u not in (0x09, 0x0A, 0x0D)) or u in (0xFFFE, 0xFFFF):
        # Control characters cannot appear in XML (EPUB XHTML); some text layers map
        # glyphs to them. They are reported like other unmappable glyphs.
        return chr(0xFFFD), False
    return chr(u), False


# Font Awesome admonition icons (AsciiDoc NOTE, TIP, WARNING, IMPORTANT, CAUTION; Pro Git)
_ICON_FONT = re.compile(r"fontawesome|font ?awesome", re.IGNORECASE)
_ICON_GLYPHS = {"\uf05a": "\u2139", "\uf0eb": "\U0001f4a1", "\uf071": "\u26a0", "\uf06a": "\u2757", "\uf06d": "\U0001f525"}


UNREADABLE_SHARE, UNREADABLE_HARD, UNREADABLE_MIN = 0.4, 0.05, 40


def _unreadable_layer(lines: list[Line]) -> bool:
    """Whether the text layer of a page cannot be read back: its font maps glyphs to
    characters that are not the printed ones (ADR-088). Such text is partly unmapped
    (U+FFFD, private-use slots) and partly letters of scripts the book is not in (rare
    Han of Extension A, Indic and other letters). A page counts when those are 40% or
    more of its characters and the unmapped ones alone 5% or more, so a book that is in
    one of those scripts does not."""
    chars = [c.ch for ln in lines for c in ln.chars if not c.ch.isspace()]
    if len(chars) < UNREADABLE_MIN:
        return False
    hard = sum(1 for ch in chars if ch == "�" or unicodedata.category(ch) == "Co")
    odd = sum(1 for ch in chars if 0x0500 <= ord(ch) <= 0x1FFF or 0xA000 <= ord(ch) <= 0xABFF or 0x3400 <= ord(ch) <= 0x4DBF)
    return hard >= UNREADABLE_HARD * len(chars) and hard + odd >= UNREADABLE_SHARE * len(chars)


def _page_lines(textpage) -> list[Line]:
    raw = textpage.raw
    n = textpage.count_chars()
    lines: list[Line] = []
    cur: list[Char] = []
    cur_raw: list[str] = []
    font_cache: dict[int, tuple[str, bool]] = {}

    def flush():
        if cur:
            lines.append(Line(list(cur), "".join(cur_raw)))
        cur.clear()
        cur_raw.clear()

    l, b, r, t = (ctypes.c_double() for _ in range(4))
    x, y = ctypes.c_double(), ctypes.c_double()
    loose = pdfium_c.FS_RECTF()
    skip_next = False
    pending_space = False
    for i in range(n):
        if skip_next:
            skip_next = False
            continue
        ch, skip_next = _decode_char(raw, i, n)
        generated = pdfium_c.FPDFText_IsGenerated(raw, i) == 1
        if ch in "\r\n":
            flush()
            continue
        if ch.isspace() or generated or ch == "￾":
            if cur:
                cur_raw.append(" " if ch in " 　\t" or generated else ch)
            pending_space = True
            continue
        pdfium_c.FPDFText_GetCharBox(raw, i, l, r, b, t)
        if ch.isdigit() and abs(r.value - l.value) <= 0.3 and abs(t.value - b.value) <= 0.3:
            # a digit with no extent is not printed: the hidden running number of a note
            # whose reference is printed as a mark ("빙정석◆" + "13" at size 0; ADR-082)
            continue
        pdfium_c.FPDFText_GetCharOrigin(raw, i, x, y)
        # FPDFText_GetFontSize returns the nominal size, which is 1.0 when the text
        # matrix carries the scale; the loose box height is the rendered size.
        pdfium_c.FPDFText_GetLooseCharBox(raw, i, ctypes.byref(loose))
        size = abs(loose.top - loose.bottom) or pdfium_c.FPDFText_GetFontSize(raw, i)
        obj = pdfium_c.FPDFText_GetTextObject(raw, i)
        key = ctypes.cast(obj, ctypes.c_void_p).value or 0
        if key not in font_cache:
            font_cache[key] = _font_info(raw, i)
        font, fixed = font_cache[key]
        if ch in _ICON_GLYPHS and _ICON_FONT.search(font or ""):
            ch = _ICON_GLYPHS[ch]  # an admonition icon in a private-use slot: its Unicode symbol
        angle = pdfium_c.FPDFText_GetCharAngle(raw, i)
        rotated = angle > 0 and min(angle % math.pi, math.pi - angle % math.pi) > 0.2
        c = Char(ch, (l.value, b.value, r.value, t.value), x.value, y.value, size, font, fixed, pending_space, rotated)
        pending_space = False
        if cur and abs(c.oy - cur[-1].oy) > 0.6 * max(c.size, cur[-1].size, 1.0):
            flush()
        cur.append(c)
        cur_raw.append(ch)
    flush()
    lines = _rejoin_raised_marks(lines)
    _mark_fixed_by_width(lines)
    return lines


def _superscript(c: Char, base: float, big: float) -> bool:
    """A character set above the body baseline as a superscript: small and raised, or
    raised well clear of the line though the text layer gives it a size near the body's
    (Re:VIEW books: "Nuxt.js²" at 18 pt over 19.2 pt text, 6.7 pt up)."""
    rise = c.oy - base
    return 0 < rise <= 0.6 * big and ((c.size < 0.8 * big and rise > 0.2 * big) or rise > 0.3 * big)


def _rejoin_raised_marks(lines: list[Line]) -> list[Line]:
    """A footnote number raised after a word can come out of the text layer split from
    the line it sits in: as a line of its own ("『Introducing Go』" / "2" / "나 앨런
    도노반…", KO-GO 57쪽), ending a short piece ("명5" / "하지만 클라우드…", KO-GO 232쪽,
    where two characters cannot even give the piece its baseline), or starting the next
    piece ("Nuxt.js" / "2を使用しま", JA-LARAVEL 20쪽). The next stage would end a paragraph
    there and miss the reference. Pieces that meet at raised digits, side by side on
    one body baseline, are one line again."""
    def body_base(ln: Line) -> float:
        big = max(c.size for c in ln.chars)
        return statistics.median(c.oy for c in ln.chars if c.size >= 0.8 * big)

    def big(ln: Line) -> float:
        return max(c.size for c in ln.chars)

    def ends_raised(ln: Line) -> bool:
        tail = [c for c in ln.chars if not c.ch.isspace()][-3:]
        k = next((j for j in range(len(tail)) if all(c.ch.isdigit() for c in tail[j:])), None)
        return (k is not None and len(tail[k:]) < len(ln.chars)
                and all(_superscript(c, body_base(ln), big(ln)) for c in tail[k:]))

    def starts_raised(ln: Line, prev: Line) -> bool:
        head = [c for c in ln.chars if not c.ch.isspace()][:3]
        n = next((j for j in range(len(head), 0, -1) if all(c.ch.isdigit() for c in head[:j])), 0)
        # a reference mark ("◆", "◆◆") starting the piece is small as well as raised (ADR-082)
        n = n or next((j for j in range(len(head), 0, -1)
                       if all(c.ch in NOTE_SYMBOLS and c.size < 0.8 * big(prev) for c in head[:j])), 0)
        return 0 < n < len(ln.chars) and all(_superscript(c, body_base(prev), big(prev)) for c in head[:n])

    out: list[Line] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        prev = out[-1] if out else None
        if (prev is not None and 1 <= len(ln.chars) <= 3 and all(c.ch.isdigit() for c in ln.chars)
                and all(_superscript(c, body_base(prev), big(prev)) for c in ln.chars)
                and -1 <= ln.box[0] - prev.box[2] <= prev.size):  # past a full-width "。" too
            out[-1] = prev = Line(prev.chars + ln.chars, prev.raw.rstrip() + ln.raw.strip())
            i += 1
            ln = lines[i] if i < len(lines) else None
        if (prev is not None and ln is not None and (ends_raised(prev) or starts_raised(ln, prev))
                and abs(body_base(ln) - body_base(prev)) <= 0.2 * prev.size
                and -1 <= ln.box[0] - prev.box[2] <= big(prev)):
            gap = " " if ln.chars[0].space_before and not ln.raw.startswith(" ") else ""
            out[-1] = Line(prev.chars + ln.chars, prev.raw.rstrip("\r\n") + gap + ln.raw)
        elif ln is not None:
            out.append(ln)
        i += 1
    return out


# ----------------------------------------------------------------------- monospace


def _advances(line: Line) -> list[float]:
    out = []
    for a, b_ in zip(line.chars, line.chars[1:]):
        if a.ch.isascii() and b_.ch.isascii() and b_.ox > a.ox:
            out.append(b_.ox - a.ox)
    return out


_NARROW = set("iljtfrI")


def _mark_fixed_by_width(lines: list[Line]) -> None:
    """A font whose letters all advance the same width is monospace, whatever its name
    or flags say (ADR-061: NanumGothicCoding has neither). Per font on the page, the
    advances of touching ASCII letters (no space between, same line) are measured
    within their line: narrow letters ("i", "l", "t") step as far as the others ("e",
    "m") only in a monospace face. Each line's steps are taken relative to that line's
    median step, as a book may squeeze some lines of a listing (BK-B: 0.46 and 0.5 of
    the size on one page). Tabular digits alone prove nothing, so the sample must hold
    narrow letters and other letters, three of each. The page's glyphs in such a font
    are marked fixed."""
    steps: dict[str, list[tuple[str, float]]] = {}
    for ln in lines:
        per_font: dict[str, list[tuple[str, float]]] = {}
        for a, b_ in zip(ln.chars, ln.chars[1:]):
            if (a.font and a.font == b_.font and not a.fixed and a.ch.isascii() and b_.ch.isascii()
                    and a.ch.isprintable() and not a.ch.isspace() and not b_.ch.isspace()
                    and not b_.space_before and b_.ox > a.ox):
                per_font.setdefault(a.font, []).append((a.ch, b_.ox - a.ox))
        for font, sample in per_font.items():
            if len(sample) < 4:
                continue  # a word or two: its own median would make it look even
            mid = statistics.median(w for _, w in sample)
            steps.setdefault(font, []).extend((ch, w / mid) for ch, w in sample)
    fixed = set()
    for font, sample in steps.items():
        narrow = [w for ch, w in sample if ch in _NARROW]
        wide = [w for ch, w in sample if ch.isalpha() and ch not in _NARROW]
        if len(sample) < 8 or len(narrow) < 3 or len(wide) < 3:  # one "ISBN" set at an even pitch proves nothing
            continue
        ws = sorted(w for _, w in sample)
        if ws[-1 - len(ws) // 10] - ws[len(ws) // 10] <= 0.06 and abs(statistics.median(narrow) - statistics.median(wide)) <= 0.06:
            fixed.add(font)
    if fixed:
        for ln in lines:
            for c in ln.chars:
                if c.font in fixed:
                    c.fixed = True


def _code_like_font(line: Line) -> bool:
    """Lines with named fonts may join code only if they are mostly in a monospace font."""
    if not all(c.font for c in line.chars):
        return True  # unnamed (Type3) fonts: geometry decides
    mono = sum(1 for c in line.chars if c.fixed or _MONO_NAME.search(c.font))
    return mono >= 0.5 * len(line.chars)


def _grid_unit(adv: list[float]) -> float | None:
    """Cell width from glyph-origin advances.

    Text layers often omit space glyphs, so consecutive glyphs are 1, 2, 3...
    cells apart; the median would mix those. The unit is the median of the
    smallest cluster of advances instead.

    Some coding faces set a few glyphs narrower than the cell ("<", "," and ">" at 3/4
    of it, ADR-066): their small cluster divides nothing else. The unit is the smallest
    cluster that at least half of the advances are whole multiples of (within 6 % of a
    cell, as monospace advances are; a proportional face keeps the smallest cluster).
    """
    adv = sorted(a for a in adv if a > 0)
    if not adv:
        return None
    clusters, k = [], 0
    while k < len(adv):
        j = k
        while j < len(adv) and adv[j] <= 1.3 * adv[k]:
            j += 1
        clusters.append(adv[k:j])
        k = j
    for cl in clusters:
        u = statistics.median(cl)
        if sum(1 for a in adv if round(a / u) >= 1 and abs(a / u - round(a / u)) <= 0.06) >= 0.5 * len(adv):
            # one advance alone does not show the cell ("6 -> 2": 2, 1, 2 cells)
            return u if len(cl) >= 2 else None
    return statistics.median(clusters[0]) if len(clusters[0]) >= 2 else None


def _cell_width(line: Line) -> float | None:
    adv = _advances(line)
    if len(adv) < 3:
        return None
    return _grid_unit(adv)


def _is_mono(line: Line) -> bool:
    named_mono = sum(1 for c in line.chars if c.fixed or (c.font and _MONO_NAME.search(c.font)))
    if named_mono >= 0.8 * len(line.chars):
        return True
    if all(c.font for c in line.chars):
        return False  # every glyph has a named font: trust the names (inline code in prose stays prose)
    # Fall back to glyph geometry (Type3 fonts have no name; some books set code in
    # fonts whose name or flags do not say monospace). A line mostly of full-width
    # letters is no evidence: Japanese fonts set kana, kanji and their half-width Latin
    # on a grid too ("このPodではS3のAPIが実行できます。", ADR-072). A comment of a listing
    # ("# 通信経路の設定", "18: # ひとつ以上の…") keeps the evidence of its grid.
    ink = [c for c in line.chars if not c.ch.isspace()]
    if (sum(1 for c in ink if unicodedata.east_asian_width(c.ch) in ("W", "F")) > 0.5 * len(ink)
            and not re.match(r"\s*(\d+[:.]?\s*)?(#|//|/\*|--|;|\*)", line.text)):
        return False
    adv = _advances(line)
    if len(adv) < 5:
        return False
    cw = _grid_unit(adv)
    if not cw:
        return False
    on_grid = sum(1 for a in adv if abs(a / cw - round(a / cw)) < 0.06 and round(a / cw) >= 1)
    narrow = sum(1 for c in line.chars if c.ch in "iIl.,:;'|!")
    return on_grid / len(adv) >= 0.9 and (narrow > 0 or len(adv) >= 12)


# --------------------------------------------------------------------------- code


def _cell_end(c: Char, cw: float) -> float:
    """Where the cell of a glyph of a listing ends. A full-width glyph fills two cells
    whatever its ink box ("く" is narrow)."""
    if c.ch.isascii():
        return c.ox + cw
    return max(c.box[2], c.ox + 2 * cw) if _wide(c.ch) else max(c.box[2], c.ox + 0.9 * cw)


def _reconstruct_code(lines: list[Line], log: list[dict], annotations: list[dict], cw_hint: float | None = None,
                     highlight: set[int] | None = None) -> tuple[str, list[int], int]:
    cws = [w for w in (_cell_width(ln) for ln in lines) if w]
    if len(cws) >= 2 or (cws and not cw_hint):
        cw = statistics.median(cws)
    elif _grid_unit([a for ln in lines for a in _advances(ln)]):
        # Short lines: pool the advances of the whole block.
        cw = _grid_unit([a for ln in lines for a in _advances(ln)])
        log.append({"op": "other", "detail": f"cell width {cw:.2f}pt from advances pooled over the block", "line": None})
    elif cw_hint:
        cw = cw_hint
        log.append({"op": "other", "detail": f"cell width {cw_hint:.2f}pt borrowed from other code on the page", "line": None})
    else:
        cw = statistics.median(ln.size for ln in lines) * 0.6
        log.append({"op": "other", "detail": "cell width guessed as 0.6 x font size", "line": None})

    # Line numbers: a leading pure-number token on most lines, increasing.
    rows: list[list[Char]] = [list(ln.chars) for ln in lines]
    numbered = []
    for row in rows:
        tok = ""
        for k, c in enumerate(row):
            # the number ends at a space: code that begins with a digit is not part of it
            if (c.ch.isdigit() or c.ch in ":.") and not (tok and (c.space_before or c.ox - row[k - 1].ox > 1.5 * cw)):
                tok += c.ch
            else:
                break
        numbered.append(tok if _LINE_NO.match(tok) else None)
    nums = [int(re.sub(r"\D", "", t)) for t in numbered if t]
    steps_ok = all(b_ - a == 1 for a, b_ in zip(nums, nums[1:]))
    separated = all(t.endswith((":", ".")) for t in numbered if t)
    gutter_left = None
    stretched: dict[int, float] = {}  # row -> the width of one space on it
    ends: dict[int, float] = {}  # row -> where the last glyph of its number begins
    # Rows that go on from a line too long for the measure have no number. Such a row
    # starts under the numbers (line numbers are the leftmost thing of a listing, give
    # or take a digit: the keys of a map are not), after a long row that runs to the right edge. It is not
    # counted among the rows that should have a number.
    # (two numbers are too few to tell line numbers from a numbered menu)
    cont: set[int] = set()  # rows that go on with the numbered line above them
    if len(nums) >= 3 and steps_ok and separated:
        under = statistics.median(row[len(tok) - 1].ox for row, tok in zip(rows, numbered) if tok) + cw
        lo = min(row[0].ox for row, tok in zip(rows, numbered) if tok)
        edge = max(row[-1].box[2] for row in rows if row) - 8 * cw
        cont = {idx for idx, row in enumerate(rows) if row and not numbered[idx] and lo - 1.5 * cw <= row[0].ox < under
                and (idx == 0 or (rows[idx - 1] and rows[idx - 1][-1].box[2] >= edge and rows[idx - 1][-1].box[2] - lo >= 30 * cw))}
    if not (len(nums) >= max(2, int(0.6 * (len(rows) - len(cont)))) and steps_ok and separated):
        cont = set()
    if len(nums) >= max(2, int(0.6 * (len(rows) - len(cont)))) and steps_ok and separated:
        for idx, tok in enumerate(numbered):
            if tok:
                ends[idx] = rows[idx][len(tok) - 1].ox
                rows[idx] = rows[idx][len(tok):]
                annotations.append({"kind": "line_number", "text": tok, "line": idx})
        usual = statistics.median(ends.values())
        # The row before one that goes on may be set to both margins: its number and
        # its words are then spread, by the same amount for each space. (So is the last
        # row, when the page ends inside its line.)
        far = max(row[-1].box[2] for row in rows if row) if any(rows) else 0.0
        for idx in sorted({i - 1 for i in cont if i} | {len(rows) - 1}):
            row = rows[idx]
            gaps = [g for g in (b_.ox - _cell_end(a, cw) for a, b_ in zip(row, row[1:])) if g > 0.5 * cw]
            wide = bool(gaps) and min(gaps) > 1.3 * cw  # between words: the indentation says nothing
            moved = ends.get(idx, usual) - usual > 1.5 * cw
            full = bool(row) and row[-1].box[2] >= far - 0.5 * cw  # runs to the right edge
            if (wide or moved) if idx + 1 in cont else ((moved and (wide or not gaps)) or (wide and full)):
                if idx in ends and row and row[0].ox - ends[idx] - cw > 0.5 * cw:
                    gaps.append(row[0].ox - ends[idx] - cw)
                stretched[idx] = min(gaps) if gaps else cw
        # code begins one cell after the separator ("NN: code")
        gutter_left = max(e for idx, e in ends.items() if idx not in stretched or len(stretched) == len(ends)) + 2 * cw
        log.append({"op": "line_number_removed", "detail": f"{len(nums)} leading line numbers", "line": None})
        if cont:
            log.append({"op": "other", "detail": f"{len(cont)} rows joined to the numbered line they go on from", "line": None})

    marks: dict[int, list[str]] = {}  # row -> its callout marks
    for idx, row in enumerate(rows):
        kept = []
        for c in row:
            if _CIRCLED.match(c.ch):
                marks.setdefault(idx, []).append(c.ch)
                log.append({"op": "callout_removed", "detail": f"U+{ord(c.ch):04X}", "line": idx})
            else:
                kept.append(c)
        rows[idx] = kept
    # A plain number at the end of a line, in a face no other glyph of the listing is
    # set in and at least two cells clear of the code: a callout drawn as a digit over
    # a disc. It is a mark of its line, not code padded out to its column (ADR-125).
    tails: dict[int, list[Char]] = {}
    for idx, row in enumerate(rows):
        k = len(row)
        while k > 0 and len(row) - k < 2 and row[k - 1].ch.isdigit() and row[k - 1].font == row[-1].font:
            k -= 1
        tail = row[k:]
        if not tail or (k and (row[k - 1].font == tail[0].font or tail[0].box[0] - row[k - 1].box[2] < 2 * cw)):
            continue
        tails[idx] = tail
    mark_fonts = {c.font for tail in tails.values() for c in tail}
    code_fonts = {c.font for idx, row in enumerate(rows) for c in row[:len(row) - len(tails.get(idx, ()))]}
    # (a single line with a number after it is a term and its page, not a marked listing)
    if len(rows) > 1 and mark_fonts and code_fonts and not (mark_fonts & code_fonts):
        for idx, tail in tails.items():
            marks.setdefault(idx, []).append("".join(c.ch for c in tail))
            log.append({"op": "callout_removed", "detail": "number in a face of its own at the end of the line", "line": idx})
            rows[idx] = rows[idx][:len(rows[idx]) - len(tail)]
    # A mark set a little above or below its line's baseline was read as a line of its
    # own: it belongs to the code line beside it, and is not an empty line (ADR-110).
    near = 0.7 * statistics.median(ln.size for ln in lines)
    alone = set()
    for idx in sorted(marks):
        if rows[idx]:
            continue
        beside = [j for j in (idx - 1, idx + 1) if 0 <= j < len(rows) and rows[j] and abs(lines[j].baseline - lines[idx].baseline) <= near]
        if beside:
            j = min(beside, key=lambda j: abs(lines[j].baseline - lines[idx].baseline))
            marks[j] = (marks.get(j, []) + marks[idx]) if j < idx else (marks[idx] + marks.get(j, []))
            alone.add(idx)
    if alone:
        keep = [i for i in range(len(rows)) if i not in alone]
        marks = {keep.index(i): m for i, m in marks.items() if i not in alone}
        highlight = {keep.index(i) for i in highlight if i in keep} if highlight else highlight
        cont = {keep.index(i) for i in cont if i in keep}
        stretched = {keep.index(i): u for i, u in stretched.items() if i in keep}
        ends = {keep.index(i): e for i, e in ends.items() if i in keep}
        rows, lines = [rows[i] for i in keep], [lines[i] for i in keep]

    nonempty = [r for r in rows if r]
    if not nonempty:
        return "", [], 0
    left = min((r[0].ox for idx, r in enumerate(rows) if r and idx not in cont), default=nonempty[0][0].ox)
    if gutter_left is not None:
        left = min(left, gutter_left)
    # Line pitch = the smallest common baseline gap, so uniformly double-spaced
    # layouts still show their blank lines.
    pitches = [a.baseline - b_.baseline for a, b_ in zip(lines, lines[1:]) if a.baseline - b_.baseline > 0]
    if pitches:
        pmin = min(pitches)
        pitch = statistics.median([p_ for p_ in pitches if p_ <= 1.3 * pmin])
    else:
        pitch = lines[0].size * 1.2

    out_lines: list[str] = []
    off_grid = 0
    above = ""  # the row before, as it was read
    for idx, row in enumerate(rows):
        unit = stretched.get(idx)
        if idx > 0 and idx not in cont:
            gap = lines[idx - 1].baseline - lines[idx].baseline
            extra = int(round(gap / pitch)) - 1 if pitch > 0 else 0
            for _ in range(max(0, min(extra, 3))):
                out_lines.append("")
        if highlight and idx in highlight:
            annotations.append({"kind": "highlight", "text": "", "line": len(out_lines)})  # output line index
        for mark in marks.get(idx, ()):
            annotations.append({"kind": "callout", "text": mark, "line": len(out_lines)})  # output line index
        s: list[str] = []
        prev = None
        for c in row:
            pos = (c.ox - left) / cw
            if c.ch.isascii() and abs(pos - round(pos)) > 0.35 and not unit and idx not in cont:
                # a narrow glyph earlier on the line ("<" in some coding faces, ADR-066)
                # shifts what follows by part of a cell; a glyph that still steps whole
                # cells (or that narrow glyph's 3/4 cell) from its ASCII neighbour is on the grid
                step = (c.ox - prev.ox) / cw if prev is not None and prev.ch.isascii() else None
                if step is None or abs(step - round(step)) > 0.3:
                    off_grid += 1
            if prev is None and unit and idx in ends:
                # one space after the number, then the indentation, all of it spread
                n_sp = max(0, int(round((c.ox - ends[idx] - cw) / unit)) - 1)
            elif prev is None:
                n_sp = 0 if idx in cont else int(round(pos))  # indentation from the block's left edge
            elif unit:
                n_sp = int(round((c.ox - _cell_end(prev, cw)) / unit))
            else:
                # Gap to the previous glyph. Proportional CJK glyphs in comments drift
                # off the grid, so spacing is measured locally, not cumulatively.
                # A full-width glyph fills two cells whatever its ink box ("く" is narrow).
                n_sp = int(round((c.ox - _cell_end(prev, cw)) / cw))
                if n_sp <= 0 and c.space_before:
                    n_sp = 1  # a space the text layer has, narrower than a cell ("# 出", proportional)
            if n_sp > 0:
                s.append(" " * n_sp)
            s.append(c.ch)
            prev = c
        text = "".join(s).rstrip()
        if idx in cont and out_lines:
            # a row is broken at a space when it has one, and inside a word when it is one
            # word; between two full-width glyphs there was no space to break at
            at_space = " " in above.strip() and text and not (_wide(above[-1]) or _wide(text[0]))
            out_lines[-1] += (" " if at_space else "") + text
        else:
            out_lines.append(text)
        above = text
    sig = [len(l_) - len(l_.lstrip(" ")) for l_ in out_lines]
    if sig and any(sig):
        log.append({"op": "indent_from_geometry", "detail": f"cell width {cw:.2f}pt, left {left:.2f}pt", "line": None})
    return "\n".join(out_lines) + "\n", sig, off_grid


# ----------------------------------------------------------------------- objects


# A line that reads as code even without grid evidence: a comment, closing brackets,
# "name = value", a block opener ("resource "a" "b" {", "tags = {").
_CODE_SHAPED = re.compile(r"""^\s*(?:\#|//|/\*|\*/|--\s
                              |[}\])]+[;,)]*\s*(?:\*/)?\s*$
                              |[A-Za-z_][\w.\-\[\]"]*\s*=\s*\S
                              |[A-Za-z_][\w\-]*(?:\s+"[^"]*")*\s*\{\s*$)""", re.VERBOSE)
_CODE_COMMENT = re.compile(r"^\s*(?:#|//|/\*|--\s)")


def _absorb_code_neighbours(regions: list, remaining: list) -> None:
    """Grow code blocks over the lines next to them that are code but were not read as
    such (O-12): comment lines in a proportional or CJK face, short lines without
    enough glyphs to show the grid ("}", "tags = {"), the wrapped tail of a long
    comment at column 0, and the next code block of the same listing.

    A line joins when it is the nearest line above or below (up to a blank line away),
    in the block's size (12 %), on its character grid (whole cells from its left edge;
    a comment line may be up to a third of a cell off, as justified wrapped comments
    are), and reads as code; a short line right under a long comment is its wrapped
    tail."""
    def free(rg):
        return rg.kind == "code" and rg.extra.get("container") is None and rg.lines

    absorbed: set[int] = set()  # lines taken in by this pass
    changed = True
    while changed:
        changed = False
        for rg in [r for r in regions if free(r)]:
            if rg not in regions:
                continue
            rg.lines.sort(key=lambda ln: -ln.baseline)
            cws = [w for w in (_cell_width(x) for x in rg.lines) if w]
            if not cws:
                continue
            cw, left = statistics.median(cws), min(x.x0 for x in rg.lines)
            size = statistics.median(x.size for x in rg.lines)
            others = [r for r in regions if r is not rg and free(r)]
            for above in (True, False):
                edge = rg.lines[0] if above else rg.lines[-1]
                pool = [(ln, None) for ln in remaining] + [(ln, r) for r in others for ln in r.lines]
                near = [(ln, r) for ln, r in pool
                        if 0 < ((ln.baseline - edge.baseline) if above else (edge.baseline - ln.baseline)) <= 4.2 * size]
                if not near:
                    continue
                ln, owner = min(near, key=lambda t: abs(t[0].baseline - edge.baseline))
                if abs(ln.size - size) > 0.12 * size or ln.x0 > rg.box[2] or len(ln.text) > 80 or _CAPTION.match(ln.text):
                    continue
                pos = (ln.x0 - left) / cw
                comment = bool(_CODE_COMMENT.match(ln.text))
                if pos < -4.2 or abs(pos - round(pos)) > (0.35 if comment else 0.15):
                    continue
                gap = abs(ln.baseline - edge.baseline)
                if owner is not None:
                    # the next block of the same listing, reached over lines taken in here;
                    # listings stacked one above the other stay apart
                    if id(edge) not in absorbed:
                        continue
                    take = owner.lines
                elif _CODE_SHAPED.match(ln.text):
                    take = [ln]
                else:
                    # the wrapped tail of a long comment: short, right under it
                    head = edge if not above else next((x for x, _ in pool if 0 < x.baseline - ln.baseline <= 2.4 * size), None)
                    tail_ok = (len(ln.text) <= 10 and gap <= 2.4 * size and head is not None
                               and _CODE_COMMENT.match(head.text) and len(head.text) >= 15)
                    if not tail_ok:
                        continue
                    take = [ln]
                    if above and head in remaining:
                        if abs(head.size - size) > 0.12 * size:
                            continue
                        take = [head, ln]
                for x in take:
                    if owner is None:
                        remaining.remove(x)
                        absorbed.add(id(x))
                    rg.lines.append(x)
                    rg.box = _union(rg.box, x.box)
                if owner is not None:
                    regions.remove(owner)
                rg.lines.sort(key=lambda x_: -x_.baseline)
                changed = True
                break


def _clip(box, crop):
    l, b, r, t = box[:4]
    return (max(l, crop[0]), max(b, crop[1]), min(r, crop[2]), min(t, crop[3])) + tuple(box[4:])


def _path_bounds(obj) -> tuple[float, float, float, float]:
    """PDFium's box for a stroked path can be far too large (a many-segment cylinder
    outline 40pt tall reported 370pt tall); the hull of its points, widened by half
    the stroke, holds all its ink, so the smaller of the two is kept."""
    l, b, r, t = obj.get_bounds()
    if max(r - l, t - b) < 50:
        return l, b, r, t
    fill, stroke = ctypes.c_int(0), ctypes.c_int(0)
    pdfium_c.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(fill), ctypes.byref(stroke))
    n = pdfium_c.FPDFPath_CountSegments(obj.raw)
    if not stroke.value or n <= 0:
        return l, b, r, t
    m = obj.get_matrix()
    xs, ys = [], []
    x, y = ctypes.c_float(), ctypes.c_float()
    for i in range(n):
        pdfium_c.FPDFPathSegment_GetPoint(pdfium_c.FPDFPath_GetPathSegment(obj.raw, i), ctypes.byref(x), ctypes.byref(y))
        xs.append(m.a * x.value + m.c * y.value + m.e)
        ys.append(m.b * x.value + m.d * y.value + m.f)
    width = ctypes.c_float(0)
    pdfium_c.FPDFPageObj_GetStrokeWidth(obj.raw, ctypes.byref(width))
    pad = width.value * max(abs(m.a) + abs(m.c), abs(m.b) + abs(m.d)) / 2
    return max(l, min(xs) - pad), max(b, min(ys) - pad), min(r, max(xs) + pad), min(t, max(ys) + pad)


def _page_paths(page) -> tuple[list[tuple], list[tuple], list[tuple], list[tuple]]:
    """Return (h_lines, v_lines, other_path_boxes, rects) in user space.

    ``rects`` are 4/5-segment rectangles as (l, b, r, t, filled, stroked); the
    caller decides whether each is a code container, table border or figure part.
    """
    h, v, other, rects = [], [], [], []
    crop = crop_box(page)
    for obj in page.get_objects(max_depth=3):
        if obj.type != pdfium_c.FPDF_PAGEOBJ_PATH:
            continue
        l, b, r, t = _clip(_path_bounds(obj), crop)
        if r <= l or t <= b:
            continue  # entirely outside the visible page
        w, ht = r - l, t - b
        if ht <= 2.5 and w >= 12:
            h.append((l, b, r, t))
        elif w <= 2.5 and ht >= 6:
            v.append((l, b, r, t))
        else:
            fill = ctypes.c_int(0)
            stroke = ctypes.c_int(0)
            pdfium_c.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(fill), ctypes.byref(stroke))
            segs = pdfium_c.FPDFPath_CountSegments(obj.raw)
            if segs in (4, 5) and (stroke.value or fill.value):
                rects.append((l, b, r, t, bool(fill.value), bool(stroke.value)))
            else:
                other.append((l, b, r, t, bool(fill.value)))
    return h, v, other, rects


PLACED_PARTS, PLACED_MAX_SHARE = 3, 0.6


def _placed_drawings(page, page_area: float) -> list[tuple[float, float, float, float]]:
    """Drawings the book placed as one object: a form on the page that holds several
    paths or pictures and no text (an illustration made in another program). Its parts
    need not touch (ovals, arrows and boxes of a flow diagram), so clustering by
    distance cuts it into pieces; the form says where the whole drawing is.
    A form that holds text or covers most of the page is a layer of the page itself."""
    out = []
    crop = crop_box(page)
    for obj in page.get_objects(max_depth=1):
        if obj.type != pdfium_c.FPDF_PAGEOBJ_FORM:
            continue
        kinds: list[int] = []
        todo, depth = [obj.raw], 0
        while todo and depth < 4 and len(kinds) < 2000:  # a form is often wrapped in another
            nxt = []
            for form in todo:
                for i in range(min(pdfium_c.FPDFFormObj_CountObjects(form), 2000)):
                    child = pdfium_c.FPDFFormObj_GetObject(form, i)
                    kind = pdfium_c.FPDFPageObj_GetType(child)
                    if kind == pdfium_c.FPDF_PAGEOBJ_FORM:
                        nxt.append(child)
                    else:
                        kinds.append(kind)
            todo, depth = nxt, depth + 1
        drawn = sum(k != pdfium_c.FPDF_PAGEOBJ_TEXT for k in kinds)
        if drawn < PLACED_PARTS or drawn < len(kinds):
            continue
        l, b, r, t = _clip(obj.get_bounds(), crop)
        if r - l < 20 or t - b < 20 or (r - l) * (t - b) > PLACED_MAX_SHARE * page_area:
            continue
        out.append((l, b, r, t))
    return out


def _has_visible_text(page) -> bool:
    for obj in page.get_objects(max_depth=3):
        if (obj.type == pdfium_c.FPDF_PAGEOBJ_TEXT
                and pdfium_c.FPDFTextObj_GetTextRenderMode(obj.raw) != pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE):
            return True
    return False


def _plain_picture(page, box, max_spread: float = 15.0) -> bool:
    """Whether the large raster images in box are plain: a paper texture or a flat colour
    (luminance spread 1-6 on a 32x32 thumbnail), not a photo (about 50)."""
    import statistics as _st

    crop = crop_box(page)
    seen = False
    for obj in page.get_objects(max_depth=3):
        if obj.type != pdfium_c.FPDF_PAGEOBJ_IMAGE:
            continue
        l, b, r, t = _clip(obj.get_bounds(), crop)
        if r <= l or t <= b or not _overlaps_much((l, b, r, t), box, share=0.5):
            continue
        try:
            thumb = obj.get_bitmap(render=False).to_pil().convert("L").resize((32, 32))
        except Exception:  # noqa: BLE001 - an image pdfium cannot decode is not known to be plain
            return False
        px = list(thumb.tobytes())
        if _st.pstdev(px) > max_spread:
            return False
        seen = True
    return seen


def _join_tiles(boxes: list[tuple], page_area: float) -> list[tuple]:
    """Images stacked edge to edge with the same left and right edges, together half the
    page or more, are one picture cut into bands: a page background set as nine strips
    (ADR-068) is then a page-sized picture, which the background rules know."""
    rest = sorted(boxes, key=lambda bx: (round(bx[0]), round(bx[2]), bx[1]))
    out: list[tuple] = []
    joined = False
    while rest:
        run = [rest.pop(0)]
        k = 0
        while k < len(rest):
            o, last = rest[k], run[-1]
            if abs(o[0] - last[0]) <= 1 and abs(o[2] - last[2]) <= 1 and abs(o[1] - last[3]) <= 1:
                run.append(rest.pop(k))
                k = 0
            else:
                k += 1
        u = (min(bx[0] for bx in run), min(bx[1] for bx in run), max(bx[2] for bx in run), max(bx[3] for bx in run))
        if len(run) >= 2 and (u[2] - u[0]) * (u[3] - u[1]) >= 0.5 * page_area:
            out.append(u)
            joined = True
        else:
            out += run
    return out if joined else boxes  # nothing joined: the order of the page stays


def _page_images(page, page_area: float) -> list[tuple]:
    out = []
    crop = crop_box(page)
    for obj in page.get_objects(max_depth=3):
        if obj.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            l, b, r, t = _clip(obj.get_bounds(), crop)
            if r <= l or t <= b:
                continue
            if (r - l) * (t - b) >= 0.015 * page_area:
                out.append((l, b, r, t))
    out = _join_tiles(out, page_area)
    # A photo laid over the bottom of a larger one (a row of step photos over the foot
    # of the dish photo) ends the larger one: it is cut at the top of the photo on it.
    res = []
    for k, a in enumerate(out):
        l, b, r, t = a
        for j, o in enumerate(out):
            if j != k and b < o[3] < t and o[1] <= b + 1 and o[0] < r and o[2] > l and (o[2] - o[0]) < (r - l):
                b = max(b, o[3])
        res.append((l, b, r, t))
    # The small photo's own box may start above its picture (a white margin over the foot
    # of the larger photo): its top is moved below the first white band, so its crop
    # does not show a strip of the photo behind it.
    render = None
    for k, a in enumerate(res):
        l, b, r, t = a
        if not any(j != k and o[1] < t < o[3] and o[0] < r and o[2] > l and (o[2] - o[0]) > (r - l)
                   for j, o in enumerate(out)):
            continue
        if render is None:
            if page.get_rotation():
                break
            render = page.render(scale=2).to_pil().convert("L")
        top_new = _below_white_band(render, crop, (l, b, r, t), scale=2)
        if top_new is not None:
            res[k] = (l, b, r, top_new)
    return res


def _below_white_band(img, crop, box, scale: float, share: float = 0.2):
    """Top (PDF y) under the first all-white band in the top fifth of box, when the band
    has picture above it; None when there is no such band."""
    l, b, r, t = box
    x0, x1 = int((l - crop[0]) * scale) + 1, int((r - crop[0]) * scale) - 1
    y_top = int((crop[3] - t) * scale)
    y_end = y_top + int((t - b) * share * scale)
    if x1 - x0 < 4 or y_top < 0 or y_end > img.height:
        return None
    seen_ink, run = False, 0
    for y in range(y_top, y_end):
        row = img.crop((x0, y, x1, y + 1))
        white = row.getextrema()[0] >= 245
        if not white:
            if run >= 2 and seen_ink:
                return crop[3] - y / scale
            seen_ink, run = True, 0
        else:
            run += 1
    return None


def _drawn_beside(page, box, lines: list, others: list, ref: float) -> bool:
    """Whether something is drawn in a picture's box beside these lines, at their height: the
    lines are a note inside a drawing then, not text set under it. Seen in the page's picture,
    where a caption's ground is one flat colour: a frame's rule or a speck is not a drawing,
    and a title in its own type is no note."""
    if page.get_rotation() or max(ln.size for ln in lines) > 1.02 * ref:
        return False
    crop = crop_box(page)
    size = max(ln.size for ln in lines)
    x0, x1 = min(ln.box[0] for ln in lines), max(ln.box[2] for ln in lines)
    y0, y1 = min(ln.box[1] for ln in lines), max(ln.box[3] for ln in lines)
    # the wider side, clear of the frame and of the lines themselves
    l, r = (x1 + size, box[2] - 4) if box[2] - x1 >= x0 - box[0] else (box[0] + 4, x0 - size)
    if r - l < 4 * size or any(o.box[0] < r and o.box[2] > l and o.box[1] < y1 and o.box[3] > y0
                               for o in others if all(o is not ln for ln in lines)):
        return False  # no room beside them, or text there: no telling
    scale = 2
    img = page.render(scale=scale).to_pil().convert("L")
    part = img.crop((int((l - crop[0]) * scale), int((crop[3] - y1) * scale), int((r - crop[0]) * scale), int((crop[3] - y0) * scale)))
    if part.width < 2 or part.height < 2:
        return False
    tones = part.histogram()
    ground = max(range(256), key=tones.__getitem__)
    return sum(n for v, n in enumerate(tones) if abs(v - ground) >= 40) >= 0.03 * part.width * part.height


SMALL_PICTURE = 0.08  # of the page: an ornament, not an illustration with words on it
DISPLAY_TYPE = 2.0    # times the body size: a title, not a name set large on a drawing


def _union(a, b_):
    return (min(a[0], b_[0]), min(a[1], b_[1]), max(a[2], b_[2]), max(a[3], b_[3]))


def _overlap(a, b_, pad=0.0) -> bool:
    return not (a[2] + pad < b_[0] or b_[2] + pad < a[0] or a[3] + pad < b_[1] or b_[3] + pad < a[1])


def _overlaps_much(a, b_, share=0.2) -> bool:
    """Two pictures overlapping by a fifth of the smaller one: parts of one figure."""
    w = min(a[2], b_[2]) - max(a[0], b_[0])
    h = min(a[3], b_[3]) - max(a[1], b_[1])
    if w <= 0 or h <= 0:
        return False
    return w * h >= share * min((a[2] - a[0]) * (a[3] - a[1]), (b_[2] - b_[0]) * (b_[3] - b_[1]))


def _contains(outer, inner, pad=2.0) -> bool:
    return outer[0] - pad <= inner[0] and outer[1] - pad <= inner[1] and outer[2] + pad >= inner[2] and outer[3] + pad >= inner[3]


_MATH_FONT = re.compile(r"STIX|Symbol|^(?:[A-Z]{6}\+)?CM(?:MI|R|SY|EX|BX|TI)\d|Cambria-?Math|MT-?Extra|Euclid|MathematicalPi", re.IGNORECASE)


def _math_line(ln: Line) -> bool:
    cs = [c for c in ln.chars if not c.ch.isspace()]
    return bool(cs) and sum(1 for c in cs if c.font and _MATH_FONT.search(c.font)) >= 0.8 * len(cs)


_ITALIC_NAME = re.compile(r"italic|oblique|[-_ ]?it$|bolditalic|[a-z]it", re.IGNORECASE)
_FUNCTION_NAMES = re.compile(r"lim|log|ln|sin|cos|tan|exp|max|min|sup|inf|det|mod|d[xyt]")
_OPERATORS = set("=−+×÷→←↔<>≤≥≠≈∫∑∏√′∞∂")


def _italic_formula(ln: Line) -> bool:
    """A formula set in the text face (KO-CALCULUS "f'(a)=lim f(a+h)−f(a)" in Minion italic):
    short, without Hangul or kana, every Latin letter italic but for function names."""
    text = ln.text
    if not text or len(text) > 40 or any(_wide(c.ch) for c in ln.chars):
        return False
    upright = "".join(c.ch if (c.ch.isascii() and c.ch.isalpha() and not _ITALIC_NAME.search(c.font or "")) else " "
                      for c in ln.chars)
    return any(c.ch.isalpha() for c in ln.chars) and all(_FUNCTION_NAMES.fullmatch(w) for w in upright.split())


def _formula_line(ln: Line) -> bool:
    return _math_line(ln) or _italic_formula(ln)


def _display_math(lines: list[Line], shapes: list[tuple], page_area: float) -> list[tuple[tuple, list[Line]]]:
    """Formulas set on their own in math fonts (STIX, Symbol, Computer Modern). Their
    symbols (∏, ×, −) are glyphs without text, so a formula is cut out as a picture.
    The lines of one formula (limits, indices, exponents) are grouped by their extent;
    a formula sharing its band with other text runs inside the text and stays text. The
    small drawing a formula labels (boxes "A1" and "A2" in a row) joins the picture. On
    a page set in a math font (STIX as the body face) nothing is a formula."""
    chars = sum(len(ln.chars) for ln in lines)
    math = [ln for ln in lines if _formula_line(ln)]
    if not math or sum(len(ln.chars) for ln in math) > 0.3 * chars:
        return []
    prose = [ln for ln in lines if not _formula_line(ln)]
    alone = [ln for ln in math if not any(o.box[1] < ln.box[3] and o.box[3] > ln.box[1] for o in prose)]
    groups: list[list] = []
    for ln in sorted(alone, key=lambda ln: -ln.box[3]):
        pad = 0.5 * ln.size
        hit = [g for g in groups if _overlap(g[0], ln.box, pad)]
        box, members = ln.box, [ln]
        for g in hit:
            box, members = _union(box, g[0]), members + g[1]
            groups.remove(g)
        groups.append([box, members])
    out = []
    for box, members in groups:
        if sum(len(ln.text) for ln in members) > 80:
            continue
        if not any(_math_line(ln) for ln in members) and not any(ch in _OPERATORS for ln in members for ch in ln.text):
            continue  # italic text in the text face without an operator is not a formula
        grown = True
        while grown:
            grown = False
            for s in shapes:
                if (s[2] - s[0]) * (s[3] - s[1]) <= 0.02 * page_area and max(s[2] - s[0], s[3] - s[1]) <= 200 \
                        and _overlap(box, s, 2) and not _contains(box, s, pad=0):
                    box, grown = _union(box, s), True
        pad = 0.2 * max(ln.size for ln in members)  # italic strokes overhang their glyph boxes
        box = (box[0] - pad, box[1] - pad / 2, box[2] + pad, box[3] + pad / 2)
        if any(_center_in(box, o.box) for o in prose):
            continue  # the drawing reaches running text: not a formula's
        out.append((box, members))
    return out


def _center_in(box, line_box) -> bool:
    cx, cy = (line_box[0] + line_box[2]) / 2, (line_box[1] + line_box[3]) / 2
    return box[0] <= cx <= box[2] and box[1] <= cy <= box[3]


def _cluster(boxes: list[tuple], pad: float, members: bool = False) -> list[tuple]:
    """Group boxes that touch (within pad): (box, count), or (box, count, items) with members."""
    groups: list[list] = []
    for bx in boxes:
        merged = [g for g in groups if _overlap(g[0], bx, pad)]
        new_box, count, items = bx[:4], 1, [bx]
        for g in merged:
            new_box = _union(new_box, g[0])
            count += g[1]
            items += g[2]
            groups.remove(g)
        groups.append([new_box, count, items])
    changed = True
    while changed:  # merge clusters that grew into each other
        changed = False
        for i in range(len(groups)):
            for j in range(i + 1, len(groups)):
                if _overlap(groups[i][0], groups[j][0], pad):
                    groups[i] = [_union(groups[i][0], groups[j][0]), groups[i][1] + groups[j][1], groups[i][2] + groups[j][2]]
                    del groups[j]
                    changed = True
                    break
            if changed:
                break
    if members:
        return [(tuple(g[0]), g[1], g[2]) for g in groups]
    return [(tuple(g[0]), g[1]) for g in groups]


def _holds_prose(box, lines: list, ref: float) -> bool:
    """Running text set inside a vector cluster: a boxed column or a ruled aside, not a figure.

    Prose lines run across most of the box; diagram labels are short and scattered.
    """
    inside = [ln for ln in lines if _center_in(box, ln.box)]
    if not inside:
        return False
    width = box[2] - box[0]
    wide = [ln for ln in inside if ln.box[2] - ln.box[0] >= 0.6 * width and len(ln.text) >= 15
            and abs(ln.size - ref) <= 0.25 * ref]
    return len(wide) >= 3 and sum(len(ln.text) for ln in wide) >= 0.5 * sum(len(ln.text) for ln in inside)


def _ruled_cells(box, items: list, lines: list) -> bool:
    """Rules that split the text into cells: a table drawn as paths, not a box of prose.

    Rules are often drawn in pieces, one per cell, so they are summed per height (row
    rules) and per x (column rules); a merged cell leaves a gap. A table has two row
    rules between its text lines, a column rule down half its height, or a row rule
    and a column rule. A picture inside a framed text (its own box edges) is narrower.
    """
    ys = [(ln.box[1] + ln.box[3]) / 2 for ln in lines if _center_in(box, ln.box)]
    if not ys:
        return False
    lo, hi, width, height = min(ys), max(ys), box[2] - box[0], box[3] - box[1]
    rows: dict[int, float] = {}
    cols: dict[int, float] = {}
    for it in items:
        y = (it[1] + it[3]) / 2
        if it[3] - it[1] <= 2.0 and lo < y < hi:
            rows[round(y)] = rows.get(round(y), 0.0) + it[2] - it[0]
        if it[2] - it[0] <= 2.0 and box[0] + 5 < it[0] and it[2] < box[2] - 5:
            x = round((it[0] + it[2]) / 2)
            cols[x] = cols.get(x, 0.0) + it[3] - it[1]
    n_rows = sum(1 for w in rows.values() if w >= 0.7 * width)
    return n_rows >= 2 or any(ht >= 0.5 * height for ht in cols.values()) or (n_rows >= 1 and any(ht >= 10 for ht in cols.values()))


def _frames(h: list[tuple], v: list[tuple], tol: float = 3.0) -> list[dict]:
    """Rectangles drawn as four separate rules (two horizontal, two vertical)."""
    out = []
    hs = sorted(h, key=lambda s_: -s_[1])
    for i, top in enumerate(hs):
        for bot in hs[i + 1:]:
            if abs(top[0] - bot[0]) > tol or abs(top[2] - bot[2]) > tol or top[1] - bot[1] < 6:
                continue
            l_, r_ = min(top[0], bot[0]), max(top[2], bot[2])
            lv = [s_ for s_ in v if abs(s_[0] - l_) <= tol and s_[1] <= bot[3] + tol and s_[3] >= top[1] - tol]
            rv = [s_ for s_ in v if abs(s_[2] - r_) <= tol and s_[1] <= bot[3] + tol and s_[3] >= top[1] - tol]
            if lv and rv:
                out.append({"rect": (l_, bot[1], r_, top[3], False, True), "segments": [top, bot, lv[0], rv[0]]})
                break
    return out


def _tables(h: list[tuple], v: list[tuple], shapes: list[tuple] = (), pictures: list[tuple] = (),
            one_row: bool = False) -> list[dict]:
    """Ruled grids. ``one_row`` also gives a single ruled row of three columns or more,
    marked ``tail``: the last row of a table that began on the page before (ADR-144)."""
    tables = []
    for box, _ in _cluster(h + v, pad=3.0):
        hs = sorted({round((ln[1] + ln[3]) / 2, 0) for ln in h if _contains(box, ln)}, reverse=True)
        vs = sorted({round((ln[0] + ln[2]) / 2, 0) for ln in v if _contains(box, ln)})
        hs = [y for i, y in enumerate(hs) if i == 0 or abs(hs[i - 1] - y) > 3]
        vs = [x for i, x in enumerate(vs) if i == 0 or abs(x - vs[i - 1]) > 3]
        if one_row and len(hs) == 1 and len(vs) >= 4 and box[3] - hs[0] > 3:
            hs = [round(box[3], 0)] + hs  # cut by the page break: no rule over the row
        tail = one_row and len(hs) == 2 and len(vs) >= 3
        if (len(hs) < 3 and not tail) or len(vs) < 3:
            continue
        # A table has an outer frame: rules that cross the whole grid. Diagrams made of
        # separate boxes do not. A rule drawn cell by cell is one rule.
        width, height = box[2] - box[0], box[3] - box[1]
        full_h = [y for y in hs if _run([(ln[0], ln[2]) for ln in h if _contains(box, ln) and abs((ln[1] + ln[3]) / 2 - y) <= 1.5]) >= 0.9 * width]
        full_v = [x for x in vs if _run([(ln[1], ln[3]) for ln in v if _contains(box, ln) and abs((ln[0] + ln[2]) / 2 - x) <= 1.5]) >= 0.9 * height]
        whole = (sum(1 for ln in h if _contains(box, ln) and ln[2] - ln[0] >= 0.9 * width) >= 2
                 and sum(1 for ln in v if _contains(box, ln) and ln[3] - ln[1] >= 0.9 * height) >= 2)
        if not whole and any(_overlap(box, s, 10) and not _contains(box, s) and not _contains(s, box)
                             for s in list(h) + list(v) + list(shapes)):
            continue  # rules joined from cell edges, among other drawn parts: boxes of a chart (a periodic table)
        if not whole and (any(_overlap(box, pc) for pc in pictures)
                          or sum(1 for s in shapes if _contains(box, s)) > 2 * (len(hs) - 1) * (len(vs) - 1)):
            continue  # cells drawn one by one around photos and icons: a picture chart, kept a picture
        open_sides = (len(full_h) >= 3 and full_h[0] == hs[0] and full_h[-1] == hs[-1] and len(full_v) == len(vs) >= 2
                      and vs[0] - box[0] > 3 and box[2] - vs[-1] > 3)
        if (len(full_h) >= (1 if tail else 2) and len(full_v) >= 2) or open_sides:
            # a table open at the sides (no outer verticals): the ends of the rules
            # bound the outer columns
            cols = ([round(box[0], 0)] if vs[0] - box[0] > 3 else []) + vs + ([round(box[2], 0)] if box[2] - vs[-1] > 3 else [])
            if tail and len(cols) < 4:
                continue
            tables.append({"box": box, "rows": hs, "cols": cols, "tail": tail})
    return tables


_SEEN_TABLE_FILLED = 0.4  # of the cells of a table seen on a scan hold text
_STACK_GAP, _STACK_STEP = 60.0, 2.5  # the first two rules of a table, in points; a later row, in rows so far


def _columns_down(h: list[tuple], v: list[tuple], lines: list) -> list[tuple]:
    """Rules down the page for the tables of a scanned page (ADR-097). Such a table is
    often ruled across only: its columns show in the filled head row, or as a faint
    dotted rule that the picture gives in part, and nothing runs down its sides. Rules
    of one length under each other get the two sides; and where three rules or more run
    across the whole of a ruled block, a column edge seen anywhere in it holds from its
    top rule to its bottom rule when no character of the page lies across it. Returns
    the rules to add."""
    out = []
    chars = [c.box for ln in lines for c in ln.chars]
    # rules of one length under each other, with no rule down the sides to hold them
    # together as one block: three or more get their two sides. The rows of a table are
    # of like height: a rule much further down than the rows so far (the box of a note
    # under the table) is not of it.
    stack: list[tuple] = []
    for s_ in sorted(h, key=lambda s_: -s_[1]) + [None]:
        if s_ is not None and stack and abs(s_[0] - stack[-1][0]) <= 3 and abs(s_[2] - stack[-1][2]) <= 3:
            gaps = [a[1] - b[3] for a, b in zip(stack, stack[1:]) if a[1] - b[3] > 3]
            if stack[-1][1] - s_[3] <= (_STACK_STEP * max(gaps) if gaps else _STACK_GAP):
                stack.append(s_)
                continue
        if len(stack) >= 3:
            l_, r_, b_, t_ = stack[0][0], stack[0][2], stack[-1][1], stack[0][3]
            out += [(l_ - 0.3, b_, l_ + 0.3, t_), (r_ - 0.3, b_, r_ + 0.3, t_)]
        stack = [s_] if s_ is not None and s_[2] - s_[0] >= 40 else []
    v = v + out
    for box, _ in _cluster(h + v, pad=3.0):
        width = box[2] - box[0]
        ys = sorted({round((s_[1] + s_[3]) / 2) for s_ in h if _contains(box, s_)}, reverse=True)
        full = [y for y in ys if _run([(s_[0], s_[2]) for s_ in h if _contains(box, s_) and abs((s_[1] + s_[3]) / 2 - y) <= 1.5]) >= 0.9 * width]
        full = [y for i, y in enumerate(full) if i == 0 or full[i - 1] - y > 3]
        if len(full) < 3:
            continue
        top, bottom = full[0], full[-1]
        xs = sorted({round((s_[0] + s_[2]) / 2) for s_ in v if _contains(box, s_)})
        for i, x in enumerate(xs):
            if i and x - xs[i - 1] <= 3:
                continue
            if _run([(s_[1], s_[3]) for s_ in v if _contains(box, s_) and abs((s_[0] + s_[2]) / 2 - x) <= 1.5]) >= 0.9 * (top - bottom):
                continue
            if not any(cb[0] < x - 1 and cb[2] > x + 1 and bottom < (cb[1] + cb[3]) / 2 < top for cb in chars):
                out.append((x - 0.3, bottom, x + 0.3, top))
    return out


def _split_across(ln: Line, boxes: list) -> list[Line] | None:
    """A line the text layer reads across two ruled boxes side by side ("파드 파드 파드"
    under two diagram panels, BK-B 33쪽) is one line per box, so each box keeps its own
    text (ADR-060). None when the line is in at most one box, or runs outside them (a
    label between two panels stays with the line it was read in)."""
    keys = [next((k for k, bx in enumerate(boxes) if _center_in(bx, c.box)), -1) for c in ln.chars]
    if -1 in keys or len(set(keys)) < 2:
        return None
    parts: dict[int, list[Char]] = {}
    for k, c in zip(keys, ln.chars):
        parts.setdefault(k, []).append(c)
    return [Line(cs, "".join((" " if c.space_before and j else "") + c.ch for j, c in enumerate(cs)))
            for cs in sorted(parts.values(), key=lambda cs: min(c.ox for c in cs))]


def _run(spans: list[tuple[float, float]], gap: float = 2.0) -> float:
    """Length of the longest stretch the spans cover, joined across gaps up to ``gap``."""
    best, cur = 0.0, None
    for a, b in sorted(spans):
        if cur is not None and a <= cur[1] + gap:
            cur = (cur[0], max(cur[1], b))
        else:
            cur = (a, b)
        best = max(best, cur[1] - cur[0])
    return best


# --------------------------------------------------------------------------- page


_PROMPT = re.compile(r"^(\$|#|>|PS>)\s")


def _face(ln: Line):
    return Counter(c.font for c in ln.chars).most_common(1)[0][0], round(ln.size, 1)


def _command_boxes(lines: list[Line], h: list, pw: float, body_hint: float | None) -> tuple[dict, list]:
    """Command boxes on a page: lines between two full-width rules that read as shell input.

    Returns ``({"pairs": [(lines, container, None)], "bottom"/"top": (lines, container, rule)},
    rules used by the pairs)``. A command with its output may run to 40 lines (ADR-070) when
    every line is set in the face of the command: a listing and the prose after it are not
    one box. "bottom" is a box cut by the page end, its upper rule the lowest unpaired rule
    with the command below it; "top" is the rest of such a box, the lines above the highest
    unpaired rule (ADR-071). Each part is a run of lines in one face from the rule to the
    page's edge of text. The caller keeps a part only when the neighbouring page has the
    other one.
    """
    out: dict = {"pairs": []}
    used: list = []
    body_size = max((ln.size for ln in lines), default=10)
    rules = sorted([ln for ln in h if (ln[2] - ln[0]) >= 0.5 * pw], key=lambda s_: -s_[1])
    taken: set[int] = set()
    for upper, lower in zip(rules, rules[1:]):
        gap = upper[1] - lower[3]
        if gap <= 0 or gap > 40 * body_size * 1.6:
            continue
        between = [ln for ln in lines if id(ln) not in taken and lower[3] < (ln.box[1] + ln.box[3]) / 2 < upper[1]
                   and ln.box[0] >= min(upper[0], lower[0]) - 2 and ln.box[2] <= max(upper[2], lower[2]) + 2]
        if between and gap > 8 * body_size * 1.6 and (
                len({_face(ln) for ln in between}) > 1
                or any(lower[3] < (ln.box[1] + ln.box[3]) / 2 < upper[1] and ln not in between for ln in lines)):
            continue  # a tall box holds nothing but its own lines
        # every command starts with a prompt; a wrapped command continues on lines
        # without one (calibre narrows the measure, F-29)
        if between and _PROMPT.match(between[0].text) and all(
                _PROMPT.match(ln.text) or not ln.text.startswith(("#", ">")) for ln in between):
            out["pairs"].append((between, (min(upper[0], lower[0]), lower[1], max(upper[2], lower[2]), upper[3]), None))
            taken.update(id(ln) for ln in between)
            used += [upper, lower]

    def run_from(seq):  # adjacent lines in one face, from the rule outward; one blank line may lie inside
        run: list[Line] = []
        for ln in seq:
            if run and (abs(run[-1].baseline - ln.baseline) > 2.4 * run[-1].size or _face(ln) != _face(run[0])):
                break
            run.append(ln)
        return run

    unpaired = [r for r in rules if r not in used]
    for rule, side in ((unpaired[-1], "bottom"), (unpaired[0], "top")) if unpaired else ():
        near = [ln for ln in lines if id(ln) not in taken and ln.box[0] >= rule[0] - 2 and ln.box[2] <= rule[2] + 2
                and ((ln.box[1] + ln.box[3]) / 2 < rule[1] if side == "bottom" else (ln.box[1] + ln.box[3]) / 2 > rule[3])]
        near.sort(key=lambda ln: -ln.baseline if side == "bottom" else ln.baseline)
        run = run_from(near)
        if not run:
            continue
        sz = run[0].size  # line boxes are no measure: "..." is 2pt tall, "NAME" 11pt
        gap = rule[1] - run[0].box[3] if side == "bottom" else run[0].box[1] - rule[3]
        rest = near[len(run):]
        if gap > 2 * sz or (rest and abs(run[-1].baseline - rest[0].baseline) < 2.5 * sz):
            continue  # the run does not reach the page's edge of text: more prose follows
        if not all(_PROMPT.match(ln.text) or not ln.text.startswith(("#", ">")) for ln in run):
            continue
        if side == "bottom" and not _PROMPT.match(run[0].text):
            continue
        if side == "top" and not (all(_is_mono(ln) for ln in run) or (body_hint and abs(sz - body_hint) > 0.06 * body_hint)):
            continue  # without a prompt to go by, the rest of a box is set apart from the body text
        if side == "bottom":
            out[side] = (run, (rule[0], min(ln.box[1] for ln in run), rule[2], rule[3]), rule)
        else:
            out[side] = (run, (rule[0], rule[1], rule[2], max(ln.box[3] for ln in run)), rule)
        taken.update(id(ln) for ln in run)
    return out, used


def _open_box_on(pdf, pi: int, side: str, body_hint: float | None) -> bool:
    """Whether page ``pi`` holds the ``side`` part of a command box cut by a page end.

    Read from the PDF itself, so a page is classified alike in any page range.
    """
    if pi < 0 or pi >= len(pdf):
        return False
    page = pdf[pi]
    l0, b0, r0, t0 = crop_box(page)
    tp = page.get_textpage()
    try:
        lines = _page_lines(tp)
    finally:
        tp.close()
    lines = [ln for ln in lines if l0 <= (ln.box[0] + ln.box[2]) / 2 <= r0 and b0 <= (ln.box[1] + ln.box[3]) / 2 <= t0
             and sum(ch.rotated for ch in ln.chars) <= 0.5 * len(ln.chars)]
    h = _page_paths(page)[0]
    return side in _command_boxes(lines, h, r0 - l0, body_hint)[0]


def _tinted(page, box, tol: float = 1.5) -> bool:
    """Whether the rectangle drawn at box shows: a border, or a fill that is not paper white."""
    crop = crop_box(page)
    for obj in page.get_objects(max_depth=3):
        if obj.type != pdfium_c.FPDF_PAGEOBJ_PATH:
            continue
        if any(abs(a - b) > tol for a, b in zip(_clip(_path_bounds(obj), crop), box)):
            continue
        fill, stroke = ctypes.c_int(0), ctypes.c_int(0)
        pdfium_c.FPDFPath_GetDrawMode(obj.raw, ctypes.byref(fill), ctypes.byref(stroke))
        if stroke.value:
            return True
        rgba = [ctypes.c_uint(0) for _ in range(4)]
        if (fill.value and pdfium_c.FPDFPageObj_GetFillColor(obj.raw, *(ctypes.byref(c) for c in rgba))
                and rgba[3].value and not all(c.value >= 250 for c in rgba[:3])):
            return True
    return False


ASIDE_WIDTH = 0.4   # of the page: a box of running text is at least this wide
ASIDE_HEIGHT = 0.7  # of the page: a taller box is the page's ground, not a note on it
ASIDE_LINE = 0.6    # of the box: a line of its text reaches this far across it (a shape with a label does not)


@dataclass
class _PageWork:
    """One page while it is classified: what the stages of ``_classify_page`` share. Each stage
    takes the lines it reads out of ``remaining`` and adds its regions; the rules of the page
    (``h``, ``v``) and its other paths lose what a stage used."""
    page: object
    pindex: int
    body_hint: float | None
    scan_pictures: list[tuple] | None
    issues: list[dict]
    asides: list | None
    l0: float  # the crop box
    b0: float
    r0: float
    t0: float
    lines: list[Line]      # every line read on the visible page
    remaining: list[Line]  # the lines no region holds yet
    regions: list[Region]
    h: list                # horizontal rules, drawn or seen on a scan
    v: list
    other: list            # paths that are not rules
    rects: list
    drawn_rules: list      # the horizontal rules as drawn, before any stage took its own
    seen_rules: bool       # the rules were seen in the page picture (a scan)
    frames: list
    mono: dict[int, bool]  # by id of a line: set in a monospace face, and not a caption or table text
    used_rects: set = field(default_factory=set)       # rectangles that hold code, or a panel
    panels: list = field(default_factory=list)         # boxes around prose and a listing (ADR-060)
    highlights: list = field(default_factory=list)     # strips behind emphasised lines of code (F-22)
    code_boxes: list = field(default_factory=list)
    ref: float = 10.0                                  # the text size the tables and figures measure by
    images: list = field(default_factory=list)
    table_boxes: list = field(default_factory=list)
    vec: list = field(default_factory=list)            # the vector paths that may be parts of figures
    text_boxes: list = field(default_factory=list)     # boxes around running text: asides on the page

    @property
    def pw(self) -> float:
        return self.r0 - self.l0

    @property
    def ph(self) -> float:
        return self.t0 - self.b0

    @property
    def page_area(self) -> float:
        return self.pw * self.ph

    def add_code(self, block_lines: list[Line], container=None) -> None:
        block_lines = sorted(block_lines, key=lambda ln: -ln.baseline)
        box = (min(ln.box[0] for ln in block_lines), min(ln.box[1] for ln in block_lines), max(ln.box[2] for ln in block_lines), max(ln.box[3] for ln in block_lines))
        self.regions.append(Region("code", box, block_lines, {"container": container}))
        for ln in block_lines:
            self.remaining.remove(ln)


def _page_work(page, lines: list[Line], issues: list[dict], pindex: int, body_hint: float | None,
               scan_pictures: list[tuple] | None, scan_rules: tuple[list, list] | None, asides: list | None) -> _PageWork:
    """The lines of the visible page, its rules and other paths, and which lines are monospace."""
    l0, b0, r0, t0 = crop_box(page)
    regions: list[Region] = []
    remaining = []
    for ln in lines:
        cx, cy = (ln.box[0] + ln.box[2]) / 2, (ln.box[1] + ln.box[3]) / 2
        if l0 <= cx <= r0 and b0 <= cy <= t0 and sum(ch.rotated for ch in ln.chars) <= 0.5 * len(ln.chars):
            remaining.append(ln)
        else:  # text outside the visible page (a cover spread's other half) or turned on its side is not read
            regions.append(Region("page_artifact", ln.box, [ln]))
    lines = list(remaining)

    h, v, other, rects = _page_paths(page)
    drawn_rules = list(h)
    seen_rules = False
    if scan_rules and not (h or v):
        # a scan has no drawn paths: its rules are the ones seen in the page picture
        h, v = list(scan_rules[0]), list(scan_rules[1])
        v += _columns_down(h, v, lines)
        seen_rules = True
    frames = _frames(h, v)
    # cells of a ruled table set in a monospace face ("git config --global core.editor …",
    # Pro Git 484쪽) are table text, not code
    grids = [tb["box"] for tb in _tables(h, v)]
    mono = {id(ln): _is_mono(ln) and not _CAPTION.match(ln.text) and not any(_center_in(g, ln.box) for g in grids) for ln in lines}
    return _PageWork(page, pindex, body_hint, scan_pictures, issues, asides, l0, b0, r0, t0, lines, remaining, regions,
                     h, v, other, rects, drawn_rules, seen_rules, frames, mono)


def _command_boxes_as_code(s: _PageWork) -> None:
    """Lines between two full-width rules that read as shell input are code."""
    page, pindex, body_hint, pw, remaining, regions, h, mono = s.page, s.pindex, s.body_hint, s.pw, s.remaining, s.regions, s.h, s.mono
    add_code = s.add_code
    # 0) Command boxes: lines between two full-width rules that read as shell input
    #    ("$ terraform plan") are code even when set in a proportional font (ADR-070),
    #    and so is a box cut by the page end when the next page holds its rest (ADR-071).
    boxes, used = _command_boxes(remaining, h, pw, body_hint)
    for side, neighbour in (("bottom", pindex + 1), ("top", pindex - 1)):
        if side in boxes and _open_box_on(page.pdf, neighbour, "top" if side == "bottom" else "bottom", body_hint):
            run, container, rule = boxes[side]
            boxes["pairs"].append((run, container, side))
            used.append(rule)
    for run, container, side in boxes["pairs"]:
        add_code(run, container=container)
        # a part in a monospace face is rebuilt on its grid like any listing, keeping
        # its indentation (YAML output in BK-B 255쪽); only the join marks it
        regions[-1].extra["command_box"] = not (side and all(mono[id(ln)] for ln in run))
        if side:
            regions[-1].extra["open"] = side
    for seg in used:
        if seg in h:
            h.remove(seg)


def _code_boxes(s: _PageWork) -> None:
    """Rectangles and frames whose lines are mostly monospace hold code; a short label on top
    names the box, a box around prose and a listing is a panel, a strip in a box marks lines."""
    b0, t0, pw, page_area, lines, remaining, regions, h, v = s.b0, s.t0, s.pw, s.page_area, s.lines, s.remaining, s.regions, s.h, s.v
    rects, frames, mono = s.rects, s.frames, s.mono
    add_code = s.add_code
    labels_for_code: list[tuple[Line, int]] = []  # (label line, index of the code region it names)
    # 1) Code containers: a rectangle (background fill or border) whose lines are mostly monospace.
    used_rects = set()
    panels = []  # boxes around prose and a listing: asides, neither code nor pictures (ADR-060)
    candidates = [(rc, None) for rc in rects] + [(fr["rect"], fr["segments"]) for fr in frames]
    # Highlight strips (F-22): a filled rectangle inside a larger candidate box, nearly
    # as wide as it and at most half as tall, marks emphasised lines of that box's
    # code. It is not a container of its own.
    strips: dict[tuple, list] = {}  # outer box -> strip rects
    # page backgrounds and narrow boxes are not code containers; filtering first keeps
    # pages drawn from many small rectangles (pixel art) from going quadratic
    # A rectangle from the page's bottom edge to its top edge that holds another box is
    # the page's background (ADR-072): the listing box drawn on it is the container, not
    # a highlight strip of the background. A listing filling the page height holds none.
    candidates = [c_ for c_ in candidates if not (
        c_[0][1] <= b0 + 1 and c_[0][3] >= t0 - 1
        and any(o_ is not c_ and (o_[0][2] - o_[0][0]) >= 0.25 * pw and tuple(o_[0][:4]) != tuple(c_[0][:4])
                and _contains(c_[0][:4], o_[0][:4]) for o_ in candidates))]
    outers = [tuple(oc[:4]) for oc, _ in candidates
              if (oc[2] - oc[0]) >= 0.25 * pw and (oc[2] - oc[0]) * (oc[3] - oc[1]) <= 0.8 * page_area]
    for rc, segments in candidates:
        if segments is not None or not rc[4] or (rc[2] - rc[0]) < 0.2 * pw:
            continue  # a strip spans at least 0.8 of an outer box at least 0.25 pw wide
        box = rc[:4]
        w, hh = box[2] - box[0], box[3] - box[1]
        for ob in outers:
            if ob == tuple(box):
                continue
            ow, oh = ob[2] - ob[0], ob[3] - ob[1]
            if _contains(ob, box) and w >= 0.8 * ow and hh <= 0.5 * oh:
                strips.setdefault(ob, []).append(rc)
                break
    highlights = []
    for ob, rcs in strips.items():
        inside = [ln for ln in lines if _center_in(ob, ln.box)]
        covered = [ln for ln in inside if any(_center_in(rc[:4], ln.box) for rc in rcs)]
        # Strips behind (nearly) every line are the box's own background drawn per
        # line (calibre output), not emphasis.
        rest = [ln for ln in inside if ln not in covered]
        per_strip = max(sum(1 for ln in inside if _center_in(rc[:4], ln.box)) for rc in rcs)
        # The outer box must itself be code (its other lines mostly monospace), and a
        # strip covers a few lines; otherwise the "strip" is a code box on a panel.
        if (inside and 0 < len(covered) <= 0.6 * len(inside) and per_strip <= 4
                and sum(mono[id(ln)] for ln in rest) >= 0.6 * len(rest)):
            highlights += [rc[:4] for rc in rcs]
            used_rects.update(rcs)
    candidates = [c_ for c_ in candidates if c_[0] not in used_rects]
    for rc, segments in sorted(candidates, key=lambda c_: (c_[0][2] - c_[0][0]) * (c_[0][3] - c_[0][1])):
        box = rc[:4]
        if (box[2] - box[0]) < 0.25 * pw or (box[2] - box[0]) * (box[3] - box[1]) > 0.8 * page_area:
            continue
        inside = [ln for ln in remaining if _center_in(box, ln.box)]
        if inside and sum(mono[id(ln)] for ln in inside) >= max(1, 0.4 * len(inside)):
            code_top = max(ln.baseline for ln in inside if mono[id(ln)])
            code_bottom = min(ln.baseline for ln in inside if mono[id(ln)])
            if sum(1 for ln in inside if not mono[id(ln)] and len(ln.text) >= 30
                   and ln.box[2] - ln.box[0] >= 0.6 * (box[2] - box[0])
                   and not code_bottom <= ln.baseline <= code_top) >= 2:
                # prose above or below the code: a panel holding a listing (ADR-060), not a code box
                panels.append(box)
                if segments is None:
                    used_rects.add(rc)
                continue
            # a figure's caption in the panel below the listing is the figure's
            inside = [ln for ln in inside if mono[id(ln)] or code_bottom <= ln.baseline <= code_top or not _CAPTION.match(ln.text)]
            inside.sort(key=lambda ln: -ln.baseline)
            top = inside[0]
            if (len(inside) > 1 and not mono[id(top)] and all(c.font for c in top.chars) and len(top.text) <= 12
                    and not any(_MONO_NAME.search(c.font) for c in top.chars)):
                # A short label in a proportional font on top of the box ("실행 결과",
                # "Output") names the box; it is a caption, not a code line.
                remaining.remove(top)
                labels_for_code.append((top, len(regions)))
                inside = inside[1:]
            add_code(inside, container=box)
            if segments is None:
                used_rects.add(rc)
            else:  # the frame's rules belong to the code box, not to tables or figures
                for seg in segments:
                    for coll in (h, v):
                        if seg in coll:
                            coll.remove(seg)

    for label, idx in labels_for_code:
        regions.append(Region("caption", label.box, [label], {"target": regions[idx]}))
    s.used_rects, s.panels, s.highlights = used_rects, panels, highlights


def _code_runs(s: _PageWork) -> None:
    """Runs of monospace lines outside any box, grown over the lines on their grid."""
    remaining, regions, mono, highlights = s.remaining, s.regions, s.mono, s.highlights
    add_code = s.add_code
    # 2) Runs of monospace lines; short lines that sit on the run's grid are kept in the run.
    run: list[Line] = []
    pending: list[Line] = []

    def on_grid(ln: Line) -> bool:
        cws = [w for w in (_cell_width(x) for x in run) if w]
        if not cws:
            return False
        cw = statistics.median(cws)
        left = min(x.x0 for x in run)
        pos = (ln.x0 - left) / cw
        size_ok = abs(ln.size - statistics.median(x.size for x in run)) <= 0.08 * ln.size
        return size_ok and _code_like_font(ln) and pos > -0.2 and abs(pos - round(pos)) < 0.12 and not _CAPTION.match(ln.text)

    closers = {"}", "]", ")", "};", "});", "},", "end", "?>"}

    def close_run():
        # Trailing grid-aligned lines are kept only when they are closing brackets.
        if pending and all(re.sub(r"^\d{1,4}[:.]\s*", "", p_.text) in closers for p_ in pending):
            run.extend(pending)
        pending.clear()
        if run and (len(run) >= 2 or len(run[0].text) >= 12):
            add_code(run)
        run.clear()

    for ln in remaining[:]:
        last = pending[-1] if pending else (run[-1] if run else None)
        gap = last.baseline - ln.baseline if last is not None else None
        # Monospace lines may be further apart (blank lines in double-spaced layouts).
        near = gap is not None and 0 < gap <= (4.5 if mono[id(ln)] else 3.2) * ln.size
        if mono[id(ln)]:
            if run and not near:
                close_run()
            run.extend(pending)
            pending.clear()
            run.append(ln)
        elif run and near and len(pending) < 3 and on_grid(ln) and len(ln.text) <= 60:
            pending.append(ln)
        else:
            close_run()
    close_run()

    # Extend run-based blocks upwards over grid-aligned lines of the same size
    # (line-number gutters and comment-only lines that alone do not look monospace).
    for rg in [r_ for r_ in regions if r_.kind == "code" and r_.extra.get("container") is None]:
        cws = [w for w in (_cell_width(x) for x in rg.lines) if w]
        if not cws:
            continue
        cw, left = statistics.median(cws), min(x.x0 for x in rg.lines)
        size = statistics.median(x.size for x in rg.lines)
        while True:
            top = rg.lines[0]
            above = [ln for ln in remaining if 0 < ln.baseline - top.baseline <= 3.2 * size]
            if not above:
                break
            cand = min(above, key=lambda ln: ln.baseline)
            pos = (cand.x0 - left) / cw
            if not _code_like_font(cand) or abs(cand.size - size) > 0.08 * size or pos < -0.2 or abs(pos - round(pos)) > 0.12 or _CAPTION.match(cand.text):
                break
            rg.lines.insert(0, cand)
            remaining.remove(cand)
            rg.box = _union(rg.box, cand.box)
    _absorb_code_neighbours(regions, remaining)
    page_cws = [w for rg in regions if rg.kind == "code" for w in (_cell_width(x) for x in rg.lines) if w]
    for rg in regions:
        if rg.kind == "code" and page_cws:
            rg.extra["cw_hint"] = statistics.median(page_cws)
    code_boxes = [rg.box for rg in regions]

    if highlights:
        for rg in regions:
            if rg.kind == "code":
                rg.extra["highlight"] = {i for i, ln in enumerate(rg.lines) if any(_center_in(hb, ln.box) for hb in highlights)}
    s.code_boxes = code_boxes


def _aside_boxes(s: _PageWork) -> None:
    """Tinted boxes around running text are handed back in ``asides`` (ADR-122)."""
    page, asides, pw, ph, lines, rects, used_rects = s.page, s.asides, s.pw, s.ph, s.lines, s.rects, s.used_rects
    # A drawn box around running text (a tinted note, a warning) is an aside (ADR-122):
    # its box is handed back, and the text blocks in it are marked when they are made.
    if asides is not None:
        for rc in rects:
            box = rc[:4]
            w, hh = box[2] - box[0], box[3] - box[1]
            if rc in used_rects or w < ASIDE_WIDTH * pw or hh > ASIDE_HEIGHT * ph or tuple(box) in asides:
                continue
            inside = [ln for ln in lines if _center_in(box, ln.box)]
            # one line on a band is a title bar, not a note
            if (len(inside) >= 2 and any(ln.box[2] - ln.box[0] >= ASIDE_LINE * w for ln in inside)
                    and _tinted(page, box)):
                asides.append(tuple(box))


def _rects_to_paths(s: _PageWork) -> None:
    """Rectangles that hold no code become rules (a stroked frame) or figure parts."""
    h, v, other, rects, used_rects = s.h, s.v, s.other, s.rects, s.used_rects
    # Rectangles not used as code containers become table borders or figure parts.
    for rc in rects:
        if rc in used_rects:
            continue
        l, b, r, t, filled, stroked = rc
        if stroked and not filled:
            h += [(l, b - 0.3, r, b + 0.3), (l, t - 0.3, r, t + 0.3)]
            v += [(l - 0.3, b, l + 0.3, t), (r - 0.3, b, r + 0.3, t)]
        else:
            other.append((l, b, r, t, filled))


def _layer_spaces(lines: list[Line]) -> tuple[set[int], set[int]]:
    """The characters the text layer puts a space after, and the last character of each line
    (by ``id``). A line whose text does not match its characters says nothing."""
    spaced, ends = set(), set()
    for ln in lines:
        if not ln.chars or sum(1 for ch in ln.raw if not ch.isspace()) != len(ln.chars):
            continue
        ends.add(id(ln.chars[-1]))
        k = 0
        for ch in ln.raw:
            if not ch.isspace():
                k += 1
            elif k:
                spaced.add(id(ln.chars[k - 1]))
    return spaced, ends


_TABLE_FILLED = 0.3  # of the cells of a table hold text


def _words_across(lines: list, cols: list, v: list, spaced: set) -> int:
    """Words that run from one column of a grid into the next with no rule drawn between
    their characters there. A word of a table stays in its cell; one in a merged cell
    crosses an edge once."""
    n = 0
    for ln in lines:
        chars = sorted(ln.chars, key=lambda c: c.ox)
        across = False
        for a, c in zip(chars, chars[1:]):
            if c.ox - a.box[2] > 0.35 * c.size or id(a) in spaced:
                n, across = n + across, False
                continue
            ax, cx, cy = (a.box[0] + a.box[2]) / 2, (c.box[0] + c.box[2]) / 2, (c.box[1] + c.box[3]) / 2
            if bisect.bisect(cols, ax) != bisect.bisect(cols, cx) and not any(
                    ax - 1 <= (g[0] + g[2]) / 2 <= cx + 1 and g[1] - 1 <= cy <= g[3] + 1 for g in v):
                across = True
        n += across
    return n


def _ruled_tables(s: _PageWork) -> None:
    """Tables from ruled grids, and a line read across two tables split per table."""
    page, body_hint, scan_pictures, page_area, remaining, regions, h, v, other = s.page, s.body_hint, s.scan_pictures, s.page_area, s.remaining, s.regions, s.h, s.v, s.other
    seen_rules = s.seen_rules
    # Tables from ruled grids.
    ref = body_hint or (statistics.median(ln.size for ln in remaining) if remaining else 10.0)
    images = _page_images(page, page_area)
    if scan_pictures is not None:
        # the lines were read off the page's scan (ADR-086): the scan is the page, not a
        # figure on it, and its pictures are what the reader found beside the text
        images = [tuple(b) for b in scan_pictures]
    # the grid and the filled head row of a table seen in a scan were found as ink beside
    # the text too: there the rules decide, and the ink inside a table is no picture
    for tb in _tables(h, v, [o[:4] for o in other], [] if seen_rules else images, one_row=not seen_rules):
        box = tb["box"]
        inside = [ln for ln in remaining if _center_in(box, ln.box)]
        if not inside:
            continue
        if tb["tail"] and (any(ln.box[1] >= box[3] for ln in remaining) or any(_overlap(box, im) for im in images)
                           or box[3] - box[1] > 8 * ref  # a screenshot with a frame, not a row
                           or any(not any(_center_in((x0, box[1], x1, box[3]), c.box) for ln in inside for c in ln.chars)
                                  for x0, x1 in zip(tb["cols"], tb["cols"][1:]))):
            continue  # one ruled row is a table's last row only at the head of the page, with every cell filled
        if seen_rules and any(_contains(im, box, pad=3) and (im[2] - im[0]) * (im[3] - im[1]) >= 1.5 * (box[2] - box[0]) * (box[3] - box[1])
                              for im in images):
            continue  # a ruled part of a larger drawing seen on the scan: the panel of a diagram
        rows, cols = tb["rows"], tb["cols"]
        if any(cols[ci + 1] - cols[ci] >= 0.6 * (box[2] - box[0])
               and _holds_prose((cols[ci], rows[ri + 1], cols[ci + 1], rows[ri]), inside, ref)
               for ri in range(len(rows) - 1) for ci in range(len(cols) - 1)):
            continue  # nested frames around running text (a page border, a boxed exercise), not a table
        cells = []
        spaced, ends = _layer_spaces(inside)
        in_cells = {}
        for ri in range(len(rows) - 1):
            for ci in range(len(cols) - 1):
                cell_box = (cols[ci], rows[ri + 1], cols[ci + 1], rows[ri])
                chars = [c for ln in inside for c in ln.chars if _center_in(cell_box, c.box)]
                chars.sort(key=lambda c: (-round(c.oy), c.ox))
                in_cells[ri, ci] = chars
        # the text layer marks line ends in this table if it marks one where a cell goes on to a new line
        hinted = any(abs(a.oy - c.oy) > 0.6 * c.size and id(a) in ends and id(a) in spaced
                     for chars in in_cells.values() for a, c in zip(chars, chars[1:]))
        for ri in range(len(rows) - 1):
            for ci in range(len(cols) - 1):
                chars = in_cells[ri, ci]
                text = ""
                for a, c in zip([None] + chars, chars):
                    if a is None:
                        pass
                    elif abs(a.oy - c.oy) > 0.6 * c.size:
                        # a new line in the cell: inside a word where the text layer marks its line
                        # ends and marks none here ("쓰" / "레기"), as in running text
                        if not (hinted and id(a) in ends and id(a) not in spaced and "가" <= a.ch <= "힣" and "가" <= c.ch <= "힣"):
                            text += " "
                    elif c.ox - a.box[2] > 0.35 * c.size or id(a) in spaced:
                        text += " "  # ... and a space of the text layer counts, however tightly the table is set
                    text += c.ch
                cells.append({"row": ri, "col": ci, "text": text, "is_header": ri == 0 and not tb["tail"]})
        if sum(1 for c_ in cells if c_["text"]) < _TABLE_FILLED * len(cells) or _words_across(inside, cols, v, spaced) >= 2:
            # the boxes of a diagram, the axes of a graph, a title on squared paper: rules
            # that make a grid, but most of its cells are empty, or its words run from one
            # cell into the next where no rule is drawn. It is left to be a picture.
            continue
        if seen_rules and (sum(1 for c_ in cells if c_["text"]) < _SEEN_TABLE_FILLED * len(cells)
                           or len({c_["row"] for c_ in cells if c_["text"]}) < len(rows) - 1
                           or len({c_["col"] for c_ in cells if c_["text"]}) < len(cols) - 1):
            # the boxes and arrows of a diagram seen on a scan make a grid too, but its
            # cells are mostly empty; a table has text in every row and every column
            continue
        regions.append(Region("table", box, inside, {"cells": cells, "n_rows": len(rows) - 1, "n_cols": len(cols) - 1}))
        for ln in inside:
            remaining.remove(ln)
    table_boxes = [rg.box for rg in regions if rg.kind == "table"]
    if seen_rules:
        images = [im for im in images if not any(
            max(0.0, min(im[2], tb[2]) - max(im[0], tb[0])) * max(0.0, min(im[3], tb[3]) - max(im[1], tb[1]))
            >= 0.5 * (im[2] - im[0]) * (im[3] - im[1]) for tb in table_boxes)]
    # A line read across two tables side by side, its centre in the gap between them,
    # becomes one text per table: each is then that table's (or picture's) label, whole
    # words and not cut at the cell edges, and no paragraph runs across both (ADR-060).
    for ln in remaining[:]:
        parts = _split_across(ln, table_boxes)
        if parts:
            remaining.remove(ln)
            regions += [Region("paragraph", p_.box, [p_]) for p_ in parts]
    s.ref, s.images, s.table_boxes = ref, images, table_boxes


def _label_pieces(ln) -> list[tuple[float, float, int]]:
    """(x0, x1, characters) of the labels a line is made of: labels side by side on one
    baseline are read as one line, with a gap of two characters or more between them."""
    chars = sorted(ln.chars, key=lambda c: c.box[0])
    out = [[chars[0].box[0], chars[0].box[2], 1]]
    for a, c in zip(chars, chars[1:]):
        if c.box[0] - a.box[2] > 2 * max(a.size, c.size):
            out.append([c.box[0], c.box[2], 1])
        else:
            out[-1][1], out[-1][2] = max(out[-1][1], c.box[2]), out[-1][2] + 1
    return [tuple(o) for o in out]


def _figure_label(ln, ref: float, body_font: str | None = None) -> bool:
    """A line in the small print of a drawing's labels: not running text, not a caption.
    Or a few words in the size of the text, in a face the text is not set in (ADR-149)."""
    if _CAPTION.match(ln.text) or _CAPTION_UNNUMBERED.match(ln.text):
        return False
    longest = max(n for _, _, n in _label_pieces(ln))
    if ln.size <= 0.95 * ref:
        return longest <= 30
    return bool(body_font) and ln.size <= 1.02 * ref and longest <= 15 and all(c.font != body_font for c in ln.chars)


def _join_figure_pieces(merged: list[list], clusters: list, shapes: dict, lines: list, labels: list, ref: float, pw: float,
                        taken: list, body_font: str | None = None) -> dict[int, list[float]]:
    """The pieces of one drawing that were grouped apart are put together (ADR-139): two
    drawings one over the other or side by side with nothing but labels between them, a small
    piece beside a drawing (an icon the arrows start from), and the labels set just outside
    its box. ``merged`` holds [box, origin, parts]; only drawings of paths are joined.

    Returns, by id of an entry, the x of the gaps where drawings standing well apart side by
    side were joined: the picture may be shown as panels there, one over the other on a
    narrow screen (ADR-140)."""
    splits: dict[int, list[float]] = {}
    def free(u, parts) -> bool:
        return (not any(_center_in(u, ln.box) and not any(_center_in(pt, ln.box) for pt in parts) and not _figure_label(ln, ref, body_font)
                        for ln in lines)
                and not any(_overlap(u, tb) and not any(_overlap(pt, tb) for pt in parts) for tb in taken))

    def captions(bx) -> list:
        return [id(ln) for ln in lines if _CAPTION.match(ln.text) and bx[0] <= (ln.box[0] + ln.box[2]) / 2 <= bx[2]
                and max(ln.box[1] - bx[3], bx[1] - ln.box[3]) <= 3 * ref and not _center_in(bx, ln.box)]

    def near(a, b_) -> bool:
        gx, gy = max(a[0], b_[0]) - min(a[2], b_[2]), max(a[1], b_[1]) - min(a[3], b_[3])
        if gx <= 0:  # one over the other
            return gy <= 2 * ref and -gx >= 0.5 * min(a[2] - a[0], b_[2] - b_[0])
        if gy <= 0:  # side by side
            return gx <= 2 * ref or (gx <= 0.25 * pw and -gy >= 0.6 * min(a[3] - a[1], b_[3] - b_[1]))
        return False

    changed = True
    while changed:
        changed = False
        vecs = [m for m in merged if m[1] == "vector"]
        for i, a in enumerate(vecs):
            for b_ in vecs[i + 1:]:
                u = _union(a[0], b_[0])
                ca, cb = captions(a[0]), captions(b_[0])
                # a frame with text set under its picture is cut there: it is not joined to
                # the one over or under it
                over = max(a[0][0], b_[0][0]) < min(a[0][2], b_[0][2])
                if (near(a[0], b_[0]) and free(u, a[2] + b_[2]) and not (ca and cb and ca != cb)
                        and not (over and (_text_under(a[0], lines, ref) or _text_under(b_[0], lines, ref)))):
                    gap = (max(a[0][0], b_[0][0]), min(a[0][2], b_[0][2]))
                    xs = splits.pop(id(a), []) + splits.pop(id(b_), [])
                    if gap[0] - gap[1] > 2 * ref and not over:
                        xs.append((gap[0] + gap[1]) / 2)
                    if xs:
                        splits[id(a)] = xs
                    a[0], a[2] = u, a[2] + b_[2]
                    merged[:] = [m for m in merged if m is not b_]
                    changed = True
                    break
            if changed:
                break
    def pieces(m) -> bool:
        grown = False
        for cbox, count in clusters:
            box = m[0]
            # beside the drawing, reaching a line and a half over or under it at most (an
            # arrow that leaves it downwards), or close under or over it and mostly within
            # its width (the second half of a diagram, too small to be a figure alone)
            beside = (cbox[1] >= box[1] - 1.5 * ref and cbox[3] <= box[3] + 1.5 * ref
                      and max(cbox[0], box[0]) - min(cbox[2], box[2]) <= 2 * ref)
            stacked = (count >= 6 and max(cbox[1], box[1]) - min(cbox[3], box[3]) <= 2 * ref
                       and min(cbox[2], box[2]) - max(cbox[0], box[0]) >= 0.5 * (cbox[2] - cbox[0]))
            if (_contains(box, cbox, pad=1) or (shapes.get(tuple(cbox), 0) < 1 and count < 3) or cbox[3] - cbox[1] > box[3] - box[1]
                    or not (beside or stacked)
                    or any(_overlap(mm[0], cbox) for mm in merged if mm is not m)
                    or any(_center_in(cbox, ln.box) and not _figure_label(ln, ref, body_font) for ln in lines)):
                continue
            u = _union(box, cbox)
            if free(u, m[2] + [cbox]):
                m[0] = u
                m[2].append(cbox)
                grown = True
        return grown

    for m in merged:
        if m[1] == "raster":
            continue
        # a screenshot with leader lines drawn over it has its labels at the end of them
        vector = m[1] == "vector"
        if vector:
            pieces(m)
        for _ in range(6):  # a label reaches the next one: a note of three lines over the drawing
            before = m[0]
            for ln in labels:
                box = m[0]
                if (_contains(box, ln.box, pad=0.5) or not _figure_label(ln, ref, body_font) or not _overlap(box, ln.box, 1.2 * ln.size)
                        or max(x1 - x0 for x0, x1, _ in _label_pieces(ln)) > 0.5 * (box[2] - box[0])):
                    continue
                if (not vector or ln.size > 0.95 * ref) and not box[1] <= (ln.box[1] + ln.box[3]) / 2 <= box[3]:
                    continue  # a few words in the size of the text are a label beside a drawing, not over or under it
                if any(o is not ln and len(o.text.strip()) > 30 and abs(o.size - ln.size) <= 0.1 * ln.size
                       and 0 < abs(o.baseline - ln.baseline) <= 2 * ln.size and o.x0 < ln.box[2] and o.box[2] > ln.x0 for o in lines):
                    continue  # a line of small print in a paragraph, not a label
                u = _union(box, ln.box)
                if any(_center_in(u, o.box) and not _center_in(box, o.box) and not _figure_label(o, ref, body_font) for o in lines):
                    continue
                if any(_overlap(u, mm[0]) for mm in merged if mm is not m):
                    continue
                m[0] = u
            if m[0] == before:
                break
        while vector and pieces(m):  # the band a label is set on (a title over each panel)
            pass
    return splits


def _figures(s: _PageWork) -> None:
    """Figures: raster images and clusters of vector paths, with the text that labels them."""
    page, pindex, scan_pictures, issues, b0, t0, ph, page_area, remaining = s.page, s.pindex, s.scan_pictures, s.issues, s.b0, s.t0, s.ph, s.page_area, s.remaining
    regions, h, v, other, panels, code_boxes, ref, images, table_boxes = s.regions, s.h, s.v, s.other, s.panels, s.code_boxes, s.ref, s.images, s.table_boxes
    # Figures: raster images and clusters of vector paths.
    used_lines = {id(seg) for seg in h + v if any(_contains(tb, seg) for tb in table_boxes)}
    vec = []
    for p in other:
        box = p[:4]
        area = (box[2] - box[0]) * (box[3] - box[1])
        if area > 0.8 * page_area:
            continue  # page background
        if any(_contains(box, cb, pad=12) for cb in code_boxes) and p[4]:
            continue  # filled background behind code
        cy = (box[1] + box[3]) / 2
        if any(cb[1] - 12 <= cy <= cb[3] + 12 and box[0] < cb[2] and box[2] > cb[0] for cb in code_boxes):
            continue  # per-line bands behind code, drawn as thick strokes
        if any(_contains(tb, box) for tb in table_boxes):
            continue
        if box[1] > t0 - 0.07 * ph or box[3] < b0 + 0.06 * ph:
            continue  # header/footer decoration
        vec.append(box)
    vec += [ln for ln in h + v if id(ln) not in used_lines and not any(_contains(tb, ln) for tb in table_boxes)]
    # a drawing placed whole comes first, so its pieces join it; not on a page read off
    # its picture, and not a frame that holds running text
    placed = [] if scan_pictures is not None else [
        bx for bx in _placed_drawings(page, page_area)
        if not (bx[1] > t0 - 0.07 * ph or bx[3] < b0 + 0.06 * ph) and not _holds_prose(bx, remaining, ref)
        # a band or an ornament behind a title is no drawing: labels are not set larger than the text
        and bx[3] - bx[1] >= 4 * ref and not any(_center_in(bx, ln.box) and ln.size >= 1.15 * ref for ln in remaining)
        and sum(max(0.0, min(bx[2], cb[2]) - max(bx[0], cb[0])) * max(0.0, min(bx[3], cb[3]) - max(bx[1], cb[1]))
                for cb in list(code_boxes) + list(table_boxes)) < 0.5 * (bx[2] - bx[0]) * (bx[3] - bx[1])]
    figures = [(bx, "vector") for bx in placed] + [(bx, "raster") for bx in images]
    clusters = []
    shapes: dict[tuple, int] = {}  # per cluster: its parts that are shapes, not rules
    members: dict[tuple, list] = {}  # per cluster: its paths
    text_boxes = list(panels)  # boxes around running text: their small print is an aside, not footnotes
    todo = [(*g, 0) for g in _cluster(vec, pad=8.0, members=True)]
    while todo:
        box, count, items, depth = todo.pop()
        # a panel of prose and listings: the rules over and under its listings are no table
        panel = any(all(abs(a - b) <= 3 for a, b in zip(pb, box)) for pb in panels)
        if not panel and (count > 500 or not _holds_prose(box, remaining, ref) or _ruled_cells(box, items, remaining)):
            # hundreds of paths are a drawing, whatever text its extent reaches
            clusters.append((box, count))
            shapes[tuple(box)] = sum(1 for it in items if min(it[2] - it[0], it[3] - it[1]) >= 1.5)
            members[tuple(box)] = items
            continue
        # A box around running text (a column, an aside, a page frame, a rule down the
        # margin): its frame and background are decoration, the text stays text. A
        # picture set inside it still clusters on its own once the frame is gone.
        inside = sum(1 for ln in remaining if _center_in(box, ln.box))
        if inside < 0.5 * len(remaining):
            text_boxes.append(box)  # an aside on the page, not the page itself
        if depth < 3:
            w, ht = box[2] - box[0], box[3] - box[1]
            rest = [it for it in items if it[2] - it[0] < 0.85 * w and it[3] - it[1] < 0.85 * ht]
            todo += [(*g, depth + 1) for g in _cluster(rest, pad=8.0, members=True)]
    for box, count in clusters:
        area = (box[2] - box[0]) * (box[3] - box[1])
        if count >= 6 and area >= 0.03 * page_area and not any(_contains(cb, box, pad=12) for cb in code_boxes):
            inside = [ln for ln in remaining if _center_in(box, ln.box)]
            if (count <= 12 and 1 <= len(inside) <= 4 and max(ln.size for ln in inside) >= 1.15 * ref
                    and max(len(ln.text) for ln in inside) >= 10):
                continue  # a framed title (box, rules, a small icon), read as text
            if scan_pictures is not None:
                # the page was read off its picture (ADR-086, ADR-088): what shows on it beside
                # the text was found there as ink, and a drawn frame or background that the
                # eye does not see as a picture would become one here (ADR-090)
                continue
            figures.append((box, "vector"))
    merged: list[list] = []
    for box, origin in figures:
        hit = next((m for m in merged if _overlap(m[0], box, 4)
                    and not (origin == "raster" and m[1] == "raster" and not _overlaps_much(m[0], box))), None)
        if hit:
            u = _union(hit[0], box)
            parts = hit[2] + [box]
            # pictures side by side are not one figure when text between them would
            # fall inside it (an ingredient column beside the dish photo)
            if any(_center_in(u, ln.box) and not any(_center_in(pt, ln.box) for pt in parts) for ln in remaining):
                merged.append([box, origin, [box]])
                continue
            hit[0] = u
            hit[1] = "mixed" if hit[1] != origin else origin
            hit[2] = parts
        else:
            merged.append([box, origin, [box]])
    # Shapes that reach out of a picture (a logo drawn over its edge) are part of what the
    # reader sees there: the picture is cut with them, not through them (ADR-104).
    for m in merged:
        if m[1] == "vector":
            continue
        for cbox, _count in clusters:
            if (shapes.get(tuple(cbox), 0) < 6  # rules and frames are no part of a picture
                    or (cbox[2] - cbox[0]) * (cbox[3] - cbox[1]) >= 0.03 * page_area or not _overlap(m[0], cbox) or _contains(m[0], cbox)):
                continue
            u = _union(m[0], cbox)
            if any(_center_in(u, ln.box) and not _center_in(m[0], ln.box) for ln in remaining):
                continue  # text between them would fall inside
            m[0] = u
            m[2].append(cbox)
    splits: dict[int, list[float]] = {}
    if scan_pictures is None:
        # the face the page's running text is set in: most characters of its long lines in body size
        faces: dict[str, int] = {}
        for ln in remaining:
            if len(ln.text) >= 30 and abs(ln.size - ref) <= 0.05 * ref:
                for c in ln.chars:
                    faces[c.font] = faces.get(c.font, 0) + 1
        splits = _join_figure_pieces(merged, clusters, shapes, remaining,
                            [ln for ln in remaining if not (ln.box[1] > t0 - 0.07 * ph or ln.box[3] < b0 + 0.06 * ph)],
                            ref, s.pw, list(code_boxes) + list(table_boxes), max(faces, key=faces.get) if faces else None)
    text_lines = len(remaining)
    for entry in merged:
        box, origin, _parts = entry
        inside = [ln for ln in remaining if _center_in(box, ln.box)]
        area = (box[2] - box[0]) * (box[3] - box[1])
        if origin == "vector" and area >= 0.5 * page_area and len(inside) > 5 and len(inside) >= 0.5 * text_lines:
            # A large vector "figure" holding most of the page's text is a background
            # panel (e.g. calibre's page-sized fill), not a figure.
            continue
        if (origin != "vector" and area >= 0.5 * page_area and len(inside) > 5 and len(inside) >= 0.5 * text_lines
                and _has_visible_text(page)
                and (sum(len(ln.text) >= 15 for ln in inside) >= 0.45 * len(inside)
                     or (sum(len(ln.text) for ln in inside if len(ln.text) >= 15) >= 0.6 * sum(len(ln.text) for ln in inside)
                         and _plain_picture(page, box)))):
            # Visible prose drawn over a large picture (a parchment texture) is the text
            # of the page; an OCR layer over a scan is invisible and keeps the image. Many
            # short lines (the star rows of a rating card) can outnumber the prose: then
            # the prose's share of the characters decides, if the picture is a plain
            # texture and not a photo with text set over it.
            continue
        if (origin != "vector" and area >= 0.5 * page_area and len(inside) > 5 and len(inside) >= 0.5 * text_lines
                and sum(len(ln.text) for ln in inside if len(ln.text) >= 15) >= 0.6 * sum(len(ln.text) for ln in inside)
                and _has_visible_text(page)):
            # Text set over a photo (a recipe over the dish): the photo stays a picture,
            # cut without the text, and the text is read as text (the plain-background
            # case was handled above)
            regions.append(Region("figure", box, [], {"origin": origin, "without_text": True}))
            continue
        if (origin != "vector" and area < SMALL_PICTURE * page_area and scan_pictures is None
                and any(_overlap(box, ln.box) and max(ln.size, ln.box[3] - ln.box[1]) >= DISPLAY_TYPE * ref for ln in remaining)):
            # A small picture under words in display type (the ornament of a chapter opener):
            # the words are the page's title, not a label of the picture. They stay text and
            # the picture is cut without them (ADR-104).
            regions.append(Region("figure", box, [], {"origin": origin, "without_text": True}))
            continue
        under = _text_under(box, remaining, ref)
        if under and origin == "vector":
            # text set under a picture runs across it and has no drawing under it: narrow
            # lines with paths below them (not the frame) are inside the drawing (the log
            # window of a dashboard), and it is not cut there
            cut = max(ln.box[3] for ln in remaining if id(ln) in under)
            below = [ln for ln in remaining if id(ln) in under]
            if max(ln.box[2] - ln.box[0] for ln in below) < 0.5 * (box[2] - box[0]) and (sum(1 for pt in _parts for it in members.get(tuple(pt), ())
                   if it[3] < cut - 2 and it[2] - it[0] < 0.85 * (box[2] - box[0])) >= 3
                    # ... or a drawing shows beside them that is no path (a shading, ADR-149)
                    or _drawn_beside(page, box, below, remaining, ref)):
                under = set()
        labels = [ln for ln in inside if id(ln) not in under]
        if under:
            # cut the picture above the text set inside its frame, clear of the 2pt crop
            # margin, so no sliver of the caption shows under the photo
            top = max(ln.box[3] for ln in remaining if id(ln) in under)
            box = (box[0], top + 3.5, box[2], box[3])
            # a line left below the cut is no label of the picture any more: it stays
            # text, so it is not lost to an alt text the cut picture does not show
            labels = [ln for ln in labels if _center_in(box, ln.box)]
        if origin != "raster" and any(_contains(pb, box, pad=12) for pb in placed):
            # a label that starts inside a placed drawing and runs out of it ("다른 작업
            # 흐름..." after the last arrow) is shown whole, not cut at the drawing's edge
            for ln in labels:
                box = _union(box, ln.box)
        # panels: where no character of a label stands on the cut
        cuts = sorted(x for x in splits.get(id(entry), ())
                      if box[0] + 2 * ref < x < box[2] - 2 * ref and not any(c.box[0] < x < c.box[2] for ln in labels for c in ln.chars))
        regions.append(Region("figure", box, labels, {"origin": origin, **({"split_x": cuts} if cuts else {})}))
        for ln in labels:
            remaining.remove(ln)
        if (box[2] - box[0]) * (box[3] - box[1]) > 0.6 * page_area and not labels:
            issues.append({"severity": "major", "rule": "figure.text_only_in_image", "message": "page-sized image without text layer; any text inside is not extracted", "block_id": None, "page_index": pindex, "bbox": None})
    s.vec, s.text_boxes = vec, text_boxes


def _formulas(s: _PageWork) -> None:
    """Displayed formulas, kept as pictures with their text as the alternative."""
    page_area, remaining, regions, vec = s.page_area, s.remaining, s.regions, s.vec
    for box, lines in _display_math(remaining, vec, page_area):
        alt, last = "", None
        for c in sorted((c for ln in lines for c in ln.chars if c.ch != "�"), key=lambda c: (round(c.box[0]), -c.box[3])):
            if last is not None and c.box[0] - last.box[2] > 0.25 * max(c.size, last.size):
                alt += " "  # a symbol without text between them (0.99 × 0.999999)
            alt, last = alt + c.ch, c
        regions.append(Region("figure", box, lines, {"origin": "vector", "alt": " ".join(alt.split()), "formula": True}))
        for ln in lines:
            remaining.remove(ln)


@dataclass
class _TextMeasure:
    """What the text left on a page measures: the sizes, pitches and edges its lines are told apart by."""
    body: float                  # the size of the body text
    pitch: float                 # the usual distance between two baselines
    pitch_of: dict[float, float]  # the same per text size: footnotes are set tighter (F-26)
    body_font: str
    body_lines: list[float]      # the baselines of the lines in body size
    lowest_body: float           # small print under this baseline is the footnote area
    column_right: float          # where a full line ends
    text_left: float
    next_of: dict[int, Line]     # by id of a line: the line after it
    mono: dict[int, bool]
    text_boxes: list
    b0: float
    ph: float


def _text_measure(s: _PageWork) -> _TextMeasure:
    body_hint, b0, t0, ph, remaining, regions = s.body_hint, s.b0, s.t0, s.ph, s.remaining, s.regions
    sizes = []
    for ln in remaining:
        sizes += [ln.size] * len(ln.text)
    body = statistics.median(sizes) if sizes else 10.0
    # Pages with long footnotes have more small text than body text (F-26): the body
    # size is the largest size holding a quarter of the characters, unless that is
    # far above the median (a title page).
    if sizes:
        hist: dict[float, int] = {}
        for sz in sizes:
            hist[round(sz * 2) / 2] = hist.get(round(sz * 2) / 2, 0) + 1
        big = [sz for sz, n in hist.items() if n >= 0.25 * len(sizes) and sz <= 1.25 * body]
        if big:
            body = max(body, max(big))
        # The book's body size wins when the page has text in it (F-26).
        if body_hint:
            near = [sz for sz in sizes if abs(sz - body_hint) <= 0.06 * body_hint]
            if len(near) >= 30:
                body = statistics.median(near)
    gaps = [a.baseline - b_.baseline for a, b_ in zip(remaining, remaining[1:]) if 0 < a.baseline - b_.baseline < 3 * max(a.size, 1)]
    pitch = statistics.median(gaps) if gaps else 1.4 * body
    # line pitch per text size: footnotes are set tighter than the body (F-26)
    by_size: dict[float, list[float]] = {}
    for a_, b2 in zip(remaining, remaining[1:]):
        g = a_.baseline - b2.baseline
        if round(a_.size * 2) == round(b2.size * 2) and 0 < g < 3 * max(a_.size, 1):
            by_size.setdefault(round(a_.size * 2) / 2, []).append(g)
    pitch_of = {k: statistics.median(v) for k, v in by_size.items() if len(v) >= 3}
    fonts: dict[str, int] = {}
    for ln in remaining:
        for c in ln.chars:
            fonts[c.font] = fonts.get(c.font, 0) + 1
    body_font = max(fonts, key=fonts.get) if fonts else ""
    # a note in small Hangul with larger Latin ("1 에스더 서든(Esther Surden)이 ...")
    # is not a body line: all its Hangul or kana is small print
    body_lines = [ln.baseline for ln in remaining if ln.size >= 0.95 * body
                  and not (any(_wide(c.ch) for c in ln.chars) and max(c.size for c in ln.chars if _wide(c.ch)) <= 0.8 * body)
                  and not (ln.box[1] > t0 - 0.06 * ph or ln.box[3] < b0 + 0.07 * ph)]
    # a displayed formula is body matter: the text under it is not small print below the body
    body_lines += [ln.baseline for rg in regions if rg.extra.get("formula") for ln in rg.lines
                   if not (ln.box[1] > t0 - 0.06 * ph or ln.box[3] < b0 + 0.07 * ph)]
    lowest_body = min(body_lines) if body_lines else t0
    rights = sorted(ln.box[2] for ln in remaining)
    column_right = rights[int(0.9 * (len(rights) - 1))]
    next_of = {id(x): y for x, y in zip(remaining, remaining[1:])}
    text_left = min(x.x0 for x in remaining)
    return _TextMeasure(body, pitch, pitch_of, body_font, body_lines, lowest_body, column_right, text_left, next_of, s.mono, s.text_boxes, b0, ph)


def _page_furniture(remaining: list[Line], b0: float, ph: float) -> set[int]:
    """The ids of the lines that are furniture of the page, not its text: the items of a header
    bar near the top, and a thumb index written down the margin."""
    # a header bar near the top: short items on one baseline far apart
    # ("제 5 장 | 간단한 미분 계산해보기 ... 접선의 기울기")
    bar = set()

    def in_column(x: Line) -> bool:  # a line of a text column, not a lone header item
        return any(o is not x and abs(o.x0 - x.x0) <= 2 and 0 < abs(x.baseline - o.baseline) <= 1.8 * x.size
                   for o in remaining)

    # vertical writing (a thumb index down the margin): upright glyphs stacked one
    # or two to a line at the same x; short labels beside the stack go with it
    tiny = sorted((ln for ln in remaining if len(ln.text.strip()) <= 3), key=lambda x: -x.baseline)
    stacks: list[list[Line]] = []
    for ln in tiny:
        st = next((g for g in stacks if abs(g[-1].x0 - ln.x0) <= 3 and 0 < g[-1].baseline - ln.baseline <= 2 * ln.size), None)
        if st:
            st.append(ln)
        else:
            stacks.append([ln])
    stacks = [g for g in stacks if len(g) >= 4]
    stacked = {id(x) for g in stacks for x in g}
    for a in remaining:
        for b_ in remaining:
            # a glyph of a vertical thumb index is no header item: a formula fragment
            # level with it is not page furniture ("nxn-1" beside "【")
            if (a is not b_ and abs(a.baseline - b_.baseline) <= 1 and len(a.text) <= 25 and len(b_.text) <= 25
                    and b_.x0 - a.box[2] >= 4 * min(a.size, b_.size) and a.box[1] > b0 + 0.75 * ph
                    and not (in_column(a) or in_column(b_)) and id(a) not in stacked and id(b_) not in stacked):
                bar.update((id(a), id(b_)))
    if stacks:
        edge = min(x.x0 for g in stacks for x in g) - 3
        # only in a margin: no longer line runs into the stack
        if not any(len(x.text) > 6 and x.x0 < edge < x.box[2] for x in remaining):
            for g in stacks:
                bar.update(id(x) for x in g)
            bar.update(id(x) for x in remaining if x.x0 >= edge and len(x.text.strip()) <= 6)
    return bar


def _own_face(ln: Line) -> str | None:
    """The face a line is set in, when all its letters but a leading number are: a dash or
    a bracket falls to another face ("A사 — 보고는 …"), and so does the number of a step
    ("5." in bold before its title)."""
    letters = [c for c in ln.chars if c.ch.isalpha()]
    if not letters:
        return None
    face = letters[0].font
    return face if face and all(c.font == face for c in letters) else None


def _line_kind(ln: Line, m: _TextMeasure, prev_line: Line | None, current_kind: str | None) -> str:
    """What a line of text is, by itself and the lines around it: a caption, a heading, a list
    item, a footnote or a line of a paragraph. The first rule that holds decides, so the
    order of the rules is part of them."""
    b0, ph, mono, next_of, body, pitch, body_font = m.b0, m.ph, m.mono, m.next_of, m.body, m.pitch, m.body_font
    body_lines, lowest_body, column_right, text_left = m.body_lines, m.lowest_body, m.column_right, m.text_left
    in_box = any(_center_in(tb, ln.box) for tb in m.text_boxes)
    # a numbered line low on the page with only notes or the folio under it is a
    # note ("24 https://etcd.io/" over "25 https://consul.io/"), not a label over
    # its text ("3. 데이터의 품질과 흐름 관리" over a body line)
    nxt_ = next_of.get(id(ln))
    low_note = (bool(_FOOTNOTE_START.match(ln.text)) and ln.box[3] < b0 + 0.2 * ph
                and (nxt_ is None or nxt_.baseline > ln.baseline or bool(_FOOTNOTE_START.match(nxt_.text))
                     or _print_size(nxt_) <= 0.88 * body or nxt_.box[3] < b0 + 0.07 * ph))
    if (cm := _CAPTION.match(ln.text)) and not _CAPTION_IN_TEXT.match(ln.text, cm.end()):
        kind = "caption"
    elif (_CAPTION_UNNUMBERED.match(ln.text) and len(ln.text) <= 40 and not _SENTENCE_END.search(ln.text)
          and ln.chars[0].font and _BOLD_NAME.search(ln.chars[0].font)):
        kind = "caption"
    elif _print_size(ln) >= 1.2 * body and len(ln.text) <= 80 and not _STATEMENT_END.search(ln.text):
        # by its Hangul or kana when it has some: inline code in a face with tall
        # glyph boxes ("json, toml, yaml") does not make a body line a heading
        kind = "heading"
    elif (len(ln.text) <= 40 and not _SENTENCE_END.search(ln.text) and not _ENUM.match(ln.text)
          and not _BULLET.match(ln.text) and not mono[id(ln)]
          and ln.box[2] < column_right - 3 * ln.size
          # "땅콩죽 154", "될 수 있다34", "쌀 2홉", "손에는,", a URL or an e-mail address
          and not re.search(r"\d\s*$|(^|\s)[\d½¼¾⅓⅔]\S*\s*$|[,，、]\s*$|://|@", ln.text)
          and not _FOOTNOTE_START.match(ln.text) and not ln.text.startswith(("#", "//", "/*", "{", "}", "$", "<"))
          and (nxt := next_of.get(id(ln))) is not None and not mono[id(nxt)] and len(nxt.text) >= 8
          and ln.size >= 1.1 * nxt.size and ln.baseline - nxt.baseline <= 2.5 * pitch
          and not _CAPTION.match(nxt.text)
          and (nn := next_of.get(id(nxt))) is not None and abs(nn.x0 - nxt.x0) <= 1.5 * nxt.size
          and abs(nn.size - nxt.size) <= 0.05 * nxt.size):
        # the title of an aside box: a short line larger than the box text right
        # under it (two lines or more of it), though not larger than the page's
        # body text, which box text is set smaller than ("LangChain과 LangGraph v1
        # 릴리스" over the column's text); table-of-contents rows end in a number
        kind = "heading"
    elif (_ENUM.match(ln.text) and len(ln.text) <= 60 and not _SENTENCE_END.search(ln.text) and not mono[id(ln)]
          and ln.chars[-1].font == ln.chars[0].font and ln.box[2] < column_right - 3 * ln.size
          and (nxt := next_of.get(id(ln))) is not None and not mono[id(nxt)] and len(nxt.text) >= 8
          and nxt.chars[0].font != ln.chars[0].font and ln.size >= 1.1 * nxt.size
          and abs(nxt.x0 - ln.x0) <= 1.5 * ln.size and ln.baseline - nxt.baseline <= 2.5 * pitch
          and not _CAPTION.match(nxt.text)):
        # a numbered step title in a panel, larger and in another face than the text
        # under it ("① EKS 클러스터의 OpenID Connect 공급자 기능을 활성화하고 IAM과
        # 연결" over 9.4pt panel text, BK-B; ADR-063): not the first line of a paragraph
        kind = "heading"
    elif _CHAPTER_TITLE.match(ln.text) and len(ln.text) <= 50 and not _SENTENCE_END.search(ln.text):
        kind = "heading"  # "第9章 Nuxtの開発環境を構築する" in body size (F-29)
    elif (_SECTION_HEAD.match(ln.text) and not _SENTENCE_END.search(ln.text) and not mono[id(ln)]
          and ((len(ln.text) <= 40 and (prev_line is None or prev_line.baseline - ln.baseline > 1.3 * pitch))
               or (len(ln.text) <= 80 and current_kind == "heading" and prev_line is not None
                   and abs(prev_line.size - ln.size) <= 0.03 * ln.size and prev_line.chars[0].font == ln.chars[0].font))):
        # "2.2.2 プロジェクトの生成": a numbered section title set apart from the text,
        # even when its size and font tell nothing (F-29); or right under a title set
        # like it (a chapter's list of its sections: "3.1 …" / "3.2 …" / "3.3 …")
        kind = "heading"
    elif (len(ln.text) <= 20 and not _SENTENCE_END.search(ln.text) and not _ENUM.match(ln.text)
          and ln.box[2] < column_right - 3 * ln.size and sum(ch.isalpha() for ch in ln.text) >= 2
          and not _FOLIO_ONLY.match(ln.text) and not ln.text.startswith(("#", "//", "{", "}", "$", "<", "-", "*"))
          and not low_note
          and not (next_of.get(id(ln)) is not None and mono[id(next_of[id(ln)])])
          and not _BULLET.match(ln.text) and not mono[id(ln)] and ln.x0 <= text_left + 1.5 * ln.size
          and (prev_line is None or prev_line.baseline - ln.baseline > 1.3 * pitch)
          and next_of.get(id(ln)) is not None and len(next_of[id(ln)].text) >= 8
          and ln.baseline - next_of[id(ln)].baseline <= 2.5 * pitch):
        # a short label on its own line before the text ("◇概要" with the mark drawn
        # as a picture): a sub-heading (F-30)
        kind = "heading"
    elif _BULLET.match(ln.text):
        kind = "list"
    elif (len(ln.text) <= 20 and not _SENTENCE_END.search(ln.text) and not _ENUM.match(ln.text)
          and not mono[id(ln)] and all(c.font and _BOLD_NAME.search(c.font) for c in ln.chars)
          and not _BOLD_NAME.search(body_font or "")
          and (nxt := next_of.get(id(ln))) is not None
          and (len(nxt.text) >= 8 or (nn := next_of.get(id(nxt))) is None
               or (abs(nn.x0 - nxt.x0) <= 1 and nn.chars[0].font == nxt.chars[-1].font)
               # one short value between two labels ("대체 식재료" / "실파 ▶ 부추" / "요리 팁")
               or (abs(nn.x0 - ln.x0) <= 1 and nn.chars[0].font == ln.chars[0].font
                   and all(c.font == ln.chars[0].font for c in nn.chars)))
          and nxt.chars[0].font != ln.chars[-1].font and ln.x0 <= nxt.x0 + 1.5 * ln.size
          and (prev_line is None or prev_line.chars[-1].font != ln.chars[0].font)):
        # a short line wholly in a bold face between lines of other fonts: a
        # sub-heading in body size ("데커레이터" in a column box)
        kind = "heading"
    elif (len(ln.text) <= 40 and not _SENTENCE_END.search(ln.text) and not _ENUM.match(ln.text)
          and not mono[id(ln)] and not low_note and sum(ch.isalpha() for ch in ln.text) >= 2
          and not _FOLIO_ONLY.match(ln.text) and not ln.text.startswith(("#", "//", "/*", "{", "}", "$", "<", "-", "*"))
          and not re.search(r"\d\s*$|[,，、:：]\s*$|://|@", ln.text)
          and (face := _own_face(ln)) is not None and face != body_font
          and ln.box[2] < column_right - 3 * ln.size
          and prev_line is not None and 1.3 * pitch < prev_line.baseline - ln.baseline
          and (nxt := next_of.get(id(ln))) is not None and not mono[id(nxt)] and len(nxt.text) >= 20
          and all(c.font != face for c in nxt.chars if c.ch.isalnum())
          and 0 < ln.baseline - nxt.baseline <= 2.5 * pitch and ln.baseline - nxt.baseline < prev_line.baseline - ln.baseline + 0.1 * pitch
          and ln.size >= nxt.size - 0.05 * nxt.size and abs(ln.x0 - nxt.x0) <= 1.5 * ln.size
          and not _CAPTION.match(nxt.text)):
        # a short line wholly in a face of its own, set apart from the text over it and
        # close over the text it heads, which has none of that face: a sub-heading in
        # body size, whatever its face is called ("Identifying Binary Files" in a bold
        # serif, a case title in a subset face without a name)
        kind = "heading"
    elif (ln.size >= 1.05 * body and len(ln.text) <= 40 and ln.chars[0].font != body_font
          and ln.chars[-1].font == ln.chars[0].font
          and not _SENTENCE_END.search(ln.text) and not _ENUM.match(ln.text) and not mono[id(ln)]):
        # a sub-heading set slightly larger in its own font ("구현", F-25)
        kind = "heading"
    elif in_box:
        kind = "paragraph"
    elif _print_size(ln) <= 0.88 * body and (ln.baseline < lowest_body or (not body_lines and ln.box[3] < b0 + 0.3 * ph)):
        # small text below every body-size line is the footnote area, however tall (F-26)
        kind = "footnote"
    elif ln.box[3] < b0 + 0.2 * ph and (
            (_FOOTNOTE_START.match(ln.text) and prev_line is not None and prev_line.baseline - ln.baseline > 1.8 * pitch)
            or current_kind == "footnote"):
        # body-size footnotes: numbered, low on the page, set apart from the text (F-25)
        kind = "footnote"
    else:
        kind = "paragraph"
    return kind


def _text_blocks(s: _PageWork) -> None:
    """The text no stage took: artifacts, captions, headings, lists, footnotes, paragraphs."""
    b0, t0, ph, remaining, regions = s.b0, s.t0, s.ph, s.remaining, s.regions
    if not remaining:
        return
    m = _text_measure(s)
    body, pitch, pitch_of, column_right = m.body, m.pitch, m.pitch_of, m.column_right
    block: list[Line] = []

    level = [0]
    line_items: list[Region] = []

    def close_block(kind="paragraph"):
        if kind == "paragraph" and _ragged_list(block):
            # one item per line (an ingredient list): each line is its own paragraph
            rows: list[list[Line]] = []
            for ln in block:
                if rows and abs(rows[-1][-1].baseline - ln.baseline) <= 0.3 * ln.size:
                    rows[-1].append(ln)
                else:
                    rows.append([ln])
            block.clear()
            for row in rows:
                block.extend(row)
                close_block("list_line")
            return
        item = kind == "list_line"
        if item:
            kind = "paragraph"
        if block:
            bx = (min(ln.box[0] for ln in block), min(ln.box[1] for ln in block), max(ln.box[2] for ln in block), max(ln.box[3] for ln in block))
            regions.append(Region(kind, bx, list(block), {"level": level[0]} if level[0] else {}))
            if item:
                line_items.append(regions[-1])
        block.clear()
        level[0] = 0

    current_kind = None
    prev_line = None
    bar = _page_furniture(remaining, b0, ph)
    for ln in remaining:
        top_zone = ln.box[1] > t0 - 0.06 * ph or id(ln) in bar
        bottom_zone = ln.box[3] < b0 + 0.07 * ph or (ln.box[3] < b0 + 0.12 * ph and bool(_FOLIO_ONLY.match(ln.text)))
        if (top_zone or bottom_zone) and len(ln.text) <= 60:
            close_block(current_kind or "paragraph")
            current_kind = None
            regions.append(Region("page_artifact", ln.box, [ln]))
            continue
        kind = _line_kind(ln, m, prev_line, current_kind)
        # A one-line bullet item that stops well short of the column in its own font is a
        # label ("• 목적지(Destination)"); the indented lines under it are its description.
        label_item = (bool(block) and len(block) == 1 and current_kind == "list" and kind == "paragraph"
                      and block[0].chars[-1].font != ln.chars[0].font
                      and block[0].box[2] < column_right - 4 * block[0].size)
        # Small print low on the page is read as a footnote: under a bullet item in the
        # same size it is the item's wrapped line all the same.
        wrapped_small = (kind == "footnote" and bool(block) and not _FOOTNOTE_START.match(ln.text)
                         and abs(ln.size - block[-1].size) <= 0.05 * ln.size)
        hanging = (bool(block) and current_kind == "list" and (kind == "paragraph" or wrapped_small) and not label_item
                   and ln.x0 > block[0].x0 + 0.5 * ln.size and block[-1].baseline - ln.baseline <= 1.45 * pitch)
        if hanging:
            # a wrapped line of a bullet item, indented under its text (F-21)
            kind, new_item = "list", False
        else:
            new_item = (kind in ("list", "caption") or kind != current_kind or bool(_ENUM.match(ln.text))
                    or (kind == "heading" and bool(_SECTION_HEAD.match(ln.text)))
                    or (kind == "footnote" and bool(_FOOTNOTE_START.match(ln.text))
                        and not (block and ln.x0 > min(x.x0 for x in block) + 0.5 * ln.size)))
        # A one-line bullet item in its own font, with the next line not indented under
        # it, is a run-in title ("￭ 웹 서버 소프트웨어"): the description is its own paragraph.
        if (not hanging and block and len(block) == 1 and current_kind == "list" and kind == "paragraph"
                and block[0].chars[-1].font != ln.chars[0].font):
            new_item = True
        same_line = bool(block) and abs(ln.baseline - block[-1].baseline) <= 0.3 * ln.size and ln.x0 > block[-1].box[2] - 1
        if same_line:  # one visual line split by the text layer (e.g. at a superscript)
            new_item = False
        lp = pitch_of.get(round(ln.size * 2) / 2) or max(pitch_of.get(round(body * 2) / 2, pitch) if ln.size > 0.8 * body else pitch,
                                                        1.5 * ln.size)
        gap_break = not same_line and bool(block) and (
            block[-1].baseline - ln.baseline > 1.45 * lp
            or ln.baseline > block[-1].baseline + 0.5 * ln.size
            # a short line ending a sentence closes the paragraph even when paragraph
            # spacing is tight (F-25)
            or (kind == "paragraph" and current_kind == "paragraph" and _SENTENCE_END.search(block[-1].text)
                and block[-1].box[2] < column_right - 2 * block[-1].size)
            # paragraphs set apart by a few points more than the line pitch: a justified
            # last line reaches the margin, so only the spacing shows the break (model
            # review of KO-GO: 1.2 to 1.4 pitches, under the 1.45 above)
            or (kind == "paragraph" and current_kind == "paragraph" and _FULL_STOP.search(block[-1].text)
                and block[-1].baseline - ln.baseline > lp + 0.35 * ln.size)
            # first-line indent; not for the hanging indent under "①"/"￭" items
            # (only after a line that ends a sentence or stops short: a full line cut
            # mid-sentence continues whatever the next line's indent, F-28)
            or (kind == "paragraph" and ln.x0 - min(x.x0 for x in block) > 0.8 * ln.size
                and not (_ENUM.match(block[0].text) or _BULLET.match(block[0].text))
                and (_SENTENCE_END.search(block[-1].text) or block[-1].box[2] < column_right - 2 * block[-1].size))
        )
        desc = label_item and ln.x0 > block[0].x0 + 0.5 * ln.size
        if block and (new_item or gap_break):
            close_block(current_kind or "paragraph")
        if not block:
            level[0] = 1 if desc else 0  # description under a bullet label (F-28)
        block.append(ln)
        current_kind = kind
        prev_line = ln
    close_block(current_kind or "paragraph")
    if line_items:
        regions = _split_like_items(regions, line_items)
    s.regions = regions


def _listing_rules(s: _PageWork) -> None:
    """A rule right over a listing opens it and one right under closes it (ADR-111)."""
    pw, regions, drawn_rules = s.pw, s.regions, s.drawn_rules
    # a rule right over a listing opens it and one right under closes it: the listing
    # does not come from the page before or run on to the next (ADR-111)
    for rg in regions:
        if rg.kind != "code":
            continue
        l, b, r, t = rg.box
        across = [ln for ln in drawn_rules if ln[2] - ln[0] >= 0.3 * pw and ln[0] < r and ln[2] > l]
        rg.extra["ruled"] = [side for side, near in (("over", lambda y: t - 2 <= y <= t + LISTING_RULE), ("under", lambda y: b - LISTING_RULE <= y <= b + 2))
                             if any(near((ln[1] + ln[3]) / 2) for ln in across)]
        box = rg.extra.get("container")
        if box is not None and "command_box" not in rg.extra:  # a command box is held by its rules
            rg.extra["boxed"] = (max(0.0, box[3] - t), max(0.0, b - box[1]))


def _classify_page(page, lines: list[Line], issues: list[dict], pindex: int, body_hint: float | None = None,
                   scan_pictures: list[tuple] | None = None, scan_rules: tuple[list, list] | None = None,
                   asides: list | None = None) -> list[Region]:
    """The regions of one page. The stages run in this order, and each reads what the ones
    before left in ``remaining``: code first, then tables, figures and formulas, then text."""
    s = _page_work(page, lines, issues, pindex, body_hint, scan_pictures, scan_rules, asides)
    _command_boxes_as_code(s)
    _code_boxes(s)
    _code_runs(s)
    _aside_boxes(s)
    _rects_to_paths(s)
    _ruled_tables(s)
    _figures(s)
    _formulas(s)
    _text_blocks(s)
    _listing_rules(s)
    return s.regions


def _split_like_items(regions: list[Region], items: list[Region]) -> list[Region]:
    """Short blocks in the style of a one-item-per-line list on the page are split the
    same way ("토마토케첩 3" / "칠리소스 1" / "머스터드 1" beside an ingredient list),
    unless they read as wrapped text: a line ends between words or at a comma, or the
    lines before the last are flush right."""
    styles = {(rg.lines[0].chars[0].font, round(rg.lines[0].size, 1)) for rg in items if rg.lines[0].chars}
    # the measure of each style: its widest line on the page (a wrapped line fills it)
    measure: dict[tuple, float] = {}
    for rg in regions:
        for ln in rg.lines:
            if ln.chars:
                st = (ln.chars[0].font, round(ln.size, 1))
                measure[st] = max(measure.get(st, 0.0), ln.box[2] - ln.x0)
    out: list[Region] = []
    for rg in regions:
        rows: list[list[Line]] = []
        for ln in rg.lines:
            if rows and abs(rows[-1][-1].baseline - ln.baseline) <= 0.3 * ln.size:
                rows[-1].append(ln)
            else:
                rows.append([ln])
        ok = (rg.kind == "paragraph" and rg not in items and len(rows) >= 2 and all(ln.chars for ln in rg.lines)
              and all(abs(r[0].x0 - rows[0][0].x0) <= 1.5 for r in rows)
              and all((ln.chars[0].font, round(ln.size, 1)) in styles for ln in rg.lines)
              and not any(r[-1].raw[-1:].isspace() or r[-1].text.rstrip().endswith((",", "，", "、")) for r in rows[:-1]))
        if ok:
            right = max(ln.box[2] for ln in rg.lines)
            if len(rows) >= 3:
                ok = sum(right - r[-1].box[2] <= 1 for r in rows[:-1]) <= 1
            else:
                x0 = rows[0][0].x0
                first, nxt = rows[0][-1], rows[1][0]
                st = (first.chars[0].font, round(first.size, 1))
                room = measure.get(st, 0.0) - (first.box[2] - x0)
                ok = (any(abs(it.lines[0].x0 - x0) <= 1
                          and min(abs(it.box[1] - rg.box[3]), abs(rg.box[1] - it.box[3])) <= 2 * rows[0][0].size
                          for it in items)
                      # the next line's first character would have fitted on the first
                      or room >= nxt.chars[0].box[2] - nxt.chars[0].box[0] + 0.5)
        if not ok:
            out.append(rg)
            continue
        for r in rows:
            bx = (min(ln.box[0] for ln in r), min(ln.box[1] for ln in r), max(ln.box[2] for ln in r), max(ln.box[3] for ln in r))
            out.append(Region("paragraph", bx, r, dict(rg.extra)))
    return out


def _text_under(box, lines: list[Line], ref: float | None = None) -> set[int]:
    """Lines in the bottom of a picture that are text set under it (a step caption close
    under its photo, inside the image frame): a column of lines at line pitch that goes
    on below the picture, or a paragraph of three lines or more. Not short labels."""
    h = box[3] - box[1]
    low = box[1] + 0.4 * h
    out: set[int] = set()
    # labels side by side on one baseline come out as one line ("종합 보고서 … 종합 보고서",
    # KO-AGENTOPS 155쪽): a wide gap inside a line marks labels, not running text
    lines = [ln for ln in lines if not any(b_.box[0] - a.box[2] > 2 * max(a.size, b_.size) for a, b_ in zip(ln.chars, ln.chars[1:]))]
    if ref:
        # print well under the body size is a drawing's own notes (KO-SCENARIO 221쪽,
        # 5.8 pt in a relation chart), not text set under a picture
        lines = [ln for ln in lines if ln.size >= 0.6 * ref]
    for ln in lines:
        if id(ln) in out or not _center_in(box, ln.box) or ln.box[3] > low:
            continue
        grp, k = [ln], 0
        while k < len(grp):
            g = grp[k]
            for o in lines:
                if (all(o is not x for x in grp) and abs(o.size - g.size) <= 0.1 * g.size
                        and 0 < abs(g.baseline - o.baseline) <= 2 * g.size and o.x0 < g.box[2] and o.box[2] > g.x0):
                    grp.append(o)
            k += 1
        if sum(len(o.text.strip()) >= 6 for o in grp) < 0.6 * len(grp):
            continue  # short labels and numbers (axis ticks, coordinates) stay with the picture
        centres = [(o.box[0] + o.box[2]) / 2 for o in grp]
        if (len(grp) >= 3 and max(len(o.text.strip()) for o in grp) <= 15 and max(centres) - min(centres) <= 1.5
                and max(o.x0 for o in grp) - min(o.x0 for o in grp) >= 0.4 * ln.size):
            continue  # labels centred in a stack of boxes (KO-AGENTOPS 412쪽 "Human Message" …), not a paragraph
        below = any(not _center_in(box, o.box) and o.baseline < ln.baseline for o in grp)
        if below or (len(grp) >= 3 and sum(len(o.text) for o in grp) >= 30):
            out.update(id(o) for o in grp if _center_in(box, o.box) and o.box[3] <= low)
    return out


def _ragged_list(block: list[Line]) -> bool:
    """Lines broken by hand, one item to a line ("풋고추 1/2개" / "홍고추 1/2개"): after
    most lines the next line's first character (or first word, after a break between
    words) would have fitted, so the breaks are not wrapping."""
    rows: list[Line] = []
    for ln in block:
        if rows and abs(rows[-1].baseline - ln.baseline) <= 0.3 * ln.size:
            continue
        rows.append(ln)
    if len(rows) < 3 or any(abs(r.x0 - rows[0].x0) > 1.5 for r in rows):
        return False  # set flush left; centred labels in a diagram are not a list
    right = max(ln.box[2] for ln in block)
    hard = 0
    for a, b_ in zip(rows, rows[1:]):
        last = max((x for x in block if abs(x.baseline - a.baseline) <= 0.3 * a.size), key=lambda x: x.box[2])
        if not b_.chars:
            continue
        if last.raw[-1:].isspace():
            word = b_.chars[: next((k for k, c in enumerate(b_.chars) if k and c.space_before), len(b_.chars))]
            need = word[-1].box[2] - word[0].box[0] + 0.25 * b_.size
        else:
            need = b_.chars[0].box[2] - b_.chars[0].box[0]
        if right - last.box[2] >= 0.9 * need:
            hard += 1
    return hard >= 2 and hard >= 0.6 * (len(rows) - 1)


def _xy_order(regions: list[Region]) -> list[Region]:
    """Reading order by recursive XY-cut: bands split by horizontal gaps are read top to
    bottom, columns split by vertical gaps inside a band left to right; what cannot be
    cut is read top to bottom, then left to right. Columns of short items side by side
    (ingredient lists, a grid of step photos) are read one column at a time."""
    def key(rg):
        return (-round(rg.box[3], 0), rg.box[0])

    def groups(rgs, lo, hi):
        spans = sorted(((lo(rg), hi(rg), rg) for rg in rgs), key=lambda t: t[0])
        out, end = [], None
        for a, b_, rg in spans:
            if out and a < end:
                out[-1].append(rg)
                end = max(end, b_)
            else:
                out.append([rg])
                end = b_
        return out

    def cut(rgs, depth=0):
        if len(rgs) <= 1 or depth > 40:
            return sorted(rgs, key=key)
        bands = groups(rgs, lambda rg: -rg.box[3] + 0.5, lambda rg: -rg.box[1] - 0.5)  # top to bottom
        # a row of headings belongs to the band under it (one heading over each column)
        k = 0
        while k < len(bands) - 1:
            if all(rg.kind == "heading" for rg in bands[k]):
                bands[k:k + 2] = [bands[k] + bands[k + 1]]
            else:
                k += 1
        # the tail of one column running below its neighbours belongs to the band above
        k = 1
        while k < len(bands):
            above = groups(bands[k - 1], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)
            x0, x1 = min(rg.box[0] for rg in bands[k]), max(rg.box[2] for rg in bands[k])
            gap = min(rg.box[1] for rg in bands[k - 1]) - max(rg.box[3] for rg in bands[k])
            hit = [c for c in above if min(rg.box[0] for rg in c) < x1 and max(rg.box[2] for rg in c) > x0]
            sizes = [ln.size for rg in bands[k] for ln in rg.lines]
            if len(above) > 1 and len(hit) == 1 and sizes and gap < 2 * max(sizes):
                bands[k - 1:k + 1] = [bands[k - 1] + bands[k]]
            else:
                k += 1
        # a row of pictures over a row of captions in the same columns: read each picture
        # with its caption (a grid of step photos)
        k = 1
        while k < len(bands):
            ca = groups(bands[k - 1], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)
            cb = groups(bands[k], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)
            if (all(rg.kind == "figure" for rg in bands[k - 1]) and len(ca) == len(cb) >= 2
                    and all(min(r.box[0] for r in a) < max(r.box[2] for r in b_) and min(r.box[0] for r in b_) < max(r.box[2] for r in a)
                            for a, b_ in zip(ca, cb))
                    and len(groups(bands[k - 1] + bands[k], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)) == len(ca)):
                bands[k - 1:k + 1] = [bands[k - 1] + bands[k]]
            else:
                k += 1
        # Two bands of the same columns, each column holding several blocks, are one run
        # of columns whose gaps happen to line up (an index: "AZ 구성" ends where "Dynamic
        # Provisioning" does, then "B" and "E" start): read column by column (ADR-062).
        # A row with a single block in a column (a term beside its description) stays a row,
        # and so does a band with a picture in it (a grid of numbered step photos).
        def n_blocks(col):
            return sum(len(r.extra["members"]) if r.kind == "stack" else 1 for r in col)

        k = 1
        while k < len(bands):
            ca = groups(bands[k - 1], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)
            cb = groups(bands[k], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)
            if (len(ca) == len(cb) >= 2 and all(n_blocks(c) >= 2 for c in ca + cb)
                    and all(r.kind in ("stack", "paragraph", "heading", "list") for r in bands[k - 1] + bands[k])
                    and all(abs(min(r.box[0] for r in a) - min(r.box[0] for r in b_)) <= 3 for a, b_ in zip(ca, cb))
                    and len(groups(bands[k - 1] + bands[k], lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)) == len(ca)):
                bands[k - 1:k + 1] = [bands[k - 1] + bands[k]]
            else:
                k += 1
        if len(bands) > 1:
            return [x for band in bands for x in cut(band, depth + 1)]
        cols = groups(rgs, lambda rg: rg.box[0] + 0.5, lambda rg: rg.box[2] - 0.5)
        if len(cols) > 1:
            return [x for col in cols for x in cut(col, depth + 1)]
        return sorted(rgs, key=key)

    # Text blocks stacked at one x with line spacing between them (the items of a list,
    # a heading over its text) are cut as one unit, so a column of them is not sliced
    # into rows that interleave with the next column.
    units: list[Region] = []
    for rg in sorted(regions, key=key):
        if rg.kind in ("paragraph", "heading", "list") and rg.lines:
            size = max(ln.size for ln in rg.lines)
            u = next((u for u in units if u.kind == "stack" and abs(u.lines[-1].x0 - rg.lines[0].x0) <= 1.5
                      and -0.5 <= u.extra["bottom"] - rg.box[3] <= 1.5 * size), None)
            if u is not None:
                u.extra["members"].append(rg)
                u.box = _union(u.box, rg.box)
                u.lines = rg.lines
                u.extra["bottom"] = rg.box[1]
                continue
            units.append(Region("stack", rg.box, rg.lines, {"members": [rg], "bottom": rg.box[1]}))
        else:
            units.append(rg)
    for u in units:
        if u.kind == "stack" and len(u.extra["members"]) == 1:
            units[units.index(u)] = u.extra["members"][0]
    out: list[Region] = []
    for u in cut(units):
        out.extend(u.extra["members"] if u.kind == "stack" else [u])
    return out


def _cap_link(regions: list[Region]) -> None:
    targets = [rg for rg in regions if rg.kind in ("figure", "table", "code")]
    for rg in regions:
        if rg.kind != "caption" or not targets:
            continue
        def dist(t):
            return min(abs(rg.box[1] - t.box[3]), abs(t.box[1] - rg.box[3]))
        best = min(targets, key=dist)
        if dist(best) <= 60:
            rg.extra["target"] = best


# -------------------------------------------------------------------------- public


def book_body_size(pdf_path: Path | str, sample: int = 40) -> float | None:
    """Body text size of the whole book: the most common character size (0.5 pt bins)
    over pages spread through the book, monospace lines excluded (F-26)."""
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        n = len(pdf)
        idx = sorted({int(i * n / sample) for i in range(sample)}) if n > sample else list(range(n))
        hist: dict[float, list[float]] = {}
        for pi in idx:
            page = pdf[pi]
            tp = page.get_textpage()
            try:
                for ln in _page_lines(tp):
                    if _is_mono(ln):
                        continue
                    for c in ln.chars:
                        if not c.ch.isspace():
                            hist.setdefault(round(c.size * 2) / 2, []).append(c.size)
            finally:
                tp.close()
                page.close()
    finally:
        pdf.close()
    if not hist:
        return None
    best = max(hist.values(), key=len)
    return round(statistics.median(best), 2)


def extract(pdf_path: Path | str, pages: list[int] | None = None, body_hint: float | None = None,
            ocr_lang: str | None = None) -> dict:
    """Return a Book IR dict (``schemas/book-ir.schema.json``) for the given pages.

    ``body_hint`` is the book's body text size; it is computed from the whole book
    when not given, so a page subset is classified like the full book.

    With ``ocr_lang`` ("ko", "ja", "en") an upright page without a text layer is read
    by the OCR engine (``engines.ocr``, ADR-086); ``ocr_pages`` of the result lists
    those pages. Their blocks carry the transform ``ocr``.

    A page that raises is kept as one picture with a critical issue ``page.failed``
    and listed in ``failed_pages``; the other pages are read as usual.
    """
    pdf_path = Path(pdf_path)
    if body_hint is None:
        body_hint = book_body_size(pdf_path)
    pdf = pdfium.PdfDocument(str(pdf_path))
    try:
        n = len(pdf)
        pages = list(range(n)) if pages is None else pages
        geoms, blocks, issues, marks, scripts, ocr_pages = [], [], [], [], [], []
        failed: list[int] = []
        for done, pi in enumerate(pages):
            progress.report("native", done, len(pages))
            page = pdf[pi]
            try:
                crop, rot = crop_box(page), page.get_rotation()
                m = user_to_canonical(crop, rot)
                cw_, ch_ = canonical_size(crop, rot)
                geoms.append({
                    "page_index": pi, "printed_page_label": pdf.get_page_label(pi) or None,
                    "mediabox": [round(v, 4) for v in media_box(page)], "cropbox": [round(v, 4) for v in crop],
                    "rotation": rot, "canonical_width": round(cw_, 4), "canonical_height": round(ch_, 4),
                    "user_to_canonical": [round(v, 6) for v in m],
                })
                # A page that cannot be read does not stop the book: what it added is taken back,
                # the page is kept as one picture (or left out if that fails too) and the failure
                # is a critical issue of the page. It is not cached, so the next run tries again.
                keep = (len(blocks), len(issues), len(marks), len(scripts), len(ocr_pages))
                try:
                    tp = page.get_textpage()
                    try:
                        lines = _page_lines(tp)
                    finally:
                        tp.close()
                    unreadable = _unreadable_layer(lines)
                    if unreadable:
                        # a layer that cannot be read back is no layer: the page is read by the
                        # OCR engine when one is asked for, and is one picture otherwise (ADR-088)
                        issues.append({"severity": "major", "rule": "text.unreadable_layer", "message": "the text layer of this page does not hold the printed characters (broken font map)"
                                       + ("" if ocr_lang else "; the page is kept as a picture, --ocr reads it"), "block_id": None, "page_index": pi, "bbox": None})
                        lines = []
                    total_chars = sum(len(ln.chars) for ln in lines)
                    read, read_pictures, read_rules = None, [], None
                    if ocr_lang and rot == 0:
                        from pubify.engines import ocr  # imports this module
                        if total_chars < ocr.MAX_LAYER_CHARS:
                            seen, info = ocr.page_lines(page, crop, ocr_lang)
                            pictures, seen_rules = info.pop("pictures"), info.pop("rules", None)
                            covered = sum((b[2] - b[0]) * (b[3] - b[1]) for b in pictures) / max((crop[2] - crop[0]) * (crop[3] - crop[1]), 1e-9)
                            # few words, or a picture over most of the page with some words on it: the page stays a picture
                            if info["chars"] >= ocr.MIN_PAGE_CHARS and not (covered >= 0.6 and info["chars"] < 200):
                                lines, read = seen, dict(info, page_index=pi)
                                total_chars = info["chars"]
                                ocr_pages.append(read)
                                read_pictures, read_rules = pictures, seen_rules
                    broken = sum(1 for ln in lines for c in ln.chars if c.ch == "�")
                    if broken:
                        issues.append({"severity": "major", "rule": "text.unmappable_char", "message": f"{broken} glyph(s) have no valid Unicode mapping (U+FFFD)", "block_id": None, "page_index": pi, "bbox": None})
                    scan_pictures = [tuple(crop)] if unreadable and read is None else read_pictures if read is not None else None
                    # the size of a line that was read is taken from its box in the page picture and
                    # is not the size the text layer gives: such a page is measured by itself (ADR-091)
                    boxes: list = []
                    regions = _classify_page(page, lines, issues, pi, None if read is not None else body_hint, scan_pictures=scan_pictures, scan_rules=read_rules,
                                             asides=boxes)
                    _cap_link(regions)
                    regions = _xy_order(regions)
                    assigned = sum(len(ln.chars) for rg in regions for ln in rg.lines)
                    if assigned != total_chars:
                        issues.append({"severity": "major", "rule": "coverage.unassigned_chars", "message": f"{total_chars - assigned} of {total_chars} chars not assigned to a block", "block_id": None, "page_index": pi, "bbox": None})
                    # Ids are per page (pN-bK), so the same block keeps its id whatever
                    # page range is extracted; review overrides rely on that.
                    ids = {id(rg): f"p{pi}-b{k:04d}" for k, rg in enumerate(regions, 1)}
                    page_blocks = [_to_block(rg, ids, pi, m) for rg in regions]
                    for k, box in enumerate(sorted(boxes, key=lambda b_: -b_[3]), 1):
                        for rg, blk in zip(regions, page_blocks):
                            if rg.kind in ("paragraph", "list", "heading") and _center_in(box, rg.box):
                                blk["content"]["aside"] = f"p{pi}-a{k}"
                    if read is not None:
                        for blk in page_blocks:
                            blk["provenance"]["transforms"].append("ocr")
                    _mark_printed_folio(page_blocks, geoms[-1])
                    blocks.extend(page_blocks)
                    for rg, blk in zip(regions, page_blocks):
                        if blk["kind"] in _NOTE_REF_KINDS:
                            marks += [dict(mk, page_index=pi, block_id=blk["id"]) for mk in _note_marks(rg.lines)]
                        if blk["kind"] in _NOTE_REF_KINDS or blk["kind"] == "footnote":
                            scripts += [dict(mk, page_index=pi, block_id=blk["id"]) for mk in _script_marks(rg.lines)]
                except Exception as exc:  # noqa: BLE001 - one page's failure is that page's
                    for seq, size in zip((blocks, issues, marks, scripts, ocr_pages), keep):
                        del seq[size:]
                    kept = "it is kept as a picture"
                    try:
                        regions = _classify_page(page, [], [], pi, body_hint, scan_pictures=[tuple(crop)], scan_rules=None)
                        ids = {id(rg): f"p{pi}-b{k:04d}" for k, rg in enumerate(regions, 1)}
                        blocks.extend(_to_block(rg, ids, pi, m) for rg in regions)
                    except Exception:  # noqa: BLE001
                        del blocks[keep[0]:]
                        kept = "it is left out"
                    issues.append({"severity": "critical", "rule": "page.failed", "block_id": None, "page_index": pi, "bbox": None,
                                   "message": f"the page could not be read ({type(exc).__name__}: {str(exc)[:200]}); {kept}"})
                    failed.append(pi)
            finally:
                page.close()
        langs = _languages(blocks)
        ir = {
            "schema": "techbook.book-ir",
            "schema_version": "0.2",
            "document": {"source_sha256": sha256_file(pdf_path), "source_page_count": n, "title": None, "authors": [], "languages": langs},
            "pages": geoms,
            "sections": [],
            "blocks": blocks,
        }
        return {"ir": ir, "issues": issues, "note_marks": marks, "script_marks": scripts, "ocr_pages": ocr_pages, "failed_pages": failed}
    finally:
        pdf.close()


def _mark_printed_folio(blocks: list[dict], page: dict) -> None:
    """Some books set the centered folio well inside the usual bottom margin."""
    label = page["printed_page_label"]
    if not label or not label.isdecimal() or len(blocks) < 2:
        return
    bottom = blocks[-1]
    if bottom["kind"] != "paragraph" or bottom["content"]["text"].strip() != label:
        return
    left, top, right, base = bottom["source_spans"][0]["bbox"]
    width, height = page["canonical_width"], page["canonical_height"]
    preceding_base = max(b["source_spans"][0]["bbox"][3] for b in blocks[:-1])
    if (top >= 0.85 * height and abs((left + right) / 2 - width / 2) <= 0.04 * width
            and top - preceding_base >= 3 * (base - top)):
        bottom["kind"] = "page_artifact"


def _languages(blocks: list[dict]) -> list[str]:
    text = "".join(b["content"].get("text", "") for b in blocks)
    out = []
    if re.search(r"[぀-ヿ]", text):
        out.append("ja")
    if re.search(r"[가-힣]", text):
        out.append("ko")
    if re.search(r"[A-Za-z]", text):
        out.append("en")
    return out or ["und"]


def _provenance(transforms: list[str]) -> dict:
    return {"engine": ENGINE, "engine_version": __version__, "transforms": transforms}


_JA = "　-〿぀-ヿㇰ-ㇿ一-鿿！-｠"
_JA_SPACE = re.compile(f"(?<=[{_JA}]) +(?=[{_JA}])")


def _line_text(ln: Line) -> str:
    return _JA_SPACE.sub("", _line_text_raw(ln))  # justified Japanese: no spaces between kana/kanji (F-29)


def _line_text_raw(ln: Line) -> str:
    """Line text; a small raised Latin run (a gloss printed as "도커^Docker") is put in
    parentheses, "도커(Docker)가", so it neither glues to the word nor splits a particle (F-28)."""
    # reference size: the line's larger text (a long gloss can outnumber it, F-30)
    sizes = sorted(c.size for c in ln.chars)
    size = sizes[int(0.8 * (len(sizes) - 1))] if sizes else 0
    base = statistics.median(c.oy for c in ln.chars if c.size >= 0.8 * size) if sizes else ln.baseline
    sup = [c.size < 0.8 * size and c.oy - base > 0.2 * size and (c.ch.isascii() and (c.ch.isalnum() or c.ch in " -.'&/"))
           for c in ln.chars]
    _mark_baseline_glosses(ln.chars, sup)
    for a, b, _ in _script_runs(ln):  # "xⁿ⁻¹" is an exponent, not a gloss "x(n-1)" (ADR-085)
        sup[a:b] = [False] * (b - a)
    for k in range(1, len(sup) - 1):  # "lingua franca": the space belongs to the gloss
        if ln.chars[k].ch.isspace() and sup[k - 1] and sup[k + 1]:
            sup[k] = True
    for k in range(1, len(sup) - 1):  # "CNCF, Cloud ...", "Deutsch’s Fallacies", "Richard (Tony) Hoare": inside a gloss
        c = ln.chars[k]
        if (c.ch in ",:;’‘'()" and sup[k - 1] and sup[k + 1] and ln.chars[k - 1].ch.isalnum()
                and c.size < 0.8 * size and abs(c.oy - ln.chars[k - 1].oy) <= 0.2 * size):
            sup[k] = True
    refs = set()  # a footnote number right after a gloss is not part of it
    for k in range(1, len(sup)):
        if sup[k] and _ref_after_gloss(ln.chars, k):
            refs.add(k)
            j = k
            while j < len(sup) and ln.chars[j].ch.isdigit():
                sup[j] = False
                j += 1
    # digits alone are footnote references ("어댑터5"), not glosses
    runs, i = [], 0
    while i < len(sup):
        if sup[i]:
            j = i
            while j < len(sup) and sup[j]:
                j += 1
            if any(c.ch.isalpha() for c in ln.chars[i:j]):
                runs.append((i, j))
            i = j
        else:
            i += 1
    if not runs:
        return ln.text
    starts, ends = {a for a, _ in runs}, {b for _, b in runs}
    out = ""
    for k, c in enumerate(ln.chars):
        if k in ends:
            out = out.rstrip() + ")"
        if c.space_before and out and not out.endswith(" ") and k not in starts and k not in refs:
            out += " "
        if k in starts:
            out = out.rstrip() + "("
        out += c.ch
    if len(ln.chars) in ends:
        out = out.rstrip() + ")"
    return out.strip()


def _ref_after_gloss(chars: list, k: int) -> bool:
    """A digit set straight after a small Latin gloss in another size, height or face: a
    footnote number ("신인성(Dependability)⁵": the gloss at 5.9 pt, the number at
    6.5 pt and higher; "관용구 idiom¹": the gloss in a light face, the number in a heavy
    one a few percent smaller, ADR-093), not the gloss's own digits ("Web 2.0")."""
    c, p = chars[k], chars[k - 1]
    return (c.ch.isdigit() and p.ch.isalpha()
            and (abs(c.size - p.size) > 0.05 * p.size or abs(c.oy - p.oy) > 0.06 * p.size
                 or bool(c.font and p.font and c.font != p.font)))


_MATH_BEFORE = set("=+−-–×÷*/<>≤≥±(（")


def _note_marks(lines: list[Line]) -> list[dict]:
    """Footnote references in a block's lines: a run of digits set small and raised
    after a word ("언어²", "카자키(Kazaki)는¹"). Each is kept with the few characters
    before it, which find it again in the finished text (notes.link): cleanup and
    corrections change the text and its offsets, not those characters."""
    marks, before = [], ""
    for ln in lines:
        sizes = sorted(c.size for c in ln.chars)
        if not sizes:
            continue
        size = sizes[int(0.8 * (len(sizes) - 1))]
        base = statistics.median(c.oy for c in ln.chars if c.size >= 0.8 * size)
        tiny = [c.size < 0.8 * size and c.oy - base > 0.2 * size for c in ln.chars]
        small = [t or (c.ch.isdigit() and _superscript(c, base, size)) for t, c in zip(tiny, ln.chars)]
        prior = [""] + [c.ch for c in ln.chars[:-1]]
        k = 0
        while k < len(ln.chars):
            c = ln.chars[k]
            if (small[k] and c.ch.isdigit() and not (k and small[k - 1] and ln.chars[k - 1].ch.isalnum()
                                                      and not _ref_after_gloss(ln.chars, k))
                    # a numerator set at body size ("3 = 4/8") is raised too; a reference
                    # follows a word, not an operator or a digit
                    and (tiny[k] or not (prior[k].isdigit() or prior[k] in _MATH_BEFORE or before[-1:] in _MATH_BEFORE))):
                j = k
                while j < len(ln.chars) and small[j] and ln.chars[j].ch.isdigit():
                    j += 1
                if before and not (j < len(ln.chars) and small[j] and ln.chars[j].ch.isalnum()) and j - k <= 3:
                    mk = {"label": "".join(x.ch for x in ln.chars[k:j]), "before": before[-8:]}
                    if j < len(ln.chars) and small[j] and ln.chars[j].ch in ")）":
                        mk["suffix"] = ln.chars[j].ch  # printed "³⁰⁾": the parenthesis is part of the mark
                    marks.append(mk)
                before += "".join(x.ch for x in ln.chars[k:j])
                k = j
                continue
            if tiny[k] and c.ch in NOTE_SYMBOLS and before and not (k and tiny[k - 1]):
                # a mark for a reference: one to three of one symbol, small and raised after a word (ADR-082)
                j = k
                while j < len(ln.chars) and tiny[j] and ln.chars[j].ch == c.ch:
                    j += 1
                if j - k <= 3 and not (j < len(ln.chars) and tiny[j] and not ln.chars[j].ch.isspace()):
                    marks.append({"label": c.ch * (j - k), "before": before[-8:]})
                before += c.ch * (j - k)
                k = j
                continue
            if not c.ch.isspace():
                before += c.ch
            k += 1
    return marks


_SCRIPT_CHARS = set("+-−")


def _script_runs(ln: Line) -> list[tuple[int, int, str]]:
    """Exponents and indices in a line (ADR-085): (start, end, "sup" | "sub") over
    ``ln.chars``. A run of one to four small characters (letters, digits, a sign) set
    above or below the baseline straight after a Latin letter, a digit or a closing
    bracket of the line's own size: "x²", "10²³", "xⁿ⁻¹", "e⁻", "KNO₃", "N_A". A small
    raised word after Hangul is a gloss and a raised number after one a footnote
    reference; neither follows a Latin character of body size."""
    chars = ln.chars
    sizes = sorted(c.size for c in chars)
    if len(chars) < 2:
        return []
    size = sizes[int(0.8 * (len(sizes) - 1))]
    body = [c.oy for c in chars if c.size >= 0.8 * size]
    if not body:
        return []
    base = statistics.median(body)

    def level(c: Char) -> str | None:
        if c.size >= 0.8 * size or not (c.ch.isascii() and c.ch.isalnum() or c.ch in _SCRIPT_CHARS):
            return None
        if c.oy - base > 0.2 * size:
            return "sup"
        if base - c.oy > 0.1 * size:
            return "sub"
        # an index set small on the baseline itself, as some books print "x1": digits only
        return "low" if c.ch.isdigit() and c.size < 0.65 * size and c.oy - base < 0.05 * size else None

    runs, k = [], 1
    while k < len(chars):
        kind, prev = level(chars[k]), chars[k - 1]
        if (kind is None or chars[k].space_before or prev.size < 0.8 * size
                or not (prev.ch.isascii() and prev.ch.isalnum() or prev.ch in ")]")):
            k += 1
            continue
        j = k
        while j < len(chars) and level(chars[j]) == kind and not (j > k and chars[j].space_before):
            j += 1
        text = "".join(c.ch for c in chars[k:j])
        # small print going on after the run is a gloss ("OSGI" + small "Open Service Gateway…"),
        # and so is a small word of letters alone ("Merge Request" + small "MR")
        gloss = (j < len(chars) and chars[j].size < 0.8 * size) or (sum(c.isalpha() for c in text) >= 2 and text.isalpha())
        if kind == "low":
            if j - k <= 2 and prev.ch.isalpha() and not gloss:
                runs.append((k, j, "sub"))
        elif j - k <= 4 and any(c.isalnum() for c in text) and not gloss:
            runs.append((k, j, kind))
        k = max(j, k + 1)
    return runs


def _script_marks(lines: list[Line]) -> list[dict]:
    """The exponents and indices of a block's lines, each with the few characters
    before it, which find it again in the finished text (``scripts.link``), as the
    footnote references are found."""
    marks, before = [], ""
    for ln in lines:
        starts = {a: (b, kind) for a, b, kind in _script_runs(ln)}
        k = 0
        while k < len(ln.chars):
            if k in starts:
                j, kind = starts[k]
                text = "".join(c.ch for c in ln.chars[k:j])
                marks.append({"kind": kind, "text": text, "before": before[-8:]})
                before += text
                k = j
                continue
            if not ln.chars[k].ch.isspace():
                before += ln.chars[k].ch
            k += 1
    return marks


def _print_size(ln: Line) -> float:
    """A line's text size for telling small print: its wide (Hangul, kana, kanji)
    characters when it has some, since a smaller Latin gloss can outnumber them
    ("(Ukaina)”였다." is body text at 10.3 pt, though most of its characters are 9 pt)."""
    wide = [c.size for c in ln.chars if _wide(c.ch)]
    return statistics.median(wide) if wide else ln.size


def _latin(ch: str) -> bool:
    """ASCII or a Latin letter with a diacritic ("Acadēmeia", "Lycée")."""
    return ch.isascii() or "À" <= ch <= "ɏ"


def _mark_baseline_glosses(chars: list, sup: list[bool]) -> None:
    """A Latin run printed straight after a Hangul word, smaller than it and on its
    baseline, is a gloss too ("라파엘로Raffaello Sanzio의", the Latin at 68-90 % of
    the Hangul size). Latin at the Hangul's size, or after a space, is text."""
    k = 1
    while k < len(chars):
        h, c = chars[k - 1], chars[k]
        if (not sup[k] and "가" <= h.ch <= "힣" and _latin(c.ch) and c.ch.isalpha() and not c.space_before
                and c.size <= 0.95 * h.size and abs(c.oy - h.oy) <= 0.15 * h.size):
            j = k
            while j < len(chars) and _latin(chars[j].ch) and (chars[j].ch.isalnum() or chars[j].ch in " -.'&/") \
                    and (chars[j].ch == " " or (abs(chars[j].size - c.size) <= 0.05 * c.size
                                                and abs(chars[j].oy - c.oy) <= 0.15 * c.size)):  # not a raised note number ("Godot¹")
                j += 1
            while j > k and chars[j - 1].ch == " ":
                j -= 1  # a space after the run belongs to the text
            for m in range(k, j):
                sup[m] = True
            while j < len(chars) and sup[j] and chars[j].ch.isdigit():
                sup[j] = False  # a raised note number right after the gloss stays outside it
                j += 1
            k = j
        k += 1


def _raised(ln: Line, c: Char) -> bool:
    sizes = sorted(x.size for x in ln.chars)
    size = sizes[int(0.8 * (len(sizes) - 1))]
    base = statistics.median(x.oy for x in ln.chars if x.size >= 0.8 * size)
    return c.size < 0.8 * size and c.oy - base > 0.2 * size


def _raised_end(ln: Line) -> bool:
    return bool(ln.chars) and _raised(ln, ln.chars[-1])


def _raised_start(ln: Line) -> bool:
    return bool(ln.chars) and _raised(ln, ln.chars[0])


_URL_TAIL = re.compile(r"(?:https?://|www\.)[!-~]*$")  # a line that ends inside or at the end of a URL
_URL_NEXT = re.compile(r"[A-Za-z0-9][!-~]*")


def _url_broken(out: str, t: str) -> bool:
    """A URL broken at the line end goes on in the next line ("https://aws." /
    "amazon.com/ko/", "…/blob/maste" / "r/src/…"): the next line starts with a Latin
    token that holds a slash, or a dot after a line that ended at a dot or slash. A URL
    that ends its line before ordinary words ("…/docs" / "for details") or before
    another URL (a list of addresses) is left alone."""
    if not _URL_TAIL.search(out):
        return False
    m = _URL_NEXT.match(t)
    if not m or re.match(r"https?://|www\.", t):
        return False
    token = m.group(0).rstrip(".,;:)")
    return "/" in token or (out[-1] in "./" and "." in token)


# a line that begins with a particle goes on the word before it ("탄소섬유" / "를 넣어")
_PARTICLE_START = re.compile(r"[은는가을를의에로와과]\s")
_PARTICLES = "은는이가을를의에로와과도만"


def _set_short(lines: list[Line], heading: bool) -> set[int]:
    """The lines that do not fill their measure, so that the break after them is
    between words and not inside one ("패턴 1 이벤트 사이트" / "패턴 2 기업 웹사이트"):

    - the lines of a block whose lines end at many different places (set ragged, or
      one entry to a line), but for those that reach its right edge; every line of a
      block whose lines begin at many different places and end at one (set to the
      right), or are centred;
    - a first line that stops well short of the second (a title over its text), and a
      line shorter than both the line over it and the line under it;
    - in a heading, a line that begins right of the others.

    Text that runs round a picture has lines of two widths and is none of these: its
    lines are full. A first line may be indented and the lines under a bullet share a
    left edge of their own, so where one line begins tells nothing in running text."""
    rows = [ln for k, ln in enumerate(lines) if k == 0 or abs(ln.baseline - lines[k - 1].baseline) > 0.3 * ln.size]
    if len(rows) < 2:
        return set()
    size = max(ln.size for ln in rows)
    right, left = max(ln.box[2] for ln in rows), min(ln.x0 for ln in rows)

    def many(values: list[float]) -> bool:
        return len({round(v / size) for v in values}) >= max(3, 0.6 * len(values))

    ragged = many([ln.box[2] for ln in rows[:-1]])
    to_right = many([ln.x0 for ln in rows]) and all(right - ln.box[2] <= 0.5 * size for ln in rows)
    mid = [(ln.x0 + ln.box[2]) / 2 for ln in rows]
    centred = max(ln.x0 for ln in rows) - left > 2.5 * size and max(mid) - min(mid) <= 0.5 * size
    if to_right or centred:
        return {id(ln) for ln in lines}
    if ragged:  # a line that reaches the edge is full all the same, and may end inside a word
        return {id(ln) for ln in lines if right - ln.box[2] > size}
    out = set()
    for k, ln in enumerate(rows[:-1]):
        gap = 2.5 * ln.size
        if (ln.box[2] < rows[k + 1].box[2] - gap and (k == 0 or ln.box[2] < rows[k - 1].box[2] - gap)) or (
                heading and ln.x0 - left > 0.5 * ln.size):
            out.add(id(ln))
    return out


def _text_of(lines: list[Line], heading: bool = False) -> str:
    """Join lines. The text layer keeps a trailing space where the source broke the
    line between words ("주석으로 " / "인식된다") and none inside a word ("소프트웨어" /
    "이기"); without that hint CJK joins without a space and Latin with one (F-25),
    except after a Korean line that does not fill its measure (``_set_short``).
    A trailing space of the last line is kept for joining across pages."""
    out = ""
    short = _set_short(lines, heading)
    hinted = any(ln.raw[-1:].isspace() for ln in lines[:-1])  # the text layer says where a line ends at a word
    for a, b_ in zip([None] + lines, lines):
        t = _line_text(b_)
        if a is not None and out.endswith(")") and t.startswith("(") and _raised_end(a) and _raised_start(b_):
            out, t = out[:-1] + " ", t[1:]  # one gloss across a line break: "(lingua franca)"
            a = None  # joined; no further separator
        if a is not None and BREAK_HYPHEN_END.search(out) and t[:1].isascii() and t[:1].islower() and not a.raw[-1:].isspace():
            # a word broken at the line end ("expres-" / "sion", "docker-" / "compose"):
            # cleanup.resolve_break_hyphens decides from the whole book whether the hyphen stays
            out, a = out[:-1] + BREAK_HYPHEN, None
        if a is not None and abs(a.baseline - b_.baseline) > 0.3 * b_.size and _url_broken(out, t):
            a = None  # one URL over two lines: no space inside it
        if a is not None:
            prev = out[-1:] if out else ""
            if abs(a.baseline - b_.baseline) <= 0.3 * b_.size:  # same visual line
                out += " " if b_.x0 - a.box[2] > 0.25 * b_.size else ""
            elif a.raw[-1:].isspace():
                out += " "
            elif not ((_wide(prev) if prev else False) or (_wide(t[:1]) if t else False)):
                out += " "
            elif prev and "가" <= t[:1] <= "힣" and (prev in ".,!?;:" or (prev in ")]" and not _PARTICLE_START.match(t)
                                                                       and t[:1] not in _PARTICLES)):
                out += " "  # no word goes on past a full stop or a comma ("등장했다." / "컴퓨터")
            elif "가" <= prev <= "힣" and t[:1] in "‘“[":
                out += " "  # a quotation or a button name opens a new word ("같이" / "‘네트워크’")
            elif not hinted and "가" <= prev <= "힣" and t[:1].isascii() and t[:1].isalnum() and not (prev == "제" and t[:1].isdigit()):
                out += " "  # the text layer marks no line end in this block: a figure or a Latin word starts a word
            elif not hinted and prev.isascii() and prev.isalpha() and "가" <= t[:1] <= "힣" and t[:1] not in _PARTICLES:
                out += " "  # ... and so does Hangul after a Latin word, unless it is its particle ("AWS" / "에서")
            elif "가" <= t[:1] <= "힣" and not (prev.isalnum() and _PARTICLE_START.match(t)) and (id(a) in short or (
                    "가" <= prev <= "힣" and a.chars and b_.chars
                    and abs(a.chars[-1].size - b_.chars[0].size) > 0.03 * b_.chars[0].size)):
                out += " "  # a short line, or Hangul in another size: not inside one word
            elif "가" <= prev <= "힣" and a.size >= 24 and b_.size >= 24:
                # display type (a cover or title page): each line break is deliberate
                # ("…설계와 운영" / "실무 가이드"), a word boundary
                out += " "
            elif ("가" <= prev <= "힣" and t[:1].isascii() and t[:1].isalpha() and b_.chars
                  and abs(b_.chars[0].size - a.chars[-1].size) <= 0.1 * a.chars[-1].size):
                # a Korean line ends at a word, so a same-size Latin word on the next line
                # starts a new word ("먼저" / "OUN-M은"); a smaller one would be a gloss
                out += " "
        out += t
    if lines and lines[-1].raw[-1:].isspace():
        out += " "
    return out


_OPENER_LABEL = re.compile(r"^(appendix|chapter|part|lesson|부록)$", re.IGNORECASE)


def _opener_text(lines: list[Line]) -> str | None:
    """A chapter or appendix opener set as a label, a giant number or letter and a title
    ("APPENDIX" / 165pt "B" / "테라폼 작업할 때 팀원들과" / "잘 협업하는 방법이 있나요?"):
    label, number and title in that order, spaced (ADR-073). The giant glyph sits across
    the lines of the title, and its size would make them one visual line in _text_of
    ("APPENDIX테라폼 작업할 때 팀원들과B잘 …"). None for any other heading."""
    ink = [c for ln in lines for c in ln.chars if not c.ch.isspace()]
    if not ink:
        return None
    big = 2.5 * statistics.median(c.size for c in ink)
    giant = [c for c in ink if c.size >= big]
    if not giant or len(giant) > 3:
        return None
    label, title = [], []
    for ln in sorted(lines, key=lambda ln: -ln.baseline):
        rest = "".join(c.ch for c in ln.chars if c.size < big).strip()
        if _OPENER_LABEL.match(rest):
            label.append(rest)
        elif rest:
            if any(c.size >= big for c in ln.chars):
                return None  # a giant letter inside the title: a drop cap, not a number
            title.append(ln)
    if len(label) != 1:
        return None
    number = "".join(c.ch for c in sorted(giant, key=lambda c: c.box[0]))
    return " ".join(p for p in (label[0], number, _text_of(title).strip()) if p)


def _to_block(rg: Region, ids: dict, pi: int, m) -> dict:
    bid = ids[id(rg)]
    span = {"page_index": pi, "bbox": [round(v, 2) for v in bbox_to_canonical(m, rg.box)], "order": 0}
    base = {"id": bid, "kind": rg.kind, "source_spans": [span], "links": {}, "qa": {"status": "NOT_EVALUATED", "checks": []}}
    if rg.kind == "code":
        log, ann = [], []
        if rg.extra.get("command_box"):
            # Proportional font: no monospace grid to rebuild spacing from; shell input has
            # no meaningful indentation, so the text-layer line is kept as written.
            # A line without a prompt continues the one above when that one was wrapped at
            # the box's right edge (F-29), within three of its glyphs (font sizes in some
            # text layers are far from the glyphs drawn). Any other line is output and keeps
            # its own line, and a wide gap between lines is a blank line (ADR-070).
            right = (rg.extra.get("container") or rg.box)[2]
            # pieces of one printed line ("--tag=" '"' "cors" '"') are one row, left to right
            rows: list[list[Line]] = []
            for ln in sorted(rg.lines, key=lambda ln: -ln.baseline):
                if rows and abs(rows[-1][0].baseline - ln.baseline) <= 0.3 * (ln.box[3] - ln.box[1]):
                    rows[-1].append(ln)
                else:
                    rows.append([ln])
            rows = [sorted(r, key=lambda ln: ln.x0) for r in rows]

            def glyph(r):  # mean glyph width of a row
                return (r[-1].box[2] - r[0].box[0]) / max(1, sum(len(ln.text) for ln in r))

            steps = [a[0].baseline - b_[0].baseline for a, b_ in zip(rows, rows[1:])]
            step = min(steps) if steps else 0.0
            cmds: list[str] = []
            prev = None
            for r in rows:
                t = re.sub(r" +", " ", " ".join(ln.raw.strip() for ln in r))
                prompt = re.match(r"^(\$|#|>|PS>)\s", t)
                if prev is not None and step and prev[0].baseline - r[0].baseline > 1.6 * step:
                    cmds.append("")
                elif cmds and cmds[-1] and not prompt and prev[-1].box[2] >= right - 3 * glyph(prev):
                    # at the very edge, letters on both sides: cut inside a word ("Cre" / "ating...")
                    tight = prev[-1].box[2] >= right - glyph(prev) and cmds[-1][-1].isalnum() and t[:1].isalnum()
                    cmds[-1] += t if cmds[-1].endswith("-") or tight else " " + t
                    prev = r
                    continue
                cmds.append(t)
                prev = r
            logical = "\n".join(cmds) + "\n"
            sig, off_grid = [0] * len(cmds), 0
            log.append({"op": "other", "detail": "rule-bounded command box in a proportional font: text-layer lines kept", "line": None})
        else:
            logical, sig, off_grid = _reconstruct_code(rg.lines, log, ann, rg.extra.get("cw_hint"), rg.extra.get("highlight"))
        if rg.extra.get("open"):
            log.append({"op": "other", "detail": OPEN_BOX[rg.extra["open"]], "line": None})
        for side in rg.extra.get("ruled", ()):
            log.append({"op": "other", "detail": LISTING_RULED[side], "line": None})
        if rg.extra.get("boxed"):
            log.append({"op": "other", "detail": f"{LISTING_BOXED}: {rg.extra['boxed'][0]:.1f} over, {rg.extra['boxed'][1]:.1f} under", "line": None})
        n_ascii = sum(1 for ln in rg.lines for c in ln.chars if c.ch.isascii())
        uncertain = n_ascii and off_grid / n_ascii > 0.02
        if uncertain:
            log.append({"op": "other", "detail": f"{off_grid}/{n_ascii} ASCII glyphs off the monospace grid", "line": None})
        base.update({
            "provenance": _provenance([e["op"] for e in log]),
            "content": {
                "language": None,
                "observed_text": "\n".join(ln.raw.rstrip() for ln in rg.lines) + "\n",
                "logical_text": logical,
                "evidence_grade": "uncertain" if uncertain else "logical_unreviewed",
                "line_count": logical.count("\n"),
                "leading_whitespace_signature": sig,
                "normalization_log": log,
                "annotations": ann,
                **_code_layout(rg),
            },
            "qa": {"status": "REVIEW_REQUIRED" if uncertain else "NOT_EVALUATED", "checks": [{"rule": "code.grid_alignment", "status": "REVIEW_REQUIRED" if uncertain else "PASS"}]},
        })
    elif rg.kind == "table":
        base.update({
            "provenance": _provenance(["ruled_grid"]),
            "content": {"n_rows": rg.extra["n_rows"], "n_cols": rg.extra["n_cols"], "cells": rg.extra["cells"], "crop_asset_id": f"{bid}-crop", "has_merged_cells": False},
            "qa": {"status": "REVIEW_REQUIRED", "checks": [{"rule": "table.merged_cells_not_detected", "status": "REVIEW_REQUIRED"}]},
        })
    elif rg.kind == "figure":
        labels = rg.extra.get("alt", " ".join(ln.text for ln in rg.lines))
        base.update({
            "provenance": _provenance(["render_crop"]),
            "content": {"asset_id": f"{bid}-img", "origin": rg.extra["origin"], "alt": labels,
                        **({"without_text": True} if rg.extra.get("without_text") else {}),
                        **({"split_x": [round(bbox_to_canonical(m, (x, rg.box[1], x, rg.box[3]))[0], 2) for x in rg.extra["split_x"]]}
                           if rg.extra.get("split_x") else {})},
        })
    else:
        content = {"text": (rg.kind == "heading" and _opener_text(rg.lines)) or _text_of(rg.lines, rg.kind == "heading")}
        if rg.extra.get("level"):
            content["level"] = rg.extra["level"]
        if rg.kind == "caption" and rg.extra.get("target") is not None:
            content["target_block_id"] = ids[id(rg.extra["target"])]
        if rg.kind == "paragraph" and rg.lines:
            # the size its lines are set in: a paragraph goes on over the page in the same type (ADR-142)
            # most of its characters, and not those in a code face: its size is often given on
            # another scale (17.7 in a 13.1 pt paragraph), and a paragraph may be mostly names
            chars = [ch for ln in rg.lines for ch in ln.chars]
            plain = [ch for ch in chars if not ch.fixed]
            # nor the names in another alphabet, where the text is Korean or Japanese
            native_ = [ch for ch in plain if "\u3040" <= ch.ch <= "\u30ff" or "\uac00" <= ch.ch <= "\ud7a3"]
            if len(native_) >= 5:
                plain = native_
            sizes: dict[float, int] = {}
            for ch in plain if 5 * len(plain) >= len(chars) else chars:
                sizes[round(ch.size, 1)] = sizes.get(round(ch.size, 1), 0) + 1
            content["type_size"] = max(sizes, key=sizes.get)
        base.update({"provenance": _provenance([]), "content": content})
    return base
