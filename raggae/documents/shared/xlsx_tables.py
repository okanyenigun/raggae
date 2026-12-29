"""The tables on a worksheet and the text around them, found by its filled cells.

Shared by the Excel layout analyzer and the Excel table extractor, so that both see
the same tables. Excel only knows the tables somebody declared ("Format as Table");
the others are told by where the cells are:

- Filled cells that touch form a block; a merged cell fills its whole range. Blocks
  whose ranges touch or overlap are one, so a value alone between empty cells stays
  in its table. An empty row or column separates two blocks.
- A block of at least two rows and two columns is a table. Everything else is text.
- A lone text on top of a table, or above it with one empty row between, is its title.
- The first row holds the column names when it is bold or coloured unlike the row
  below, or when the table is the only one on its sheet, as in a CSV file.

The cells are gone through once, row by row, and not kept: rows filled in the same columns
are remembered as one range, so a long table takes no more memory than a short one.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from itertools import groupby
from typing import TYPE_CHECKING, Any, Literal
from .header_rows import FilledCell, header_rows
from .xlsx_text import Box, range_box

if TYPE_CHECKING:
    from .xlsx_book import SheetCell, SheetRow

# Whether all the cells are bold, and their colours, None for a cell without one.
type _Look = tuple[bool, frozenset[Any]]
# What a cell on its own may be: a title, a text too long for one, or not a text.
type _Words = Literal["title", "note", ""]

# A longer text is a note, not a title.
_TITLE_LENGTH = 100
# With more separate blocks than this, a sheet has no tables to find.
_MOST_BLOCKS = 1000
# Blocks that only touch are joined while at least one position in this many is filled.
_SPARSEST = 20


@dataclass(frozen=True, slots=True)
class SheetTable:
    """One table: its range, how many header rows it starts with, and its title's ranges."""

    box: Box
    header_rows: int
    title: tuple[Box, ...] = ()


@dataclass(frozen=True, slots=True)
class SheetMap:
    """A sheet's tables with their titles, and the ranges of its other text; no two ranges overlap.

    ``cut`` says that the sheet has more cells than were asked for.
    """

    tables: tuple[SheetTable, ...]
    texts: tuple[Box, ...]
    cut: bool = False


@dataclass(slots=True)
class _Piece:
    """Filled cells side by side, over one or more rows that are alike; or one merged cell."""

    box: Box  # A merged cell's whole range.
    look: _Look
    words: _Words  # When it is one cell wide.
    merged: bool = False

    @property
    def held(self) -> Box:
        """Where the values are: a merged cell's is in its first position."""
        left, top, _, _ = self.box
        return (left, top, left, top) if self.merged else self.box

    @property
    def cells(self) -> int:
        return 1 if self.merged else _size(self.box)


@dataclass(slots=True)
class _Block:
    box: Box
    pieces: list[_Piece]

    @property
    def cells(self) -> int:
        return sum(piece.cells for piece in self.pieces)


@dataclass(slots=True)
class _Found:
    """A table found by its cells, before its header rows are known."""

    block: _Block
    title: list[_Piece]


def map_sheet(
    sheet: Any, rows: "Iterable[SheetRow]", most_cells: int | None = None
) -> SheetMap:
    """The sheet's tables and text; ``rows`` are its filled cells, the first ``most_cells`` counted."""
    declared = [
        SheetTable(range_box(table.ref), _declared_header_rows(table))
        for table in sheet.tables.values()
    ]
    fixed = [table.box for table in declared]
    pieces, cut = _pieces(sheet, rows, fixed, most_cells)
    found: list[_Found] = []
    texts: list[_Block] = []
    blocks = _blocks(pieces)
    if blocks is None:
        texts = _stretches(pieces)
    else:
        for block in blocks:
            _sort_out(block, found, texts)
    # A block around a declared table would claim the table's own cells.
    for table in [table for table in found if _meets_any(table.block.box, fixed)]:
        found.remove(table)
        texts += _stretches([*table.title, *table.block.pieces])
    for text in [text for text in texts if _meets_any(text.box, fixed)]:
        texts.remove(text)
        texts += _stretches(text.pieces)
    alone = len(declared) + len(found) == 1
    tables = declared + [
        SheetTable(
            table.block.box,
            _header_rows(table.block, alone),
            tuple(piece.box for piece in table.title),
        )
        for table in found
    ]
    tables = [_with_title_above(table, texts) for table in tables]
    # A merged cell on its own is given with its whole range.
    whole = {area.bounds[:2]: area.bounds for area in sheet.merged_cells.ranges}
    tables = [
        replace(table, title=tuple(whole.get(box[:2], box) for box in table.title))
        for table in tables
    ]
    return SheetMap(
        tables=tuple(sorted(tables, key=lambda table: _place(table.box))),
        texts=tuple(sorted((_text_box(text, whole) for text in texts), key=_place)),
        cut=cut,
    )


def _declared_header_rows(table: Any) -> int:
    return 1 if table.headerRowCount is None else int(table.headerRowCount)


def _place(box: Box) -> tuple[int, int]:
    return box[1], box[0]


def _by_place(pieces: Iterable[_Piece]) -> list[_Piece]:
    return sorted(pieces, key=lambda piece: _place(piece.box))


def _meet(first: Box, second: Box, distance: int = 0) -> bool:
    """Whether the ranges share a cell or, at ``distance`` 1, lie side by side or corner to corner."""
    return not (
        first[2] + distance < second[0]
        or second[2] + distance < first[0]
        or first[3] + distance < second[1]
        or second[3] + distance < first[1]
    )


def _meets_any(box: Box, others: Iterable[Box]) -> bool:
    return any(_meet(box, other) for other in others)


def _around(first: Box, second: Box) -> Box:
    return (
        min(first[0], second[0]),
        min(first[1], second[1]),
        max(first[2], second[2]),
        max(first[3], second[3]),
    )


def _size(box: Box) -> int:
    return (box[2] - box[0] + 1) * (box[3] - box[1] + 1)


def _pieces(
    sheet: Any, rows: "Iterable[SheetRow]", fixed: Sequence[Box], most_cells: int | None
) -> tuple[list[_Piece], bool]:
    """The filled cells outside the ``fixed`` ranges, and whether there were more than ``most_cells``."""
    merged = {area.bounds[:2]: area.bounds for area in sheet.merged_cells.ranges}
    look = _looks(sheet)
    pieces: list[_Piece] = []
    above: dict[tuple[int, int, _Look, _Words], _Piece] = {}
    above_row = count = 0
    cut = False
    for row, cells in rows:
        if most_cells is not None and count + len(cells) > most_cells:
            cells, cut = cells[: most_cells - count], True
        count += len(cells)
        taken = [(left, right) for left, top, right, end in fixed if top <= row <= end]
        here: dict[tuple[int, int, _Look, _Words], _Piece] = {}
        stretch: list[SheetCell] = []

        def close() -> None:
            """Remember the stretch, as part of the one above when they are alike."""
            left, right = stretch[0].column, stretch[-1].column
            words = _words(stretch[0]) if left == right else ""
            styles = {cell.style for cell in stretch}
            key = left, right, look(styles), words
            piece = above.get(key) if above_row == row - 1 else None
            if piece is None:
                piece = _Piece((left, row, right, row), key[2], words)
                pieces.append(piece)
            else:
                piece.box = (left, piece.box[1], right, row)
            here[key] = piece
            stretch.clear()

        for cell in cells:
            column = cell.column
            if stretch and stretch[-1].column != column - 1:
                close()
            if taken and any(left <= column <= right for left, right in taken):
                continue
            if (column, row) in merged:
                if stretch:
                    close()
                area = merged[column, row]
                pieces.append(_Piece(area, look({cell.style}), _words(cell), True))
                continue
            stretch.append(cell)
        if stretch:
            close()
        above, above_row = here, row
        if cut:
            break
    # A merged cell reaches no further than the sheet's last filled ones.
    last_column = max((piece.held[2] for piece in pieces), default=0)
    last_row = max((piece.held[3] for piece in pieces), default=0)
    for piece in pieces:
        if piece.merged:
            left, top, right, bottom = piece.box
            piece.box = (left, top, min(right, last_column), min(bottom, last_row))
    return pieces, cut


def _words(cell: "SheetCell") -> _Words:
    if cell.formula:
        return (
            "title"  # Its text is not known everywhere: some readers see the formula.
        )
    if not isinstance(cell.value, str) or not cell.value.strip():
        return ""
    return "title" if len(cell.value.strip()) <= _TITLE_LENGTH else "note"


def _looks(sheet: Any) -> Callable[[set[int]], _Look]:
    """How cells with these formats look together, by the numbers of the formats."""
    workbook = sheet.parent
    known: dict[frozenset[int], _Look] = {}

    def one(style: int) -> tuple[bool, Any]:
        styles = workbook._cell_styles
        if not 0 <= style < len(styles):
            return False, None
        font = workbook._fonts[styles[style].fontId]
        fill = workbook._fills[styles[style].fillId]
        solid = getattr(fill, "fill_type", None) == "solid"
        colour = (fill.fgColor.type, fill.fgColor.value) if solid else None
        return bool(font.b), colour

    def look(styles: set[int]) -> _Look:
        key = frozenset(styles)
        if key not in known:
            each = [one(style) for style in key]
            known[key] = (
                all(bold for bold, _ in each),
                frozenset(colour for _, colour in each),
            )
        return known[key]

    return look


def _stretches(pieces: Iterable[_Piece]) -> list[_Block]:
    """The merged cells one by one, and the other pieces row by row."""
    return [
        _Block(piece.box, [piece])
        if piece.merged
        else _Block(row, [replace(piece, box=row)])
        for piece in pieces
        for left, top, right, bottom in [piece.box]
        for row in (
            [piece.box]
            if piece.merged
            else [(left, row, right, row) for row in range(top, bottom + 1)]
        )
    ]


def _blocks(pieces: Sequence[_Piece]) -> list[_Block] | None:
    """The pieces in blocks; None when there are too many to tell tables apart."""
    joined: list[tuple[_Block, int]] = []  # With how many positions they fill.
    # The largest first, so that the many small pieces inside a table find it at once.
    for block, filled in sorted(
        (
            (block, sum(_size(piece.box) for piece in block.pieces))
            for block in _columns_of(pieces)
        ),
        key=lambda item: -item[1],
    ):
        while (hit := _touching(block, filled, joined)) is not None:
            other = joined.pop(hit)
            block, filled = _together(block, other[0]), filled + other[1]
        joined.append((block, filled))
        if len(joined) > _MOST_BLOCKS:
            return None
    for block, _ in joined:
        block.pieces = _by_place(block.pieces)
    return [block for block, _ in joined]


def _together(first: _Block, second: _Block) -> _Block:
    """The larger block, with the smaller one's pieces added to it."""
    small, large = sorted((first, second), key=lambda block: len(block.pieces))
    large.pieces += small.pieces
    large.box = _around(large.box, small.box)
    return large


def _columns_of(pieces: Sequence[_Piece]) -> list[_Block]:
    """The pieces that share a column with one just above them, joined; merged cells as they are.

    Each row's pieces are gone through once, beside those that end on the row before.
    """
    done = [_Block(piece.box, [piece]) for piece in pieces if piece.merged]
    plain = _by_place(piece for piece in pieces if not piece.merged)
    ending: defaultdict[int, list[_Piece]] = defaultdict(list)
    for piece in plain:
        ending[piece.box[3]].append(piece)
    blocks: dict[int, _Block] = {}  # Each piece's block, by the piece's identity.
    # A block that was joined to another points to it.
    moved: dict[int, _Block] = {}

    def current(piece: _Piece) -> _Block:
        block = blocks[id(piece)]
        while id(block) in moved:
            block = moved[id(block)]
        return block

    every: list[_Block] = []
    for row, here in groupby(plain, lambda piece: piece.box[1]):
        above = sorted(ending.get(row - 1, ()), key=lambda piece: piece.box[0])
        start = 0
        for piece in here:
            left, _, right, _ = piece.box
            while start < len(above) and above[start].box[2] < left:
                start += 1
            block = blocks[id(piece)] = _Block(piece.box, [piece])
            every.append(block)
            for index in range(start, len(above)):
                if above[index].box[0] > right:
                    break
                other = current(above[index])
                if other is not block:
                    large = _together(block, other)
                    moved[id(block if large is other else other)] = large
                    block = large
    return done + [block for block in every if id(block) not in moved]


def _touching(
    block: _Block, filled: int, others: Sequence[tuple[_Block, int]]
) -> int | None:
    for index, (other, positions) in enumerate(others):
        if _meet(block.box, other.box) or (
            _meet(block.box, other.box, 1)
            and _size(_around(block.box, other.box)) <= _SPARSEST * (filled + positions)
        ):
            return index
    return None


def _is_table(block: _Block) -> bool:
    left, top, right, bottom = block.box
    return right > left and bottom > top and block.cells > 2


def _sort_out(block: _Block, tables: list[_Found], texts: list[_Block]) -> None:
    """The block as a table with its title, as text, or as the tables a title above them had joined."""
    if not _is_table(block):
        texts.append(block)
        return
    title: list[_Piece] = []
    rest = block.pieces
    while _is_title(rest):
        first, rest = _first_row(rest)
        title.append(first)
    parts = _blocks(rest) if title else [block]
    if not parts or not any(map(_is_table, parts)):
        texts.append(block)
    elif len(parts) == 1:
        named = [piece for piece in title if piece.words == "title"]
        tables.append(_Found(parts[0], named))
        texts += _stretches(piece for piece in title if piece.words != "title")
    else:
        texts += _stretches(title)
        for part in parts:
            _sort_out(part, tables, texts)


def _is_title(pieces: Sequence[_Piece]) -> bool:
    """Whether the first row is a text alone, over or left of all that follows."""
    first = pieces[0]
    left, top, right, bottom = first.box
    if not first.words or (right > left and not first.merged):
        return False
    if sum(piece.cells for piece in pieces) < 4:
        return False
    # Beside it, or beside a cell merged down several rows, is more.
    if len(pieces) > 1 and pieces[1].box[1] <= (bottom if first.merged else top):
        return False
    return all(left <= piece.box[0] for piece in pieces[1:])


def _first_row(pieces: Sequence[_Piece]) -> tuple[_Piece, list[_Piece]]:
    """The first piece's first row, and all that is left without it."""
    first, *rest = pieces
    left, top, right, bottom = first.box
    if first.merged or top == bottom:
        return first, rest
    below = replace(first, box=(left, top + 1, right, bottom))
    return replace(first, box=(left, top, right, top)), _by_place([below, *rest])


def _with_title_above(table: SheetTable, texts: list[_Block]) -> SheetTable:
    """The table with the nearest lone text above it as its title, unless it has one."""
    if table.title:
        return table
    left, top, right, _ = table.box
    above = [
        text
        for text in texts
        if left <= text.box[0]
        and text.box[2] <= right
        and 1 <= top - text.box[3] <= 2
        and text.cells == 1
        and text.pieces[0].words == "title"
    ]
    if not above:
        return table
    nearest = max(above, key=lambda text: text.box[3])
    texts.remove(nearest)
    return replace(table, title=(nearest.box,))


def _header_rows(block: _Block, alone: bool) -> int:
    """How many rows of a table that is not declared hold its column names."""
    left, top, right, bottom = block.box

    def cells(row: int) -> list[FilledCell]:
        return [
            FilledCell(
                column=piece.box[0] - left,
                width=piece.box[2] - piece.box[0] + 1,
                height=piece.box[3] - piece.box[1] + 1 if piece.merged else 1,
                merged=piece.merged,
                bold=piece.look[0],
                colours=piece.look[1],
            )
            for piece in block.pieces
            if piece.held[1] <= top + row <= piece.held[3]
        ]

    return header_rows(cells, bottom - top + 1, right - left + 1, known=alone)


def _text_box(text: _Block, whole: dict[tuple[int, int], Box]) -> Box:
    """The range to read: a merged cell's own, or that of the cells that hold the values."""
    if text.cells == 1:
        return whole.get(text.box[:2], text.box)
    held = [piece.held for piece in text.pieces]
    return (
        min(box[0] for box in held),
        min(box[1] for box in held),
        max(box[2] for box in held),
        max(box[3] for box in held),
    )
