"""Coordinate convention tests (review v0.2 R-06)."""
from __future__ import annotations

import pytest

from techbook.geometry import apply, canonical_size, invert, user_to_canonical

CROP = (10.0, 20.0, 585.0, 822.0)  # w=575, h=802


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_cropbox_corners_map_onto_canonical_rectangle(rotation):
    m = user_to_canonical(CROP, rotation)
    w, h = canonical_size(CROP, rotation)
    corners = [(CROP[0], CROP[1]), (CROP[2], CROP[1]), (CROP[0], CROP[3]), (CROP[2], CROP[3])]
    mapped = sorted((round(x, 6), round(y, 6)) for x, y in (apply(m, *c) for c in corners))
    assert mapped == sorted([(0, 0), (w, 0), (0, h), (w, h)])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_round_trip(rotation):
    m = user_to_canonical(CROP, rotation)
    inv = invert(m)
    for p in [(10, 20), (100.5, 333.25), (585, 822), (300, 400)]:
        x, y = apply(inv, *apply(m, *p))
        assert x == pytest.approx(p[0], abs=1e-9) and y == pytest.approx(p[1], abs=1e-9)


def test_top_left_of_unrotated_page_is_origin():
    m = user_to_canonical(CROP, 0)
    assert apply(m, 10, 822) == pytest.approx((0, 0))
    assert canonical_size(CROP, 0) == (575, 802)


def test_rotate_90_is_clockwise():
    # PDF /Rotate 90 rotates clockwise for display: the original top-left corner
    # ends up at the displayed top-right.
    m = user_to_canonical(CROP, 90)
    w, _ = canonical_size(CROP, 90)
    assert apply(m, 10, 822) == pytest.approx((w, 0))
    assert canonical_size(CROP, 90) == (802, 575)


def test_rejects_unsupported_rotation():
    with pytest.raises(ValueError):
        user_to_canonical(CROP, 45)


def test_matches_pdfium_rendering(synthetic_dir):
    """Cross-check against an actual render: the fixture draws a black marker
    square at a known user-space spot on rotated/cropped pages."""
    import pypdfium2 as pdfium

    from tests.fixtures.synthetic.make_fixtures import MARKER

    pdf = pdfium.PdfDocument(synthetic_dir / "geometry_rotated.pdf")
    try:
        for i in range(len(pdf)):
            page = pdf[i]
            crop = page.get_cropbox()
            rot = page.get_rotation()
            m = user_to_canonical(crop, rot)
            x0, y0, x1, y1 = MARKER
            pts = [apply(m, x, y) for x, y in [(x0, y0), (x1, y1)]]
            cx = (pts[0][0] + pts[1][0]) / 2
            cy = (pts[0][1] + pts[1][1]) / 2
            scale = 2.0
            img = page.render(scale=scale).to_pil().convert("L")
            w, h = canonical_size(crop, rot)
            assert img.size == (round(w * scale), round(h * scale))
            # centre of marker must be dark; a point 30pt away must be light
            assert img.getpixel((int(cx * scale), int(cy * scale))) < 60, f"page {i} rot {rot}"
            far = ((cx + 30) % w, (cy + 30) % h)
            assert img.getpixel((int(far[0] * scale), int(far[1] * scale))) > 200
    finally:
        pdf.close()
