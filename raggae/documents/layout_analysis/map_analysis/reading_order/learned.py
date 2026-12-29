"""Learned reading order: a model ranks each page's region boxes."""

import asyncio
from collections.abc import Generator, Sequence
from typing import Any, Literal, cast
from .policy import LearnedReadingOrderPolicy
from .models import ReadingOrderEdge, ReadingOrderResult
from .services.base import ReadingOrderService, ScaledBox
from ...models import LayoutAnalysisResult, LayoutFinding

type Basis = Literal["model", "page_order"]
# The resolution: yields each page's scaled boxes, is sent their ranks, returns the result.
type _Steps = Generator[tuple[ScaledBox, ...], Sequence[int], ReadingOrderResult]


class LearnedReadingOrderResolver:
    """Order each page's regions with a learned model, through a service.

    The service gets one page's region boxes scaled to 0-1000, mirrored
    horizontally for direction="rtl" since the models read left to right, and
    returns a complete order. Every link it yields has basis "model". A model
    reports no doubt, so nothing comes back unresolved except regions without
    boxes and pages over the policy's region limit. Pages follow their order
    in the map.

    Configure it with a ``LearnedReadingOrderPolicy``, or with the policy's fields as keywords
    (``LearnedReadingOrderResolver(service, max_regions_per_surface=200)``), not both.
    """

    def __init__(
        self,
        service: ReadingOrderService,
        policy: LearnedReadingOrderPolicy | None = None,
        **settings: Any,
    ) -> None:
        if not isinstance(service, ReadingOrderService):
            raise TypeError("service must provide rank(boxes) and rank_async(boxes)")
        if policy is not None and settings:
            raise TypeError(
                "pass a LearnedReadingOrderPolicy or its fields as keywords, not both"
            )
        self._service = service
        self._policy = (
            policy if policy is not None else LearnedReadingOrderPolicy(**settings)
        )

    @property
    def policy(self) -> LearnedReadingOrderPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_learned_reading_order"

    def resolve_order(self, layout: LayoutAnalysisResult) -> ReadingOrderResult:
        steps = self._steps(layout)
        try:
            boxes = next(steps)
            while True:
                boxes = steps.send(self._service.rank(boxes))
        except StopIteration as done:
            return done.value
        finally:
            steps.close()

    async def resolve_order_async(
        self, layout: LayoutAnalysisResult
    ) -> ReadingOrderResult:
        """``resolve_order``, awaiting the service's ``rank_async``; each page's box work runs in a worker thread."""
        steps = self._steps(layout)
        try:
            done, value = await asyncio.to_thread(self._advance, steps, None)
            while not done:
                done, value = await asyncio.to_thread(
                    self._advance, steps, await self._service.rank_async(value)
                )
            return value
        finally:
            steps.close()

    @staticmethod
    def _advance(steps: _Steps, ranks: Sequence[int] | None) -> tuple[bool, Any]:
        """Run to the next page's boxes, or to the end: (done, boxes or result).

        A finished generator's StopIteration cannot cross a thread's future, so the end
        comes back as a value.
        """
        try:
            # A generator's first send must be None, before it has yielded anything.
            return False, steps.send(cast(Sequence[int], ranks))
        except StopIteration as finished:
            return True, finished.value

    def _steps(self, layout: LayoutAnalysisResult) -> _Steps:
        """The resolution, written once for both methods: yields each page's scaled boxes, is sent their ranks."""
        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        direction = self._policy.direction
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
                        message="Native document structure has no page rectangles; model ordering does not apply.",
                    ),
                ),
            )

        by_surface: dict[str, list[tuple[str, tuple[float, float, float, float]]]] = {
            surface.id_: [] for surface in layout.surfaces
        }
        unlocated = []
        for region in layout.regions:
            if region.bbox is None:
                unlocated.append(region.id)
            else:
                by_surface[region.surface_id].append((region.id, region.bbox))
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
            regions = by_surface[surface.id_]
            if not regions:
                continue
            if len(regions) > self._policy.max_regions_per_surface:
                ordered = [tuple(identifier for identifier, _ in regions)]
                findings.append(
                    LayoutFinding(
                        code="layout.order.region_limit",
                        surface_id=surface.id_,
                        message="The page has more regions than the model limit; their order is unresolved.",
                    )
                )
            else:
                assert surface.width is not None and surface.height is not None
                scaled = self._scale(
                    [box for _, box in regions],
                    surface.width,
                    surface.height,
                    direction,
                )
                ranks = tuple((yield scaled))
                if sorted(ranks) != list(range(len(scaled))):
                    raise ValueError(
                        "service must return each box's position: a permutation of 0..len(boxes)-1"
                    )
                ordered = [
                    (identifier,)
                    for _, (identifier, _) in sorted(
                        zip(ranks, regions), key=lambda pair: pair[0]
                    )
                ]
            if groups:
                boundaries.append("page_order")
            groups.extend(ordered)
            boundaries.extend("model" for _ in ordered[1:])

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

    @staticmethod
    def _scale(
        boxes: list[tuple[float, float, float, float]],
        width: float,
        height: float,
        direction: Literal["ltr", "rtl"],
    ) -> tuple[ScaledBox, ...]:
        """Boxes scaled to 0-1000, mirrored for right-to-left, as the service reads them."""

        def scale(value: float, size: float) -> int:
            return min(1000, max(0, round(value * 1000 / size)))

        scaled: list[ScaledBox] = []
        for left, top, right, bottom in boxes:
            x0, y0 = scale(left, width), scale(top, height)
            x1, y1 = scale(right, width), scale(bottom, height)
            scaled.append(
                (1000 - x1, y0, 1000 - x0, y1)
                if direction == "rtl"
                else (x0, y0, x1, y1)
            )
        return tuple(scaled)
