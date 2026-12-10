"""Lines of a scanned page, read by a local OCR engine (FR-023, ADR-086).

A page without a text layer is a picture of its text. With ``techbook convert --ocr``
such a page is rendered, read by RapidOCR (PP-OCR models through onnxruntime, on this
machine) and handed to the native engine as the same ``Line``/``Char`` objects a text
layer gives, so the layout rules that follow are the ones every other page goes through.

What the reader gives and what is made of it:

* one box and one string per line, and a box per character. Sizes and baselines are
  taken from the line box, so every character of a line has the line's size;
* no fonts: nothing is bold or monospace, so code is told only by its shape;
* spaces inside a line: the Korean model drops spaces, in one scanned novel about half
  of them, and nearly every one after a full stop or comma. The gaps between the
  character boxes still show them, so a space the model saw is kept and one is added
  where the gap is wide enough for the two characters beside it (``_gap_space``).
  The widths were set on 40 pages of 8 books whose text layer gives the answer;
* spaces at the line end: a text layer says whether a line broke between two words;
  a scan does not, and Korean breaks lines inside words. A line that ends in one of
  ``LINE_END_SPACE`` (particles, endings, punctuation after which a space followed in
  at least 65 % of 9,477 line ends of 18 books) is taken to end a word. That is right
  for about four line ends in five; the fifth is a space too many or too few.

The direction classifier of the reader is off: it turned upright lines of clean pages
upside down and lost 6 to 9 % of them (measured 2026-12-08). Pages are read upright.

Nothing leaves the machine. The models (about 25 MB for Korean) are fetched by RapidOCR
from its model host the first time a language is used.
"""
from __future__ import annotations

import re
import statistics
import unicodedata

from techbook.engines.native import Char, Line

ENGINE = "rapidocr"
LANGUAGES = ("ko", "ja", "en")
# OCR is tried on a page whose text layer has fewer characters than this ...
MAX_LAYER_CHARS = 5
# ... and the page is text when the reader finds at least this many, else it stays a picture.
MIN_PAGE_CHARS = 40
# Pixels per point of the rendering handed to the reader: at least 200 dpi, and the
# scan's own resolution when that is finer, up to MAX_SIDE pixels along the longer edge.
# Below about 30 pixels of line height the model loses spaces and characters (a body
# line at 150 dpi: 152 of 263 spaces seen; at 200 dpi: 215).
SCALE = 200 / 72
MAX_SIDE = 3600
# Gaps, in widths of a CJK character of the line, that are a space between two CJK
# characters, after a CJK character before a Latin one, and the other way round.
GAP_CJK, GAP_CJK_LATIN, GAP_LATIN_CJK, GAP_CLOSING = 0.45, 0.2, 0.25, 0.3
# A line ending in one of these ends a word: the next line starts a new one.
LINE_END_SPACE = frozenset(".,!?는의을로한가를은고할면과게야와")
# A line box this close to the page's usual height is a line of the usual size.
SAME_SIZE = 0.3
# ... and so is a line whose CJK characters are this close to the usual width.
SAME_WIDTH = 0.15
# A line of speech this short is measured by its quotation marks, not by its letters.
SPOKEN_CHARS = 8
QUOTES = frozenset("\"'“”‘’「」『』")
# A picture of a page does not say which lines are set in a typewriter face. In a book
# written in Korean or Japanese a line without one character of that script is not a
# sentence of the book: with the signs of a program in it, it is a line of a listing.
CODE_SIGNS = frozenset("{}()[];=<>:_/\\\"'`*&|+$@#%~^")
CODE_SIGN_SHARE = 0.08   # of the characters of a line
# ... and these alone do not make a listing: "(evasion attack)", "Compliance):", a web address
CODE_WEAK_SIGNS = frozenset("():/\"'“”‘’")
CODE_NOT = ("http", "www.")
CODE_BULLETS = frozenset("•·▪■●○◦")
CODE_COMMENT = ("//", "#", "/*", "*/", "--", "<!--")
PIECE_MARK = 3           # a mark before a line has no more characters
PIECE_SPACE = 1.2        # pieces of one printed line lie no further apart, in character sizes
CODE_LANGS = ("ko", "ja", "ch")  # the languages this holds for
CODE_LINE_STEP = 2.4     # lines of one listing follow each other within this many line sizes
# A listing set between two rules across the column: the rules lie closer to its first
# and last line than BOX_GAP line sizes (in 34 boxes of two books 0.26 to 0.87, around
# the text between two boxes 1.07 and more), and it is not running text, whose lines
# fill the measure (BOX_WIDE of the rule; at most BOX_WIDE_SHARE of the lines may).
BOX_GAP, BOX_WIDE, BOX_WIDE_SHARE, BOX_RULE = 0.95, 0.85, 0.25, 0.6
# A filled box is a listing when this share of its rows reads as one.
BOX_CODE_SHARE = 0.4
BOX_ROW_SIZE, BOX_SIDE = 1.15, 5.0
CUT_BLANK = 3.8  # an empty line in a listing that runs over the page end, in line sizes
# ... and its rule may lie a line further off than BOX_GAP: the reader does not see a
# closing brace alone on the last line, and the rows are asked to read as a listing anyway
CUT_GAP = 2.5
# Lines the reader is less sure of than this are listed for review.
LOW_SCORE = 0.8

_engines: dict[str, object] = {}


def available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        import rapidocr  # noqa: F401
    except Exception:
        return False
    return True


def version() -> str:
    from importlib.metadata import PackageNotFoundError, version as dist_version
    try:
        return dist_version("rapidocr")
    except PackageNotFoundError:
        return "unknown"


def _engine(lang: str):
    if lang not in _engines:
        from rapidocr import RapidOCR
        from rapidocr.utils.typings import LangRec, ModelType, OCRVersion
        params = {"Global.use_cls": False, "Global.log_level": "error",
                  "Global.return_word_box": True, "Global.return_single_char_box": True}
        if lang == "ko":
            # the multilingual default does not read Hangul; the Korean model has no Han characters
            params.update({"Rec.lang_type": LangRec.KOREAN, "Rec.ocr_version": OCRVersion.PPOCRV5, "Rec.model_type": ModelType.MOBILE})
        _engines[lang] = RapidOCR(params=params)
    return _engines[lang]


def model(lang: str) -> str:
    return "korean_PP-OCRv5_rec_mobile" if lang == "ko" else "multi_PP-OCRv6_rec_small"


def _cjk(ch: str) -> bool:
    return "가" <= ch <= "힣" or "぀" <= ch <= "ヿ" or "一" <= ch <= "鿿"


def _gap_space(prev: str, ch: str, gap: float) -> bool:
    """Whether the gap between two characters (in character widths) is a space the
    model did not write."""
    if _cjk(prev) and _cjk(ch):
        return gap >= GAP_CJK
    if _cjk(ch):
        if prev in ".,!?;:":
            return True  # "했다. 그", "하지만, 그": the model writes almost none of these
        if prev.isascii() and prev.isalnum():
            return gap >= GAP_LATIN_CJK
        return prev in ")]’”\"'" and gap >= GAP_CLOSING
    if _cjk(prev):
        return ch.isascii() and ch.isalnum() and gap >= GAP_CJK_LATIN
    return False  # between Latin characters and signs the model's own spaces are right


def line_from(items: list[tuple[str, float, float]], text: str, top: float, bottom: float,
              height: float | None = None) -> Line | None:
    """A native line from the characters of one OCR line. ``items`` are (character,
    left, right) in page units from left to right, ``text`` the line as the model read
    it (with the spaces it saw), ``top``/``bottom`` the line box (bottom < top),
    ``height`` the box height to take the size from when it is not the box's own."""
    items = [(ch, l, r) for ch, l, r in items if ch.strip()]
    if not items:
        return None
    height = height or max(top - bottom, 0.1)
    size = 0.78 * height  # the line box is padded above and below the glyphs
    base = bottom + 0.2 * height
    widths = [r - l for ch, l, r in items if _cjk(ch)] or [r - l for _, l, r in items]
    unit = statistics.median(widths)
    # spaces the model saw: after which character (counted without spaces) one follows
    seen, k = set(), 0
    for ch in unicodedata.normalize("NFC", text):
        if ch.isspace():
            seen.add(k)
        else:
            k += 1
    aligned = k == len(items)
    chars: list[Char] = []
    raw: list[str] = []
    for n, (ch, l, r) in enumerate(items):
        space = False
        if n:
            prev_ch, _, prev_r = items[n - 1]
            space = (aligned and n in seen) or _gap_space(prev_ch, ch, (l - prev_r) / unit)
        if space:
            raw.append(" ")
        raw.append(ch)
        chars.append(Char(ch, (l, bottom, r, top), l, base, size, "OCR", False, space_before=space))
    if items[-1][0] in LINE_END_SPACE:
        raw.append(" ")  # read by native._text_of when the next line is joined
    return Line(chars, "".join(raw))


# Pixel values at or under the first become black, at or over the second white.
LEVELS = (60, 200)
_LEVELS_TABLE = [0 if v <= LEVELS[0] else 255 if v >= LEVELS[1] else round((v - LEVELS[0]) * 255 / (LEVELS[1] - LEVELS[0]))
                 for v in range(256)] * 3


def _prepare(img):
    """The page picture as the reader gets it: paper pushed to white and ink to black.
    The speckle a JPEG leaves in the white between two words makes the model run them
    together (a page saved at quality 75: 168 of 263 spaces read, with this 252); the
    characters read are the same."""
    return img.point(_LEVELS_TABLE)


def render_scale(page, crop: tuple[float, float, float, float]) -> float:
    """Pixels per point to read the page at: the resolution of its largest picture (the
    scan), not less than ``SCALE``, as far as ``MAX_SIDE`` allows."""
    import pypdfium2.raw as pdfium_c
    scale = SCALE
    for obj in page.get_objects(max_depth=2):
        if obj.type != pdfium_c.FPDF_PAGEOBJ_IMAGE:
            continue
        l, b, r, t = obj.get_bounds()
        try:
            px_w, px_h = obj.get_px_size()
        except Exception:
            continue
        if r - l > 0.5 * (crop[2] - crop[0]) and t - b > 0.5 * (crop[3] - crop[1]):
            scale = max(scale, px_w / (r - l), px_h / (t - b))
    longer = max(crop[2] - crop[0], crop[3] - crop[1])
    return min(scale, MAX_SIDE / longer)


# Pictures on a scanned page: ink outside the lines of text, looked for on a grid of
# CELL pixels. A picture is at least PICTURE_SIDE of the page's width and height wide
# and tall and PICTURE_AREA of its area.
CELL, INK, PICTURE_SIDE, PICTURE_AREA = 8, 215, 0.08, 0.02
BAND_WIDTH, BAND_HEIGHT, PIECE_GAP = 0.9, 0.12, 0.08  # a band of page dress; the gap between pieces of one picture


def picture_boxes(gray, quads, min_fill: float = 0.12) -> list[tuple[int, int, int, int]]:
    """Boxes (left, top, right, bottom, in pixels) of the pictures of a page picture
    ``gray`` (a 2-D array, 0 black) whose text lines lie in ``quads``. A scan has no
    picture objects: what is not a line of text and still holds ink is a drawing, a
    photo or a screenshot, and is kept as a figure rather than dropped."""
    import numpy as np
    h, w = gray.shape
    gh, gw = h // CELL, w // CELL
    if gh < 8 or gw < 8:
        return []
    cells = gray[:gh * CELL, :gw * CELL].reshape(gh, CELL, gw, CELL)
    ink = (cells < INK).mean(axis=(1, 3)) > 0.08
    for q in quads:  # the text itself, with a margin of a cell
        xs, ys = [p[0] for p in q], [p[1] for p in q]
        ink[max(int(min(ys)) // CELL - 1, 0):int(max(ys)) // CELL + 2, max(int(min(xs)) // CELL - 1, 0):int(max(xs)) // CELL + 2] = False
    grown = ink.copy()  # join the parts of one picture across two cells of white
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            src = ink[max(dy, 0):gh + min(dy, 0), max(dx, 0):gw + min(dx, 0)]
            grown[max(-dy, 0):gh + min(-dy, 0), max(-dx, 0):gw + min(-dx, 0)] |= src
    seen = np.zeros_like(grown)
    out = []
    for y0, x0 in zip(*np.nonzero(grown)):
        if seen[y0, x0]:
            continue
        stack, seen[y0, x0] = [(int(y0), int(x0))], True
        top, left, bottom, right, n = gh, gw, 0, 0, 0
        while stack:
            y, x = stack.pop()
            top, left, bottom, right = min(top, y), min(left, x), max(bottom, y), max(right, x)
            n += bool(ink[y, x])
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < gh and 0 <= nx < gw and grown[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        bw, bh = right - left + 1, bottom - top + 1
        if bw >= PICTURE_SIDE * gw and bh >= PICTURE_SIDE * gh and bw * bh >= PICTURE_AREA * gw * gh and n >= min_fill * bw * bh:
            if bw >= BAND_WIDTH * gw and bh <= BAND_HEIGHT * gh and (top <= 1 or bottom >= gh - 2):
                continue  # a band along the head or foot of the page: its dress, not a picture on it
            out.append((left * CELL, top * CELL, (right + 1) * CELL, (bottom + 1) * CELL))
    # The labels of a diagram were taken out with the text, which can leave its drawing
    # in pieces: pieces side by side or one over the other, a short gap apart, are one picture.
    joined = True
    while joined:
        joined = False
        for i, a in enumerate(out):
            for j in range(i + 1, len(out)):
                b = out[j]
                gap_x, gap_y = max(a[0], b[0]) - min(a[2], b[2]), max(a[1], b[1]) - min(a[3], b[3])
                over_x = (min(a[2], b[2]) - max(a[0], b[0])) / min(a[2] - a[0], b[2] - b[0])
                over_y = (min(a[3], b[3]) - max(a[1], b[1])) / min(a[3] - a[1], b[3] - b[1])
                if (gap_x <= PIECE_GAP * w and over_y >= 0.5) or (gap_y <= PIECE_GAP * h and over_x >= 0.5):
                    out[i] = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
                    del out[j]
                    joined = True
                    break
            if joined:
                break
    return out


# Rules on a scanned page: a straight run of ink at least RULE_LENGTH points long and no
# thicker than RULE_THICK points (a slanted scan adds RULE_SLANT of the length to that).
RULE_INK, RULE_LENGTH, RULE_THICK, RULE_SLANT = 215, 20.0, 3.0, 0.01
# A filled box (the head row of a table, the tint behind a column or a listing) is looked
# for on a grid of FILL_CELL pixels: cells FILL_STEP grey levels or more under the paper,
# next to each other and within FILL_NEAR levels of each other. It is a box when the
# cells along each of its four sides are FILL_EDGE filled and it is FILL_SIDE points wide
# and half that tall at least.
FILL_CELL, FILL_STEP, FILL_NEAR, FILL_EDGE, FILL_SIDE = 4, 8, 10, 0.85, 20.0
# A dotted rule down a table: dots no further apart than this many points are one rule.
# Only down the page; along a line of text the dots of a contents page would be rules.
DOT_GAP = 1.0


def _long_runs(mask, length: int) -> list[tuple[int, int, int, int]]:
    """Boxes (x0, y0, x1, y1, ends exclusive) of the connected groups of runs of at
    least ``length`` set cells along the rows of ``mask``."""
    import numpy as np
    hh, ww = mask.shape
    if ww <= length:
        return []
    c = np.zeros((hh, ww + 1), dtype=np.int32)
    np.cumsum(mask, axis=1, out=c[:, 1:])
    starts = (c[:, length:] - c[:, :-length]) == length  # a run of ``length`` starts here
    c2 = np.zeros((hh, starts.shape[1] + 1), dtype=np.int32)
    np.cumsum(starts, axis=1, out=c2[:, 1:])
    # a cell is of a long run when one starts at it or within ``length`` cells before it
    idx = np.arange(ww)
    hi = np.minimum(idx + 1, starts.shape[1])
    lo = np.clip(idx - length + 1, 0, starts.shape[1])
    part = (c2[:, hi] - c2[:, lo]) > 0
    edge = np.diff(np.pad(part.astype(np.int8), ((0, 0), (1, 1))), axis=1)
    ys, xs = np.nonzero(edge)  # the two ends of every run, row by row
    groups: list[dict] = []

    def top(g):  # the group a group was joined into
        while "into" in g:
            g = g["into"]
        return g
    before: list[tuple[int, int, dict]] = []  # the runs of the row above
    here: list[tuple[int, int, dict]] = []
    row = -2
    for k in range(0, len(ys), 2):
        y, x0, x1 = int(ys[k]), int(xs[k]), int(xs[k + 1])
        if y != row:
            before, here = (here if y == row + 1 else []), []
            row = y
        g = None
        for b0, b1, o in before:
            if b0 < x1 + 2 and b1 > x0 - 2:
                o = top(o)
                if g is None:
                    g = o
                elif o is not g:  # two groups meet in this run
                    g["box"] = [min(g["box"][0], o["box"][0]), min(g["box"][1], o["box"][1]), max(g["box"][2], o["box"][2]), y + 1]
                    o["into"] = g
        if g is None:
            g = {"box": [x0, y, x1, y + 1]}
            groups.append(g)
        g["box"] = [min(g["box"][0], x0), g["box"][1], max(g["box"][2], x1), y + 1]
        here.append((x0, x1, g))
    return [tuple(g["box"]) for g in groups if "into" not in g]


def fills(gray, scale: float) -> list[tuple[int, int, int, int]]:
    """Boxes (left, top, right, bottom, in pixels) of the filled rectangles of a page
    picture ``gray``: a band or a tint that is not the paper. The text on it leaves
    holes, so the sides are asked to be filled, not the whole."""
    import numpy as np
    hh, ww = gray.shape
    gh, gw = hh // FILL_CELL, ww // FILL_CELL
    if gh < 8 or gw < 8:
        return []
    level = np.median(gray[:gh * FILL_CELL, :gw * FILL_CELL].reshape(gh, FILL_CELL, gw, FILL_CELL).transpose(0, 2, 1, 3)
                      .reshape(gh, gw, FILL_CELL * FILL_CELL), axis=2).astype(np.int16)
    paper = int(np.median(level))
    filled = level <= paper - FILL_STEP
    # a rule a cell thick is not a fill, and a tint must not run along it into the next box:
    # a cell counts when it has a like cell over or under it and one beside it
    like_down = filled[:-1] & filled[1:] & (np.abs(level[:-1] - level[1:]) <= FILL_NEAR)
    like_right = filled[:, :-1] & filled[:, 1:] & (np.abs(level[:, :-1] - level[:, 1:]) <= FILL_NEAR)
    upright = np.zeros_like(filled)
    upright[:-1] |= like_down
    upright[1:] |= like_down
    level_with = np.zeros_like(filled)
    level_with[:, :-1] |= like_right
    level_with[:, 1:] |= like_right
    filled &= upright & level_with
    seen = np.zeros_like(filled)
    out = []
    side = FILL_SIDE * scale / FILL_CELL
    for y0, x0 in zip(*np.nonzero(filled)):
        if seen[y0, x0]:
            continue
        stack, seen[y0, x0] = [(int(y0), int(x0))], True
        top, left, bottom, right = gh, gw, 0, 0
        cells = []
        while stack:
            y, x = stack.pop()
            cells.append((y, x))
            top, left, bottom, right = min(top, y), min(left, x), max(bottom, y), max(right, x)
            for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
                if 0 <= ny < gh and 0 <= nx < gw and filled[ny, nx] and not seen[ny, nx] and abs(int(level[ny, nx]) - int(level[y, x])) <= FILL_NEAR:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        if right - left + 1 < side or bottom - top + 1 < side / 2:
            continue
        own = np.zeros((bottom - top + 1, right - left + 1), dtype=bool)
        for y, x in cells:
            own[y - top, x - left] = True
        # a few cells that stick out along a rule are not a side of the box
        while own.shape[0] > 2 and own[0].mean() < 0.5:
            own, top = own[1:], top + 1
        while own.shape[0] > 2 and own[-1].mean() < 0.5:
            own, bottom = own[:-1], bottom - 1
        while own.shape[1] > 2 and own[:, 0].mean() < 0.5:
            own, left = own[:, 1:], left + 1
        while own.shape[1] > 2 and own[:, -1].mean() < 0.5:
            own, right = own[:, :-1], right - 1
        if (own.shape[1] >= side and own.shape[0] >= side / 2
                and min(own[0].mean(), own[-1].mean(), own[:, 0].mean(), own[:, -1].mean()) >= FILL_EDGE):
            out.append((left * FILL_CELL, top * FILL_CELL, (right + 1) * FILL_CELL, (bottom + 1) * FILL_CELL))
    return out


def rules(gray, scale: float) -> tuple[list[tuple], list[tuple]]:
    """The rules of a page picture ``gray`` (a 2-D array, 0 black) of ``scale`` pixels a
    point: boxes (left, top, right, bottom, in pixels) of the horizontal ones and of
    the vertical ones. A scan has no drawn paths, and the grid of a table is ink like
    its text: what tells them is that a rule runs straight much further than a stroke
    of a letter and is thin."""
    dark = gray < RULE_INK
    length = max(int(RULE_LENGTH * scale), 8)

    def thin(b):
        return b[3] - b[1] <= RULE_THICK * scale + RULE_SLANT * (b[2] - b[0])

    def alone(b, mask):  # paper over and under it: not a strip of a filled band beside its text
        over = mask[b[1] - 2, b[0]:b[2]].mean() if b[1] >= 2 else 0.0
        under = mask[b[3] + 1, b[0]:b[2]].mean() if b[3] + 1 < mask.shape[0] else 0.0
        return max(over, under) < 0.5
    h = [b for b in _long_runs(dark, length) if thin(b) and alone(b, dark)]
    v = []
    dotted = dark.copy()
    for k in range(1, int(DOT_GAP * scale) + 1):
        dotted[k:] |= dark[:-k]
    v += [(y0, x0, y1, x1) for x0, y0, x1, y1 in _long_runs(dotted.T, length) if thin((x0, y0, x1, y1)) and alone((x0, y0, x1, y1), dark.T)]
    return h, v


def _spoken(text: str) -> bool:
    """A line of a few characters that opens or closes with a quotation mark."""
    t = text.replace(" ", "")
    return 0 < len(t) <= SPOKEN_CHARS and (t[0] in QUOTES or t[-1] in QUOTES)


_QUOTED = re.compile(r"""["“][^"“”]*["”]|'[^']*'""")


def join_pieces(lines: list[Line]) -> list[Line]:
    """The reader can give one printed line in two pieces (the number of a footnote and
    its text, a bullet and its item): pieces at one height, less than PIECE_SPACE
    character sizes apart, are one line with a space between them. They are of one
    size, or the first is a mark of a few characters, which takes the size of the line."""
    rows: list[list[Line]] = []  # pieces at one height, from the left
    for ln in sorted(lines, key=lambda ln: -(ln.box[1] + ln.box[3])):
        if rows and abs((rows[-1][0].box[1] + rows[-1][0].box[3]) - (ln.box[1] + ln.box[3])) <= ln.chars[0].size:
            rows[-1].append(ln)
        else:
            rows.append([ln])
    out: list[Line] = []
    for ln in (ln for row in rows for ln in sorted(row, key=lambda ln: ln.box[0])):
        size = ln.chars[0].size
        prev = None
        for o in reversed(out[-4:]):
            mid = (o.box[1] + o.box[3]) / 2
            same = abs(o.box[3] - ln.box[3]) <= 0.5 * size and abs(o.chars[0].size - size) <= 0.05 * size
            mark = len(o.chars) <= PIECE_MARK and o.chars[0].size <= size and ln.box[1] <= mid <= ln.box[3]
            if (same or mark) and -0.5 * size <= ln.box[0] - o.box[2] <= PIECE_SPACE * size:
                prev = o
                break
        if prev is None:
            out.append(ln)
            continue
        if prev.chars[0].size != size:
            for c in prev.chars:  # the mark is of the line it opens
                c.size, c.oy, c.box = size, ln.chars[0].oy, (c.box[0], ln.box[1], c.box[2], ln.box[3])
        ln.chars[0].space_before = True
        prev.raw = prev.raw.rstrip() + " " + ln.raw.lstrip()
        prev.chars += ln.chars
    return out


def listing_boxes(lines: list[Line], h: list[tuple], marks: list[tuple] = ()) -> tuple[list[tuple], list[tuple], list[tuple]]:
    """Boxes (page units) of the listings set between two rules; the boxes between two
    rules that lie a line further off; and the rules that may close or open a listing
    that runs over the page end, as ``(rule, True)`` for the lines over the first rule
    of the page and ``(rule, False)`` for the lines under the last. The last two are
    half the evidence: ``mark_code`` asks of those that their rows read as a listing too. A scan does not say
    which lines are in a typewriter face, and the output of a program or a listing with
    comments in the book's language reads like the book. What the page still shows is
    the box: two rules of one length across the column, close over and under the lines
    between them. The rows of a table ruled across are as close: boxes that share a
    rule are rows and not listings. A title set between two rules and a table ruled
    over and under only are boxes of the same shape: a box of one row, of rows larger
    than the page's lines, or with one of ``marks`` in it and off its sides (the filled boxes and the
    rules down the page: cells, a tinted row, a badge) is half the evidence too."""
    worded = [ln for ln in lines if len(ln.text.replace(" ", "")) >= 4]
    if not worded or not h:
        return [], [], []
    usual = statistics.median(ln.chars[0].size for ln in worded)
    measure = max(ln.box[2] for ln in lines) - min(ln.box[0] for ln in lines)
    long = sorted((s for s in h if s[2] - s[0] >= BOX_RULE * measure), key=lambda s: -s[3])
    long = [s for k, s in enumerate(long) if k == 0 or long[k - 1][1] - s[3] > 3]
    tight, loose = [], []
    for a, b in zip(long, long[1:]):
        if abs(a[0] - b[0]) > 3 or abs(a[2] - b[2]) > 3:
            continue
        inside = [ln for ln in lines if b[3] < (ln.box[1] + ln.box[3]) / 2 < a[1] and ln.box[0] >= a[0] - 3 and ln.box[2] <= a[2] + 3]
        if not inside:
            continue
        gap = max(a[1] - max(ln.box[3] for ln in inside), min(ln.box[1] for ln in inside) - b[3])
        wide = sum(1 for ln in inside if ln.box[2] - ln.box[0] >= BOX_WIDE * (a[2] - a[0]))
        if wide > BOX_WIDE_SHARE * len(inside):
            continue
        rows = len({round((ln.box[1] + ln.box[3]) / 2 / (0.5 * usual)) for ln in inside})
        plain = (rows >= 2 and max(ln.chars[0].size for ln in inside) <= BOX_ROW_SIZE * usual
                 and not any(m[0] > a[0] + BOX_SIDE and m[2] < a[2] - BOX_SIDE and m[1] < a[1] - 1 and m[3] > b[3] + 1
                             or m[2] - m[0] > 2 * BOX_SIDE and (m[0] > a[0] + BOX_SIDE or m[2] < a[2] - BOX_SIDE)
                             and m[0] < a[2] and m[2] > a[0] and m[1] < a[1] - 1 and m[3] > b[3] + 1 for m in marks))
        if gap <= BOX_GAP * usual and plain:
            tight.append((a, b))
        elif gap <= CUT_GAP * usual:
            loose.append((a[0], b[3], a[2], a[1]))
    closed = [(min(a[0], b[0]), b[3], max(a[2], b[2]), a[1]) for a, b in tight
              if not any(o is not a and p is not b and (o is b or p is a) for o, p in tight)]
    cut = []
    for rule, up in ((long[0], True), (long[-1], False)) if long else ():
        side = [ln for ln in lines if rule[0] - 3 <= ln.box[0] and ln.box[2] <= rule[2] + 3
                and ((ln.box[1] + ln.box[3]) / 2 > rule[3] if up else (ln.box[1] + ln.box[3]) / 2 < rule[1])]
        if side and (min(ln.box[1] for ln in side) - rule[3] if up else rule[1] - max(ln.box[3] for ln in side)) <= CUT_GAP * usual:
            cut.append((rule, up))
    return closed, loose, cut


def mark_code(lines: list[Line], boxes: list[tuple] = (), fills: list[tuple] = (), cut: list[tuple] = ()) -> list[Line]:
    """For a book in a CJK language (the caller knows; in an English book every line
    would pass). Mark the lines of program listings among the lines read off a page as set in a
    fixed-width face (``Char.fixed``), which is what the page classifier goes by; returns
    the lines. The reader gives a line of a listing in pieces (the statement, and the
    comment after it): the pieces at one height are one row, and come back as one line. A row is of a listing
    when it has no CJK character outside a comment and stands in a run of such rows
    with program signs in one of them; a row in the book's language next to such a run
    is its comment when it carries a comment sign or lies inside the run. Every row in
    one of ``boxes`` (``listing_boxes``) is of a listing, and every row in one of
    ``fills`` (the filled boxes of the page) when enough of its rows are. So are the
    rows that run from one of the ``cut`` rules to the page end, an empty line apart at
    most; the last of them is left out when it stands an empty line off and does not
    read as a listing, so that the head or the number of the page is not taken."""
    def bare(ln):
        return ln.text.replace(" ", "")

    def has_cjk(ln):  # outside a quoted string: echo "앞뒤"; is a statement
        return any(_cjk(ch) for ch in _QUOTED.sub("", ln.text))

    worded = [ln for ln in lines if len(bare(ln)) >= 4]
    if not worded:
        return lines
    usual = statistics.median(ln.chars[0].size for ln in worded)
    rows: list[list[Line]] = []
    for ln in sorted(lines, key=lambda ln: -ln.box[3]):
        if rows and abs(rows[-1][0].box[3] - ln.box[3]) <= 0.5 * usual:
            rows[-1].append(ln)
        else:
            rows.append([ln])
    for row in rows:
        row.sort(key=lambda ln: ln.box[0])

    def comment(ln):
        return any(mark in ln.text for mark in CODE_COMMENT)

    def text_of(row):
        return "".join(bare(ln) for ln in row)

    def plain(row):  # of the usual size, no CJK outside a comment, more than a page number
        t = text_of(row)
        if any(ln.chars[0].size > 1.05 * usual for ln in row) or has_cjk(row[0]):
            return False
        if t[0] in CODE_BULLETS or any(word in t.lower() for word in CODE_NOT):
            return False
        if any(has_cjk(ln) and not comment(ln) for ln in row):
            return False
        # words of the program outside its strings: a line of speech ("흠, 이건?") has none
        rest = _QUOTED.sub("", t)
        words = sum(1 for ch in rest if ch.isascii() and ch.isalpha())
        if len(t) >= 3 and (words >= 2 or (words and any(ch in CODE_SIGNS and ch not in QUOTES for ch in rest))):
            return True  # "x := 10" has one letter and its signs
        return all(ch in CODE_SIGNS and ch not in QUOTES for ch in t)

    def signed(row):
        t = "".join(bare(ln) for ln in row if not has_cjk(ln))
        return sum(1 for ch in t if ch in CODE_SIGNS) >= CODE_SIGN_SHARE * max(len(t), 1)

    def alone(row):  # one line between sentences is a listing on better evidence than a run is
        t = "".join(bare(ln) for ln in row if not has_cjk(ln))
        return (sum(1 for ch in _QUOTED.sub("", t) if ch.isascii() and ch.isalpha()) >= 4
                and sum(1 for ch in t if ch in CODE_SIGNS and ch not in CODE_WEAK_SIGNS) >= CODE_SIGN_SHARE * len(t))

    def strong(row):
        return any(ch in CODE_SIGNS and ch not in CODE_WEAK_SIGNS for ln in row if not has_cjk(ln) for ch in ln.text)

    def follows(a, b):  # row b is the next row of the listing row a is in
        return a[0].box[3] - b[0].box[3] <= CODE_LINE_STEP * usual

    code = [False] * len(rows)
    k = 0
    while k < len(rows):
        if not plain(rows[k]):
            k += 1
            continue
        j = k
        while j + 1 < len(rows) and plain(rows[j + 1]) and follows(rows[j], rows[j + 1]):
            j += 1
        run = rows[k:j + 1]
        if any(signed(row) for row in run) and any(strong(row) for row in run) and (j > k or alone(rows[k])):
            code[k:j + 1] = [True] * (j - k + 1)
        k = j + 1
    for k, row in enumerate(rows):  # the comments of a listing, written in the book's language
        if code[k] or any(ln.chars[0].size > 1.05 * usual for ln in row):
            continue
        above = k > 0 and code[k - 1] and follows(rows[k - 1], row)
        below = k + 1 < len(rows) and code[k + 1] and follows(row, rows[k + 1])
        if (above and below) or ((above or below) and comment(row[0])):
            code[k] = True
    def within(row, box):
        return all(box[0] - 3 <= ln.box[0] and ln.box[2] <= box[2] + 3 and box[1] < (ln.box[1] + ln.box[3]) / 2 < box[3] for ln in row)

    for box in boxes:
        for k, row in enumerate(rows):
            if within(row, box):
                code[k] = True
    for box in fills:
        inside = [k for k, row in enumerate(rows) if within(row, box)]
        if inside and sum(code[k] for k in inside) >= BOX_CODE_SHARE * len(inside):
            for k in inside:
                code[k] = True
    for rule, up in cut:
        ks = [k for k, row in enumerate(rows) if all(rule[0] - 3 <= ln.box[0] and ln.box[2] <= rule[2] + 3 for ln in row)
              and (row[0].box[1] > rule[3] if up else row[0].box[3] < rule[1])]
        def step(a, b):
            return abs(rows[a][0].box[3] - rows[b][0].box[3])
        run: list[int] = []
        for k in (reversed(ks) if up else ks):  # outward from the rule
            if run and (abs(k - run[-1]) != 1 or step(k, run[-1]) > CUT_BLANK * usual):
                break
            run.append(k)
        while len(run) > 1 and not code[run[-1]] and step(run[-1], run[-2]) > CODE_LINE_STEP * usual:
            run.pop()  # the head or the number of the page, an empty line off
        wide = sum(1 for k in run if rows[k][-1].box[2] - rows[k][0].box[0] >= BOX_WIDE * (rule[2] - rule[0]))
        if run and sum(code[k] for k in run) >= BOX_CODE_SHARE * len(run) and wide <= BOX_WIDE_SHARE * len(run):
            for k in run:
                code[k] = True
    out: list[Line] = []
    for flag, row in zip(code, rows):
        if not flag:
            out += row
            continue
        chars, raw = list(row[0].chars), row[0].raw.rstrip()
        for ln in row[1:]:  # the gap between two pieces, in the characters of the listing
            pitch = statistics.median(c.box[2] - c.box[0] for c in chars)
            raw += " " * max(round((ln.box[0] - chars[-1].box[2]) / max(pitch, 0.1)), 1) + ln.raw.strip()
            ln.chars[0].space_before = True
            chars += ln.chars
        for c in chars:
            c.fixed = True
        out.append(Line(chars, raw))
    return out


def page_lines(page, crop: tuple[float, float, float, float], lang: str) -> tuple[list[Line], dict]:
    """The lines the reader finds on a page (upright pages only), and what it did:
    ``{"lines", "chars", "mean_score", "low_lines", "pictures", "rules"}``; ``pictures``
    are the boxes (page units) of what is on the page beside its text, ``rules`` the
    horizontal and the vertical rules seen on it (page units), the edges of its
    filled boxes among them: they bound the cells of a table as rules do."""
    import numpy as np
    SCALE = render_scale(page, crop)  # noqa: N806 - the page's own scale from here on
    raw = page.render(scale=SCALE).to_pil().convert("RGB")
    pil = _prepare(raw)
    img = np.asarray(pil)
    res = _engine(lang)(img)
    quads = [[(float(p[0]), float(p[1])) for p in box] for box in (res.boxes if res.boxes is not None else ())]
    pictures = [(l0_ / SCALE + crop[0], crop[3] - b_ / SCALE, r_ / SCALE + crop[0], crop[3] - t_ / SCALE)
                for l0_, t_, r_, b_ in picture_boxes(np.asarray(pil.convert("L")), quads)]
    l0, _, _, t0 = crop
    # a long dash, an underline or the stem of a large letter is ink of a line of text,
    # not a rule between lines: what lies inside the box of a line read is left out
    text_boxes = [(min(p[0] for p in q), min(p[1] for p in q), max(p[0] for p in q), max(p[1] for p in q)) for q in quads]
    gray = np.asarray(raw.convert("L"))
    seen_rules = tuple([(l0 + x0 / SCALE, t0 - y1 / SCALE, l0 + x1 / SCALE, t0 - y0 / SCALE) for x0, y0, x1, y1 in part
                        if not any(b[0] - 1 <= x0 and x1 <= b[2] + 1 and b[1] - 1 <= y0 and y1 <= b[3] + 1 for b in text_boxes)]
                       for part in rules(gray, SCALE))
    seen_fills = [(l0 + x0 / SCALE, t0 - y1 / SCALE, l0 + x1 / SCALE, t0 - y0 / SCALE) for x0, y0, x1, y1 in fills(gray, SCALE)]
    drawn = seen_rules[0]  # the rules that are lines: a listing is set between two of those
    edge = 0.5 / SCALE
    seen_rules = (seen_rules[0] + [s for l, b, r, t in seen_fills for s in ((l, t - edge, r, t), (l, b, r, b + edge))],
                  seen_rules[1] + [s for l, b, r, t in seen_fills for s in ((l, b, l + edge, t), (r - edge, b, r, t))])
    lines: list[Line] = []
    scores: list[float] = []
    words = res.word_results or ()
    rows = list(zip(res.txts or (), res.scores or (), res.boxes if res.boxes is not None else (), words))
    # The box of a line is as tall as its tallest glyph, so the lines of one paragraph
    # differ by a few percent. A line within SAME_SIZE of the page's usual line height
    # is set in the usual size; only a clearly larger or smaller one keeps its own.
    heights = sorted((max(float(p[1]) for p in box) - min(float(p[1]) for p in box)) / SCALE
                     for text, _, box, _ in rows for _ in text.replace(" ", ""))
    usual = heights[len(heights) // 2] if heights else 0.0
    # The box of a short line ("그래." in quotation marks) comes out a third taller than
    # the lines around it, so the width of its characters is asked as well: CJK
    # characters as wide as the page's usual ones are of the usual size.
    def cjk_width(word):
        ws = [(max(float(p[0]) for p in quad) - min(float(p[0]) for p in quad)) / max(len(piece), 1)
              for piece, _, quad in word if piece and all(_cjk(ch) for ch in piece)]
        return statistics.median(ws) if len(ws) >= 2 else None
    widths = sorted(w for w in (cjk_width(word) for _, _, _, word in rows) if w)
    usual_width = widths[len(widths) // 2] if widths else None
    for text, score, box, word in rows:
        ys = [float(p[1]) for p in box]
        top, bottom = t0 - min(ys) / SCALE, t0 - max(ys) / SCALE
        own = top - bottom
        width = cjk_width(word)
        same = usual and (abs(own - usual) <= SAME_SIZE * usual
                          or (width and usual_width and abs(width - usual_width) <= SAME_WIDTH * usual_width and own <= 1.6 * usual)
                          # a few signs alone ("……", "?!") have no width to go by
                          or (width is None and len(text.replace(" ", "")) <= 8 and own <= 1.6 * usual)
                          # a few words of speech: the quotation marks reach above and below
                          # the letters and the box is a third taller, whatever the width of
                          # the few characters comes out as (ADR-090)
                          or (_spoken(text) and own <= 1.6 * usual))
        height = usual if same else None
        items = []
        for piece, _, quad in word:
            xs = [float(p[0]) for p in quad]
            left, right = l0 + min(xs) / SCALE, l0 + max(xs) / SCALE
            step = (right - left) / max(len(piece), 1)
            items += [(ch, left + k * step, left + (k + 1) * step) for k, ch in enumerate(piece)]
        ln = line_from(sorted(items, key=lambda it: it[1]), text, top, bottom, height)
        if ln is not None:
            lines.append(ln)
            scores.append(float(score))
    lines = join_pieces(lines)
    if lang in CODE_LANGS:
        closed, loose, cut = listing_boxes(lines, drawn, seen_fills + seen_rules[1])
        lines = mark_code(lines, closed, seen_fills + loose, cut)
    info = {"lines": len(lines), "chars": sum(len(ln.chars) for ln in lines),
            "mean_score": round(statistics.fmean(scores), 4) if scores else 0.0,
            "low_lines": sum(1 for s in scores if s < LOW_SCORE), "pictures": pictures, "rules": seen_rules}
    return lines, info
