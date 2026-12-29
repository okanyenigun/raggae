"""Tables declared in an Excel workbook, and worksheet ranges, with openpyxl."""

import asyncio
import warnings
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from ..models import (
    ExtractedTable,
    LazyCells,
    TableExtractFinding,
    TableExtractResult,
    TableFindingCode,
)
from ..utils import (
    failure,
    finding,
    finish,
    nothing_selected,
    office_package,
    picture_regions,
    place_spans,
    read_source,
    select_table_regions,
)
from ...layout_analysis.models import (
    LayoutAnalysisResult,
    LayoutRegion,
    XlsxDrawingLocation,
    XlsxRangeLocation,
)
from ...shared.artifacts import Artifact
from ...shared.csv_text import require_header
from ...shared.sources import as_artifact
from ...shared.xlsx_tables import SheetTable, map_sheet
from ...shared.xlsx_text import (
    MISSING,
    Box,
    CellValues,
    MergedColumns,
    conflicts,
    contains,
    is_worksheet,
    point,
    range_box,
    require_cell_values,
    value_text,
)

if TYPE_CHECKING:
    from ...shared.xlsx_book import SheetCell, SheetRows, XlsxBook

# A table of more cells is read from the workbook again whenever it is used. The texts
# of a shorter one are kept: that takes about 1 MB, and opening the workbook takes longer
# than reading them.
_KEPT_CELLS = 10_000

type _TableRow = tuple[str | None, ...]


@dataclass(frozen=True, slots=True)
class _Range:
    """A worksheet range to read as a table."""

    box: Box
    merged: tuple[Box, ...]  # The merged cells it meets.
    spans: Mapping[tuple[int, int], tuple[int, int]]  # Of those that start in it.
    inner: tuple[Box, ...]  # Ranges read on their own, left empty in this one.


class _RangeReader:
    """Turns a sheet's rows, given from the top, into the table's rows.

    A position without a cell of its own, covered by a merged one, is None.
    """

    def __init__(self, area: _Range) -> None:
        self._area = area
        self._merged = MergedColumns(area.merged)
        self._next = area.box[1]
        self.missing = 0  # Formulas without a saved result.

    def upto(self, number: int, cells: "Sequence[SheetCell]") -> Iterator[_TableRow]:
        """The table's rows down to the sheet's row ``number``, which has these cells."""
        while self._next < number and self._next <= self._area.box[3]:
            yield self._row(())
        if number == self._next <= self._area.box[3]:
            yield self._row(cells)

    def rest(self) -> Iterator[_TableRow]:
        """The rows after the sheet's last filled one."""
        return self.upto(self._area.box[3] + 1, ())

    def _row(self, cells: "Sequence[SheetCell]") -> _TableRow:
        left, top, right, _ = self._area.box
        number = self._next
        self._next += 1
        texts: list[str | None] = [""] * (right - left + 1)
        for column in self._merged.covered(number):
            at = number - top, column - left
            if left <= column <= right and at not in self._area.spans:
                texts[column - left] = None
        for cell in cells:
            if not left <= cell.column <= right or any(
                contains(box, point((number, cell.column))) for box in self._area.inner
            ):
                continue
            if cell.value is MISSING:
                self.missing += 1
            else:
                texts[cell.column - left] = value_text(cell.value)
        return tuple(texts)


@dataclass(frozen=True, slots=True)
class _RowsLater:
    """A long table's rows, read from the workbook at each call; none is kept."""

    sheet: "SheetRows"
    area: _Range

    def __call__(self) -> Iterator[_TableRow]:
        reader = _RangeReader(self.area)
        for number, cells in self.sheet():
            yield from reader.upto(number, cells)
            if number >= self.area.box[3]:
                return
        yield from reader.rest()


class _Reading:
    """A range while its sheet is gone through: what its table needs to be known."""

    def __init__(
        self, area: _Range, cut: bool, title: Sequence[Box], region_id: str | None
    ) -> None:
        left, top, right, bottom = area.box
        self.area = area
        self.cut = cut  # Whether a merged cell reaches out of the range.
        self.region_id = region_id
        self.reader = _RangeReader(area)
        self.length = 0
        self.has_text = False
        few = (right - left + 1) * (bottom - top + 1) <= _KEPT_CELLS
        self.kept: list[_TableRow] | None = [] if few else None
        self._title = {(box[1], box[0]): "" for box in title}

    def add(self, number: int, cells: "Sequence[SheetCell]") -> None:
        self._take(self.reader.upto(number, cells))
        for cell in cells if self._title else ():
            if (number, cell.column) in self._title and cell.value is not MISSING:
                self._title[number, cell.column] = value_text(cell.value)

    def finish(self) -> None:
        self._take(self.reader.rest())

    def _take(self, rows: Iterable[_TableRow]) -> None:
        for row in rows:
            self.length += len(row) - row.count(None)
            self.has_text = self.has_text or any(text and text.strip() for text in row)
            if self.kept is not None:
                self.kept.append(row)

    @property
    def caption(self) -> str | None:
        """The table's title, on one line."""
        texts = [" ".join(text.split()) for text in self._title.values()]
        return " - ".join(filter(None, texts)) or None


class XlsxTableExtractor:
    """Return the tables in an Excel workbook, or worksheet ranges, with openpyxl.

    Without a layout: every table on every worksheet, in sheet order and from the
    top of each sheet. A table is a declared one (a ``ListObject``), or a block of
    touching filled cells with at least two rows and two columns; an empty row or
    column separates two tables. Other cells are not read; each sheet holding some
    gets one informational ``cells_outside_tables``.
    A table that is not declared has header cells in its first row, or its first
    rows when names there are merged over several columns, if that row is bold or
    coloured unlike the row below, or if the table is alone on its sheet;
    ``header=False`` gives none of them header cells.
    Each table is an ``ExtractedTable`` with ``method="declared"``,
    ``page_index`` the sheet's zero-based position (chart sheets counted) and
    ``sheet_name`` its name. A declared table's
    grid is the table's range, empty cells included; the table's header rows
    (``headerRowCount``, usually 1) hold header cells. ``caption`` is the table's
    title: a lone text of at most 100 characters on top of the table, or above it
    with one empty row between. A declared table's name (``Table1``) is not one.

    A cell's value is written as ``XlsxTextReader`` writes it: stored values,
    not Excel's display formats; numbers as stored, dates in ISO 8601,
    ``TRUE``/``FALSE``; line breaks kept. By default a formula cell gives its
    saved result (``cell_values="cached"``); ``cell_values="formulas"`` gives
    the formula text. Formulas are never evaluated: a formula without a saved
    result is left empty and reported (``formula_result_missing``). A merged
    range is one cell with its spans; a merge reaching past the range is cut at
    its edge (``span_shortened``), and positions merged from outside the range
    are not covered. A table with no text is not returned (``empty_table``).
    Hidden sheets, rows, and columns are read and reported (``hidden_content``).

    The sheets are read row by row, and a table's ``cells`` are ``LazyCells``: a long
    table takes no more memory than a short one. One of more than 10,000 cells is read
    from the file again each time it is used. Keep the file as it is until then:
    reading a file that has changed raises ``RuntimeError``, and a deleted one
    ``FileNotFoundError``. ``tuple(table.cells)`` loads them all. Given bytes, a long
    table holds on to them instead.

    With a layout: each requested range is read as one grid, so a range the
    analyzer marks ``unknown`` gives a table when asked for by ID. Without
    ``region_ids`` only table regions are used. A range that is one of the
    sheet's tables gets its header cells and title; cells in a declared
    table's header rows are header cells in any range. As in the text readers, a range inside another selected
    range owns its cells (left empty in the outer one), and ranges that cross
    are both refused (``selection_overlap``). Images and charts get
    ``selection_unsupported``; a sheet not in the workbook,
    ``region_unresolved``.
    """

    _INFORMATIONAL = frozenset(
        {
            TableFindingCode.EMPTY,
            TableFindingCode.NOTHING_SELECTED,
            TableFindingCode.EMPTY_TABLE,
            TableFindingCode.SPAN_SHORTENED,
            TableFindingCode.HIDDEN_CONTENT,
            TableFindingCode.FORMULA_RESULT_MISSING,
            TableFindingCode.BACKEND_COVERAGE,
            TableFindingCode.CELLS_OUTSIDE_TABLES,
        }
    )

    def __init__(
        self, *, cell_values: CellValues = "cached", header: bool = True
    ) -> None:
        self._cell_values: CellValues = require_cell_values(cell_values)
        self._header = require_header(header)

    @property
    def name(self) -> str:
        return "table_extractor_xlsx"

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TableExtractResult:
        """``extract``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(
            self.extract, source, layout=layout, region_ids=region_ids
        )

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TableExtractResult:
        artifact = as_artifact(source)
        selected = select_table_regions(layout, region_ids)
        if selected == ():
            return nothing_selected(self.name, explicit=region_ids is not None)
        data = read_source(artifact, self.name)
        if isinstance(data, TableExtractResult):
            return data
        if (refused := office_package(data, self.name)) is not None:
            return refused
        try:
            import openpyxl  # noqa: F401
            from ...shared.xlsx_book import UnreadableWorkbook, XlsxBook
        except ImportError as error:
            raise ImportError(
                "Excel table extraction requires: pip install 'raggae[text-office]'"
            ) from error
        try:
            with warnings.catch_warnings(record=True) as captured:
                warnings.simplefilter("always")
                book = XlsxBook(artifact, data, self._cell_values)
                result = (
                    self._standalone(book)
                    if selected is None
                    else self._regions(book, selected, picture_regions(layout))
                )
        except UnreadableWorkbook:
            return failure(
                self.name,
                TableFindingCode.DECODE_FAILED,
                "Source could not be opened as a workbook.",
            )
        if any(issubclass(item.category, UserWarning) for item in captured):
            result = result.model_copy(
                update={
                    "findings": result.findings
                    + (
                        finding(
                            TableFindingCode.BACKEND_COVERAGE,
                            "The workbook backend reported unsupported features; "
                            "some content may be missing.",
                        ),
                    )
                }
            )
        return result

    def _standalone(self, book: "XlsxBook") -> TableExtractResult:
        tables: list[ExtractedTable] = []
        findings: list[TableExtractFinding] = []
        found_anywhere = False
        for index, name in enumerate(book.frame.sheetnames):
            sheet = book.frame[name]
            if not is_worksheet(sheet):
                continue
            found = map_sheet(sheet, book.rows(name))
            readings = [self._reading(sheet, one.box, one) for one in found.tables]
            self._read(book, name, readings)
            for one, reading in zip(found.tables, readings):
                headers = self._headers(sheet, one.box, one)
                XlsxTableExtractor._collect(
                    self._table(book, name, index, reading, headers, one),
                    reading,
                    index,
                    tables,
                    findings,
                )
            found_anywhere = found_anywhere or bool(found.tables)
            missing = sum(reading.reader.missing for reading in readings)
            if missing:
                findings.append(XlsxTableExtractor._missing(missing, index))
            if found.tables and XlsxTableExtractor._has_hidden(sheet):
                findings.append(XlsxTableExtractor._hidden(index))
            if found.texts:
                findings.append(
                    finding(
                        TableFindingCode.CELLS_OUTSIDE_TABLES,
                        "This sheet holds filled cells that are not in a table; they "
                        "were not read. Select their ranges with a layout to read them.",
                        index,
                    )
                )
        if not found_anywhere:
            findings.insert(
                0,
                finding(TableFindingCode.EMPTY, "No tables in the workbook."),
            )
        return finish(self.name, tables, findings, 1, self._INFORMATIONAL)

    def _regions(
        self,
        book: "XlsxBook",
        selected: tuple[LayoutRegion, ...],
        drawn: tuple[LayoutRegion, ...],
    ) -> TableExtractResult:
        names = book.frame.sheetnames
        findings: list[TableExtractFinding] = []
        resolved: list[tuple[LayoutRegion, str, Box]] = []
        for region in selected:
            location = region.location
            if isinstance(location, XlsxDrawingLocation):
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_UNSUPPORTED,
                        "Images and charts are not tables.",
                        XlsxTableExtractor._position(names, location.sheet_name),
                        region.id,
                    )
                )
                continue
            if not isinstance(location, XlsxRangeLocation):
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_UNSUPPORTED,
                        "Selection is not a worksheet range.",
                        region_id=region.id,
                    )
                )
                continue
            index = XlsxTableExtractor._position(names, location.sheet_name)
            if index is None:
                findings.append(
                    finding(
                        TableFindingCode.REGION_UNRESOLVED,
                        "The region's sheet does not exist in this workbook.",
                        region_id=region.id,
                    )
                )
            elif not is_worksheet(book.frame[location.sheet_name]):
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_UNSUPPORTED,
                        "This sheet holds no cells.",
                        index,
                        region.id,
                    )
                )
            else:
                resolved.append(
                    (region, location.sheet_name, range_box(location.cell_range))
                )

        rejected = conflicts(resolved)
        # Each sheet is gone through once, for all its ranges.
        readings: dict[str, tuple[_Reading, SheetTable | None]] = {}
        for name in dict.fromkeys(name for _, name, _ in resolved):
            boxes = {
                region.id: box
                for region, other, box in resolved
                if other == name and region.id not in rejected
            }
            if not boxes:
                continue
            sheet = book.frame[name]
            found = {one.box: one for one in map_sheet(sheet, book.rows(name)).tables}
            here: list[_Reading] = []
            for region_id, box in boxes.items():
                inner = [
                    other
                    for other in boxes.values()
                    if other != box and contains(box, other)
                ]
                one = found.get(box)
                here.append(self._reading(sheet, box, one, inner, region_id))
                readings[region_id] = here[-1], one
            self._read(book, name, here)

        tables: list[ExtractedTable] = []
        completed = 0
        noted: set[str] = set()
        for region, name, box in resolved:
            index = names.index(name)
            if region.id in rejected:
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_OVERLAP,
                        "Another selected range shares cells with this one without "
                        "containing it; neither was extracted.",
                        index,
                        region.id,
                    )
                )
                continue
            completed += 1
            sheet = book.frame[name]
            if name not in noted:
                noted.add(name)
                if XlsxTableExtractor._has_hidden(sheet):
                    findings.append(XlsxTableExtractor._hidden(index))
            reading, one = readings[region.id]
            headers = self._headers(sheet, box, one)
            if reading.reader.missing:
                findings.append(
                    XlsxTableExtractor._missing(
                        reading.reader.missing, index, region.id
                    )
                )
            XlsxTableExtractor._collect(
                self._table(
                    book,
                    name,
                    index,
                    reading,
                    headers,
                    one,
                    XlsxTableExtractor._images(name, reading.area, drawn),
                ),
                reading,
                index,
                tables,
                findings,
            )
        return finish(self.name, tables, findings, completed, self._INFORMATIONAL)

    @staticmethod
    def _reading(
        sheet: Any,
        box: Box,
        found: SheetTable | None,
        inner: Sequence[Box] = (),
        region_id: str | None = None,
    ) -> _Reading:
        """The range, ready to be read, with its merged cells cut at its edge."""
        left, top, right, bottom = box
        merged: list[Box] = []
        wanted: dict[tuple[int, int], tuple[int, int]] = {}
        cut = False
        for area in sheet.merged_cells.ranges:
            first_column, first_row, last_column, last_row = area.bounds
            if (
                last_column < left
                or first_column > right
                or last_row < top
                or first_row > bottom
            ):
                continue
            merged.append(area.bounds)
            if contains(box, point((first_row, first_column))):
                cut = cut or last_row > bottom or last_column > right
                wanted[first_row - top, first_column - left] = (
                    min(last_row, bottom) - first_row + 1,
                    min(last_column, right) - first_column + 1,
                )
        spans, shortened = place_spans(wanted)
        return _Reading(
            _Range(box, tuple(merged), spans, tuple(inner)),
            cut or shortened,
            () if found is None else found.title,
            region_id,
        )

    @staticmethod
    def _read(book: "XlsxBook", name: str, readings: Sequence[_Reading]) -> None:
        """Go through the sheet once, for all these ranges."""
        waiting = list(readings)
        for number, cells in book.rows(name) if waiting else ():
            for reading in waiting:
                reading.add(number, cells)
            waiting = [reading for reading in waiting if number < reading.area.box[3]]
            if not waiting:
                break
        for reading in waiting:
            reading.finish()

    def _headers(
        self, sheet: Any, box: Box, found: SheetTable | None
    ) -> set[tuple[int, int]]:
        """The header cells' positions in the range: the header rows of the declared
        tables it meets, and its own when it is a table found by its cells."""
        left, top, right, bottom = box
        rows: dict[Box, int] = {}
        if self._header and found is not None:
            rows[found.box] = found.header_rows
        for declared in sheet.tables.values():
            count = declared.headerRowCount
            rows[range_box(declared.ref)] = 1 if count is None else int(count)
        return {
            (row - top, column - left)
            for (first, start, last, end), count in rows.items()
            for row in range(max(start, top), min(start + count, end + 1, bottom + 1))
            for column in range(max(first, left), min(last, right) + 1)
        }

    def _table(
        self,
        book: "XlsxBook",
        name: str,
        page_index: int,
        reading: _Reading,
        headers: set[tuple[int, int]],
        found: SheetTable | None,
        images: Mapping[tuple[int, int], tuple[str, ...]] | None = None,
    ) -> ExtractedTable | None:
        """The table, or None when no cell has text."""
        if not reading.has_text:
            return None
        left, top, right, bottom = reading.area.box
        header_rows = XlsxTableExtractor._leading_header_rows(reading.area, headers)
        rows = (
            _RowsLater(book.later(name), reading.area)
            if reading.kept is None
            else tuple(reading.kept).__iter__
        )
        return ExtractedTable(
            cells=LazyCells(
                rows,
                length=reading.length,
                header_rows=header_rows,
                header_known=header_rows > 0 or not self._header,
                headers=frozenset(at for at in headers if at[0] >= header_rows),
                spans=reading.area.spans,
                images=images,
            ),
            row_count=bottom - top + 1,
            column_count=right - left + 1,
            page_index=page_index,
            sheet_name=name,
            region_id=reading.region_id,
            method="declared",
            caption=None if found is None else reading.caption,
        )

    @staticmethod
    def _images(
        name: str, area: _Range, drawn: Sequence[LayoutRegion]
    ) -> dict[tuple[int, int], tuple[str, ...]]:
        """The sheet's pictures by the cell of the range they are anchored to, which holds
        their top left corner."""
        left, top, _, _ = area.box
        found: dict[tuple[int, int], tuple[str, ...]] = {}
        for region in drawn:
            location = region.location
            if (
                not isinstance(location, XlsxDrawingLocation)
                or location.sheet_name != name
                or location.anchor_cell is None
            ):
                continue
            cell = range_box(location.anchor_cell)
            if not contains(area.box, cell) or any(
                contains(box, cell) for box in area.inner
            ):
                continue
            at = cell[1] - top, cell[0] - left
            for start, (rows, columns) in area.spans.items():
                if start[0] <= at[0] < start[0] + rows and (
                    start[1] <= at[1] < start[1] + columns
                ):
                    at = start
                    break
            found[at] = (*found.get(at, ()), region.id)
        return found

    @staticmethod
    def _leading_header_rows(area: _Range, headers: set[tuple[int, int]]) -> int:
        """The first rows whose cells are all header cells; one merged down several counts in each."""
        left, top, right, bottom = area.box
        merged = MergedColumns(area.merged)
        reach = 0  # The row that the header cells so far do not get to.
        for row in range(bottom - top + 1):
            covered = merged.covered(row + top)
            for column in range(right - left + 1):
                at = row, column
                if column + left in covered and at not in area.spans:
                    continue
                if at not in headers:
                    return min(reach, row)
                reach = max(reach, row + area.spans.get(at, (1, 1))[0])
            if reach <= row:
                return row
        return bottom - top + 1

    @staticmethod
    def _collect(
        table: ExtractedTable | None,
        reading: _Reading,
        page_index: int,
        tables: list[ExtractedTable],
        findings: list[TableExtractFinding],
    ) -> None:
        if reading.cut:
            findings.append(
                finding(
                    TableFindingCode.SPAN_SHORTENED,
                    "A merged range reaches past the range read; it was cut at its edge.",
                    page_index,
                    reading.region_id,
                )
            )
        if table is None:
            findings.append(
                finding(
                    TableFindingCode.EMPTY_TABLE,
                    "A table with no text in any cell was not returned.",
                    page_index,
                    reading.region_id,
                )
            )
        else:
            tables.append(table)

    @staticmethod
    def _has_hidden(sheet: Any) -> bool:
        return (
            sheet.sheet_state != "visible"
            or any(item.hidden for item in sheet.row_dimensions.values())
            or any(item.hidden for item in sheet.column_dimensions.values())
        )

    @staticmethod
    def _hidden(page_index: int) -> TableExtractFinding:
        return finding(
            TableFindingCode.HIDDEN_CONTENT,
            "This sheet is hidden or has hidden rows or columns; their stored content "
            "was read.",
            page_index,
        )

    @staticmethod
    def _missing(
        count: int, page_index: int, region_id: str | None = None
    ) -> TableExtractFinding:
        cells = "cell has" if count == 1 else "cells have"
        return finding(
            TableFindingCode.FORMULA_RESULT_MISSING,
            f"{count} formula {cells} no saved result; left empty rather than "
            "calculated.",
            page_index,
            region_id,
        )

    @staticmethod
    def _position(names: list[str], name: str) -> int | None:
        return names.index(name) if name in names else None
