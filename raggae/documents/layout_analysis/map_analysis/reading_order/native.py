"""Declared-order and cell-position ordering, from what the map already states."""

import asyncio
from typing import Literal
from .models import ReadingOrderEdge, ReadingOrderResult
from ...models import (
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutRegion,
    LayoutSurface,
    XlsxDrawingLocation,
    XlsxRangeLocation,
)
from ...utils import cell_bounds

type Basis = Literal["native_order", "cell_position", "page_order"]


class NativeReadingOrderResolver:
    """Order regions from the positions the map already states.

    Word and HTML flows, and the pages of a tagged PDF, follow each region's
    native_order. Excel sheets follow each range's top-left cell, or a
    drawing's anchor cell: rows first, then columns, right to left for
    direction="rtl". Surfaces follow their order in the map. A region without
    a position stays unordered; regions sharing a position stay unresolved as
    a group. A map with page sizes and no native positions (an untagged PDF,
    slides, images) is the geometric resolver's job: not_applicable.
    """

    def __init__(self, *, direction: Literal["ltr", "rtl"] = "ltr") -> None:
        if direction not in ("ltr", "rtl"):
            raise ValueError("direction must be 'ltr' or 'rtl'")
        self._direction: Literal["ltr", "rtl"] = direction

    @property
    def direction(self) -> Literal["ltr", "rtl"]:
        return self._direction

    @property
    def name(self) -> str:
        return "layout_analysis_native_reading_order"

    async def resolve_order_async(
        self, layout: LayoutAnalysisResult
    ) -> ReadingOrderResult:
        """``resolve_order``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.resolve_order, layout)

    def resolve_order(self, layout: LayoutAnalysisResult) -> ReadingOrderResult:
        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        direction = self._direction
        if layout.outcome in ("failed", "not_applicable"):
            return ReadingOrderResult(outcome=layout.outcome, findings=layout.findings)

        if any(
            surface.width is not None or surface.height is not None
            for surface in layout.surfaces
        ) and all(region.native_order is None for region in layout.regions):
            return ReadingOrderResult(
                outcome="not_applicable",
                findings=layout.findings
                + (
                    LayoutFinding(
                        code="layout.order.no_native_order",
                        message="The map has page rectangles and no native positions; native ordering does not apply.",
                    ),
                ),
            )

        by_surface: dict[str, list[LayoutRegion]] = {
            surface.id_: [] for surface in layout.surfaces
        }
        for region in layout.regions:
            by_surface[region.surface_id].append(region)

        groups: list[tuple[str, ...]] = []
        boundaries: list[Basis] = []
        unplaced: list[str] = []
        findings = list(layout.findings)
        for surface in layout.surfaces:
            regions = by_surface[surface.id_]
            if not regions:
                continue
            basis: Basis = (
                "cell_position" if surface.kind == "sheet" else "native_order"
            )
            positions: dict[tuple[int, int], list[str]] = {}
            missing: list[str] = []
            for region in regions:
                position = self._position(region, surface, direction)
                if position is None:
                    missing.append(region.id)
                else:
                    positions.setdefault(position, []).append(region.id)
            ordered = [tuple(positions[key]) for key in sorted(positions)]
            if missing:
                unplaced.extend(missing)
                findings.append(
                    LayoutFinding(
                        code="layout.order.unresolved",
                        surface_id=surface.id_,
                        message="Some regions have no native position; they remain unordered.",
                    )
                )
            if any(len(group) > 1 for group in ordered):
                findings.append(
                    LayoutFinding(
                        code="layout.order.unresolved",
                        surface_id=surface.id_,
                        message="Some regions share a native position; their internal order is unresolved.",
                    )
                )
            if not ordered:
                continue
            if groups:
                boundaries.append("page_order")
            groups.extend(ordered)
            boundaries.extend(basis for _ in ordered[1:])

        edges: list[ReadingOrderEdge] = []
        for before, after, basis in zip(groups, groups[1:], boundaries):
            # Same rule as the geometric resolver: no all-to-all links between
            # two unresolved groups. Their members already remain unresolved.
            if len(before) > 1 and len(after) > 1:
                continue
            edges.extend(
                ReadingOrderEdge(
                    before_region_id=first, after_region_id=second, basis=basis
                )
                for first in before
                for second in after
            )
        unresolved = tuple(
            identifier for group in groups if len(group) > 1 for identifier in group
        ) + tuple(unplaced)
        return ReadingOrderResult(
            outcome="partial" if findings or layout.outcome == "partial" else "success",
            edges=tuple(edges),
            unresolved_region_ids=unresolved,
            findings=tuple(findings),
        )

    @staticmethod
    def _position(
        region: LayoutRegion,
        surface: LayoutSurface,
        direction: Literal["ltr", "rtl"],
    ) -> tuple[int, int] | None:
        if surface.kind != "sheet":
            if region.native_order is None:
                return None
            return (region.native_order, 0)
        if isinstance(region.location, XlsxRangeLocation):
            cell: str | None = region.location.cell_range.split(":")[0]
        elif isinstance(region.location, XlsxDrawingLocation):
            cell = region.location.anchor_cell
        else:
            cell = None
        if cell is None:
            return None
        # The location models already validated the reference with cell_bounds.
        column, row = cell_bounds(cell)
        return (row, -column if direction == "rtl" else column)
