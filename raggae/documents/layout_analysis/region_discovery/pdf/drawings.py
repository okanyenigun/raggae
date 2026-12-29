"""Charts, diagrams and other figures that a PDF page draws with lines, shapes and curves."""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any
from ....shared.pdf_geometry import DisplayedBox, contains_center

# Points between shapes of one figure.
_GAP = 6
# A figure is at least so wide and high; smaller drawings are icons, bullets and check boxes.
_SMALLEST = 40
_THIN = 2.5
# A line of text with so many words is running text, not a label.
_PROSE = 6
_LABEL_WORDS = 8
_LABEL_LINES = 4
# A closed grid with more words than this is a table, not the grid of a chart.
_GRID_WORDS = 15
_MANY_STROKES = 100
_BAR_LENGTHS = 3


@dataclass(frozen=True, slots=True)
class TextPiece:
    """Lines of text that belong together, as layout found them."""

    box: DisplayedBox
    words: int
    lines: int
    caption: bool


@dataclass(frozen=True, slots=True)
class _Shape:
    box: DisplayedBox
    slanted: bool


def drawn_figures(
    page: DisplayedBox,
    shapes: Iterable[dict[str, Any]],
    words: Sequence[DisplayedBox],
    lines: Sequence[tuple[DisplayedBox, int]],
    pieces: Sequence[TextPiece],
    tables: Sequence[DisplayedBox],
    pictures: Sequence[DisplayedBox],
) -> list[DisplayedBox]:
    """The boxes of the figures drawn on a page, each with its labels.

    ``shapes`` are pdfplumber's lines, rects and curves; ``lines`` the lines of text, each
    with its number of words. Shapes that touch or almost touch are one drawing. It is a
    figure when it has slanted lines or curves, bars of several lengths, or very many
    strokes and hardly any text. A drawing with running text in it, or next to a
    table's cells, is not. The short texts around a figure, such as the numbers of an axis
    and a legend, are part of it; a caption is not.

    A table with only a few words does not count as one: it can be a chart's grid lines.
    """
    grids = [table for table in tables if _held(table, words) > _GRID_WORDS]
    prose = [box for box, count in lines if count >= _PROSE]
    drawn = list(_visible(page, shapes, prose, grids, pictures))
    found: list[DisplayedBox] = []
    for group in _touching([shape.box for shape in drawn]):
        members = [drawn[index] for index in group]
        box = _around(shape.box for shape in members)
        if (
            min(box[2] - box[0], box[3] - box[1]) >= _SMALLEST
            and _is_figure(box, members, _held(box, words))
            and sum(contains_center(box, line) for line in prose) < 3
        ):
            found.append(_with_labels(box, pieces, words, grids))
    # Parts of one figure, such as two plots with one legend.
    joined: list[DisplayedBox] = []
    while found:
        box = found.pop()
        other = next((other for other in joined if _near(box, other, 0)), None)
        if other is None:
            joined.append(box)
        else:
            # The joined box may reach others, so it is checked again.
            joined.remove(other)
            found.append(_around((box, other)))
    return sorted(
        (box for box in joined if not any(_overlap(box, table) for table in grids)),
        key=lambda box: (box[1], box[0]),
    )


def _visible(
    page: DisplayedBox,
    shapes: Iterable[dict[str, Any]],
    prose: Sequence[DisplayedBox],
    grids: Sequence[DisplayedBox],
    pictures: Sequence[DisplayedBox],
) -> Iterator[_Shape]:
    """The shapes that can be part of a figure.

    Not those one cannot see, those of a table or on a picture, and those that only
    hold a text or the page: a background or a frame.
    """
    page_size = _size(page)
    pictures = [picture for picture in pictures if _size(picture) < 0.8 * page_size]
    for shape in shapes:
        box = (
            max(page[0], float(shape["x0"])),
            max(page[1], float(shape["top"])),
            min(page[2], float(shape["x1"])),
            min(page[3], float(shape["bottom"])),
        )
        if box[2] < box[0] or box[3] < box[1] or _size(box) > 0.5 * page_size:
            continue
        if not (
            shape.get("fill")
            and not _is_white(shape.get("non_stroking_color"))
            or shape.get("stroke")
            and not _is_white(shape.get("stroking_color"))
        ):
            continue
        if any(contains_center(area, box) for area in (*grids, *pictures)):
            continue
        thick = min(box[2] - box[0], box[3] - box[1]) >= _THIN
        if thick and sum(contains_center(box, line) for line in prose) > 1:
            continue
        yield _Shape(box, _is_slanted(shape))


def _is_white(color: Any) -> bool:
    values = color if isinstance(color, (tuple, list)) else (color,)
    if not values or not all(isinstance(value, (int, float)) for value in values):
        return False  # No colour set is black; a pattern is visible.
    if len(values) == 4:
        return all(value < 0.03 for value in values)
    return all(value > 0.97 for value in values)


def _is_slanted(shape: dict[str, Any]) -> bool:
    """Whether a shape has a slanted line or a curve, other than the round corners of a box."""
    points = shape.get("pts") or ()
    if shape["object_type"] == "rect" or len(points) < 2:
        return False
    xs, ys = [point[0] for point in points], [point[1] for point in points]
    left, right, low, high = min(xs), max(xs), min(ys), max(ys)
    width, height = right - left, high - low
    if min(width, height) <= 1:
        return False
    return any(
        abs(x1 - x0) > width / 4 and abs(y1 - y0) > height / 4
        for (x0, y0), (x1, y1) in zip(points, points[1:])
    ) or any(
        min(x - left, right - x) > 1
        and min(y - low, high - y) > 1
        and abs(x - before[0]) > 0.1
        and abs(y - before[1]) > 0.1
        for before, (x, y) in zip(points, points[1:])
    )


def _is_figure(box: DisplayedBox, members: list[_Shape], words: int) -> bool:
    slanted = [shape.box for shape in members if shape.slanted]
    if slanted:
        reach = _around(slanted)
        if (
            _size(reach) > 0.2 * _size(box)
            and max(reach[2] - reach[0], reach[3] - reach[1]) > 25
        ):
            return True
    if len(members) >= _MANY_STROKES and 20 * words < len(members):
        return True
    areas = [
        shape.box
        for shape in members
        if min(shape.box[2] - shape.box[0], shape.box[3] - shape.box[1]) > 4
    ]
    return len(areas) <= 400 and (_has_bars(areas) or _has_bars(areas, lying=True))


def _has_bars(areas: list[DisplayedBox], *, lying: bool = False) -> bool:
    """Whether areas are as thick as each other and of several lengths.

    Areas side by side that start and end together are the cells of a row, not bars.
    Cells of one row also have several widths, so ``lying`` bars are in several rows.
    """
    if lying:
        areas = [(top, left, bottom, right) for left, top, right, bottom in areas]
    bars = [
        area
        for area in areas
        if not any(
            abs(area[1] - other[1]) < 1
            and abs(area[3] - other[3]) < 1
            and abs(area[0] - other[0]) > 2
            for other in areas
        )
    ]
    for bar in bars:
        alike = [
            other
            for other in bars
            if abs((other[2] - other[0]) - (bar[2] - bar[0])) < 1.5
        ]
        lengths = {round((other[3] - other[1]) / 3) for other in alike}
        places = {round(other[0] / 3) for other in alike}
        if len(lengths) >= _BAR_LENGTHS and len(places) >= (3 if lying else 2):
            return True
    return False


def _with_labels(
    drawing: DisplayedBox,
    pieces: Sequence[TextPiece],
    words: Sequence[DisplayedBox],
    grids: Sequence[DisplayedBox],
) -> DisplayedBox:
    """The drawing's box with the short texts along its sides, and with whole words."""
    labels = [
        piece.box
        for piece in pieces
        if not piece.caption
        and piece.words <= _LABEL_WORDS
        and piece.lines <= _LABEL_LINES
        and not any(contains_center(grid, piece.box) for grid in grids)
    ]
    left, top, right, bottom = box = drawing
    for _ in range(3):  # An axis has its numbers, then its name, then the legend.
        for label in labels:
            line = min(label[2] - label[0], label[3] - label[1], 14)
            # Above a figure, a text further away is more often a heading than a label.
            reach = 1.3 * line if label[3] <= box[1] else min(2 * line, 16)
            if not _near(box, label, reach) or _covers(box, label):
                continue
            x, y = (label[0] + label[2]) / 2, (label[1] + label[3]) / 2
            across = left - line <= x <= right + line
            beside = top - line <= y <= bottom + line
            if (
                across
                and top - 3 * line <= label[1]
                and label[3] <= bottom + 5 * line
                or beside
                and left - 60 <= label[0]
                and label[2] <= right + 90
            ):
                box = _around((box, label))
    # A word at the edge is in or out: with one letter in, all of it is.
    while True:
        cut = [w for w in words if _reaches_into(w, box) and not _covers(box, w)]
        if not cut:
            return box
        box = _around((box, *cut))


def _reaches_into(word: DisplayedBox, box: DisplayedBox) -> bool:
    """Whether letters of a word, written across or sideways, have their centre in the box."""
    if contains_center(box, word):
        return True
    x, y = (word[0] + word[2]) / 2, (word[1] + word[3]) / 2
    if word[2] - word[0] >= word[3] - word[1]:
        return (
            box[1] <= y <= box[3]
            and min(box[2], word[2]) - max(box[0], word[0]) > _THIN
        )
    return box[0] <= x <= box[2] and min(box[3], word[3]) - max(box[1], word[1]) > _THIN


def _touching(boxes: Sequence[DisplayedBox]) -> list[list[int]]:
    """The indexes of the boxes, grouped with those not more than ``_GAP`` away, step by step.

    A page can have very many shapes, so not every pair is compared. The page is cut
    into bands as high as the gap, and the boxes are taken from left to right. The boxes
    of one band that still reach the next box are all near each other, so any one of
    them stands for the others.
    """
    parents = list(range(len(boxes)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    # For each band, the box that reaches furthest right, and those that can still be
    # near a box in the band below, or above: none reaches less far both ways.
    furthest: dict[int, int] = {}
    lowest: dict[int, list[int]] = {}
    highest: dict[int, list[int]] = {}
    for index in sorted(parents, key=lambda index: (boxes[index][0], index)):
        left, top, right, bottom = boxes[index]
        first, last = int(top // _GAP), int(bottom // _GAP)
        near = [furthest[at] for at in range(first, last + 1) if at in furthest]
        near += [
            other
            for other in lowest.get(first - 1, ())
            if boxes[other][3] >= top - _GAP
        ]
        near += [
            other
            for other in highest.get(last + 1, ())
            if boxes[other][1] <= bottom + _GAP
        ]
        for other in near:
            if boxes[other][2] >= left - _GAP:
                parents[root(index)] = root(other)
        for band in range(first, last + 1):
            if band not in furthest or boxes[furthest[band]][2] < right:
                furthest[band] = index
        for kept, band, side, sign in ((lowest, last, 3, 1), (highest, first, 1, -1)):
            reach = sign * boxes[index][side]
            others = kept.get(band, [])
            if not any(
                boxes[other][2] >= right and sign * boxes[other][side] >= reach
                for other in others
            ):
                kept[band] = [
                    other
                    for other in others
                    if boxes[other][2] > right or sign * boxes[other][side] > reach
                ] + [index]
    groups: dict[int, list[int]] = {}
    for index in range(len(boxes)):
        groups.setdefault(root(index), []).append(index)
    return list(groups.values())


def _held(area: DisplayedBox, boxes: Sequence[DisplayedBox]) -> int:
    return sum(contains_center(area, box) for box in boxes)


def _size(box: DisplayedBox) -> float:
    return (box[2] - box[0]) * (box[3] - box[1])


def _around(boxes: Iterable[DisplayedBox]) -> DisplayedBox:
    lefts, tops, rights, bottoms = zip(*boxes)
    return min(lefts), min(tops), max(rights), max(bottoms)


def _covers(outer: DisplayedBox, inner: DisplayedBox) -> bool:
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and outer[2] >= inner[2]
        and outer[3] >= inner[3]
    )


def _near(first: DisplayedBox, second: DisplayedBox, gap: float) -> bool:
    return (
        first[0] <= second[2] + gap
        and second[0] <= first[2] + gap
        and first[1] <= second[3] + gap
        and second[1] <= first[3] + gap
    )


def _overlap(first: DisplayedBox, second: DisplayedBox) -> bool:
    return (
        min(first[2], second[2]) - max(first[0], second[0]) > 1
        and min(first[3], second[3]) - max(first[1], second[1]) > 1
    )
