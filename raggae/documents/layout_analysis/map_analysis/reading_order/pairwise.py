"""Pairwise precedence ordering: decide every pair of regions, then sort."""

import asyncio
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from heapq import heappop, heappush
from typing import Any, Literal
from .policy import PairwiseReadingOrderPolicy
from .models import ReadingOrderEdge, ReadingOrderResult
from ...models import BoundingBox, LayoutAnalysisResult, LayoutFinding

type Basis = Literal["above", "beside", "native_order", "page_order"]


@dataclass(frozen=True, slots=True)
class _Surface:
    """One page's links and its first and last regions, for linking pages."""

    links: tuple[tuple[str, str, Basis], ...]
    unresolved: tuple[str, ...]
    sources: tuple[str, ...]
    sinks: tuple[str, ...]


class PairwiseReadingOrderResolver:
    """Decide "a before b" for every pair of regions on a page, then sort.

    Two rules, after T. Breuel, "High performance document layout analysis"
    (2003). Region a comes before region b when:

    - they overlap horizontally and a lies wholly above b (basis "above"); or
    - a lies wholly to the left of b (to the right for direction="rtl") and no
      third region whose centre lies vertically between them overlaps both
      horizontally (basis "beside").

    Pairs the rules leave unordered are ordered by native_order when both
    regions have one (in PDFs, tag order or drawing order; basis
    "native_order"), unless the policy's native_order_tiebreak is off. Such a
    link is added only where it agrees with one overall order of the page, so
    it never contradicts the rules.

    Only links not implied by other links are returned. A region whose order
    against some other region on its page stays unknown is unresolved: boxes
    that overlap, or rules that contradict each other in a cycle. Pages follow
    their order in the map. Every returned edge is a suggestion, not a truth
    claim.

    Configure it with a ``PairwiseReadingOrderPolicy``, or with the policy's fields as keywords
    (``PairwiseReadingOrderResolver(max_regions_per_surface=200)``), not both.
    """

    def __init__(
        self, policy: PairwiseReadingOrderPolicy | None = None, **settings: Any
    ) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a PairwiseReadingOrderPolicy or its fields as keywords, not both"
            )
        self._policy = (
            policy if policy is not None else PairwiseReadingOrderPolicy(**settings)
        )

    @property
    def policy(self) -> PairwiseReadingOrderPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_pairwise_reading_order"

    async def resolve_order_async(
        self, layout: LayoutAnalysisResult
    ) -> ReadingOrderResult:
        """``resolve_order``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.resolve_order, layout)

    def resolve_order(self, layout: LayoutAnalysisResult) -> ReadingOrderResult:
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
                        message="Native document structure has no page rectangles; pairwise ordering does not apply.",
                    ),
                ),
            )

        by_surface: dict[str, list[tuple[str, BoundingBox, int | None]]] = {
            surface.id_: [] for surface in layout.surfaces
        }
        unlocated = []
        for region in layout.regions:
            if region.bbox is None:
                unlocated.append(region.id)
            else:
                by_surface[region.surface_id].append(
                    (region.id, region.bbox, region.native_order)
                )
        findings = list(layout.findings)
        if unlocated:
            findings.append(
                LayoutFinding(
                    code="layout.order.no_geometry",
                    message="Some regions have no page rectangles and remain unordered.",
                )
            )

        edges: list[ReadingOrderEdge] = []
        unresolved: list[str] = []
        previous: _Surface | None = None
        for surface in layout.surfaces:
            regions = by_surface[surface.id_]
            if not regions:
                continue
            if len(regions) > self._policy.max_regions_per_surface:
                identifiers = tuple(identifier for identifier, _, _ in regions)
                ordered = _Surface((), identifiers, identifiers, identifiers)
                findings.append(
                    LayoutFinding(
                        code="layout.order.region_limit",
                        surface_id=surface.id_,
                        message="The page has more regions than the pairwise limit; their order is unresolved.",
                    )
                )
            else:
                ordered = self._order(regions, direction)
                if ordered.unresolved:
                    findings.append(
                        LayoutFinding(
                            code="layout.order.unresolved",
                            surface_id=surface.id_,
                            message="Some regions could not be placed against every other region on the page; their order is unresolved.",
                        )
                    )
            # Link pages from the last regions of one to the first of the next,
            # without all-to-all links between two unresolved ends.
            if previous is not None and not (
                len(previous.sinks) > 1 and len(ordered.sources) > 1
            ):
                edges.extend(
                    ReadingOrderEdge(
                        before_region_id=first,
                        after_region_id=second,
                        basis="page_order",
                    )
                    for first in previous.sinks
                    for second in ordered.sources
                )
            edges.extend(
                ReadingOrderEdge(
                    before_region_id=first, after_region_id=second, basis=basis
                )
                for first, second, basis in ordered.links
            )
            unresolved.extend(ordered.unresolved)
            previous = ordered
        return ReadingOrderResult(
            outcome="partial" if findings or layout.outcome == "partial" else "success",
            edges=tuple(edges),
            unresolved_region_ids=tuple(unresolved) + tuple(unlocated),
            findings=tuple(findings),
        )

    def _order(
        self,
        regions: list[tuple[str, BoundingBox, int | None]],
        direction: Literal["ltr", "rtl"],
    ) -> _Surface:
        identifiers = [identifier for identifier, _, _ in regions]
        native = [position for _, _, position in regions]
        boxes = [
            (-right, top, -left, bottom)
            if direction == "rtl"
            else (left, top, right, bottom)
            for _, (left, top, right, bottom), _ in regions
        ]
        count = len(boxes)
        centres = [(top + bottom) / 2 for _, top, _, bottom in boxes]
        by_height = sorted(range(count), key=lambda index: centres[index])
        heights = [centres[index] for index in by_height]

        def overlap(first: int, second: int) -> bool:
            return (
                boxes[first][0] < boxes[second][2]
                and boxes[second][0] < boxes[first][2]
            )

        def spanned(first: int, second: int) -> bool:
            low, high = sorted((centres[first], centres[second]))
            return any(
                index not in (first, second)
                and overlap(index, first)
                and overlap(index, second)
                for index in by_height[
                    bisect_right(heights, low) : bisect_left(heights, high)
                ]
            )

        following: list[dict[int, Basis]] = [{} for _ in range(count)]
        for first in range(count):
            for second in range(count):
                if first == second:
                    continue
                if overlap(first, second):
                    if boxes[first][3] <= boxes[second][1]:
                        following[first][second] = "above"
                elif boxes[first][2] <= boxes[second][0] and not spanned(first, second):
                    following[first][second] = "beside"

        # The rules can contradict each other in a cycle. Drop the links inside
        # each cycle; its members end up unordered against each other.
        component = self._components(following)
        for first in range(count):
            kept: dict[int, Basis] = {
                second: basis
                for second, basis in following[first].items()
                if component[second] != component[first]
            }
            following[first] = kept
        preceding: list[list[int]] = [[] for _ in range(count)]
        for first in range(count):
            for second in following[first]:
                preceding[second].append(first)

        # A topological order. Ties go to the lower native_order (regions without
        # one last), then top to bottom, then left to right.
        def priority(index: int) -> tuple[bool, int, float, float, int]:
            position = native[index]
            return (
                position is None,
                0 if position is None else position,
                boxes[index][1],
                boxes[index][0],
                index,
            )

        waiting = [len(preceding[index]) for index in range(count)]
        ready = [priority(index) for index in range(count) if not waiting[index]]
        ready.sort()
        order: list[int] = []
        while ready:
            index = heappop(ready)[-1]
            order.append(index)
            for second in following[index]:
                waiting[second] -= 1
                if not waiting[second]:
                    heappush(ready, priority(second))
        position = {index: rank for rank, index in enumerate(order)}

        def closure() -> tuple[list[int], list[int]]:
            """Ancestor and descendant sets as bit masks, over the order above."""
            ancestors = [0] * count
            for index in order:
                for before in preceding[index]:
                    ancestors[index] |= ancestors[before] | (1 << before)
            descendants = [0] * count
            for index in reversed(order):
                for after in following[index]:
                    descendants[index] |= descendants[after] | (1 << after)
            return ancestors, descendants

        ancestors, descendants = closure()
        if self._policy.native_order_tiebreak:
            # Link pairs the rules leave unordered by native_order, only where
            # that agrees with the order above: no added link can close a cycle.
            added = False
            for first in range(count):
                first_native = native[first]
                if first_native is None:
                    continue
                known = ancestors[first] | descendants[first]
                for second in range(count):
                    second_native = native[second]
                    if (
                        second_native is not None
                        and first_native < second_native
                        and position[first] < position[second]
                        and not (known >> second) & 1
                    ):
                        following[first][second] = "native_order"
                        preceding[second].append(first)
                        added = True
            if added:
                ancestors, descendants = closure()
        everyone = (1 << count) - 1

        links: list[tuple[str, str, Basis]] = []
        for index in order:
            befores = sorted(preceding[index], key=position.__getitem__)
            implied = 0
            for before in befores:
                implied |= ancestors[before]
            links.extend(
                (identifiers[before], identifiers[index], following[before][index])
                for before in befores
                if not (implied >> before) & 1
            )
        return _Surface(
            links=tuple(links),
            unresolved=tuple(
                identifiers[index]
                for index in order
                if ancestors[index] | descendants[index] | (1 << index) != everyone
            ),
            sources=tuple(
                identifiers[index] for index in order if not preceding[index]
            ),
            sinks=tuple(identifiers[index] for index in order if not following[index]),
        )

    @staticmethod
    def _components(following: list[dict[int, Basis]]) -> list[int]:
        """Strongly connected components (Tarjan, iterative): a cycle shares one ID."""
        count = len(following)
        component = [-1] * count
        lowest = [0] * count
        visited = [-1] * count
        stack: list[int] = []
        on_stack = [False] * count
        counter = 0
        found = 0
        for root in range(count):
            if visited[root] != -1:
                continue
            work = [(root, iter(following[root]))]
            visited[root] = lowest[root] = counter
            counter += 1
            stack.append(root)
            on_stack[root] = True
            while work:
                node, children = work[-1]
                child = next(children, None)
                if child is not None:
                    if visited[child] == -1:
                        visited[child] = lowest[child] = counter
                        counter += 1
                        stack.append(child)
                        on_stack[child] = True
                        work.append((child, iter(following[child])))
                    elif on_stack[child]:
                        lowest[node] = min(lowest[node], visited[child])
                    continue
                work.pop()
                if work:
                    parent = work[-1][0]
                    lowest[parent] = min(lowest[parent], lowest[node])
                if lowest[node] == visited[node]:
                    while True:
                        member = stack.pop()
                        on_stack[member] = False
                        component[member] = found
                        if member == node:
                            break
                    found += 1
        return component
