"""Show an Excel layout as HTML: each sheet's regions, as small grids or pictures, in boxes colored by kind."""

from html import escape
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any
from .flow_html import box, check_size, page, picture, text
from ...shared.artifacts import Artifact


if TYPE_CHECKING:
    from ..models import LayoutAnalysisResult


class XlsxRegionRenderer:
    """Turn an Excel layout into an HTML page, for a notebook or a browser.

    A sheet region is a cell range or a drawing, not a place on a printed page,
    so each sheet gets a title and its regions follow in the layout's order,
    each in a box colored by its kind and labelled with its ID, kind and range.
    A cell range is shown as a small grid with its column letters and row
    numbers, merged cells spanning as in the sheet; a picture is embedded,
    scaled down to ``max_picture_pixels``; a chart is shown as a note.

    Cells show their stored values: a formula shows its last calculated result,
    or nothing if the file was never calculated. A range longer than
    ``max_rows`` shows its first rows and says how many were left out. Values
    are escaped, so nothing in a sheet can act as HTML. Needs openpyxl:
    ``pip install 'raggae[layout-xlsx]'``. In a notebook::

        from IPython.display import HTML
        HTML(XlsxRegionRenderer().render("book.xlsx", layout))
    """

    _CELL = "border:1px solid #ccc;padding:2px 6px"
    _HEADER = "border:1px solid #ccc;padding:2px 6px;background:#F3F4F6;color:#6B7280;font-size:11px"

    def __init__(self, *, max_rows: int = 50, max_picture_pixels: int = 360) -> None:
        if not isinstance(max_rows, int) or isinstance(max_rows, bool):
            raise TypeError("max_rows must be an integer")
        if max_rows < 1:
            raise ValueError("max_rows must be at least 1")
        check_size(max_picture_pixels)
        self._max_rows = max_rows
        self._max_picture_pixels = max_picture_pixels

    def render(
        self, source: Path | str | bytes | Artifact, layout: "LayoutAnalysisResult"
    ) -> str:
        """The HTML of ``layout``'s sheets and regions, read from ``source``, the workbook it describes."""
        from ..models import (
            LayoutAnalysisResult,
            XlsxDrawingLocation,
            XlsxRangeLocation,
            XlsxSheetLocation,
        )

        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        if not layout.surfaces or not all(
            isinstance(surface.location, XlsxSheetLocation)
            for surface in layout.surfaces
        ):
            raise ValueError(
                "layout must be an Excel layout, as XlsxLayoutAnalyzer gives"
            )
        workbook = self._open(source)
        parts: list[str] = []
        for surface in layout.surfaces:
            location = surface.location
            assert isinstance(location, XlsxSheetLocation)
            if location.sheet_name not in workbook.sheetnames:
                raise ValueError("layout does not match the source workbook")
            sheet = workbook[location.sheet_name]
            parts.append(
                f'<div style="margin:14px 0 4px;font-weight:600">'
                f"Sheet {location.sheet_number}: {text(location.sheet_name)}</div>"
            )
            regions = [
                region for region in layout.regions if region.surface_id == surface.id_
            ]
            for region in sorted(regions, key=lambda region: region.native_order or 0):
                where = region.location
                if (
                    isinstance(where, XlsxRangeLocation)
                    and where.sheet_name == location.sheet_name
                ):
                    label, content = (
                        where.cell_range,
                        self._grid(sheet, where.cell_range),
                    )
                elif (
                    isinstance(where, XlsxDrawingLocation)
                    and where.sheet_name == location.sheet_name
                ):
                    label = (
                        f"{where.drawing_kind} at {where.anchor_cell}"
                        if where.anchor_cell
                        else where.drawing_kind
                    )
                    content = self._drawing(
                        sheet, where.drawing_kind, where.drawing_index
                    )
                else:
                    raise ValueError("layout does not match the source workbook")
                parts.append(box(f"{region.id} · {label}", region.kind, content))
        return page(parts)

    @staticmethod
    def _open(source: Path | str | bytes | Artifact) -> Any:
        try:
            from openpyxl import load_workbook
        except ImportError as error:
            raise ImportError(
                "Rendering an Excel layout requires: pip install 'raggae[layout-xlsx]'"
            ) from error
        if isinstance(source, bytes):
            data = source
        elif isinstance(source, Path | str):
            path = Path(source)
            if not S_ISREG(path.stat().st_mode):
                raise ValueError("source must be a regular file")
            data = path.read_bytes()
        elif isinstance(source, Artifact):
            data = source.read_bytes()
        else:
            raise TypeError("source must be a path, bytes, or Artifact")
        return load_workbook(BytesIO(data), data_only=True, keep_links=False)

    def _grid(self, sheet: Any, cell_range: str) -> str:
        """The range as a table with column letters and row numbers; merged cells span."""
        from openpyxl.utils import get_column_letter, range_boundaries

        first_column, first_row, last_column, last_row = range_boundaries(cell_range)
        if (
            first_column is None
            or first_row is None
            or last_column is None
            or last_row is None
        ):
            raise ValueError("layout does not match the source workbook")
        shown_last = min(last_row, first_row + self._max_rows - 1)
        spans: dict[tuple[int, int], tuple[int, int]] = {}
        covered: set[tuple[int, int]] = set()
        for merged in sheet.merged_cells.ranges:
            top, left = (
                max(merged.min_row, first_row),
                max(merged.min_col, first_column),
            )
            bottom, right = (
                min(merged.max_row, shown_last),
                min(merged.max_col, last_column),
            )
            if top > bottom or left > right:
                continue
            spans[(top, left)] = (bottom - top + 1, right - left + 1)
            covered.update(
                (row, column)
                for row in range(top, bottom + 1)
                for column in range(left, right + 1)
                if (row, column) != (top, left)
            )
        header = "".join(
            f'<th style="{self._HEADER}">{get_column_letter(column)}</th>'
            for column in range(first_column, last_column + 1)
        )
        rows = [f'<tr><th style="{self._HEADER}"></th>{header}</tr>']
        for row in range(first_row, shown_last + 1):
            cells = [f'<th style="{self._HEADER}">{row}</th>']
            for column in range(first_column, last_column + 1):
                if (row, column) in covered:
                    continue
                height, width = spans.get((row, column), (1, 1))
                attributes = (f' rowspan="{height}"' if height > 1 else "") + (
                    f' colspan="{width}"' if width > 1 else ""
                )
                value = sheet.cell(row=row, column=column).value
                cells.append(
                    f'<td style="{self._CELL}"{attributes}>{"" if value is None else text(str(value))}</td>'
                )
            rows.append(f"<tr>{''.join(cells)}</tr>")
        more = last_row - shown_last
        note = (
            f"<div><em>… {more} more row{'s' if more != 1 else ''} not shown</em></div>"
            if more > 0
            else ""
        )
        return f'<table style="border-collapse:collapse;font-size:13px">{"".join(rows)}</table>{note}'

    def _drawing(self, sheet: Any, kind: str, index: int) -> str:
        drawings = sheet._images if kind == "image" else sheet._charts
        if not 0 <= index < len(drawings):
            raise ValueError("layout does not match the source workbook")
        if kind != "image":
            return "<em>(a chart, not shown)</em>"
        try:
            data = drawings[index]._data()
        except (OSError, ValueError, AttributeError):
            data = b""
        shown = picture(data, self._max_picture_pixels)
        if shown is None:
            return f"<em>(a {escape(str(getattr(drawings[index], 'format', 'picture')))} picture that cannot be shown)</em>"
        return shown
