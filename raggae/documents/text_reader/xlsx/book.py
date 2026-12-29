"""The workbook as the readers see it: rows of cells and the groups of cells to read."""

from collections.abc import Iterator, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from ...shared.xlsx_text import (
    Box,
    Cell,
    Owned,
    cells_in,
    components,
    contains,
    is_worksheet,
    point,
    range_box,
)

if TYPE_CHECKING:
    from ...shared.xlsx_book import XlsxBook

__all__ = ["Book", "is_worksheet", "sheet_blocks"]

type Values = Mapping[
    tuple[int, int], Any
]  # The filled cells' values, by (row, column).


class Book:
    """A workbook, and the values of the cells to read: those in ``wanted``, or all without it.

    Each sheet is gone through once, when its first cells are asked for, and its
    other cells are not kept, so a note beside a long table costs little.
    """

    def __init__(
        self, book: "XlsxBook", wanted: Mapping[str, Sequence[Box]] | None = None
    ) -> None:
        self.frame = book.frame
        self._book = book
        self._wanted = wanted
        # By sheet: the values, and the positions merged cells span beyond their first column.
        self._sheets: dict[str, tuple[Values, set[tuple[int, int]]]] = {}

    def values(self, name: str) -> Values:
        """The wanted cells of the sheet that hold a value."""
        return self._sheet(name)[0]

    def rows(
        self, name: str, box: Box, owned: Owned
    ) -> Iterator[tuple[int, list[Cell]]]:
        """Each row of ``box``; cells failing ``owned`` read as empty.

        A merged cell is read once: columns it spans beyond its first are skipped.
        """
        left, top, right, bottom = box
        values, spanned = self._sheet(name)
        for row in range(top, bottom + 1):
            yield (
                row,
                [
                    Cell(
                        column,
                        values.get((row, column)) if owned((row, column)) else None,
                    )
                    for column in range(left, right + 1)
                    if (row, column) not in spanned
                ],
            )

    def _sheet(self, name: str) -> tuple[Values, set[tuple[int, int]]]:
        if name in self._sheets:
            return self._sheets[name]
        boxes = None if self._wanted is None else self._wanted.get(name, ())
        last = None if boxes is None else max((box[3] for box in boxes), default=0)
        values: dict[tuple[int, int], Any] = {}
        for row, cells in self._book.rows(name):
            if last is not None and row > last:
                break
            here = None if boxes is None else [b for b in boxes if b[1] <= row <= b[3]]
            for cell in cells:
                if here is None or any(b[0] <= cell.column <= b[2] for b in here):
                    values[row, cell.column] = cell.value
        if self._wanted is None:
            self._sheets.clear()  # All of a sheet may be much; one at a time.
        spanned = {
            (row, column)
            for merged in self.frame[name].merged_cells.ranges
            for row in range(merged.min_row, merged.max_row + 1)
            for column in range(merged.min_col + 1, merged.max_col + 1)
        }
        self._sheets[name] = values, spanned
        return self._sheets[name]


def sheet_blocks(
    sheet: Any, values: Values
) -> list[tuple[Box, frozenset[tuple[int, int]]]]:
    """Declared tables, merged cells with a value, then connected filled cells."""
    blocks: list[tuple[Box, frozenset[tuple[int, int]]]] = []
    covered: list[Box] = []
    for table in sheet.tables.values():
        box = range_box(table.ref)
        covered.append(box)
        blocks.append((box, cells_in(box)))
    for merged in sorted(
        sheet.merged_cells.ranges, key=lambda item: (item.min_row, item.min_col)
    ):
        if (merged.min_row, merged.min_col) not in values:
            continue
        box = merged.bounds
        if any(contains(outer, box) for outer in covered):
            continue
        covered.append(box)
        blocks.append((box, frozenset({(merged.min_row, merged.min_col)})))
    occupied = {
        position
        for position in values
        if not any(contains(outer, point(position)) for outer in covered)
    }
    for cells in components(occupied):
        rows = [row for row, _ in cells]
        columns = [column for _, column in cells]
        blocks.append(((min(columns), min(rows), max(columns), max(rows)), cells))
    return blocks
