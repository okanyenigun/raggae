"""Plain positional ordering: top to bottom, then left to right."""

import asyncio
from typing import Literal
from .models import ReadingOrderEdge, ReadingOrderResult
from ...models import LayoutAnalysisResult, LayoutFinding

type Basis = Literal["position", "page_order"]


class PlainReadingOrderResolver:
    """Sort each page's regions by top edge, then left edge, and link them in turn.

    The simplest order: no columns, no gaps, no rules. Regions side by side on
    the same line are read left to right (right to left for direction="rtl"),
    so a two-column page is read across both columns, line by line. Every
    link has basis "position". Regions sharing exactly the same top-left
    corner stay unresolved as a group. Pages follow their order in the map.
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
        return "layout_analysis_plain_reading_order"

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
        if all(
            surface.width is None and surface.height is None
            for surface in layout.surfaces
        ):
            return ReadingOrderResult(
                outcome="not_applicable",
                findings=layout.findings
                + (
                    LayoutFinding(
                        code="layout.order.no_geometry",
                        message="Native document structure has no page rectangles; positional ordering does not apply.",
                    ),
                ),
            )

        by_surface: dict[str, dict[tuple[float, float], list[str]]] = {
            surface.id_: {} for surface in layout.surfaces
        }
        unlocated = []
        for region in layout.regions:
            if region.bbox is None:
                unlocated.append(region.id)
                continue
            left, top, right, _ = region.bbox
            corner = (top, -right if direction == "rtl" else left)
            by_surface[region.surface_id].setdefault(corner, []).append(region.id)
        findings = list(layout.findings)
        if unlocated:
            findings.append(
                LayoutFinding(
                    code="layout.order.no_geometry",
                    message="Some regions have no page rectangles and remain unordered.",
                )
            )

        groups: list[tuple[str, ...]] = []
        boundaries: list[Basis] = []
        for surface in layout.surfaces:
            corners = by_surface[surface.id_]
            if not corners:
                continue
            ordered = [tuple(corners[corner]) for corner in sorted(corners)]
            if any(len(group) > 1 for group in ordered):
                findings.append(
                    LayoutFinding(
                        code="layout.order.unresolved",
                        surface_id=surface.id_,
                        message="Some regions share the same top-left corner; their internal order is unresolved.",
                    )
                )
            if groups:
                boundaries.append("page_order")
            groups.extend(ordered)
            boundaries.extend("position" for _ in ordered[1:])

        edges: list[ReadingOrderEdge] = []
        for before, after, basis in zip(groups, groups[1:], boundaries):
            # Same rule as the other resolvers: no all-to-all links between two
            # unresolved groups. Their members already remain unresolved.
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
        ) + tuple(unlocated)
        return ReadingOrderResult(
            outcome="partial" if findings or layout.outcome == "partial" else "success",
            edges=tuple(edges),
            unresolved_region_ids=unresolved,
            findings=tuple(findings),
        )
