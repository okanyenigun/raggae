"""Tables and charts on PowerPoint slides, with python-pptx."""

import asyncio
from collections.abc import Sequence
from io import BytesIO
from itertools import accumulate
from pathlib import Path
from typing import Any
from zipfile import BadZipFile
from .chart import chart_cells, chart_title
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
    office_package,
    picture_regions,
    pictures_by_cell,
    place_spans,
    read_source,
    select_table_regions,
)
from ...layout_analysis.models import (
    BoundingBox,
    LayoutAnalysisResult,
    LayoutRegion,
    PptxShapeLocation,
)
from ...shared.artifacts import Artifact
from ...shared.header_rows import FilledCell, header_rows
from ...shared.pptx_text import A, P, body_text, hidden, resolve
from ...shared.pptx_text import kind as shape_kind
from ...shared.pptx_text import slides as slide_list
from ...shared.sources import as_artifact

_TRUE = frozenset({"1", "true"})


class PptxTableExtractor:
    """Return the tables and the charts on PowerPoint slides, with python-pptx.

    Without a layout: every table and chart on every slide, in slide order and, on
    a slide, in the order shapes are stored (not visual reading order); those
    inside groups included. Each is an ``ExtractedTable`` with
    ``method="declared"`` and ``page_index`` the slide's zero-based position.
    The grid is DrawingML's: one ``a:tc`` per grid position, ``gridSpan`` and
    ``rowSpan`` on the cell that starts a merge, ``hMerge`` and ``vMerge`` on
    the positions it covers. A span reaching past the grid or over another
    cell is shortened (``span_shortened``). The table's first-row and
    first-column flags (``firstRow``, ``firstCol``) make header cells. Without a
    first-row flag, the first row holds header cells if it is bold or coloured
    unlike the row below. The row of names under a merged one, which the flag
    cannot say, does too.
    ``caption`` is the table shape's alt-text title, else its alt-text
    description.

    A cell's text is its paragraphs as ``PptxTextReader`` reads them, one per
    line, without bullet symbols or numbering; blank paragraphs at its edges
    are left out. Text PowerPoint hides in a covered position is added to the
    merged cell, and a covered position no merge reaches keeps its own text.
    A table with no text in any cell is not returned (``empty_table``).
    Tables on hidden slides are read and reported (``hidden_slide``). SmartArt and
    embedded objects are not tables.

    A chart gives the numbers it is drawn from: one row per category and one column
    per series, under the series' name and, when its axis has one, the axis' title.
    ``caption`` is the title on the chart, else the alt text as for a table. How the
    chart looks, and its type, are not kept. Numbers are as stored: 0.42 where the
    chart shows 42%. A chart whose numbers the file does not keep is not returned
    (``empty_table``). The chart types added in Office 2016, such as waterfall and
    treemap, are not found.

    With a layout: the tables at or inside each requested shape, located as
    ``PptxLayoutAnalyzer`` locates them (slide part, shape path, shape ID).
    Without ``region_ids`` only table regions are used; explicit
    ``region_ids`` of any kind give the tables inside them, so a group region
    gives its tables. As in the text reader, a table inside another selected
    region belongs only to that region, and regions locating the same shape
    are both refused (``selection_overlap``). SmartArt or another unsupported
    shape gets ``selection_unsupported``; a shape not found,
    ``region_unresolved``; one without a table, ``empty``.
    """

    _INFORMATIONAL = frozenset(
        {
            TableFindingCode.EMPTY,
            TableFindingCode.NOTHING_SELECTED,
            TableFindingCode.EMPTY_TABLE,
            TableFindingCode.SPAN_SHORTENED,
            TableFindingCode.HIDDEN_SLIDE,
        }
    )

    @property
    def name(self) -> str:
        return "table_extractor_pptx"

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
            from lxml.etree import LxmlError
            from pptx import Presentation
            from pptx.exc import PackageNotFoundError
        except ImportError as error:
            raise ImportError(
                "PowerPoint table extraction requires: pip install 'raggae[text-office]'"
            ) from error
        try:
            slides = slide_list(Presentation(BytesIO(data)))
        except (
            BadZipFile,
            PackageNotFoundError,
            LxmlError,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
        ):
            return failure(
                self.name,
                TableFindingCode.DECODE_FAILED,
                "Source could not be opened as a presentation.",
            )
        try:
            if selected is None:
                return self._standalone(slides)
            return self._regions(slides, selected, picture_regions(layout))
        except RecursionError:
            return failure(
                self.name,
                TableFindingCode.STRUCTURE_UNSUPPORTED,
                "Shape groups are nested too deeply to read within Python's "
                "recursion limit.",
            )

    def _standalone(self, slides: list[Any]) -> TableExtractResult:
        tables: list[ExtractedTable] = []
        findings: list[TableExtractFinding] = []
        any_table = False
        for index, slide in enumerate(slides):
            found = PptxTableExtractor._tables(slide.shapes, frozenset())
            any_table = any_table or bool(found)
            if found and hidden(slide):
                findings.append(PptxTableExtractor._hidden(index))
            for shape in found:
                PptxTableExtractor._read(shape, index, None, [], tables, findings)
        if not any_table:
            findings.append(finding(TableFindingCode.EMPTY, "No tables on the slides."))
        return finish(self.name, tables, findings, 1, self._INFORMATIONAL)

    def _regions(
        self,
        slides: list[Any],
        selected: tuple[LayoutRegion, ...],
        drawn: tuple[LayoutRegion, ...],
    ) -> TableExtractResult:
        by_part = {
            str(slide.part.partname).lstrip("/"): (index, slide)
            for index, slide in enumerate(slides)
        }
        findings: list[TableExtractFinding] = []
        resolved: list[tuple[LayoutRegion, int, Any]] = []
        for region in selected:
            location = region.location
            if not isinstance(location, PptxShapeLocation):
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_UNSUPPORTED,
                        "Selection is not a slide shape.",
                        region_id=region.id,
                    )
                )
                continue
            found = by_part.get(location.part)
            shape = None if found is None else resolve(found[1], location.shape_path)
            if found is None or shape is None or shape.shape_id != location.shape_id:
                findings.append(
                    finding(
                        TableFindingCode.REGION_UNRESOLVED,
                        "The region's shape was not found in this presentation.",
                        None if found is None else found[0],
                        region.id,
                    )
                )
                continue
            if shape_kind(shape) == "unsupported":
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_UNSUPPORTED,
                        "SmartArt and embedded objects are not tables.",
                        found[0],
                        region.id,
                    )
                )
                continue
            resolved.append((region, found[0], shape))

        counts: dict[int, int] = {}
        for _, _, shape in resolved:
            counts[id(shape.element)] = counts.get(id(shape.element), 0) + 1
        owners = frozenset(id(shape.element) for _, _, shape in resolved)
        hidden_reported: set[int] = set()
        tables: list[ExtractedTable] = []
        completed = 0
        for region, index, shape in resolved:
            if counts[id(shape.element)] > 1:
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_OVERLAP,
                        "Selected regions locate the same shape; neither was extracted.",
                        index,
                        region.id,
                    )
                )
                continue
            completed += 1
            excluded = owners - {id(shape.element)}
            found = PptxTableExtractor._tables_at(shape, excluded)
            if not found:
                findings.append(
                    finding(
                        TableFindingCode.EMPTY,
                        "No table in this region.",
                        index,
                        region.id,
                    )
                )
                continue
            if index not in hidden_reported and hidden(slides[index]):
                hidden_reported.add(index)
                findings.append(PptxTableExtractor._hidden(index))
            pictures = [
                (picture.id, picture.bbox)
                for picture in drawn
                if picture.surface_id == region.surface_id and picture.bbox is not None
            ]
            for table in found:
                PptxTableExtractor._read(
                    table, index, region.id, pictures, tables, findings
                )
        return finish(self.name, tables, findings, completed, self._INFORMATIONAL)

    @staticmethod
    def _tables(shapes: Any, excluded: frozenset[int]) -> list[Any]:
        """Tables and charts in storage order, looking into groups."""
        found: list[Any] = []
        for shape in shapes:
            if id(shape.element) in excluded:
                continue
            kind = shape_kind(shape)
            if kind == "group":
                found.extend(PptxTableExtractor._tables(shape.shapes, excluded))
            elif kind in ("table", "chart"):
                found.append(shape)
        return found

    @staticmethod
    def _tables_at(shape: Any, excluded: frozenset[int]) -> list[Any]:
        """The table or chart itself, or those inside a group."""
        kind = shape_kind(shape)
        if kind in ("table", "chart"):
            return [shape]
        if kind == "group":
            return PptxTableExtractor._tables(shape.shapes, excluded)
        return []

    @staticmethod
    def _read(
        shape: Any,
        page_index: int,
        region_id: str | None,
        pictures: list[tuple[str, BoundingBox]],
        tables: list[ExtractedTable],
        findings: list[TableExtractFinding],
    ) -> None:
        if shape_kind(shape) == "chart":
            chart = PptxTableExtractor._chart(shape, page_index, region_id)
            if chart is not None:
                tables.append(chart)
                return
            findings.append(
                finding(
                    TableFindingCode.EMPTY_TABLE,
                    "A chart without its numbers in the file was not returned.",
                    page_index,
                    region_id,
                )
            )
            return
        table, shortened = PptxTableExtractor._grid(
            shape, page_index, region_id, pictures
        )
        if shortened:
            findings.append(
                finding(
                    TableFindingCode.SPAN_SHORTENED,
                    "A cell's span ran past the table or into another cell and was "
                    "shortened.",
                    page_index,
                    region_id,
                )
            )
        if table is None:
            findings.append(
                finding(
                    TableFindingCode.EMPTY_TABLE,
                    "A table with no text in any cell was not returned.",
                    page_index,
                    region_id,
                )
            )
        else:
            tables.append(table)

    @staticmethod
    def _chart(
        shape: Any, page_index: int, region_id: str | None
    ) -> ExtractedTable | None:
        """The chart's numbers as a table; None when the file does not keep them."""
        try:
            space = getattr(shape.chart_part, "_element", None)
        except (KeyError, ValueError):  # Its part is not in the file.
            space = None
        cells = () if space is None else chart_cells(space)
        if not cells:
            return None
        return ExtractedTable(
            cells=cells,
            row_count=cells[-1].row + 1,
            column_count=cells[-1].column + 1,
            page_index=page_index,
            region_id=region_id,
            method="declared",
            caption=chart_title(space) or PptxTableExtractor._caption(shape),
        )

    @staticmethod
    def _grid(
        shape: Any,
        page_index: int,
        region_id: str | None,
        pictures: list[tuple[str, BoundingBox]],
    ) -> tuple[ExtractedTable | None, bool]:
        """The table's grid; None when no cell has text, and whether a span was cut."""
        table = shape.table._tbl
        rows = table.findall(f"{A}tr")
        grid = table.find(f"{A}tblGrid")
        declared = 0 if grid is None else len(grid.findall(f"{A}gridCol"))
        row_count = len(rows)
        column_count = max(
            [declared, *(len(row.findall(f"{A}tc")) for row in rows)], default=0
        )
        starts: dict[tuple[int, int], str] = {}
        elements: dict[tuple[int, int], Any] = {}
        covered_texts: list[tuple[int, int, str]] = []
        wanted: dict[tuple[int, int], tuple[int, int]] = {}
        clipped = False
        for y, row in enumerate(rows):
            for x, cell in enumerate(row.findall(f"{A}tc")):
                body = cell.find(f"{A}txBody")
                text = (None if body is None else body_text(body)) or ""
                if cell.get("hMerge") in _TRUE or cell.get("vMerge") in _TRUE:
                    if text.strip():
                        covered_texts.append((y, x, text))
                    continue
                want_rows = PptxTableExtractor._span(cell.get("rowSpan"))
                want_columns = PptxTableExtractor._span(cell.get("gridSpan"))
                fitted = (
                    min(want_rows, row_count - y),
                    min(want_columns, column_count - x),
                )
                clipped = clipped or fitted != (want_rows, want_columns)
                wanted[(y, x)] = fitted
                starts[(y, x)] = text
                elements[(y, x)] = cell
        spans, shortened = place_spans(wanted)
        owner = {
            (inner, other): start
            for start, (rows_spanned, columns_spanned) in spans.items()
            for inner in range(start[0], start[0] + rows_spanned)
            for other in range(start[1], start[1] + columns_spanned)
        }
        texts = dict(starts)
        for y, x, text in covered_texts:
            start = owner.get((y, x))
            if start is None:
                spans[(y, x)] = (1, 1)  # A covered position no merge reaches.
                texts[(y, x)] = text
            else:
                texts[start] = f"{texts[start]}\n{text}" if texts[start] else text
        if not any(text.strip() for text in texts.values()):
            return None, shortened or clipped
        properties = table.find(f"{A}tblPr")
        first_row = properties is not None and properties.get("firstRow") in _TRUE
        first_column = properties is not None and properties.get("firstCol") in _TRUE

        def filled(row: int) -> list[FilledCell]:
            return [
                PptxTableExtractor._filled(element, x, *spans[(y, x)])
                for (y, x), element in elements.items()
                if y == row and texts[(y, x)].strip()
            ]

        headers = max(
            int(first_row),
            header_rows(filled, row_count, column_count, known=first_row),
        )
        images = (
            pictures_by_cell(PptxTableExtractor._boxes(shape, spans), pictures)
            if pictures
            else {}
        )
        cells = tuple(
            TableCell(
                row=y,
                column=x,
                row_span=spans[(y, x)][0],
                column_span=spans[(y, x)][1],
                text=texts[(y, x)],
                header=y < headers or (first_column and x == 0),
                image_region_ids=images.get((y, x), ()),
            )
            for y, x in sorted(spans)
        )
        return (
            ExtractedTable(
                cells=cells,
                row_count=row_count,
                column_count=column_count,
                page_index=page_index,
                region_id=region_id,
                method="declared",
                caption=PptxTableExtractor._caption(shape),
            ),
            shortened or clipped,
        )

    @staticmethod
    def _boxes(
        shape: Any, spans: dict[tuple[int, int], tuple[int, int]]
    ) -> dict[tuple[int, int], BoundingBox]:
        """Where each cell is on its slide, in points; none for a table in a group,
        whose own place is relative to the group, or without its sizes."""
        table = shape.table
        if shape.element.getparent().tag != f"{P}spTree" or shape.left is None:
            return {}
        try:
            xs = list(accumulate((c.width for c in table.columns), initial=shape.left))
            ys = list(accumulate((r.height for r in table.rows), initial=shape.top))
        except (TypeError, ValueError):
            return {}
        return {
            (y, x): (
                xs[x] / 12700,
                ys[y] / 12700,
                xs[min(x + width, len(xs) - 1)] / 12700,
                ys[min(y + height, len(ys) - 1)] / 12700,
            )
            for (y, x), (height, width) in spans.items()
            if x < len(xs) and y < len(ys)
        }

    @staticmethod
    def _filled(cell: Any, column: int, height: int, width: int) -> FilledCell:
        """A cell with text as the header rule takes it."""
        bold = [
            (properties := run.find(f"{A}rPr")) is not None
            and properties.get("b") in _TRUE
            for run in cell.iter(f"{A}r")
            if (run.findtext(f"{A}t") or "").strip()
        ]
        return FilledCell(
            column=column,
            width=width,
            height=height,
            merged=width > 1 or height > 1,
            bold=bool(bold) and all(bold),
            colours=frozenset({PptxTableExtractor._colour(cell)}),
        )

    @staticmethod
    def _colour(cell: Any) -> tuple[str, ...] | None:
        """The colours of the cell's own background; None without one, and for white."""
        properties = cell.find(f"{A}tcPr")
        for name in ("solidFill", "gradFill", "pattFill"):
            fill = None if properties is None else properties.find(f"{A}{name}")
            if fill is not None:
                values = (part.get("val") for part in fill.iter())
                colours = tuple(value for value in values if value)
                return None if colours in (("FFFFFF",), ("bg1",)) else colours
        return None

    @staticmethod
    def _span(value: str | None) -> int:
        """A gridSpan or rowSpan; 1 when absent or invalid."""
        digits = (value or "").strip()
        if not digits.isdigit():
            return 1
        return max(1, int(digits[:6]))

    @staticmethod
    def _caption(shape: Any) -> str | None:
        names = shape.element.findall(f"{P}nvGraphicFramePr/{P}cNvPr")
        if not names:
            return None
        return names[0].get("title") or names[0].get("descr") or None

    @staticmethod
    def _hidden(page_index: int) -> TableExtractFinding:
        return finding(
            TableFindingCode.HIDDEN_SLIDE,
            "This slide is hidden in slide shows; its tables were read.",
            page_index,
        )
