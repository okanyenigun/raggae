"""How many rows of a table hold its column names, told by how they look.

Shared by the Excel, Word, PowerPoint and HTML table extractors, for tables whose
file does not declare a header row:

- The first row holds the names when all its text is bold, or all its cells are
  coloured, unlike the row below.
- A name merged over several columns has their own names in the row below, when
  that row stands out too, or when it names just the columns that the first row
  leaves open.
"""

from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FilledCell:
    """A cell with text in one of a table's first rows; or cells side by side that look alike."""

    column: int  # Zero-based.
    bold: bool
    colours: frozenset[Hashable]  # None in it stands for a cell without one.
    width: int = 1
    height: int = 1
    merged: bool = False

    @property
    def columns(self) -> range:
        return range(self.column, self.column + self.width)


def header_rows(
    cells: Callable[[int], Sequence[FilledCell]],
    rows: int,
    columns: int,
    *,
    known: bool = False,
) -> int:
    """The header rows of a table with this many rows and columns; 0 when nothing tells them.

    ``cells`` gives a row's filled cells, by its zero-based place; a merged cell is
    in its first row alone. ``known`` says that the first row holds names, whatever
    it looks like.
    """
    if rows < 2:
        return 0
    count = 1
    names = cells(0)
    groups = [cell for cell in names if cell.merged and cell.width > 1]
    if groups and rows > 2:
        below = cells(1)
        # What the first row names itself, outside the groups and only there.
        single = {
            column
            for cell in names
            if cell not in groups and cell.height == 1
            for column in cell.columns
        }
        named_twice = any(not single.isdisjoint(cell.columns) for cell in below)
        over_all = groups[0].width >= columns
        if _stands_out(cells, 1, 2) or not (over_all or named_twice):
            count = max(2, *(cell.height for cell in names if cell.height < rows))
    return count if known or _stands_out(cells, 0, count) else 0


def _stands_out(
    cells: Callable[[int], Sequence[FilledCell]], row: int, below: int
) -> bool:
    """Whether all of the row is bold, or all of it coloured, unlike the row ``below``."""
    bold, colours = _look(cells(row))
    bold_below, colours_below = _look(cells(below))
    return (bold and not bold_below) or (bool(colours) and colours != colours_below)


def _look(cells: Sequence[FilledCell]) -> tuple[bool, frozenset[Hashable]]:
    """Whether the cells are all bold, and their colours; no colours when one cell has none."""
    colours = frozenset[Hashable]().union(*(cell.colours for cell in cells))
    bold = bool(cells) and all(cell.bold for cell in cells)
    return bold, frozenset() if None in colours else colours
