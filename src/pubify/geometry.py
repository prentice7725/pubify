"""Coordinate convention (review v0.2 R-06).

Canonical space: the *displayed* CropBox after applying /Rotate, origin at the
top-left, x to the right, y downwards, unit = PDF point. PDF /Rotate turns the
page clockwise for display.

Matrices use the PDF convention ``[a, b, c, d, e, f]``:
``x' = a*x + c*y + e`` and ``y' = b*x + d*y + f``.
"""
from __future__ import annotations

from collections.abc import Sequence

Matrix = tuple[float, float, float, float, float, float]


def _norm_rotation(rotation: int) -> int:
    r = int(rotation) % 360
    if r not in (0, 90, 180, 270):
        raise ValueError(f"unsupported page rotation: {rotation}")
    return r


def crop_box(page) -> tuple[float, float, float, float]:
    """The CropBox of a pypdfium2 page, clipped to the MediaBox, as rendering shows it.

    ``page.get_cropbox()`` reads the page dictionary only and falls back to US Letter
    when the page inherits its boxes from the page tree (Eloquent JavaScript 4th ed.:
    A4 pages reported as 612 x 792, every bbox 50 pt too high). pdfium's bounding box
    follows the inheritance."""
    return tuple(float(v) for v in page.get_bbox())


def media_box(page) -> tuple[float, float, float, float]:
    """The page's own MediaBox, or the inherited box :func:`crop_box` sees."""
    return tuple(float(v) for v in (page.get_mediabox(fallback_ok=False) or page.get_bbox()))


def canonical_size(cropbox: Sequence[float], rotation: int) -> tuple[float, float]:
    left, bottom, right, top = cropbox
    w, h = right - left, top - bottom
    return (h, w) if _norm_rotation(rotation) in (90, 270) else (w, h)


def user_to_canonical(cropbox: Sequence[float], rotation: int) -> Matrix:
    left, bottom, right, top = (float(v) for v in cropbox)
    w, h = right - left, top - bottom
    r = _norm_rotation(rotation)
    # Unrotated top-left space: u = x - left, v = top - y
    if r == 0:  # (u, v)
        return (1.0, 0.0, 0.0, -1.0, -left, top)
    if r == 90:  # (h - v, u) = (y - bottom, x - left)
        return (0.0, 1.0, 1.0, 0.0, -bottom, -left)
    if r == 180:  # (w - u, h - v) = (right - x, y - bottom)
        return (-1.0, 0.0, 0.0, 1.0, right, -bottom)
    # 270: (v, w - u) = (top - y, right - x)
    return (0.0, -1.0, -1.0, 0.0, top, right)


def apply(m: Sequence[float], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def invert(m: Sequence[float]) -> Matrix:
    a, b, c, d, e, f = m
    det = a * d - b * c
    if det == 0:
        raise ValueError("singular matrix")
    ia, ib, ic, id_ = d / det, -b / det, -c / det, a / det
    ie = -(ia * e + ic * f)
    if_ = -(ib * e + id_ * f)
    return (ia, ib, ic, id_, ie, if_)


def bbox_to_canonical(m: Sequence[float], box: Sequence[float]) -> list[float]:
    """Map a user-space box [l, b, r, t] to a canonical bbox [x0, y0, x1, y1]."""
    l, b, r, t = box
    pts = [apply(m, x, y) for x, y in ((l, b), (r, b), (l, t), (r, t))]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]
