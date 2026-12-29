"""The table a CSV file is, read with the standard library."""

import asyncio
import codecs
import sys
from collections.abc import Generator, Iterator, Sequence
from contextlib import closing
from dataclasses import dataclass
from io import TextIOWrapper
from pathlib import Path
from stat import S_ISREG
from typing import BinaryIO, cast, get_args
from ..models import (
    ExtractedTable,
    LazyCells,
    TableExtractFinding,
    TableExtractResult,
    TableFindingCode,
)
from ..utils import (
    extracts_whole_documents,
    failure,
    finding,
    finish,
    prepare_source,
)
from ...shared.csv_text import (
    CsvParseError,
    CsvRow,
    parsed_rows,
    require_delimiter,
    require_header,
)
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact
from ...shared.sources import reopened, source_version
from ...normalization.models import TextEncoding


@dataclass(frozen=True, slots=True)
class _CsvRows:
    """The rows of one CSV document, read anew at each call; none is kept."""

    source: Artifact
    delimiter: str
    encoding: TextEncoding
    version: tuple[int, int] | None  # A file's size and time of change; None for bytes.

    def __call__(self) -> Iterator[tuple[str, ...]]:
        with closing(self.parsed()) as rows:
            for row in rows:
                if isinstance(row, CsvParseError):
                    return  # The table ends here, as its extraction reported.
                yield row.fields

    def parsed(self) -> Generator[CsvRow | CsvParseError]:
        with reopened(self.source, self.version, "CSV file") as data:
            with TextIOWrapper(data, encoding=self._codec(data), newline="") as text:
                yield from parsed_rows(text, delimiter=self.delimiter)
                while text.read(65536):
                    pass  # After an unreadable record, the rest must still be text.

    def _codec(self, data: BinaryIO) -> str:
        """The encoding; UTF-16 and UTF-32 without a byte order mark in this machine's order."""
        marks = {
            "utf-16": (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE),
            "utf-32": (codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE),
        }.get(self.encoding)
        if marks is None:
            return self.encoding
        start = data.read(4)
        data.seek(0)
        if start.startswith(marks):
            return self.encoding
        # bytes.decode reads such text; a stream would refuse it.
        return f"{self.encoding}-{'le' if sys.byteorder == 'little' else 'be'}"


class CsvTableExtractor:
    """Return the table a CSV file is, read with the standard library.

    The whole file is one ``ExtractedTable``: each record a row, in source
    order (blank lines skipped), each field a cell, with ``method="declared"``
    and ``page_index=0``. With ``header=True`` (the default) the first record
    holds header cells; ``header=False`` declares none. Fields are read as
    ``CsvTextReader`` reads them: strings, never trimmed, typed, or
    reformatted, so ``00123`` stays ``00123``; a quoted field keeps its line
    breaks.

    A row with a different number of fields than the header keeps the fields
    written: a short row is not padded and a long one widens the grid. It is
    reported (``row_length_mismatch``), since its values may sit in the wrong
    columns. Malformed quoting ends the read (``parse_failed``), as does a field
    above the ``csv`` module's size limit (``field_too_large``): the rows before
    it are kept. A file without fields is ``empty``; one whose fields are all
    empty, ``empty_table``. No dialect, header, or encoding is guessed. CSV has
    no layout regions, so any layout is refused before the source is opened.

    The file is read row by row and its cells are not kept, so a long file takes
    no more memory than a short one: ``table.cells`` are ``LazyCells``, which read
    the file again each time the table is used. Keep the file as it is until then:
    reading a file that has changed raises ``RuntimeError``, and a deleted one
    ``FileNotFoundError``. ``tuple(table.cells)`` loads them all. Given bytes, the
    table holds on to them instead.
    """

    _INFORMATIONAL = frozenset(
        {
            TableFindingCode.EMPTY,
            TableFindingCode.EMPTY_TABLE,
            TableFindingCode.ROW_LENGTH_MISMATCH,
        }
    )

    _encoding: TextEncoding

    def __init__(
        self,
        *,
        header: bool = True,
        delimiter: str = ",",
        encoding: TextEncoding = "utf-8",
    ) -> None:
        self._header = require_header(header)
        self._delimiter = require_delimiter(delimiter)
        if not isinstance(encoding, str):
            raise TypeError("encoding must be a string")
        if encoding not in get_args(TextEncoding):
            raise ValueError(
                "encoding must be one of: " + ", ".join(get_args(TextEncoding))
            )
        self._encoding = cast(TextEncoding, encoding)

    @property
    def name(self) -> str:
        return "table_extractor_csv"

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

    @extracts_whole_documents
    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TableExtractResult:
        prepared = prepare_source(
            source,
            extractor=self.name,
            layout=layout,
            region_ids=region_ids,
            unsupported_message="CSV has no layout regions; this extractor reads "
            "whole files.",
        )
        if isinstance(prepared, TableExtractResult):
            return prepared
        if prepared.path is not None and not self._regular(prepared.path):
            return failure(
                self.name,
                TableFindingCode.SOURCE_UNREADABLE,
                "Source must be a regular file.",
            )
        try:
            version = source_version(prepared)
            rows = _CsvRows(prepared, self._delimiter, self._encoding, version)
            return self._read(rows)
        except OSError:
            return failure(
                self.name,
                TableFindingCode.SOURCE_UNREADABLE,
                "Source could not be read.",
            )
        except UnicodeError:
            return failure(
                self.name,
                TableFindingCode.DECODE_FAILED,
                "Source could not be decoded using the configured encoding.",
            )

    def _read(self, rows: _CsvRows) -> TableExtractResult:
        """One pass over the file: check it and measure the table, keeping only the first row."""
        first: CsvRow | None = None
        mismatched: CsvRow | None = None
        stopped: CsvParseError | None = None
        row_count = cell_count = widest = 0
        has_text = False
        for row in rows.parsed():
            if isinstance(row, CsvParseError):
                stopped = row
                continue
            width = len(row.fields)
            if first is None:
                first = row
            elif self._header and mismatched is None and width != len(first.fields):
                mismatched = row
            row_count += 1
            cell_count += width
            widest = max(widest, width)
            has_text = has_text or any(map(str.strip, row.fields))
        findings: list[TableExtractFinding] = []
        if first is not None and mismatched is not None:
            findings.append(self._mismatch(mismatched, first))
        if stopped is not None:
            findings.append(self._stopped(stopped))
        if first is None:
            if findings:  # Parsing stopped at the first record: nothing was read.
                return finish(self.name, [], findings, 0, self._INFORMATIONAL)
            empty = finding(TableFindingCode.EMPTY, "Source contains no CSV rows.", 0)
            return finish(self.name, [], [empty], 1, self._INFORMATIONAL)
        if not has_text:
            findings.append(
                finding(
                    TableFindingCode.EMPTY_TABLE,
                    "A table with no text in any cell was not returned.",
                    0,
                )
            )
            return finish(self.name, [], findings, 1, self._INFORMATIONAL)
        table = ExtractedTable(
            cells=LazyCells(rows, length=cell_count, header_rows=int(self._header)),
            row_count=row_count,
            column_count=widest,
            page_index=0,
            method="declared",
        )
        return finish(self.name, [table], findings, 1, self._INFORMATIONAL)

    @staticmethod
    def _regular(path: Path) -> bool:
        """Whether the path is a file; a missing one is left to the open that follows."""
        try:
            return S_ISREG(path.stat().st_mode)
        except OSError:
            return True

    @staticmethod
    def _mismatch(row: CsvRow, header: CsvRow) -> TableExtractFinding:
        def fields(count: int) -> str:
            return f"{count} field" if count == 1 else f"{count} fields"

        return finding(
            TableFindingCode.ROW_LENGTH_MISMATCH,
            f"Row starting on line {row.line} has {fields(len(row.fields))}; the "
            f"header has {fields(len(header.fields))}. Rows that differ keep the "
            "fields written, which may sit in the wrong columns.",
            0,
        )

    @staticmethod
    def _stopped(error: CsvParseError) -> TableExtractFinding:
        if error.field_too_large:
            return finding(
                TableFindingCode.FIELD_TOO_LARGE,
                f"Row starting on line {error.line} has a field larger than Python's "
                "csv field size limit; it and later rows were not read.",
                0,
            )
        return finding(
            TableFindingCode.PARSE_FAILED,
            f"Row starting on line {error.line} could not be parsed as CSV; it and "
            "later rows were not read.",
            0,
        )
