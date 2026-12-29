"""Tables pdfplumber finds on PDF pages, from drawn lines or from text alignment."""

import asyncio
from bisect import bisect_left
from collections.abc import Sequence
from io import BytesIO
from math import isclose
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from ..models import (
    ExtractedTable,
    TableCell,
    TableExtractFinding,
    TableExtractMethod,
    TableExtractResult,
    TableFindingCode,
)
from ..utils import (
    failure,
    finding,
    finish,
    nothing_selected,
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
    LayoutSurface,
    PdfPageLocation,
)
from ...shared.artifacts import Artifact, password_message
from ...shared.pdf_geometry import assembled_text, contains_center, displayed_crop
from ...shared.pdf_open_tables import OpenTable, open_tables
from ...shared.sources import as_artifact

if TYPE_CHECKING:
    from pdfplumber.page import Page

type PdfplumberStrategy = Literal["all", "lines", "text"]


class PdfplumberTableExtractor:
    """Return the tables pdfplumber finds on PDF pages, as inferred grids.

    ``strategy="lines"`` finds the tables with drawn lines and rectangle
    edges. Closed cells give the grid as drawn: ``method="ruled"``. A table
    with horizontal lines only, one above and one below its header and at
    least one more, gets its columns from the gaps between the words:
    ``method="aligned"``. ``strategy="text"`` builds each grid from where the
    words sit, also ``"aligned"``. ``strategy="all"`` does both: first the
    tables with lines, then the others among the characters none of those
    holds, so no text is in two tables; the tables come top to bottom, each
    with its own ``method``. Except for tables with horizontal lines only, all
    are pdfplumber's ``find_tables()`` with its default settings. A grid is a
    hypothesis: the lines strategy misses tables with fewer lines, and the
    text strategy also turns ordinary text into rows and cuts words at cell
    edges. The text strategy makes each gap between text lines a row; rows
    with no text are dropped from its grids, while ``ruled`` grids keep their
    empty rows, which were drawn.

    The default (``strategy=None``) depends on the layout. With a layout it
    is ``"all"``: only the selected regions are searched, so each table
    region is read the way it is drawn. Without one it is ``"lines"``: on a
    whole page the text strategy turns ordinary paragraphs into tables, so
    it runs only when asked for.

    Without a layout: the tables found on each page's visible area, in
    pdfplumber's order (top to bottom), with the page's zero-based
    ``page_index``. A cell that spans several of the grid's row or column
    bands gets that ``row_span`` or ``column_span``; a span that would cover
    another cell is shortened (``span_shortened``). The PDF declares neither
    headers nor captions: no table has a caption, and the only header cells are
    those between the first two lines of a table with horizontal lines only.
    A cell's text is the stored characters whose centers lie in it,
    assembled as ``PdfplumberTextReader`` assembles them; no OCR. A grid with
    no text in any cell is not returned (``empty_table``); a document without
    tables gets ``empty``.

    With a layout: tables are searched inside each requested rectangle, in
    the coordinates ``NativePdfLayoutAnalyzer`` and ``VisualLayoutAnalyzer``
    use (displayed crop, top-left origin, points, rotation and UserUnit
    applied). Each table found there gets the region's ID; none gives
    ``empty``. Without ``region_ids`` only table regions are used; explicit
    ``region_ids`` of any kind are searched. As in the text reader, regions
    sharing characters are both refused (``selection_overlap``); a region
    that is not on a PDF page gets ``selection_unsupported``, one on a page
    of another size ``layout_mismatch``, one past the last page
    ``page_missing``.

    Passwords come from the ``Artifact``. A page that cannot be read gets
    ``page_unreadable`` and the other pages are kept.
    """

    # Cell edges come from the same snapped intersections, so they match exactly;
    # the tolerance only absorbs floating-point noise.
    _EDGE_TOLERANCE = 1e-3
    # Points around a region in which its table's border lines are looked for: the region
    # ends on those lines, and rounding can leave one just outside it.
    _BORDER_MARGIN = 0.5

    _INFORMATIONAL = frozenset(
        {
            TableFindingCode.EMPTY,
            TableFindingCode.NOTHING_SELECTED,
            TableFindingCode.EMPTY_TABLE,
            TableFindingCode.SPAN_SHORTENED,
        }
    )

    def __init__(self, *, strategy: PdfplumberStrategy | None = None) -> None:
        if strategy is not None:
            if not isinstance(strategy, str):
                raise TypeError("strategy must be a string or None")
            if strategy not in ("all", "lines", "text"):
                raise ValueError("strategy must be 'all', 'lines', or 'text'")
        self._strategy: PdfplumberStrategy | None = strategy

    @property
    def name(self) -> str:
        return "table_extractor_pdfplumber"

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
        if b"%PDF-" not in data[:1024]:
            return TableExtractResult(
                extractor=self.name,
                outcome="not_applicable",
                findings=(
                    finding(
                        TableFindingCode.NOT_APPLICABLE, "Source has no PDF header."
                    ),
                ),
            )
        surfaces = {} if layout is None else {s.id_: s for s in layout.surfaces}
        return self._extract_pdf(
            data, artifact.password, surfaces, selected, picture_regions(layout)
        )

    def _extract_pdf(
        self,
        data: bytes,
        password: str | None,
        surfaces: dict[str, LayoutSurface],
        selected: tuple[LayoutRegion, ...] | None,
        drawn: tuple[LayoutRegion, ...],
    ) -> TableExtractResult:
        try:
            import pdfplumber
            from pdfminer.pdfdocument import PDFPasswordIncorrect
            from pdfminer.pdfpage import PDFPage
            from pdfminer.pdftypes import PDFException
            from pdfminer.psparser import PSException
            from pdfplumber.page import Page
            from pdfplumber.utils.exceptions import (
                MalformedPDFException,
                PdfminerException,
            )
        except ImportError as error:
            raise ImportError(
                "PDF table extraction requires: pip install 'raggae[text-pdf]'"
            ) from error
        parse_errors = (
            PDFException,
            PSException,
            PdfminerException,
            MalformedPDFException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            OverflowError,
            RecursionError,
            OSError,
        )
        tables: list[ExtractedTable] = []
        findings: list[TableExtractFinding] = []
        completed = 0
        pending: dict[int, list[LayoutRegion]] = {}
        if selected is not None:
            for region in selected:
                location = surfaces[region.surface_id].location
                if not isinstance(location, PdfPageLocation):
                    findings.append(
                        finding(
                            TableFindingCode.SELECTION_UNSUPPORTED,
                            "Selection is not a region on a PDF page.",
                            region_id=region.id,
                        )
                    )
                    continue
                pending.setdefault(location.page_number, []).append(region)
            if not pending:
                return finish(self.name, [], findings, 0, self._INFORMATIONAL)

        pending_code = TableFindingCode.PAGE_MISSING
        pending_message = "Requested page does not exist in this PDF."
        with BytesIO(data) as stream:
            try:
                document = pdfplumber.open(
                    stream, password=password, strict_metadata=True
                )
            except parse_errors as error:
                cause = (
                    error.args[0]
                    if isinstance(error, PdfminerException) and error.args
                    else error
                )
                if isinstance(cause, PDFPasswordIncorrect):
                    code = (
                        TableFindingCode.INVALID_PASSWORD
                        if password
                        else TableFindingCode.PASSWORD_REQUIRED
                    )
                    return failure(
                        self.name,
                        code,
                        password_message(password),
                    )
                return failure(
                    self.name,
                    TableFindingCode.DECODE_FAILED,
                    "PDF could not be opened.",
                )
            try:
                # Parse only requested pages and release each page promptly;
                # PDF.pages would materialize every page.
                for number, raw_page in enumerate(
                    PDFPage.create_pages(document.doc), 1
                ):
                    if selected is not None and number not in pending:
                        continue
                    regions = pending.pop(number) if selected is not None else None
                    page = None
                    try:
                        page = Page(document, raw_page, page_number=number)
                        page_tables, page_findings, page_completed = self._page(
                            page, regions, surfaces, drawn
                        )
                    except parse_errors:
                        for region in regions if regions is not None else (None,):
                            findings.append(
                                finding(
                                    TableFindingCode.PAGE_UNREADABLE,
                                    "Tables on this PDF page could not be read.",
                                    number - 1,
                                    None if region is None else region.id,
                                )
                            )
                    else:
                        tables.extend(page_tables)
                        findings.extend(page_findings)
                        completed += page_completed
                    finally:
                        if page is not None:
                            page.close()
                    if selected is not None and not pending:
                        break
            except parse_errors:
                pending_code = TableFindingCode.DECODE_FAILED
                pending_message = "PDF page traversal could not finish."
                findings.append(finding(pending_code, pending_message))
            finally:
                document.flush_cache()

        for number, regions in pending.items():
            for region in regions:
                findings.append(
                    finding(pending_code, pending_message, number - 1, region.id)
                )
        if not completed and not findings:
            findings.append(
                finding(TableFindingCode.NO_PAGES, "PDF contains no usable pages.")
            )
        elif selected is None and completed and not tables and not findings:
            findings.append(
                finding(TableFindingCode.EMPTY, "No tables were found in the document.")
            )
        return finish(self.name, tables, findings, completed, self._INFORMATIONAL)

    def _page(
        self,
        page: "Page",
        regions: list[LayoutRegion] | None,
        surfaces: dict[str, LayoutSurface],
        drawn: tuple[LayoutRegion, ...],
    ) -> tuple[list[ExtractedTable], list[TableExtractFinding], int]:
        crop, unit = displayed_crop(page)
        width, height = (crop[2] - crop[0]) * unit, (crop[3] - crop[1]) * unit
        page_index = page.page_number - 1
        findings: list[TableExtractFinding] = []
        scopes: list[tuple[str | None, BoundingBox]] = []

        def on_page(bbox: BoundingBox) -> BoundingBox:
            """A layout region's box, which starts at the visible area, on pdfplumber's page."""
            left, top, right, bottom = bbox
            return (
                max(crop[0], crop[0] + left / unit),
                max(crop[1], crop[1] + top / unit),
                min(crop[2], crop[0] + right / unit),
                min(crop[3], crop[1] + bottom / unit),
            )

        if regions is None:
            scopes.append((None, crop))
        else:
            for region in regions:
                surface = surfaces[region.surface_id]
                if (
                    region.bbox is None
                    or surface.width is None
                    or surface.height is None
                    or not isclose(surface.width, width, abs_tol=0.01, rel_tol=1e-6)
                    or not isclose(surface.height, height, abs_tol=0.01, rel_tol=1e-6)
                ):
                    findings.append(
                        finding(
                            TableFindingCode.LAYOUT_MISMATCH,
                            "Layout dimensions do not match the source page.",
                            page_index,
                            region.id,
                        )
                    )
                    continue
                scopes.append((region.id, on_page(region.bbox)))
        if not scopes:
            return [], findings, 0

        # Each visible character belongs to the one scope holding its center;
        # scopes sharing a character are refused, as in the text reader.
        assignments: list[list[dict[str, Any]]] = [[] for _ in scopes]
        conflicts: set[int] = set()
        for char in page.chars:
            box = PdfplumberTableExtractor._box(char)
            if not contains_center(crop, box):
                continue
            owners = [
                index
                for index, (_, area) in enumerate(scopes)
                if contains_center(area, box)
            ]
            if len(owners) > 1:
                conflicts.update(owners)
            elif owners:
                assignments[owners[0]].append(char)

        here = {region.surface_id for region in regions or ()}
        pictures = [
            (picture.id, on_page(picture.bbox))
            for picture in drawn
            if picture.surface_id in here and picture.bbox is not None
        ]
        # The default searches regions both ways, whole pages only for lines.
        strategy = self._strategy or ("lines" if regions is None else "all")
        tables: list[ExtractedTable] = []
        completed = 0
        for index, (region_id, area) in enumerate(scopes):
            if index in conflicts:
                findings.append(
                    finding(
                        TableFindingCode.SELECTION_OVERLAP,
                        "Selected regions share source characters; neither was extracted.",
                        page_index,
                        region_id,
                    )
                )
                continue
            completed += 1
            margin = PdfplumberTableExtractor._BORDER_MARGIN
            bordered = (
                max(crop[0], area[0] - margin),
                max(crop[1], area[1] - margin),
                min(crop[2], area[2] + margin),
                min(crop[3], area[3] + margin),
            )
            found = PdfplumberTableExtractor._find(
                page.crop(area), page.crop(bordered), assignments[index], strategy
            )
            if not found and region_id is not None:
                findings.append(
                    finding(
                        TableFindingCode.EMPTY,
                        "No table was found in this area.",
                        page_index,
                        region_id,
                    )
                )
            shortened = False
            for backend_table, chars, method in found:
                if isinstance(backend_table, OpenTable):
                    cells = PdfplumberTableExtractor._open_cells(
                        backend_table, chars, pictures
                    )
                    rows = len(backend_table.row_edges) - 1
                    columns, cut = len(backend_table.column_edges) - 1, False
                else:
                    cells, rows, columns, cut = PdfplumberTableExtractor._grid(
                        backend_table.rows, chars, pictures
                    )
                shortened = shortened or cut
                if not any(cell.text.strip() for cell in cells):
                    findings.append(
                        finding(
                            TableFindingCode.EMPTY_TABLE,
                            "A table with no text in any cell was not returned.",
                            page_index,
                            region_id,
                        )
                    )
                    continue
                if method == "aligned":
                    cells, rows = PdfplumberTableExtractor._text_rows(cells, rows)
                tables.append(
                    ExtractedTable(
                        cells=tuple(cells),
                        row_count=rows,
                        column_count=columns,
                        page_index=page_index,
                        region_id=region_id,
                        method=method,
                    )
                )
            if shortened:
                findings.append(
                    finding(
                        TableFindingCode.SPAN_SHORTENED,
                        "A cell's span ran into another cell and was shortened.",
                        page_index,
                        region_id,
                    )
                )
        return tables, findings, completed

    @staticmethod
    def _find(
        area: Any,
        bordered: Any,
        chars: list[dict[str, Any]],
        strategy: PdfplumberStrategy,
    ) -> list[tuple[Any, list[dict[str, Any]], TableExtractMethod]]:
        """The tables found in an area, top to bottom, each with the characters
        its cells may hold and its method. ``bordered`` is the area with its
        border lines, for the ruled tables.

        With ``strategy="all"``, the text strategy runs only on the characters
        no ruled table holds, and its tables take their text only from them.
        """
        from pdfplumber.utils.text import extract_words

        found: list[tuple[Any, list[dict[str, Any]], TableExtractMethod]] = []
        if strategy in ("all", "lines"):
            closed = bordered.find_tables(
                {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
            )
            open_ = open_tables(bordered.edges, extract_words(chars), closed)
            found.extend((table, chars, "aligned") for table in open_)
            found.extend(
                (table, chars, "ruled")
                for table in closed
                if not any(contains_center(other.bbox, table.bbox) for other in open_)
            )
        if strategy in ("all", "text"):
            drawn = [table.bbox for table, _, _ in found]

            def free(item: dict[str, Any]) -> bool:
                box = PdfplumberTableExtractor._box(item)
                return not any(contains_center(bbox, box) for bbox in drawn)

            searched = (
                area.filter(
                    lambda item: item.get("object_type") != "char" or free(item)
                )
                if drawn
                else area
            )
            rest = [char for char in chars if free(char)]
            for table in searched.find_tables(
                {"vertical_strategy": "text", "horizontal_strategy": "text"}
            ):
                found.append((table, rest, "aligned"))
        found.sort(key=lambda item: (item[0].bbox[1], item[0].bbox[0]))
        return found

    @staticmethod
    def _grid(
        rows: Sequence[Any],
        chars: list[dict[str, Any]],
        pictures: list[tuple[str, BoundingBox]],
    ) -> tuple[list[TableCell], int, int, bool]:
        """Cells from pdfplumber's rows, spans measured against its bands.

        Each row lists, per column band, the cell box starting there or None.
        A box reaching over further bands spans them; a span stops before any
        position another cell starts at or already covers.
        """
        starts = {
            (r, c): box
            for r, row in enumerate(rows)
            for c, box in enumerate(row.cells)
            if box is not None
        }
        boxes = list(starts.values())
        tolerance = PdfplumberTableExtractor._EDGE_TOLERANCE
        tops = sorted({box[1] for box in boxes})
        lefts = sorted({box[0] for box in boxes})
        spans, shortened = place_spans(
            {
                (r, c): (
                    bisect_left(tops, box[3] - tolerance) - r,
                    bisect_left(lefts, box[2] - tolerance) - c,
                )
                for (r, c), box in starts.items()
            }
        )
        images = pictures_by_cell(starts, pictures)
        cells: list[TableCell] = []
        for (r, c), box in sorted(starts.items()):
            inside = [
                char
                for char in chars
                if box[0] <= (char["x0"] + char["x1"]) / 2 < box[2]
                and box[1] <= (char["top"] + char["bottom"]) / 2 < box[3]
            ]
            text = assembled_text(inside)
            row_span, column_span = spans[(r, c)]
            cells.append(
                TableCell(
                    row=r,
                    column=c,
                    row_span=row_span,
                    column_span=column_span,
                    text=text,
                    image_region_ids=images.get((r, c), ()),
                )
            )
        return cells, len(rows), len(lefts), shortened

    @staticmethod
    def _open_cells(
        table: OpenTable,
        chars: list[dict[str, Any]],
        pictures: list[tuple[str, BoundingBox]],
    ) -> list[TableCell]:
        """The cells of a table with horizontal lines only, each with the characters of its words."""
        images = pictures_by_cell(
            {
                (cell.row, cell.column): (
                    table.column_edges[cell.column],
                    table.row_edges[cell.row],
                    table.column_edges[cell.column + cell.column_span],
                    table.row_edges[cell.row + 1],
                )
                for cell in table.cells
            },
            pictures,
        )
        return [
            TableCell(
                row=cell.row,
                column=cell.column,
                column_span=cell.column_span,
                text=assembled_text(
                    char
                    for char in chars
                    if any(
                        contains_center(place, PdfplumberTableExtractor._box(char))
                        for place in cell.places
                    )
                ),
                header=cell.row < table.header_rows,
                image_region_ids=images.get((cell.row, cell.column), ()),
            )
            for cell in table.cells
        ]

    @staticmethod
    def _text_rows(
        cells: list[TableCell], row_count: int
    ) -> tuple[list[TableCell], int]:
        """The grid without its rows where no cell with text or a picture starts, renumbered.

        Cells starting in a dropped row hold neither and go with it; a cell
        spanning a dropped row spans one row fewer.
        """
        kept = sorted(
            {cell.row for cell in cells if cell.text.strip() or cell.image_region_ids}
        )
        number = {row: index for index, row in enumerate(kept)}
        return [
            cell.model_copy(
                update={
                    "row": number[cell.row],
                    "row_span": sum(
                        row in number
                        for row in range(cell.row, cell.row + cell.row_span)
                    ),
                }
            )
            for cell in cells
            if cell.row in number
        ], len(kept)

    @staticmethod
    def _box(char: dict[str, Any]) -> tuple[float, float, float, float]:
        return (
            float(char["x0"]),
            float(char["top"]),
            float(char["x1"]),
            float(char["bottom"]),
        )
