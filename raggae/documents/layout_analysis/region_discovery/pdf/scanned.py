"""Find the tables drawn with lines on a scanned page, and the parts of the page around them."""

from math import ceil, floor
from typing import Any
from PIL import Image
from ....shared.scans import before_turning, skew, turned

type PixelBox = tuple[int, int, int, int]

# The dots per inch the page is drawn at here; enough for lines, and fast.
DPI = 150
# Pixels between a table's outer line and its box, and between a table and the parts around it.
_MARGIN = 4
_GAP = 2
# A mark at least this wide or high, in pixels, may be writing; a smaller one is dust.
_WRITING = 6
# A mark this high, as a part of the height looked at, and this thin, as a part of the
# page's width, is a line or a scan's edge. In fewer pixels it may be a letter.
_WHOLE_HEIGHT = 0.9
_TALLER_THAN_A_LETTER = 50
_THIN = 0.05
# How light the paper of a table's cells is, from 0 to 255, and in how many of them.
_LIGHT = 150
_LIGHT_CELLS = 0.75


def scanned_parts(image: Image.Image) -> list[tuple[bool, PixelBox]]:
    """The page from top to bottom: each table (True), and each part with writing between them (False).

    Empty when there is no table. A table has at least two rows and two columns of closed
    cells. One with other writing at its height is left in the part around it, so that
    no word is cut or lost.
    """
    import cv2
    import numpy

    pixels = numpy.array(image.convert("L"))
    ink = cv2.adaptiveThreshold(
        pixels, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15
    )
    tables: list[PixelBox] = []
    for corners in _tables(image):
        x, y = zip(*corners)
        box = (
            max(0, floor(min(x)) - _MARGIN),
            max(0, floor(min(y)) - _MARGIN),
            min(image.width, ceil(max(x)) + _MARGIN),
            min(image.height, ceil(max(y)) + _MARGIN),
        )
        others = ink.copy()
        shape = numpy.array([[round(a), round(b)] for a, b in corners], numpy.int32)
        cv2.fillConvexPoly(others, shape, (0,))
        cv2.polylines(others, [shape], True, (0,), 2 * _MARGIN)
        above = tables[-1][3] if tables else 0
        if box[1] >= above + _GAP and not _writing(others[box[1] : box[3]]):
            tables.append(box)
    parts: list[tuple[bool, PixelBox]] = []
    top = 0
    for table in [*tables, None] if tables else []:
        bottom = image.height if table is None else table[1] - _GAP
        if bottom > top and _writing(ink[top:bottom]):
            parts.append((False, (0, top, image.width, bottom)))
        if table is not None:
            parts.append((True, table))
            top = table[3] + _GAP
    return parts


def _tables(image: Image.Image) -> list[list[tuple[float, float]]]:
    """The four corners of each table on the page as it is, from top to bottom.

    img2table gives no table with fewer than two rows or columns.
    """
    import numpy

    try:
        from img2table.tables.image import TableImage
    except ImportError as error:
        raise ImportError(
            "Tables on scanned pages require: pip install 'raggae[table-ocr]'"
        ) from error

    angle = skew(image)
    straight = numpy.array((turned(image, angle) if angle else image).convert("RGB"))
    try:
        found = TableImage(img=straight).extract_tables(
            implicit_rows=False, implicit_columns=False, borderless_tables=False
        )
    # img2table and OpenCV raise assorted errors on unusual pixels.
    except Exception:  # noqa: BLE001
        return []
    tables = []
    for table in found:
        rows = list(table.extracted_table.content.values())
        if not _on_paper(straight, rows):
            continue
        box = table.extracted_table.bbox
        corners = [
            (box.x1, box.y1),
            (box.x2, box.y1),
            (box.x2, box.y2),
            (box.x1, box.y2),
        ]
        tables.append([before_turning(point, image.size, angle) for point in corners])
    return sorted(tables, key=lambda corners: min(y for _, y in corners))


def _on_paper(pixels: Any, rows: list[Any]) -> bool:
    """Whether most cells are light, unlike the squares found in a photo."""
    import numpy

    boxes = {
        (cell.bbox.x1, cell.bbox.y1, cell.bbox.x2, cell.bbox.y2)
        for row in rows
        for cell in row
    }
    light = sum(
        bool(numpy.median(pixels[top:bottom, left:right]) >= _LIGHT)
        for left, top, right, bottom in boxes
        if right > left and bottom > top
    )
    return light >= _LIGHT_CELLS * len(boxes)


def _writing(ink: Any) -> bool:
    """Whether there is a mark larger than dust.

    A scan's dark edge is none: it runs off the page's side, or, when it is wide, its
    outline is a thin mark from top to bottom.
    """
    import cv2

    height, width = ink.shape
    count, _, marks, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    return any(
        max(across, down) >= _WRITING
        and left > 0
        and left + across < width
        and not (
            down >= max(_WHOLE_HEIGHT * height, _TALLER_THAN_A_LETTER)
            and across <= _THIN * width
        )
        for left, _, across, down, _ in marks[1:count].tolist()
    )
