"""The text that stands for a table: what it is about, and each column with its name, type and values.

Names, types and numbers are computed from every row, so they are exact and need no
model. A model only writes what the table and its columns mean, from ``TablePart.summary``,
which grows with the columns and not with the rows.
"""

import csv
import math
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from io import StringIO
from itertools import chain, islice
from typing import Literal
from ..shared.content import TableColumn
from ..table_extractor.models import ExtractedTable, LazyCells

# Rows a model sees, spread evenly from the first to the last.
_SAMPLE_ROWS = 5
# A text column with at most this many different values has them all listed.
_LISTED_VALUES = 10
# Different values are counted up to this many, since counting means remembering them.
_COUNTED_VALUES = 1000
# A longer value is cut, in the lists and in the sample rows.
_VALUE_LENGTH = 100

# 1,385 is a number; 00123 is not a number but a code, so it stays text, and so does 1,38.
_NUMBER = re.compile(r"[+-]?(0|[1-9]\d*|[1-9]\d{0,2}(,\d{3})+)(\.\d+)?([eE][+-]?\d+)?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True, slots=True)
class TablePart:
    """Neighbouring columns of a table: all of them, or some when the table is wide."""

    heading: (
        str  # "Sheet: Sales 2026" and "Table: ..."; outside a workbook, the caption.
    )
    columns: tuple[TableColumn, ...]
    row_count: int
    size: str  # "40 rows, 30 columns", or "40 rows, columns 51 to 100 of 120".
    summary: str  # What a model is told, to describe these columns.

    def described(self, meanings: Mapping[str, str]) -> "TablePart":
        """The part with what each column holds, by its name; one left out keeps its type and values alone."""
        known = {_line(name): _line(meaning) for name, meaning in meanings.items()}
        return replace(
            self,
            columns=tuple(
                column.model_copy(
                    update={"description": known.get(column.name) or None}
                )
                for column in self.columns
            ),
        )

    def text(self, description: str = "") -> str:
        """The part in words: its heading, ``description``, then one line per column."""
        listed = "\n".join(
            [f"{self.size}:", *(f"- {column}" for column in self.columns)]
        )
        return "\n\n".join(filter(None, [self.heading, description.strip(), listed]))


def heading(table: ExtractedTable) -> str:
    """The table's caption, or the lines that name its worksheet and its title there; empty without either.

    Sheets often hold the same columns, for a product or a month each, and a sheet
    may hold several tables, so the names are what tells their texts apart.
    """
    if not table.sheet_name:
        return (table.caption or "").strip()
    title = f"\nTable: {_line(table.caption)}" if table.caption else ""
    return f"Sheet: {_line(table.sheet_name)}{title}"


def with_pictures(
    table: ExtractedTable, descriptions: Mapping[str, str], *, values: bool = False
) -> ExtractedTable:
    """The table with the pictures in its cells told in words: ``dusty [image: A blue attic.]``.

    ``descriptions`` are by the picture's layout region; a picture without one leaves
    its cell as it is. ``values`` is for telling what the columns hold: a number or
    a date is left alone, so that a column of numbers with icons stays one.
    """
    added = {
        at: " ".join(
            f"[image: {_line(descriptions[region])}]"
            for region in regions
            if region in descriptions
        )
        for at, regions in table.image_cells().items()
    }
    added = {at: words for at, words in added.items() if words}
    if not added:
        return table

    def told(at: tuple[int, int], text: str) -> str:
        own = text.strip()
        if at not in added or (
            values and (_NUMBER.fullmatch(own) or _DATE.fullmatch(own))
        ):
            return text
        return f"{text.rstrip()} {added[at]}" if own else added[at]

    cells = table.cells
    if isinstance(cells, LazyCells):
        rows = cells.rows

        def told_rows() -> Iterator[tuple[str | None, ...]]:
            for row, texts in enumerate(rows()):
                yield tuple(
                    None if text is None else told((row, column), text)
                    for column, text in enumerate(texts)
                )

        return table.model_copy(update={"cells": cells.with_rows(told_rows)})
    return table.model_copy(
        update={
            "cells": tuple(
                cell.model_copy(
                    update={"text": told((cell.row, cell.column), cell.text)}
                )
                for cell in cells
            )
        }
    )


def table_html(table: ExtractedTable) -> str:
    """A short table as a model gets it: HTML, with its worksheet's name in the caption."""
    if not table.sheet_name:
        return table.to_html()
    caption = ". ".join(heading(table).split("\n"))
    return table.model_copy(update={"caption": caption}).to_html()


def table_parts(
    table: ExtractedTable,
    max_columns: int | None = None,
    *,
    find_header: bool = True,
) -> list[TablePart]:
    """The table in parts of at most ``max_columns`` columns, or in one part without it.

    The rows are gone through once, one at a time, so a table read from its file
    is never in memory as a whole. ``find_header=False`` says that a table without
    declared header rows has none.
    """
    names = table.column_labels()
    # A cell merged over several rows, such as a month, holds for each of them.
    rows = table.data_rows(fill_down=True)
    row_count = table.row_count - table.header_row_count()
    columns = [_Column(_clipped(name)) for name in names]
    first: Sequence[str | None] | None = None
    if (
        find_header
        and row_count == table.row_count > 1
        # The rows of a CSV file have a header only when the caller said so.
        and not (isinstance(table.cells, LazyCells) and table.cells.header_known)
    ):
        first = next(rows)
        if not _may_be_names(first):
            rows, first = chain([first], rows), None
    # The rows after the first one alone, when that may hold the names.
    left = row_count - (first is not None)
    samples = _Sample(left), _Sample(row_count, start=first is not None)
    for index, row in enumerate(rows):
        for column, value in zip(columns, row):
            column.add(value)
        for sample in samples:
            sample.add(index, row)
    sample = samples[0]
    if first is not None and any(column.is_measure for column in columns):
        for column, value in zip(columns, first):
            column.name = _clipped(value or "")
        row_count = left
    elif first is not None:
        for column, value in zip(columns, first):
            column.add_first(value)
        sample = samples[1]
        sample.rows.insert(0, _shown(first))
    step = max_columns or len(columns)
    return [
        _part(table, columns, row_count, sample.rows, start, start + step)
        for start in range(0, len(columns), step)
    ]


class _Sample:
    """A few rows for a model, spread evenly from the first of ``row_count`` to the last.

    ``start`` 1 says that the first row is not among those added.
    """

    def __init__(self, row_count: int, start: int = 0) -> None:
        steps = _SAMPLE_ROWS - 1
        self._wanted = {
            round(step * (row_count - 1) / steps) - start
            for step in range(_SAMPLE_ROWS)
        }
        self.rows: list[list[str]] = []

    def add(self, index: int, row: Sequence[str | None]) -> None:
        if index in self._wanted:
            self.rows.append(_shown(row))


def _shown(row: Sequence[str | None]) -> list[str]:
    return [_clipped(value or "") for value in row]


def _may_be_names(row: Sequence[str | None]) -> bool:
    """Whether a table's first row can hold the column names, where no header is declared.

    A PDF does not say which row is the header. The first one is when the values make
    it clear: its cells are all filled, different, and neither numbers nor dates, while
    a column below has only those. The table itself keeps the row as it was extracted.
    """
    values = [(value or "").strip() for value in row]
    return (
        all(values)
        and len(set(values)) == len(values)
        and not any(
            _NUMBER.fullmatch(value) or _DATE.fullmatch(value) for value in values
        )
    )


class _Column:
    """What is known about a column's values so far; the values themselves are not kept."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._present = self._missing = 0
        self._numbers = self._dates = True  # Until another value is met.
        self._low = self._high = ""  # As written, for numbers and for dates.
        self._total = 0.0
        # In the order they first appear, up to one more than are counted.
        self._different: dict[str, None] = {}

    def add(self, value: str | None) -> None:
        value = value.strip() if value else ""
        if not value:
            self._missing += 1
            return
        self._present += 1
        if len(self._different) <= _COUNTED_VALUES:
            self._different[value] = None
        if self._numbers:
            self._numbers = _NUMBER.fullmatch(value) is not None
        if self._dates:
            self._dates = _DATE.fullmatch(value) is not None
        if self._numbers:
            number = _number(value)
            self._total += number
            if not self._low or number < _number(self._low):
                self._low = value
            if not self._high or number > _number(self._high):
                self._high = value
        elif self._dates:
            self._low = min(self._low or value, value)
            self._high = max(self._high, value)

    def add_first(self, value: str | None) -> None:
        """Add a text that comes before all the values so far; none of them is all numbers or dates."""
        value = value.strip() if value else ""
        self._present += 1
        self._numbers = self._dates = False
        self._different = dict.fromkeys(chain([value], self._different))

    @property
    def is_measure(self) -> bool:
        """Whether the values are all numbers or all dates, blank ones aside."""
        return self._present > 0 and (self._numbers or self._dates)

    def known(self) -> TableColumn:
        """The column's type and what its values are."""
        if not self._present:
            return TableColumn(name=self.name, values="no values")
        type_: Literal["number", "date", "text"] = "text"
        if self._numbers:
            type_ = "number"
            values = f"{_short(self._low)} to {_short(self._high)}"
            average = self._total / self._present
            if math.isfinite(average):
                values += f", average {_rounded(average, commas=',' in self._low + self._high)}"
        elif self._dates:
            type_, values = "date", f"{self._low} to {self._high}"
        elif len(self._different) == 1:
            values = f"always {_clipped(next(iter(self._different)))}"
        elif len(self._different) > _COUNTED_VALUES:
            values = f"more than {_COUNTED_VALUES:,} different values"
        else:
            values = f"{len(self._different)} different values"
            if len(self._different) <= _LISTED_VALUES:
                values += f": {', '.join(map(_clipped, self._different))}"
        if self._missing:
            values += f", {self._missing} missing"
        return TableColumn(name=self.name, type_=type_, values=values)

    def examples(self) -> str:
        """A few values for the model, when the column's line does not list them."""
        if self._numbers or self._dates or len(self._different) <= _LISTED_VALUES:
            return ""
        return f", such as {', '.join(map(_clipped, islice(self._different, 3)))}"


def _part(
    table: ExtractedTable,
    columns: Sequence[_Column],
    row_count: int,
    sample: Sequence[Sequence[str]],
    start: int,
    stop: int,
) -> TablePart:
    total = len(columns)
    names = [column.name for column in columns]
    shown = range(start, min(stop, total))
    height = f"{row_count} row{'' if row_count == 1 else 's'}"
    width = f"{total} column{'' if total == 1 else 's'}"
    named = heading(table)
    lines = [named] if table.sheet_name else []
    if named and not table.sheet_name:
        lines.append(f"Caption: {_line(named)}")
    lines.append(f"{height}, {width}.")
    if len(shown) == total:
        size = f"{height}, {width}"
    else:
        place = (
            f"columns {start + 1} to {shown[-1] + 1}"
            if len(shown) > 1
            else f"column {start + 1}"
        )
        size = f"{height}, {place} of {total}"
        lines.append(
            f"This is one part of the table: {place}. All its columns: {', '.join(names)}."
        )
    known = [columns[index].known() for index in shown]
    lines += ["", "Columns:"]
    lines += [
        f"- {column}{columns[index].examples()}" for index, column in zip(shown, known)
    ]
    # The first column usually says what a row is, so every part's sample has it.
    sampled = [*([] if start == 0 else [0]), *shown]
    lines += ["", "Sample rows:", _csv([names, *sample], sampled)]
    return TablePart(
        heading=named,
        columns=tuple(known),
        row_count=row_count,
        size=size,
        summary="\n".join(lines),
    )


def _csv(rows: Sequence[Sequence[str]], columns: Sequence[int]) -> str:
    """The rows' values in these columns, as CSV."""
    with StringIO() as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerows([row[column] for column in columns] for row in rows)
        return output.getvalue().rstrip("\n")


def _line(text: str) -> str:
    """The text on one line."""
    return " ".join(text.split())


def _clipped(text: str) -> str:
    text = _line(text)
    return text if len(text) <= _VALUE_LENGTH else text[: _VALUE_LENGTH - 1] + "…"


def _number(written: str) -> float:
    """The value of a number, written with commas between its thousands or without."""
    return float(written.replace(",", ""))


def _short(number: str) -> str:
    """The number as it is written, rounded only when it has a long row of decimals."""
    if len(number) <= 12:
        return number
    return _rounded(_number(number), number, commas="," in number)


def _rounded(number: float, written: str = "", *, commas: bool = False) -> str:
    if not math.isfinite(number) or (written and "." not in written):
        return written
    if abs(number) < 1000:
        return f"{number:.4g}"
    return f"{number:,.0f}" if commas else f"{number:.0f}"
