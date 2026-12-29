"""Pipe tables in a Markdown document, with markdown-it-py."""

import asyncio
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, get_args
from ..models import (
    ExtractedTable,
    TableCell,
    TableExtractFinding,
    TableExtractResult,
    TableFindingCode,
)
from ..utils import (
    failure,
    finding,
    finish,
    nothing_selected,
    picture_regions,
    read_source,
    select_table_regions,
)
from ...layout_analysis.models import (
    LayoutAnalysisResult,
    LayoutRegion,
    MarkdownLinesLocation,
)
from ...shared.markdown_text import (
    HTML_TABLE,
    Place,
    inline_text,
    inside,
    locate,
    owned,
    parser,
    picture_parser,
    pictures_in_tables,
    source_lines,
)
from ...shared.artifacts import Artifact
from ...shared.sources import as_artifact
from ...normalization.models import TextEncoding

# One blockquote marker at the start of a line, as CommonMark reads it.
_QUOTE = re.compile(r"^ {0,3}> ?")


class MarkdownTableExtractor:
    """Return the pipe tables in a Markdown document, with markdown-it-py.

    Every GFM pipe table, in document order, tables inside lists and quotes
    included; table syntax inside code is not a table. Each is an
    ``ExtractedTable`` with ``method="declared"`` and ``page_index=0``. The
    header row holds header cells, as GFM always declares one; the format has
    no spans, captions, or row headers. A row with fewer cells than the header
    keeps only the cells written (no padding); a row with more loses the
    extra ones, as GFM does, and says so (``fields_dropped``).

    A cell's text is what ``MarkdownTextReader`` reads from it: link labels,
    image alt text, code as written, emphasis markers removed. A cell holding
    raw HTML (``<br>`` included) is not read, as the text reader leaves out
    inline text with raw HTML; neither is a table written as raw HTML, which
    ``HtmlTableExtractor`` reads. Both are reported (``html_omitted``). A
    table with no text is not returned (``empty_table``).

    The source is decoded with ``encoding`` (UTF-8 by default), never guessed.

    With a layout: the tables in each requested region, located as
    ``MarkdownLayoutAnalyzer`` locates them, by source lines. Without
    ``region_ids`` only table regions are used; explicit ``region_ids`` of any
    kind give the tables inside them, except a picture's, which are refused
    (``selection_unsupported``). The innermost selected region owns a table;
    regions with the same lines are both refused (``selection_overlap``); one
    without a table gets ``empty``.
    """

    _INFORMATIONAL = frozenset({TableFindingCode.EMPTY, TableFindingCode.EMPTY_TABLE})

    def __init__(self, *, encoding: TextEncoding = "utf-8") -> None:
        if not isinstance(encoding, str):
            raise TypeError("encoding must be a string")
        if encoding not in get_args(TextEncoding):
            raise ValueError(
                "encoding must be one of: " + ", ".join(get_args(TextEncoding))
            )
        self._encoding = encoding

    @property
    def name(self) -> str:
        return "table_extractor_markdown"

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
        data = read_source(artifact, self.name, allow_empty=True)
        if isinstance(data, TableExtractResult):
            return data
        try:
            text = data.decode(self._encoding, errors="strict")
        except UnicodeDecodeError:
            return failure(
                self.name,
                TableFindingCode.DECODE_FAILED,
                "Source could not be decoded using the configured encoding.",
            )
        try:
            markdown = parser()
            from markdown_it.rules_block.table import escapedSplit
        except ImportError as error:
            raise ImportError(
                "Markdown table extraction requires: pip install 'raggae[text-markdown]'"
            ) from error
        try:
            tokens = markdown.parse(text)
        except (ValueError, RecursionError):
            return failure(
                self.name,
                TableFindingCode.PARSE_FAILED,
                "Markdown could not be parsed.",
            )
        lines = [line.rstrip("\r\n") for line in source_lines(text)]
        written, html = self._written(tokens)
        if selected is not None:
            images: dict[tuple[int, int], tuple[str, ...]] = {}
            if drawn := picture_regions(layout):
                # As the layout read them: this parser takes every picture's target.
                cells = pictures_in_tables(picture_parser().parse(text))
                for region in drawn:
                    at = region.location
                    if isinstance(at, MarkdownLinesLocation) and (
                        cell := cells.get((at.first_line, at.last_line, at.image_index))
                    ):
                        images[cell] = (*images.get(cell, ()), region.id)
            return self._regions(written, html, lines, escapedSplit, selected, images)

        tables: list[ExtractedTable] = []
        findings: list[TableExtractFinding] = []
        notes = {TableFindingCode.HTML_OMITTED} if html else set()
        for _, table, quotes in written:
            self._read(
                table, quotes, None, lines, escapedSplit, {}, tables, findings, notes
            )
        findings.extend(self._note(code, None) for code in sorted(notes))
        if not written and not notes:
            findings.append(
                finding(TableFindingCode.EMPTY, "No tables in the document.", 0)
            )
        return finish(self.name, tables, findings, 1, self._INFORMATIONAL)

    def _regions(
        self,
        written: list[tuple[Place, list[Any], int]],
        html: list[Place],
        lines: list[str],
        split: Any,
        selected: tuple[LayoutRegion, ...],
        images: dict[tuple[int, int], tuple[str, ...]],
    ) -> TableExtractResult:
        usable, problems = locate(selected, len(lines))
        places = [place for _, place in usable]
        tables: list[ExtractedTable] = []
        findings = [
            finding(TableFindingCode(code), message, 0, region.id)
            for region, code, message in problems
        ]
        parts = owned(places, [place for place, _, _ in written])
        html_parts = owned(places, html)
        for (region, place), positions, raw in zip(
            usable, parts, html_parts, strict=True
        ):
            notes = {TableFindingCode.HTML_OMITTED} if raw else set()
            for position in positions:
                _, table, quotes = written[position]
                self._read(
                    table,
                    quotes,
                    region.id,
                    lines,
                    split,
                    images,
                    tables,
                    findings,
                    notes,
                )
            findings.extend(self._note(code, region.id) for code in sorted(notes))
            if not notes and not any(inside(at, place) for at, _, _ in written):
                findings.append(
                    finding(
                        TableFindingCode.EMPTY, "No table in this region.", 0, region.id
                    )
                )
        return finish(self.name, tables, findings, len(usable), self._INFORMATIONAL)

    @staticmethod
    def _written(
        tokens: list[Any],
    ) -> tuple[list[tuple[Place, list[Any], int]], list[Place]]:
        """Each pipe table's lines, tokens and quote depth, and the lines of raw HTML tables."""
        written: list[tuple[Place, list[Any], int]] = []
        html: list[Place] = []
        quotes = 0
        position = 0
        while position < len(tokens):
            token = tokens[position]
            if token.type == "blockquote_open":
                quotes += 1
            elif token.type == "blockquote_close":
                quotes -= 1
            elif token.type == "html_block" and HTML_TABLE.search(token.content):
                html.append((token.map[0] + 1, token.map[1], None))
            elif token.type == "table_open":
                end = MarkdownTableExtractor._close(tokens, position)
                place = (token.map[0] + 1, token.map[1], None)
                written.append((place, tokens[position:end], quotes))
                position = end
            position += 1
        return written, html

    @staticmethod
    def _read(
        tokens: list[Any],
        quotes: int,
        region_id: str | None,
        lines: list[str],
        split: Any,
        images: dict[tuple[int, int], tuple[str, ...]],
        tables: list[ExtractedTable],
        findings: list[TableExtractFinding],
        notes: set[TableFindingCode],
    ) -> None:
        """Add one table to ``tables``, or a finding when it has no text."""
        table = MarkdownTableExtractor._grid(
            tokens, lines, quotes, region_id, split, images, notes
        )
        if table is not None:
            tables.append(table)
            return
        findings.append(
            finding(
                TableFindingCode.EMPTY_TABLE,
                "A table with no text in any cell was not returned.",
                0,
                region_id,
            )
        )

    @staticmethod
    def _note(code: TableFindingCode, region_id: str | None) -> TableExtractFinding:
        messages = {
            TableFindingCode.HTML_OMITTED: (
                "Table cells holding raw HTML, and tables written as raw HTML, were "
                "not read; HtmlTableExtractor reads HTML tables."
            ),
            TableFindingCode.FIELDS_DROPPED: (
                "A table row has more cells than its header; the extra cells were "
                "dropped, as GFM drops them."
            ),
        }
        return finding(code, messages[code], 0, region_id)

    @staticmethod
    def _close(tokens: list[Any], start: int) -> int:
        """The position of the ``table_close`` matching the ``table_open`` at ``start``."""
        depth = 0
        for position in range(start, len(tokens)):
            if tokens[position].type == "table_open":
                depth += 1
            elif tokens[position].type == "table_close":
                depth -= 1
                if depth == 0:
                    return position
        return len(tokens) - 1

    @staticmethod
    def _grid(
        tokens: list[Any],
        lines: list[str],
        quotes: int,
        region_id: str | None,
        split: Any,
        images: dict[tuple[int, int], tuple[str, ...]],
        notes: set[TableFindingCode],
    ) -> ExtractedTable | None:
        """The table's cells; None when no cell has text. ``images`` are by line and column."""
        rows: list[tuple[list[str], int | None]] = []
        current: list[str] | None = None
        line: int | None = None
        for token in tokens:
            if token.type == "tr_open":
                current, line = [], token.map[0] if token.map else None
            elif token.type == "tr_close" and current is not None:
                rows.append((current, line))
                current = None
            elif token.type == "inline" and current is not None:
                text = inline_text(token.children or [])
                if text is None:
                    notes.add(TableFindingCode.HTML_OMITTED)
                    text = ""
                current.append(text)
        if not rows:
            return None
        columns = len(rows[0][0])
        cells: list[TableCell] = []
        for number, (texts, line) in enumerate(rows):
            written = columns
            if number > 0 and line is not None and line < len(lines):
                written = MarkdownTableExtractor._count(lines[line], quotes, split)
                if written > columns:
                    notes.add(TableFindingCode.FIELDS_DROPPED)
            for column, text in enumerate(texts[: min(written, columns)]):
                cells.append(
                    TableCell(
                        row=number,
                        column=column,
                        text=text,
                        header=number == 0,
                        image_region_ids=images.get((line, column), ())
                        if line is not None
                        else (),
                    )
                )
        if not any(cell.text.strip() for cell in cells):
            return None
        return ExtractedTable(
            cells=tuple(cells),
            row_count=len(rows),
            column_count=columns,
            page_index=0,
            region_id=region_id,
            method="declared",
        )

    @staticmethod
    def _count(line: str, quotes: int, split: Any) -> int:
        """Cells written on a table row's source line, split as markdown-it splits it."""
        for _ in range(quotes):
            line = _QUOTE.sub("", line, count=1)
        cells = split(line.strip())
        if cells and cells[0] == "":
            cells.pop(0)
        if cells and cells[-1] == "":
            cells.pop()
        return len(cells)
