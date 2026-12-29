"""Helpers shared by the table extractors: sources, findings, region selection, outcomes."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from functools import wraps
from io import BytesIO
from pathlib import Path
from typing import Any
from stat import S_ISREG
from zipfile import BadZipFile, ZipFile
from .models import (
    ExtractedTable,
    TableExtractFinding,
    TableExtractResult,
    TableFindingCode,
)
from ..layout_analysis.models import LayoutAnalysisResult, LayoutRegion
from ..shared.artifacts import Artifact
from ..shared.sources import as_artifact, select_regions


def finding(
    code: TableFindingCode,
    message: str,
    page_index: int | None = None,
    region_id: str | None = None,
) -> TableExtractFinding:
    return TableExtractFinding(
        code=code, message=message, page_index=page_index, region_id=region_id
    )


def failure(extractor: str, code: TableFindingCode, message: str) -> TableExtractResult:
    return TableExtractResult(
        extractor=extractor, outcome="failed", findings=(finding(code, message),)
    )


def extracts_whole_documents[**P](
    extract: Callable[P, TableExtractResult],
) -> Callable[P, TableExtractResult]:
    """Decorate the ``extract`` of an extractor that cannot work by region.

    Given a layout and no ``region_ids``, it extracts from the whole document,
    and a ``layout_not_used`` finding says so. Named regions are still refused:
    a caller who asked for some regions must not get the rest.
    """

    @wraps(extract)
    def whole(*args: P.args, **kwargs: P.kwargs) -> TableExtractResult:
        layout: Any = kwargs.get("layout")
        if layout is None or kwargs.get("region_ids") is not None:
            return extract(*args, **kwargs)
        select_regions(layout, None)  # Only to check it.
        kwargs["layout"] = None
        result = extract(*args, **kwargs)
        if result.outcome not in ("success", "partial"):
            return result
        note = finding(
            TableFindingCode.LAYOUT_NOT_USED,
            "This extractor works on whole documents, so the layout was not used.",
        )
        return result.model_copy(update={"findings": (*result.findings, note)})

    return whole


def prepare_source(
    source: Path | str | bytes | Artifact,
    *,
    extractor: str,
    layout: LayoutAnalysisResult | None,
    region_ids: Sequence[str] | None,
    unsupported_message: str,
) -> Artifact | TableExtractResult:
    """Resolve the source and refuse any layout before the source is opened.

    For extractors that cannot work from layout regions: one
    ``selection_unsupported`` finding per selected region, or one without a
    region when the selection is empty.
    """
    artifact = as_artifact(source)
    selected = select_regions(layout, region_ids)
    if selected is None:
        return artifact
    return TableExtractResult(
        extractor=extractor,
        outcome="failed",
        findings=tuple(
            finding(
                TableFindingCode.SELECTION_UNSUPPORTED,
                unsupported_message,
                region_id=region.id,
            )
            for region in selected
        )
        or (finding(TableFindingCode.SELECTION_UNSUPPORTED, unsupported_message),),
    )


def select_table_regions(
    layout: LayoutAnalysisResult | None, region_ids: Sequence[str] | None
) -> tuple[LayoutRegion, ...] | None:
    """None without a layout; the table regions when no IDs are given; else exactly the IDs.

    Explicit IDs are honoured whatever their kind, so a caller can ask for the
    tables inside any region.
    """
    selected = select_regions(layout, region_ids)
    if selected is not None and region_ids is None:
        selected = tuple(region for region in selected if region.kind == "table")
    return selected


def picture_regions(layout: LayoutAnalysisResult | None) -> tuple[LayoutRegion, ...]:
    """The layout's pictures, any of which may be in a table's cell."""
    if layout is None:
        return ()
    return tuple(region for region in layout.regions if region.kind == "image")


type _Box = tuple[float, float, float, float]


def pictures_by_cell(
    cells: Mapping[tuple[int, int], _Box], pictures: Iterable[tuple[str, _Box]]
) -> dict[tuple[int, int], tuple[str, ...]]:
    """The pictures in each cell, by where they are drawn: more than half of a picture is in its cell.

    One that covers several cells, such as a page's background, is in none.
    """
    found: dict[tuple[int, int], tuple[str, ...]] = {}
    for region_id, (left, top, right, bottom) in pictures:
        half = (right - left) * (bottom - top) / 2
        for at, cell in cells.items():
            width = min(right, cell[2]) - max(left, cell[0])
            height = min(bottom, cell[3]) - max(top, cell[1])
            if width > 0 and height > 0 and width * height > half:
                found[at] = (*found.get(at, ()), region_id)
                break
    return found


def nothing_selected(extractor: str, *, explicit: bool) -> TableExtractResult:
    """A valid request for zero regions: success, with a finding saying why.

    ``explicit`` is an empty ``region_ids``; otherwise the layout had no table
    regions to select by default.
    """
    message = (
        "No regions were selected, so nothing was extracted."
        if explicit
        else "The layout has no table regions, so nothing was extracted."
    )
    return TableExtractResult(
        extractor=extractor,
        outcome="success",
        findings=(finding(TableFindingCode.NOTHING_SELECTED, message),),
    )


def read_source(
    source: Artifact, extractor: str, *, allow_empty: bool = False
) -> bytes | TableExtractResult:
    """The source's bytes, or a failed result for a missing or irregular file.

    An empty source fails too, unless ``allow_empty`` (an empty text file is a
    valid, empty document).
    """
    try:
        if source.path is not None and not S_ISREG(source.path.stat().st_mode):
            return failure(
                extractor,
                TableFindingCode.SOURCE_UNREADABLE,
                "Source must be a regular file.",
            )
        data = source.read_bytes()
    except OSError:
        return failure(
            extractor, TableFindingCode.SOURCE_UNREADABLE, "Source could not be read."
        )
    if not data and not allow_empty:
        return failure(extractor, TableFindingCode.DECODE_FAILED, "Source is empty.")
    return data


def office_package(data: bytes, extractor: str) -> TableExtractResult | None:
    """A failed result when the bytes are not an Office package; None when they are."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            names = archive.namelist()
    except BadZipFile:
        names = []
    if not names or len(set(names)) != len(names) or "[Content_Types].xml" not in names:
        return failure(
            extractor,
            TableFindingCode.DECODE_FAILED,
            "Source is not a readable Office document package.",
        )
    return None


def place_spans(
    wanted: dict[tuple[int, int], tuple[int, int]],
) -> tuple[dict[tuple[int, int], tuple[int, int]], bool]:
    """Spans for cells listed at their top-left positions, none covering another.

    ``wanted`` maps each cell's ``(row, column)`` to the ``(rows, columns)`` it
    asks to cover. Row by row, a span stops before a position where another
    cell starts or that an earlier cell already covers. Returns each cell's
    placed span, and whether any span was shortened.
    """
    covered: set[tuple[int, int]] = set()
    placed: dict[tuple[int, int], tuple[int, int]] = {}
    shortened = False
    for (row, column), (want_rows, want_columns) in sorted(wanted.items()):
        columns = 1
        while (
            columns < want_columns
            and (row, column + columns) not in wanted
            and (row, column + columns) not in covered
        ):
            columns += 1
        rows = 1
        while rows < want_rows and all(
            (row + rows, other) not in wanted and (row + rows, other) not in covered
            for other in range(column, column + columns)
        ):
            rows += 1
        shortened = shortened or rows < want_rows or columns < want_columns
        covered.update(
            (inner, other)
            for inner in range(row, row + rows)
            for other in range(column, column + columns)
        )
        placed[(row, column)] = (rows, columns)
    return placed, shortened


def finish(
    extractor: str,
    tables: list[ExtractedTable],
    findings: list[TableExtractFinding],
    completed: int,
    informational: frozenset[TableFindingCode],
) -> TableExtractResult:
    """The result: partial when a non-informational finding exists, failed with no work."""
    incomplete = any(f.code not in informational for f in findings)
    return TableExtractResult(
        extractor=extractor,
        outcome=("partial" if incomplete else "success") if completed else "failed",
        tables=tuple(tables),
        findings=tuple(findings),
    )
