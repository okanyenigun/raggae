"""Tables of a PDF page drawn with horizontal lines only, so that no line closes a cell.

Shared by PDF layout analysis, which finds them, and table extraction, which reads
them: an area that layout marks as such a table is read as the same table.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from statistics import median
from typing import Any
from .captions import is_caption
from .pdf_geometry import DisplayedBox, contains_center

type _Span = tuple[float, float]  # Left and right.

# Points by which lines may miss each other's ends, or text the ends of its table's lines.
_SLACK = 3
# Lines closer than this are one: the two edges of a drawn line, a double line.
_THICKNESS = 2.5
_NARROWEST = 60
# More lines of text than this between two lines are not a header.
_HEADER_LINES = 4
# A column with cells of so few words, typically, holds values; the columns of a page of text have none.
_SHORT = 3


@dataclass(frozen=True, slots=True)
class OpenCell:
    """A cell, with the places of its text, one per line of text; an empty cell has none."""

    row: int
    column: int
    column_span: int
    places: tuple[DisplayedBox, ...]


@dataclass(frozen=True, slots=True)
class OpenTable:
    """A table: its cells, and where its rows and columns end, the first one's start included."""

    bbox: DisplayedBox
    cells: tuple[OpenCell, ...]
    row_edges: tuple[float, ...]
    column_edges: tuple[float, ...]
    header_rows: int


@dataclass(frozen=True, slots=True)
class _Text:
    """Words side by side in one line, with no column's gap between them."""

    box: DisplayedBox
    text: str


@dataclass(frozen=True, slots=True)
class _Placed:
    """Texts in one cell of a row: its first column, the one after its last, and the texts."""

    start: int
    stop: int
    texts: tuple[_Text, ...]


type _Line = list[_Text]
type _Row = list[_Placed]


def open_tables(
    edges: Iterable[dict[str, Any]],
    words: Iterable[dict[str, Any]],
    closed: Iterable[Any],
) -> list[OpenTable]:
    """The tables among pdfplumber's ``edges`` and ``words``, top to bottom.

    A table starts with a header between two lines of the same width, with text in two
    columns or more. At least one more line follows inside that width, whole or in
    pieces, such as one under each column. Most rows have several cells, and two columns
    or more have text in most of them, one of them short texts. ``closed`` are the tables
    pdfplumber finds, with closed cells: a table here may hold a small one, such as a row
    with a frame or a header whose cells are shaded one by one.
    """
    # One row with closed cells is a frame or a shade, most often.
    ruled = [table.bbox for table in closed if len(table.rows) > 1]
    edges = list(edges)
    lines = _drawn_lines(edges)
    if len(lines) < 3:
        return []
    upright: list[dict[str, Any]] = []
    sideways: list[dict[str, Any]] = []
    for word in words:
        (upright if word["upright"] else sideways).append(word)
    bars = [
        (float(edge["x0"]), float(edge["top"]), float(edge["bottom"]))
        for edge in edges
        if edge["orientation"] == "v"
    ]
    found: list[OpenTable] = []
    for index, (top, pieces) in enumerate(lines):
        for left, right in pieces:
            if right - left < _NARROWEST or any(
                contains_center(table.bbox, (left, top, right, top)) for table in found
            ):
                continue
            table = _table(lines[index:], (left, right), upright, bars, ruled)
            if table is not None:
                found.append(_with_sideways(table, sideways))
    return found


def _with_sideways(table: OpenTable, words: list[dict[str, Any]]) -> OpenTable:
    """The table with the ``words`` written sideways in it, those of one line in the cell at its centre."""
    lines: list[DisplayedBox] = []
    for word in sorted(words, key=lambda word: word["top"]):
        box = _around([word])
        width = box[2] - box[0]
        for at, line in enumerate(lines):
            shared = min(line[2], box[2]) - max(line[0], box[0])
            if 2 * shared > width and box[1] - line[3] <= 0.6 * width:
                lines[at] = (
                    min(line[0], box[0]),
                    line[1],
                    max(line[2], box[2]),
                    max(line[3], box[3]),
                )
                break
        else:
            lines.append(box)
    added: dict[tuple[int, int], list[DisplayedBox]] = {}
    for box in lines:
        if contains_center(table.bbox, box):
            row = bisect_right(table.row_edges, (box[1] + box[3]) / 2) - 1
            column = bisect_right(table.column_edges, (box[0] + box[2]) / 2) - 1
            at = max(
                cell.column
                for cell in table.cells
                if cell.row == row and cell.column <= column
            )
            added.setdefault((row, at), []).append(box)
    return replace(
        table,
        cells=tuple(
            replace(
                cell, places=(*cell.places, *added.get((cell.row, cell.column), ()))
            )
            for cell in table.cells
        ),
    )


def _drawn_lines(edges: list[dict[str, Any]]) -> list[tuple[float, list[_Span]]]:
    """The horizontal lines, as heights, each with its pieces from left to right."""
    drawn = [
        (
            (float(edge["top"]) + float(edge["bottom"])) / 2,
            float(edge["x0"]),
            float(edge["x1"]),
        )
        for edge in edges
        if edge["orientation"] == "h"
    ]
    heights: list[tuple[float, list[_Span]]] = []
    for height, left, right in sorted(drawn):
        if not heights or height - heights[-1][0] > _THICKNESS:
            heights.append((height, []))
        heights[-1][1].append((left, right))
    return [(height, _merged(pieces, _SLACK)) for height, pieces in heights]


def _merged(spans: Iterable[_Span], gap: float = 0) -> list[_Span]:
    """The spans with those joined that overlap, or are not more than ``gap`` apart."""
    merged: list[_Span] = []
    for left, right in sorted(spans):
        if merged and left - merged[-1][1] <= gap:
            merged[-1] = merged[-1][0], max(merged[-1][1], right)
        else:
            merged.append((left, right))
    return merged


def _table(
    lines: list[tuple[float, list[_Span]]],
    width: _Span,
    words: list[dict[str, Any]],
    bars: list[tuple[float, float, float]],
    ruled: Sequence[DisplayedBox],
) -> OpenTable | None:
    """The table that starts at the first of ``lines``, where that line has the piece ``width``."""
    left, right = width

    def whole(pieces: list[_Span]) -> bool:
        return any(
            abs(piece[0] - left) <= _SLACK and abs(piece[1] - right) <= _SLACK
            for piece in pieces
        )

    top = lines[0][0]
    under = next((at for at in range(1, len(lines)) if whole(lines[at][1])), None)
    if under is None:
        return None
    words = [
        word
        for word in words
        if left - _SLACK <= (word["x0"] + word["x1"]) / 2 <= right + _SLACK
        and word["top"] + word["bottom"] > 2 * top
    ]
    texts = _text_lines(words, bars)
    middles = [_middle(line) for line in texts]

    def between(start: float, end: float) -> list[_Line]:
        return texts[bisect_left(middles, start) : bisect_left(middles, end)]

    header = between(top, lines[under][0])
    if not header or len(header) > _HEADER_LINES or not any(len(x) > 1 for x in header):
        return None
    tall = median(text.box[3] - text.box[1] for line in header for text in line)
    room = lines[under][0] - top - _extent(header)

    # The body, as the text above each line that belongs to the table; True for a whole line.
    bands: list[tuple[list[_Line], float, bool]] = []
    start = lines[under][0]
    columns: list[_Span] = []
    for height, pieces in lines[under + 1 :]:
        pieces = [piece for piece in pieces if piece[1] > left and piece[0] < right]
        if not pieces:
            continue
        if pieces[0][0] < left - _SLACK or pieces[-1][1] > right + _SLACK:
            break
        band = between(start, height)
        if any(is_caption(" ".join(text.text for text in line)) for line in band):
            break
        several = [line for line in band if len(line) > 1]
        fits = 2 * len(several) >= len(band) if band else height - start <= tall
        if whole(pieces):
            # A line of one text is a group's title when it has no more room around it than
            # the header. With more, it is a text between two tables.
            if not fits and not (
                len(band) == 1 and height - start - _extent(band) <= room + _SLACK
            ):
                break
        elif not fits:
            continue
        rows = [line for lines, _, _ in bands for line in lines if len(line) > 1]
        grown = _columns(rows + several)
        if len(grown) < len(columns):
            break  # Text of another shape: these rows would close a gap between columns.
        columns = grown
        bands.append((band, height, whole(pieces)))
        start = height
    while bands and not any(len(line) > 1 for line in bands[-1][0]):
        bands.pop()

    body = [line for lines, _, _ in bands for line in lines]
    several = [line for line in body if len(line) > 1]
    if len(several) < 2 or 2 * len(several) < len(body):
        return None
    framed = sum(
        any(box[1] <= _middle(line) <= box[3] for box in ruled)
        for line in header + body
    )
    if 2 * framed > len(header + body):
        return None  # It is a table with closed cells, or around one.
    columns = _columns(several)
    # Now the columns are known, names as close together as words can be told apart.
    texts = _text_lines(words, bars, columns)
    header = between(top, lines[under][0])
    start = lines[under][0]
    parts: list[list[_Line]] = [[]]
    for _, height, is_whole in bands:
        parts[-1].extend(between(start, height))
        start = height
        if is_whole:
            parts.append([])
    placed = [_placed(line, columns) for line in several]
    filled = [
        [
            len(" ".join(text.text for text in cell.texts).split())
            for row in placed
            for cell in row
            if cell.start <= column < cell.stop
        ]
        for column in range(len(columns))
    ]
    filled = [counts for counts in filled if 2 * len(counts) >= len(several)]
    if len(filled) < 2 or min(median(counts) for counts in filled) > _SHORT:
        return None

    first = _header_rows(header, lines[1:under], columns)
    rows = first + _body_rows([part for part in parts if part], columns)
    return _built(rows, len(first), columns, (left, top, right, bands[-1][1]))


def _extent(lines: list[_Line]) -> float:
    """The height of lines of text, from the top of the first to the bottom of the last."""
    boxes = [text.box for line in lines for text in line]
    return max(box[3] for box in boxes) - min(box[1] for box in boxes)


def _middle(line: _Line) -> float:
    """The middle height of a line's tallest text: a raised mark does not move it."""
    box = max((text.box for text in line), key=lambda box: box[3] - box[1])
    return (box[1] + box[3]) / 2


def _text_lines(
    words: list[dict[str, Any]],
    bars: list[tuple[float, float, float]],
    columns: Sequence[_Span] = (),
) -> list[_Line]:
    """The words as lines of text, top to bottom, each cut where a gap or a drawn bar is between words.

    With ``columns``, words with a normal space between them are cut too, when that gives
    each column a text of its own (``_by_column``).
    """
    rows: list[list[dict[str, Any]]] = []
    tallest: dict[str, Any] | None = None
    for word in sorted(words, key=lambda word: word["top"] + word["bottom"]):
        if tallest is not None:
            shared = min(word["bottom"], tallest["bottom"]) - max(
                word["top"], tallest["top"]
            )
            heights = word["bottom"] - word["top"], tallest["bottom"] - tallest["top"]
            # A raised or lowered mark shares part of its height with its line.
            if shared >= 0.3 * min(heights):
                rows[-1].append(word)
                if heights[0] > heights[1]:
                    tallest = word
                continue
        rows.append([word])
        tallest = word
    lines: list[_Line] = []
    for row in rows:
        row.sort(key=lambda word: word["x0"])
        height = max(word["bottom"] - word["top"] for word in row)
        parts = [[row[0]]]
        reach = row[0]["x1"]
        for word in row[1:]:
            middle = (word["top"] + word["bottom"]) / 2
            gap = word["x0"] - reach
            if gap > max(_SLACK, 0.6 * height) or any(
                reach - 1 <= x <= word["x0"] + 1 and top <= middle <= bottom
                for x, top, bottom in bars
            ):
                parts.append([])
                reach = word["x1"]
            parts[-1].append(word)
            reach = max(reach, word["x1"])
        lines.append(
            [
                _Text(_around(words), " ".join(word["text"] for word in words))
                for part in parts
                for words in _by_column(part, columns)
            ]
        )
    return sorted(lines, key=_middle)


def _around(words: list[dict[str, Any]]) -> DisplayedBox:
    return (
        min(float(word["x0"]) for word in words),
        min(float(word["top"]) for word in words),
        max(float(word["x1"]) for word in words),
        max(float(word["bottom"]) for word in words),
    )


def _by_column(
    words: list[dict[str, Any]], columns: Sequence[_Span]
) -> list[list[dict[str, Any]]]:
    """Words side by side, apart by column when the words over each one line up with it.

    Column names can be as close together as words. A note over several columns is as
    long as they are, but its words do not start, end or centre where they do.
    """
    edges = [(a[1] + b[0]) / 2 for a, b in zip(columns, columns[1:])]
    over: dict[int, list[dict[str, Any]]] = {}
    for word in words:
        over.setdefault(bisect_left(edges, (word["x0"] + word["x1"]) / 2), []).append(
            word
        )
    for at, part in over.items():
        left, _, right, _ = _around(part)
        start, end = columns[at] if columns else (left, right)
        if (
            min(
                abs(left - start), abs(right - end), abs(left + right - start - end) / 2
            )
            > _SLACK
        ):
            return [words]
    return [over[at] for at in sorted(over)]


def _columns(rows: list[_Line]) -> list[_Span]:
    """The columns of rows with several texts: what is left between the gaps they share.

    In a long table, a few texts may reach over a gap, such as a note over two columns.
    """
    few = len(rows) // 8
    texts = [(text.box[0], text.box[2]) for row in rows for text in row]
    ends = sorted([(left, 0) for left, _ in texts] + [(right, 1) for _, right in texts])
    columns: list[_Span] = []
    covering = 0
    start = 0.0
    for place, ending in ends:
        if not ending:
            covering += 1
            if covering == few + 1:
                start = place
        else:
            if covering == few + 1:
                columns.append((start, place))
            covering -= 1
    # A column with only a few texts of its own.
    apart = [
        text
        for text in texts
        if not any(text[0] <= right and text[1] >= left for left, right in columns)
    ]
    return _merged(columns + apart)


def _placed(line: _Line, columns: list[_Span], under: Sequence[_Span] = ()) -> _Row:
    """A line's texts in their columns; ``under`` are the drawn lines under groups of columns.

    A text is in the column it shares most width with, and also in those beside it that
    it covers half of. One over the gap between two columns is over both.
    """
    cells: list[_Placed] = []
    for text in line:
        left, _, right, _ = text.box
        shared = [min(right, end) - max(left, start) for start, end in columns]
        middle = (left + right) / 2
        group = next(
            (
                (start, end)
                for start, end in under
                if start <= middle <= end
                # Under one name: a line under several belongs to none of them.
                and sum(start < x.box[2] and x.box[0] < end for x in line) == 1
            ),
            None,
        )
        if group is not None:
            over = [
                at
                for at, (start, end) in enumerate(columns)
                if group[0] <= (start + end) / 2 <= group[1]
            ]
        elif max(shared) >= 0:
            most = shared.index(max(shared))
            over = [
                at
                for at, (start, end) in enumerate(columns)
                if at == most or (shared[at] > 0 and 2 * shared[at] >= end - start)
            ]
        else:
            after = sum(end < left for _, end in columns)
            over = [at for at in (after - 1, after) if 0 <= at < len(columns)]
        over = over or [min(range(len(columns)), key=lambda at: -shared[at])]
        cells.append(_Placed(over[0], over[-1] + 1, (text,)))
    # A text keeps off the columns of the next one.
    for at in range(len(cells) - 1):
        cell, following = cells[at], cells[at + 1]
        if cell.start < following.start < cell.stop:
            cells[at] = _Placed(cell.start, following.start, cell.texts)
    return _one_row([cells])


def _one_row(rows: list[_Row]) -> _Row:
    """Rows as one: the cells of a column joined, in the order of the rows."""
    joined: _Row = []
    for cell in sorted((cell for row in rows for cell in row), key=lambda c: c.start):
        if joined and cell.start < joined[-1].stop:
            last = joined[-1]
            joined[-1] = _Placed(
                last.start, max(last.stop, cell.stop), last.texts + cell.texts
            )
        else:
            joined.append(cell)
    return joined


def _is_one_row(rows: list[_Row]) -> bool:
    """Whether lines of text are one row with wrapped texts: half of its columns have a single line.

    Not when a text is over several columns that have texts of their own.
    """
    cells = [cell for row in rows for cell in row]
    if any(
        cell.start <= first.start < second.start < cell.stop
        for cell in cells
        for row in rows
        for first, second in zip(row, row[1:])
    ):
        return False
    counts: dict[int, int] = {}
    for row in rows:
        for cell in row:
            for column in range(cell.start, cell.stop):
                counts[column] = counts.get(column, 0) + 1
    return 2 * sum(count == 1 for count in counts.values()) >= len(counts)


def _header_rows(
    header: list[_Line],
    inner: list[tuple[float, list[_Span]]],
    columns: list[_Span],
) -> list[_Row]:
    """The header's rows: one, however many lines its names take, or one per level of names.

    ``inner`` are the drawn lines inside the header, under the names of groups of columns.
    """
    rows = []
    for at, line in enumerate(header):
        end = _middle(header[at + 1]) if at + 1 < len(header) else _middle(line)
        under = [
            piece
            for height, pieces in inner
            if _middle(line) < height < end
            for piece in pieces
        ]
        rows.append(_placed(line, columns, under))
    return [_one_row(rows)] if _is_one_row(rows) else rows


def _body_rows(between: list[list[_Line]], columns: list[_Span]) -> list[_Row]:
    """The body's rows, from the lines of text ``between`` its whole drawn lines.

    A row is a line of text, or all the text between two drawn lines when each row has its own.
    """
    parts = [[_placed(line, columns) for line in lines] for lines in between]
    if len(parts) > 1 and all(_is_one_row(part) for part in parts):
        return [_one_row(part) for part in parts]
    return [row for part in parts for row in part]


def _built(
    rows: list[_Row], header_rows: int, columns: list[_Span], lines: DisplayedBox
) -> OpenTable:
    """The table with every position of its grid in a cell; ``lines`` is the box of its drawn lines."""
    boxes = [[text.box for cell in row for text in cell.texts] for row in rows]
    left = min(lines[0], *(box[0] for row in boxes for box in row))
    right = max(lines[2], *(box[2] for row in boxes for box in row))
    cells: list[OpenCell] = []
    for at, row in enumerate(rows):
        starts = {cell.start: cell for cell in row}
        column = 0
        while column < len(columns):
            cell = starts.get(column)
            stop = column + 1 if cell is None else cell.stop
            texts = () if cell is None else cell.texts
            places = tuple(
                text.box for text in sorted(texts, key=lambda t: (t.box[1], t.box[0]))
            )
            cells.append(OpenCell(at, column, stop - column, places))
            column = stop
    return OpenTable(
        bbox=(left, lines[1], right, lines[3]),
        cells=tuple(cells),
        row_edges=(
            lines[1],
            *(
                (max(b[3] for b in above) + min(b[1] for b in below)) / 2
                for above, below in zip(boxes, boxes[1:])
            ),
            lines[3],
        ),
        column_edges=(
            left,
            *((a[1] + b[0]) / 2 for a, b in zip(columns, columns[1:])),
            right,
        ),
        header_rows=header_rows,
    )
