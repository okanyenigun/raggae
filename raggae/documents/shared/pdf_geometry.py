"""PDF geometry and character assembly shared by PDF layout analysis, text readers,
image extractors, and table extractors."""

from collections import Counter
from collections.abc import Iterable, Sequence
from math import isfinite
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pdfplumber.page import Page

type Box = tuple[float, float, float, float]  # PDF space: left, bottom, right, top
# pdfplumber's displayed space, origin at the top left: left, top, right, bottom.
type DisplayedBox = tuple[float, float, float, float]


def visible_crop(media: Any, crop: Any, rotation: int) -> Box:
    """The crop box clipped to the media box, in PDF space."""
    mx0, mx1 = sorted((float(media[0]), float(media[2])))
    my0, my1 = sorted((float(media[1]), float(media[3])))
    cx0, cx1 = sorted((float(crop[0]), float(crop[2])))
    cy0, cy1 = sorted((float(crop[1]), float(crop[3])))
    box = (max(mx0, cx0), max(my0, cy0), min(mx1, cx1), min(my1, cy1))
    if (
        not all(isfinite(value) for value in box)
        or box[2] <= box[0]
        or box[3] <= box[1]
        or rotation not in (0, 90, 180, 270)
    ):
        raise ValueError("unsupported page geometry")
    return box


def displayed_size(crop: Box, rotation: int, unit: float) -> tuple[float, float]:
    """Width and height of the visible area as displayed, in points."""
    width, height = crop[2] - crop[0], crop[3] - crop[1]
    if rotation in (90, 270):
        width, height = height, width
    return width * unit, height * unit


def pdf_box(bbox: Any, crop: Box, rotation: int, unit: float) -> Box:
    """Displayed-crop, top-left, UserUnit-scaled points -> PDF space."""
    cx0, cy0, cx1, cy1 = crop
    corners = []
    for x, y in ((bbox[0], bbox[1]), (bbox[2], bbox[3])):
        x, y = x / unit, y / unit
        if rotation == 0:
            corners.append((cx0 + x, cy1 - y))
        elif rotation == 90:
            corners.append((cx0 + y, cy0 + x))
        elif rotation == 180:
            corners.append((cx1 - x, cy0 + y))
        else:
            corners.append((cx1 - y, cy1 - x))
    (ax, ay), (bx, by) = corners
    return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)


def displayed_box(box: Box, crop: Box, rotation: int, unit: float) -> Box:
    """PDF space -> displayed-crop, top-left, UserUnit-scaled points; undoes pdf_box."""
    cx0, cy0, cx1, cy1 = crop
    corners = []
    for x, y in ((box[0], box[1]), (box[2], box[3])):
        if rotation == 0:
            corners.append((x - cx0, cy1 - y))
        elif rotation == 90:
            corners.append((y - cy0, x - cx0))
        elif rotation == 180:
            corners.append((cx1 - x, y - cy0))
        else:
            corners.append((cy1 - y, cx1 - x))
    (ax, ay), (bx, by) = corners
    return (
        min(ax, bx) * unit,
        min(ay, by) * unit,
        max(ax, bx) * unit,
        max(ay, by) * unit,
    )


def inside(area: Box, box: Box) -> bool:
    """Centre of ``box`` inside ``area`` (both in PDF space)."""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return area[0] <= x <= area[2] and area[1] <= y <= area[3]


def user_unit(value: Any) -> float:
    unit = float(value)
    if not isfinite(unit) or unit <= 0:
        raise ValueError("invalid UserUnit")
    return unit


def text_turn(matrix: Sequence[float]) -> int:
    """The quarter turn clockwise, in degrees, of text drawn with a PDF text matrix.

    0 for text that reads from left to right, and for mirrored text. A page's own turn
    (/Rotate) does not tell it: many pages are stored turned, so that they show upright.
    """
    a, b, c, d = matrix[:4]
    if abs(a) >= abs(b):
        return 180 if a < 0 and d < 0 else 0
    if b < 0 < c:
        return 90
    return 270 if c < 0 < b else 0


def main_turn(turns: Iterable[int]) -> int:
    """The turn most characters of a page have; 0 for a page without text."""
    counts = Counter(turns)
    return max(counts, key=lambda turn: (counts[turn], -turn), default=0)


def upright_box(box: DisplayedBox, turn: int) -> DisplayedBox:
    """The box of text turned by ``turn``, after turning the text upright.

    Only good for comparing boxes with each other: they are turned about the origin.
    """
    left, top, right, bottom = box
    if turn == 90:
        return top, -right, bottom, -left
    if turn == 180:
        return -right, -bottom, -left, -top
    if turn == 270:
        return -bottom, left, -top, right
    return box


def assembled_text(characters: Iterable[dict[str, Any]]) -> str:
    """The text of pdfplumber characters, each read in the direction it is written.

    Text of another direction, such as a label written sideways, is on lines of its own.
    """
    from pdfplumber.utils.text import extract_text

    by_turn: dict[int, list[dict[str, Any]]] = {}
    for char in characters:
        by_turn.setdefault(text_turn(char["matrix"]), []).append(char)
    texts = []
    for turn, chars in by_turn.items():
        top = min(char["top"] for char in chars)
        if turn:
            chars = [_upright(char, turn) for char in chars]
        texts.append((top, extract_text(chars)))
    return "\n".join(text for _, text in sorted(texts) if text)


def _upright(char: dict[str, Any], turn: int) -> dict[str, Any]:
    x0, top, x1, bottom = upright_box(
        (char["x0"], char["top"], char["x1"], char["bottom"]), turn
    )
    return {
        **char,
        "x0": x0,
        "top": top,
        "x1": x1,
        "bottom": bottom,
        "width": x1 - x0,
        "height": bottom - top,
        "doctop": top,
        "upright": True,
    }


def assemble(
    characters: list[tuple[str, Box]], owners: list[list[int]], scope: int
) -> str:
    """Join a scope's characters, keeping one space or line break between them.

    Whitespace (PDFium's generated or stored) and characters of other scopes
    become a single separator; a line break wins over a space.
    """
    pieces: list[str] = []
    newline = space = False
    for (character, _), found in zip(characters, owners):
        if character in "\r\n":
            newline = True
        elif character.isspace() or scope not in found:
            space = True
        else:
            if pieces and (newline or space):
                pieces.append("\n" if newline else " ")
            pieces.append(character)
            newline = space = False
    return "".join(pieces)


def displayed_crop(page: "Page") -> tuple[DisplayedBox, float]:
    """Return the visible box in pdfplumber coordinates and the PDF unit scale.

    Compute the crop from PDF coordinates: merely swapping its axes misses the
    translation needed for asymmetric crops on rotated pages.
    """
    from pdfminer.pdftypes import resolve1

    media = [float(value) for value in page.page_obj.mediabox]
    crop = [float(value) for value in page.page_obj.cropbox]
    mx0, mx1 = sorted((media[0], media[2]))
    my0, my1 = sorted((media[1], media[3]))
    cx0, cx1 = sorted((crop[0], crop[2]))
    cy0, cy1 = sorted((crop[1], crop[3]))
    cx0, cy0 = max(mx0, cx0), max(my0, cy0)
    cx1, cy1 = min(mx1, cx1), min(my1, cy1)
    unit = float(resolve1(page.page_obj.attrs.get("UserUnit", 1)))
    if (
        not all(isfinite(value) for value in (*media, *crop, unit))
        or cx1 <= cx0
        or cy1 <= cy0
        or unit <= 0
        or page.rotation not in (0, 90, 180, 270)
    ):
        raise ValueError("unsupported page geometry")
    if page.rotation == 0:
        box = (cx0 - mx0, my1 - cy1, cx1 - mx0, my1 - cy0)
    elif page.rotation == 90:
        box = (cy0 - my0, cx0 - mx0, cy1 - my0, cx1 - mx0)
    elif page.rotation == 180:
        box = (mx1 - cx1, cy0 - my0, mx1 - cx0, cy1 - my0)
    else:
        box = (my1 - cy1, mx1 - cx1, my1 - cy0, mx1 - cx0)
    bx, by = page.mediabox[:2]
    return (box[0] + bx, box[1] + by, box[2] + bx, box[3] + by), unit


def local_box(
    box: DisplayedBox, crop: DisplayedBox, unit: float
) -> DisplayedBox | None:
    """Clip a backend rectangle to the visible crop and express it in points."""
    left, top = max(box[0], crop[0]), max(box[1], crop[1])
    right, bottom = min(box[2], crop[2]), min(box[3], crop[3])
    if right <= left or bottom <= top:
        return None
    return (
        (left - crop[0]) * unit,
        (top - crop[1]) * unit,
        (right - crop[0]) * unit,
        (bottom - crop[1]) * unit,
    )


def contains_center(container: DisplayedBox, box: DisplayedBox) -> bool:
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return container[0] <= x <= container[2] and container[1] <= y <= container[3]
