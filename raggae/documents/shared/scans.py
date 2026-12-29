"""Scanned pages: which layout pages are scans, and how to make a crooked picture straight."""

from collections.abc import Sequence
from math import atan2, cos, degrees, hypot, radians, sin
from PIL import Image
from ..layout_analysis.models import (
    LayoutAnalysisResult,
    LayoutRegion,
    LayoutSurface,
)

# The part of a page a picture covers when the page is a scan.
_COVERAGE = 0.8
# The region kinds that hold a page's stored text.
_STORED_TEXT = frozenset({"text", "heading", "caption"})
# A scan is not turned further than this, in degrees; steeper lines are drawings.
_MOST_TURNED = 10
# Less than this, in degrees, moves a page-wide line by about one pixel.
_STRAIGHT = 0.05
# The longest side of the picture the angle is measured on, in pixels.
_MEASURED = 1800


def page_picture(
    surface: LayoutSurface, regions: Sequence[LayoutRegion]
) -> LayoutRegion | None:
    """The picture that is the page, when the page is a scan: it covers the page, and there is no stored text.

    ``regions`` are the page's own. Tables found on the scan, and the ``unknown``
    parts around them, are not stored text.
    """
    width, height = surface.width, surface.height
    pictures = [region for region in regions if region.kind == "image"]
    if not pictures or width is None or height is None:
        return None
    if any(region.kind in _STORED_TEXT for region in regions):
        return None
    largest = max(pictures, key=_area)
    return largest if _area(largest) >= _COVERAGE * width * height else None


def scanned_regions(layout: LayoutAnalysisResult) -> list[LayoutRegion]:
    """The regions of the pages that are scans: the page's picture, the tables on it, and the parts around them."""
    found: dict[str, list[LayoutRegion]] = {}
    for region in layout.regions:
        found.setdefault(region.surface_id, []).append(region)
    return [
        region
        for surface in layout.surfaces
        if page_picture(surface, found.get(surface.id_, [])) is not None
        for region in found[surface.id_]
    ]


def _area(region: LayoutRegion) -> float:
    if region.bbox is None:
        return 0
    left, top, right, bottom = region.bbox
    return (right - left) * (bottom - top)


def skew(image: Image.Image) -> float:
    """The degrees to turn a picture, counter-clockwise, so that its long lines are level; 0 when they are.

    Needs OpenCV, which comes with ``raggae[table-ocr]``.
    """
    import cv2
    import numpy

    with image.convert("L") as grey:
        grey.thumbnail((_MEASURED, _MEASURED))
        pixels = numpy.array(grey)
    ink = cv2.adaptiveThreshold(
        pixels, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15
    )
    width = pixels.shape[1]
    lines = cv2.HoughLinesP(
        ink,
        1,
        radians(0.1),
        threshold=max(1, int(0.1 * width)),
        minLineLength=int(0.15 * width),
        maxLineGap=8,
    )
    if lines is None:
        return 0
    # The middle angle, where a line counts by its length.
    angles = sorted(
        (angle, hypot(right - left, bottom - top))
        for left, top, right, bottom in lines.reshape(-1, 4).tolist()
        if abs(angle := degrees(atan2(bottom - top, right - left))) <= _MOST_TURNED
    )
    half = sum(length for _, length in angles) / 2
    for angle, length in angles:
        half -= length
        if half <= 0:
            return angle if abs(angle) >= _STRAIGHT else 0
    return 0


def turned(image: Image.Image, angle: float) -> Image.Image:
    """The picture turned counter-clockwise about its middle, in the same size, on white."""
    return image.rotate(
        angle,
        fillcolor="white" if image.mode == "L" else (255, 255, 255),
        resample=Image.Resampling.BICUBIC,
    )


def before_turning(
    point: tuple[float, float], size: tuple[int, int], angle: float
) -> tuple[float, float]:
    """Where a point of a ``turned`` picture was before; with ``-angle``, where a point of the first one went."""
    middle_x, middle_y = size[0] / 2, size[1] / 2
    x, y = point[0] - middle_x, point[1] - middle_y
    turn = radians(angle)
    return (
        cos(turn) * x - sin(turn) * y + middle_x,
        sin(turn) * x + cos(turn) * y + middle_y,
    )
