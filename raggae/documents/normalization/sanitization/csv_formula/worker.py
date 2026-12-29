"""Opt-in apostrophe prefixing for formula-like cells in comma-separated CSV."""

import csv
import re
import asyncio
from collections.abc import Iterator
from pathlib import Path
from io import StringIO
from typing import BinaryIO
from .models import (
    CsvFormulaFinding,
    CsvFormulaIssue,
    CsvFormulaOutcome,
    CsvFormulaReport,
)
from ...io import SharedInputOutputHandler
from ...utils import write_all_bytes
from ...models import NormalizationResult, NormalizationSource


# Preserve conventional signed decimal/scientific numbers, not arbitrary float()
# inputs such as +NaN, -Infinity, or Python-only underscores.
_SIGNED_NUMBER = re.compile(r"[+-](?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


class CsvFormulaSanitizer:
    """Prefix selected cells; do not execute formulas or infer another CSV dialect."""

    def __init__(self) -> None:
        self._io_handler = SharedInputOutputHandler()

    @property
    def name(self) -> str:
        return "normalization_csv_formula"

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[CsvFormulaReport]:
        """``normalize``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.normalize, source, output_path=output_path)

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[CsvFormulaReport]:
        """Normalize ``source`` (a path or bytes) in memory, or into ``output_path`` when given."""
        return self._io_handler.execute(
            source=source,
            output_path=output_path,
            transform=self._transform,
        )

    def _transform(self, source: BinaryIO, output: BinaryIO) -> CsvFormulaReport:
        try:
            text = source.read().decode("utf-8", errors="strict")
            # UTF-8 BOM is a file marker, not part of the first cell's value.
            bom = text.startswith("\ufeff")
            if bom:
                text = text[1:]
            # Rows are read one at a time, here and below: a long file's do not fit in memory.
            count = sum(
                self._formula_like(cell) for row in self._rows(text) for cell in row
            )
        except (UnicodeDecodeError, csv.Error):
            return self._failure(
                CsvFormulaFinding.DECODE_FAILED,
                "CSV source must be valid UTF-8 and readable comma-separated CSV.",
            )
        if count == 0:
            return CsvFormulaReport(outcome=CsvFormulaOutcome.NO_CHANGE)
        try:
            with StringIO(newline="") as destination:
                csv.writer(destination, dialect="excel", lineterminator="\n").writerows(
                    ["'" + cell if self._formula_like(cell) else cell for cell in row]
                    for row in self._rows(text)
                )
                rendered = destination.getvalue()
            if bom:
                rendered = "\ufeff" + rendered
            data = rendered.encode("utf-8", errors="strict")
        except (UnicodeEncodeError, csv.Error):
            return self._failure(
                CsvFormulaFinding.ENCODE_FAILED, "Sanitized CSV could not be encoded."
            )
        write_all_bytes(output, data)
        return CsvFormulaReport(outcome=CsvFormulaOutcome.CHANGED, changed_cells=count)

    @staticmethod
    def _rows(text: str) -> Iterator[list[str]]:
        return csv.reader(StringIO(text, newline=""), dialect="excel", strict=True)

    @staticmethod
    def _failure(code: CsvFormulaFinding, message: str) -> CsvFormulaReport:
        return CsvFormulaReport(
            outcome=CsvFormulaOutcome.FAILED,
            issues=(CsvFormulaIssue(code=code, message=message),),
        )

    @staticmethod
    def _formula_like(cell: str) -> bool:
        if not cell or cell[0] not in "=+-@":
            return False
        if cell[0] in "+-" and _SIGNED_NUMBER.fullmatch(cell) is not None:
            return False
        return True
