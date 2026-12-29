"""Join the parts of a PDF table that continues on the next page."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from ..models import ExtractedTable
from ...layout_analysis.map_analysis.repeated_margin.models import RepeatedMarginResult
from ...layout_analysis.models import (
    LayoutAnalysisResult,
    LayoutRegion,
    PdfPageLocation,
)
from ...shared.captions import caption_label
from ...shared.pdf_geometry import DisplayedBox, contains_center

# Points by which the same place, or the same width, may differ on two pages.
_SLACK = 3

# Gives the texts of regions, by their IDs.
type RegionTexts = Callable[[tuple[str, ...]], Mapping[str, str]]


@dataclass(frozen=True, slots=True)
class _Placed:
    """A layout region of a page, with its box."""

    region: LayoutRegion
    box: DisplayedBox


@dataclass(slots=True)
class _Whole:
    """The parts of a table so far, each with how many of its first rows repeat the header."""

    parts: list[tuple[ExtractedTable, int]]
    header_rows: int

    def table(self) -> ExtractedTable:
        first = self.parts[0][0]
        if len(self.parts) == 1:
            return first
        cells = []
        rows = 0
        for part, repeated in self.parts:
            for cell in part.cells:
                if cell.row >= repeated:
                    row = cell.row - repeated + rows
                    header = cell.header or row < self.header_rows
                    cells.append(cell.model_copy(update={"row": row, "header": header}))
            rows += part.row_count - repeated
        return ExtractedTable(
            cells=tuple(cells),
            row_count=rows,
            column_count=first.column_count,
            page_index=first.page_index,
            region_id=first.region_id,
            method=first.method,
            caption=first.caption,
        )


def join_over_pages(
    tables: Sequence[ExtractedTable],
    layout: LayoutAnalysisResult,
    margins: RepeatedMarginResult | None,
    read: RegionTexts,
) -> tuple[ExtractedTable, ...]:
    """The tables, with each one that continues on the next page as one table.

    Two tables are parts of one when only a page break is between them, they have the
    same width and number of columns, and the second has no other header. The first is
    then the last thing on its page, and the second the first on the next. Left aside
    are ``margins``, pictures at the same place on both pages, and a line over the second
    that starts as the first one's caption does ("Table 3 (continued)"). First rows
    that both have are the header, and are kept once.
    """
    pages = _pages(layout, margins)
    placed = {item.region.id: (page, item) for page in pages for item in pages[page]}
    in_region: dict[str | None, int] = {}
    for table in tables:
        in_region[table.region_id] = in_region.get(table.region_id, 0) + 1

    wholes: list[_Whole] = []
    # The tables with a part on a page, by the page's number.
    on_page: dict[int, list[tuple[_Whole, _Placed]]] = {}
    for table in tables:
        page, place = placed.get(table.region_id or "", (0, None))
        whole = None
        if place is not None and in_region[table.region_id] == 1:
            for candidate, above in on_page.get(page - 1, []):
                repeated = _repeated_rows(candidate, table)
                if repeated is not None and _only_a_page_break_between(
                    above, pages[page - 1], place, pages[page], read
                ):
                    whole = candidate
                    whole.parts.append((table, repeated))
                    whole.header_rows = whole.header_rows or repeated
                    break
        if whole is None:
            whole = _Whole([(table, 0)], table.header_row_count())
            wholes.append(whole)
        if place is not None and in_region[table.region_id] == 1:
            on_page.setdefault(page, []).append((whole, place))
    return tuple(whole.table() for whole in wholes)


def _pages(
    layout: LayoutAnalysisResult, margins: RepeatedMarginResult | None
) -> dict[int, list[_Placed]]:
    """The regions of each PDF page, by its number, without repeated headers and footers."""
    numbers = {
        surface.id_: surface.location.page_number
        for surface in layout.surfaces
        if isinstance(surface.location, PdfPageLocation)
    }
    repeated = {
        region
        for group in (() if margins is None else margins.groups)
        for region in group.region_ids
    }
    pages: dict[int, list[_Placed]] = {}
    for region in layout.regions:
        number = numbers.get(region.surface_id)
        if number is not None and region.bbox is not None and region.id not in repeated:
            pages.setdefault(number, []).append(_Placed(region, region.bbox))
    return pages


def _only_a_page_break_between(
    above: _Placed,
    above_page: list[_Placed],
    below: _Placed,
    below_page: list[_Placed],
    read: RegionTexts,
) -> bool:
    """Whether two tables of the same width have nothing between them, on a page and on the next."""

    def width(item: _Placed) -> float:
        return item.box[2] - item.box[0]

    if abs(width(above) - width(below)) > _SLACK:
        return False
    if any(
        item.box[3] > above.box[1] + _SLACK
        and not contains_center(above.box, item.box)
        and not _is_on(item, below_page)
        for item in above_page
    ):
        return False
    over = [
        item
        for item in below_page
        if item.box[1] < below.box[3] - _SLACK
        and not contains_center(below.box, item.box)
        and not _is_on(item, above_page)
    ]
    if not over:
        return True
    titles = [item for item in above_page if item.box[3] <= above.box[1] + _SLACK]
    if len(over) > 1 or not titles:
        return False
    title = max(titles, key=lambda item: item.box[3]).region.id
    texts = read((title, over[0].region.id))
    label = caption_label(texts.get(title, ""))
    line = texts.get(over[0].region.id, "").strip()
    return label is not None and "\n" not in line and caption_label(line) == label


def _is_on(item: _Placed, page: list[_Placed]) -> bool:
    """Whether a picture is on another page too, at the same place, such as a logo."""
    return any(
        item.region.kind == other.region.kind == "image"
        and all(abs(a - b) <= _SLACK for a, b in zip(item.box, other.box))
        for other in page
    )


def _repeated_rows(whole: _Whole, table: ExtractedTable) -> int | None:
    """How many of a table's first rows repeat the header; None when it is not the next part.

    A header is known when the extractor found one, or once a part repeated it.
    """
    first, _ = whole.parts[0]
    if table.column_count != first.column_count:
        return None
    header, rows = _rows(first), _rows(table)
    repeated = 0
    for mine, own in zip(header, rows):
        if mine != own or not any(text for *_, text in own):
            break
        repeated += 1
    # A cell that goes on under these rows is not part of a header.
    while any(cell.row < repeated < cell.row + cell.row_span for cell in table.cells):
        repeated -= 1
    if whole.header_rows:
        repeated = whole.header_rows if repeated >= whole.header_rows else 0
    if repeated == table.row_count or table.header_row_count() > repeated:
        return None
    previous, skipped = whole.parts[-1]
    if len(whole.parts) == 1:
        skipped = whole.header_rows or repeated
    same = _same_form(_rows(previous)[skipped:], rows[repeated:])
    return None if same else repeated


# A row's cells: column, rows and columns covered, and text.
type _Row = list[tuple[int, int, int, str]]


def _rows(table: ExtractedTable) -> list[_Row]:
    rows: list[_Row] = [[] for _ in range(table.row_count)]
    for cell in table.cells:
        text = " ".join(cell.text.split())
        rows[cell.row].append((cell.column, cell.row_span, cell.column_span, text))
    return rows


def _same_form(first: list[_Row], second: list[_Row]) -> bool:
    """Whether the rows start with the same labels, as a form does that is on every page."""

    def label(row: _Row) -> str:
        return row[0][3] if row and row[0][0] == 0 else ""

    pairs = [(label(a), label(b)) for a, b in zip(first, second)]
    pairs = [pair for pair in pairs if all(pair)]
    same = {a for a, b in pairs if a == b}
    return len(same) > 1 and 2 * sum(a == b for a, b in pairs) > len(pairs)
