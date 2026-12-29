"""An Excel workbook opened without its cells, which are read row by row when asked for.

openpyxl keeps an object for every cell, so a sheet of 100,000 rows and 5 columns takes
250 MB. Here a workbook is opened as its frame: openpyxl's own workbook with everything
but the cells, such as merged ranges, declared tables, pictures and styles.
``SheetRows`` then goes through a sheet's cells without keeping them.

openpyxl's readers do both, so the values are those of ``load_workbook``. This uses their
internals, which is why the package pins openpyxl's version.
"""

import datetime
import warnings
from collections.abc import Generator, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from io import BytesIO
from itertools import groupby, pairwise
from typing import IO, Any, BinaryIO, NamedTuple
from xml.parsers import expat
from zipfile import BadZipFile, ZipFile
from openpyxl.packaging.manifest import Manifest
from openpyxl.reader.excel import ExcelReader
from openpyxl.reader.strings import read_string_table
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet._reader import (
    DATA_TAG,
    FORMULA_TAG,
    ROW_TAG,
    WorkSheetParser,
)
from openpyxl.xml.constants import SHARED_STRINGS, SHEET_MAIN_NS
from openpyxl.xml.functions import iterparse
from .artifacts import Artifact
from .sources import reopened, source_version
from .xlsx_text import MISSING, Box, CellValues, MergedColumns

_CHUNK = 1 << 20


class UnreadableWorkbook(Exception):
    """openpyxl could not read the workbook, or one of its sheets."""


class SheetCell(NamedTuple):
    """A filled cell of a row; its value is ``MISSING`` for a formula without a saved result."""

    column: int
    value: Any
    formula: bool
    style: int  # The number of its format in the workbook.


type SheetRow = tuple[int, list[SheetCell]]  # The row's number and its filled cells.


@contextmanager
def _reading() -> Generator[None]:
    try:
        yield
    except (
        BadZipFile,
        InvalidFileException,
        SyntaxError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
    ) as error:
        raise UnreadableWorkbook from error


class XlsxBook:
    """A workbook without its cells (``frame``), and its sheets' cells to go through.

    ``cell_values`` says what a formula cell gives: its saved result or its text.
    """

    def __init__(self, source: Artifact, data: bytes, cell_values: CellValues) -> None:
        self._data = data
        self._strings: list[str] | None = None
        with _reading():
            version = source_version(source)
            reader = _FrameReader(data)
            reader.read()
        self.frame: Any = reader.wb
        strings = reader.package.find(SHARED_STRINGS)
        self._sheets = {
            sheet.title: SheetRows(
                source=source,
                version=version,
                part=part,
                strings=None if strings is None else strings.PartName[1:],
                epoch=self.frame.epoch,
                dates=frozenset(self.frame._date_formats),
                durations=frozenset(self.frame._timedelta_formats),
                merged=tuple(area.bounds for area in sheet.merged_cells.ranges),
                in_order=part not in reader.frames.unordered,
                cell_values=cell_values,
            )
            for sheet, part in zip(self.frame._sheets, reader.parts, strict=True)
            if hasattr(sheet, "merged_cells")  # A chart sheet holds no cells.
        }

    def rows(self, name: str) -> Iterator[SheetRow]:
        """The sheet's rows that have filled cells, from the top."""
        sheet = self._sheets[name]
        if self._strings is None:
            with _reading(), ZipFile(BytesIO(self._data)) as package:
                self._strings = _strings(package, sheet.strings)
        return sheet.read(BytesIO(self._data), self._strings)

    def later(self, name: str) -> "SheetRows":
        """The sheet's rows, to be read from the source when they are needed."""
        return self._sheets[name]


@dataclass(frozen=True, slots=True)
class SheetRows:
    """A worksheet's rows that have filled cells, read anew from the workbook at each call.

    None is kept. A cell covered by a merged one is left out, as openpyxl does.
    """

    source: Artifact
    version: tuple[int, int] | None
    part: str
    strings: str | None
    epoch: datetime.datetime
    dates: frozenset[int]
    durations: frozenset[int]
    merged: tuple[Box, ...]
    in_order: bool
    cell_values: CellValues

    def __call__(self) -> Iterator[SheetRow]:
        with reopened(self.source, self.version, "Excel file") as file:
            with _reading(), ZipFile(file) as package:
                strings = _strings(package, self.strings)
            # A date Excel cannot have is all it warns of, and that was reported before.
            yield from self.read(file, strings, quiet=bool(self.dates))

    def read(
        self, file: BinaryIO, strings: list[str], *, quiet: bool = False
    ) -> Iterator[SheetRow]:
        """The rows, from the open file; ``quiet`` when openpyxl's warnings were reported before."""
        rows = self._filled(file, strings, quiet)
        if not self.in_order:
            rows = self._sorted(rows)
        if not self.merged:
            yield from rows
            return
        merged = MergedColumns(self.merged)
        for number, cells in rows:
            covered = merged.covered(number)
            if covered:
                cells = [cell for cell in cells if cell.column not in covered]
            if cells:
                yield number, cells

    def _filled(
        self, file: BinaryIO, strings: list[str], quiet: bool
    ) -> Iterator[SheetRow]:
        with _reading(), ZipFile(file) as package, package.open(self.part) as part:
            parser = _RowParser(
                part,
                strings,
                data_only=self.cell_values == "cached",
                epoch=self.epoch,
                date_formats=self.dates,
                timedelta_formats=self.durations,
            )
            every: Any = None
            for event, element in iterparse(part, events=("start", "end")):
                if event == "start":
                    if element.tag == DATA_TAG:
                        every = element
                elif element.tag == ROW_TAG:
                    if quiet:
                        with warnings.catch_warnings():
                            warnings.simplefilter("ignore")
                            number, found = parser.parse_row(element)
                    else:
                        number, found = parser.parse_row(element)
                    parser.row_dimensions.clear()
                    if every is not None:
                        every.clear()  # Or the rows read so far would pile up.
                    cells = [
                        SheetCell(
                            cell["column"],
                            MISSING if cell["value"] is None else cell["value"],
                            cell["formula"],
                            cell["style_id"],
                        )
                        for cell in found
                        if cell["value"] is not None or cell["formula"]
                    ]
                    if any(
                        one.column >= next_.column for one, next_ in pairwise(cells)
                    ):
                        cells = _by_column(cells)
                    if cells:
                        yield number, cells
                elif element.tag == DATA_TAG:
                    return

    @staticmethod
    def _sorted(rows: Iterable[SheetRow]) -> Iterator[SheetRow]:
        """The rows from the top, for a file that lists them in another order: all are read first."""
        for number, same in groupby(
            sorted(rows, key=lambda row: row[0]), key=lambda row: row[0]
        ):
            yield number, _by_column([cell for _, cells in same for cell in cells])


def _by_column(cells: list[SheetCell]) -> list[SheetCell]:
    """The cells from the left; the last one counts when a column is there twice."""
    return [cell for _, cell in sorted({cell.column: cell for cell in cells}.items())]


def _strings(package: ZipFile, part: str | None) -> list[str]:
    """The texts the workbook's cells refer to by number."""
    if part is None:
        return []
    with package.open(part) as stream:
        return read_string_table(stream)


class _RowParser(WorkSheetParser):
    """openpyxl's parser, also telling which cells are formulas when it reads their saved results."""

    def parse_cell(self, element: Any) -> dict[str, Any]:
        cell = super().parse_cell(element)
        cell["formula"] = element.find(FORMULA_TAG) is not None
        return cell


class _FrameReader(ExcelReader):
    """openpyxl's reader, for everything but the cells and their texts."""

    package: Manifest

    def __init__(self, data: bytes) -> None:
        super().__init__(BytesIO(data), keep_links=False)
        self.archive.close()
        self.archive = self.frames = _Frames(BytesIO(data))
        self.parts: list[str] = []

    def read_strings(self) -> None:
        """Left out: only cells refer to them."""

    def read_worksheets(self) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # The same warnings follow.
            self.parts = [
                target.target
                for _, target in self.parser.find_sheets()
                if target.target in self.valid_files
            ]
        self.frames.sheets = frozenset(self.parts)
        super().read_worksheets()
        sheets: list[Any] = getattr(self.wb, "_sheets")
        for sheet, part in zip(sheets, self.parts, strict=True):
            if part in self.frames.hidden:
                sheet.row_dimensions[self.frames.hidden[part]].hidden = True


class _Frames(ZipFile):
    """A workbook's package whose worksheets open without their rows."""

    def __init__(self, file: IO[bytes]) -> None:
        super().__init__(file)
        self.sheets: frozenset[str] = frozenset()
        self.hidden: dict[str, int] = {}  # A hidden row of the sheet, if it has any.
        self.unordered: set[str] = set()

    def open(self, name: Any, *args: Any, **options: Any) -> IO[bytes]:
        if name not in self.sheets:
            return super().open(name, *args, **options)
        with super().open(name) as part:
            scan = _RowScan()
            frame = scan.frame(part)
        if frame is None:
            # Unusual or broken: openpyxl reads it whole, or says why not.
            return super().open(name, *args, **options)
        if scan.hidden is not None:
            self.hidden[name] = scan.hidden
        if not scan.in_order:
            self.unordered.add(name)
        return BytesIO(frame)


class _RowScan:
    """Goes through a worksheet's XML, to cut its rows out and see what they tell."""

    def __init__(self) -> None:
        self.hidden: int | None = None
        self.in_order = True
        self._row = 0
        self._inside = False
        self._first: int | None = None  # Where the first row starts, in bytes.
        self._end: int | None = None  # Where the rows' element ends.
        self._parser = expat.ParserCreate(namespace_separator=" ")
        self._parser.StartElementHandler = self._start
        self._parser.EndElementHandler = self._stop

    def frame(self, part: IO[bytes]) -> bytes | None:
        """The XML without its rows; None when they were not found or it is not well-formed."""
        head = bytearray()
        recent, base = b"", 0  # The last two chunks, and where they start.
        while chunk := part.read(_CHUNK):
            base += max(0, len(recent) - _CHUNK)
            recent = recent[-_CHUNK:] + chunk
            if self._first is None:
                head += chunk
            try:
                self._parser.Parse(chunk)
            except expat.ExpatError:
                return None
            if self._end is not None:
                if self._first is None:  # A sheet without rows.
                    return bytes(head) + part.read()
                if self._end < base:
                    return None
                rest = recent[self._end - base :]
                return bytes(head[: self._first]) + rest + part.read()
        return None

    def _start(self, name: str, attributes: dict[str, str]) -> None:
        if not self._inside:
            self._inside = name == f"{SHEET_MAIN_NS} sheetData" and self._end is None
            return
        if self._first is None:
            self._first = self._parser.CurrentByteIndex
        if name != f"{SHEET_MAIN_NS} row":
            return
        number = attributes.get("r", "")
        row = int(number) if number.isdecimal() else self._row + 1
        self.in_order = self.in_order and row > self._row
        self._row = row
        if self.hidden is None and attributes.get("hidden") in ("1", "true", "t"):
            self.hidden = row

    def _stop(self, name: str) -> None:
        if self._inside and name == f"{SHEET_MAIN_NS} sheetData":
            self._inside = False
            self._end = self._parser.CurrentByteIndex
