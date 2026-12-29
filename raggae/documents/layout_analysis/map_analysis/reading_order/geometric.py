"""Whitespace-cut ordering under an explicit column-reading convention."""

import asyncio
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal
from .policy import ReadingOrderPolicy
from .models import ReadingOrderEdge, ReadingOrderResult
from ...models import (
    BoundingBox,
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutRegion,
    PptxShapeLocation,
)

type Axis = Literal["x", "y"]
type Basis = Literal["vertical_gap", "horizontal_gap", "page_order"]

# A partition leaf split into a chain ordered by native_order, and loose members
# whose order stays unresolved. A singleton leaf is a chain of one.
type _Part = tuple[tuple[str, ...], tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class _Box:
    id: str
    bbox: BoundingBox
    # Where a slide's shape is: its group's place, the place in that group, and so on.
    path: tuple[int, ...] = ()
    kind: str = "unknown"


@dataclass(frozen=True, slots=True)
class _Partition:
    # A singleton leaf is located in sequence; a larger leaf has no internal order.
    groups: tuple[tuple[str, ...], ...]
    boundaries: tuple[Basis, ...] = ()


class GeometricReadingOrderResolver:
    """Suggest column-first order from boxes; do not infer semantic relationships.

    Prefer clear vertical gutters. When a spanning region blocks a gutter, peel
    off its horizontal band, then search again. Remaining inseparable groups stay
    unordered, unless the policy's native_order_tiebreak orders them: members
    with distinct native_order values are chained in that order (basis
    native_order), and the rest stay unresolved. A picture and a text inside it, such as
    a chart and its words, are read in that order when their native_order does not tell
    (basis position). Every returned edge is a
    suggestion, not a truth claim.

    The shapes that a slide's author grouped are read together: a group is placed as
    one region, and its shapes are then ordered among themselves. A group that no
    gap separates from the shapes around it is not kept together.

    Configure it with a ``ReadingOrderPolicy``, or with the policy's fields as keywords
    (``GeometricReadingOrderResolver(minimum_gap_ratio=0.01)``), not both.
    """

    def __init__(
        self, policy: ReadingOrderPolicy | None = None, **settings: Any
    ) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a ReadingOrderPolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else ReadingOrderPolicy(**settings)

    @property
    def policy(self) -> ReadingOrderPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_geometric_reading_order"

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
                        message="Native document structure has no page rectangles; geometric ordering does not apply.",
                    ),
                ),
            )
        by_surface: dict[str, list[_Box]] = {
            surface.id_: [] for surface in layout.surfaces
        }
        unlocated = []
        for region in layout.regions:
            if region.bbox is None:
                unlocated.append(region.id)
            else:
                by_surface[region.surface_id].append(
                    _Box(region.id, region.bbox, self._path(region), region.kind)
                )
        native = {region.id: region.native_order for region in layout.regions}
        parts: list[_Part] = []
        boundaries: list[Basis] = []
        findings = list(layout.findings)
        if unlocated:
            findings.append(
                LayoutFinding(
                    code="layout.order.no_geometry",
                    message="Some regions have no page rectangles and remain unordered.",
                )
            )
        for surface in layout.surfaces:
            regions = tuple(by_surface[surface.id_])
            if not regions:
                continue
            assert surface.width is not None and surface.height is not None
            surface_parts, inner_boundaries = self._arrange(
                regions,
                surface.width * self._policy.minimum_gap_ratio,
                surface.height * self._policy.minimum_gap_ratio,
                direction,
                native,
            )
            if any(loose for _, loose in surface_parts):
                findings.append(
                    LayoutFinding(
                        code="layout.order.unresolved",
                        surface_id=surface.id_,
                        message="Some regions could not be separated by the geometric rules; their internal order is unresolved.",
                    )
                )
            if parts:
                boundaries.append("page_order")
            parts.extend(surface_parts)
            boundaries.extend(inner_boundaries)

        edges: list[ReadingOrderEdge] = []
        for index, (chain, loose) in enumerate(parts):
            if index:
                edges.extend(
                    ReadingOrderEdge(
                        before_region_id=first, after_region_id=second, basis=basis
                    )
                    for first, second, basis in self._links(
                        parts[index - 1], (chain, loose), boundaries[index - 1]
                    )
                )
            if len(chain) > 1:
                edges.extend(
                    ReadingOrderEdge(
                        before_region_id=first,
                        after_region_id=second,
                        basis=(
                            "position"
                            if native[first] is None or native[second] is None
                            else "native_order"
                        ),
                    )
                    for first, second in zip(chain, chain[1:])
                )
        unresolved = tuple(
            identifier for _, loose in parts for identifier in loose
        ) + tuple(unlocated)
        return ReadingOrderResult(
            outcome="partial" if findings or layout.outcome == "partial" else "success",
            edges=tuple(edges),
            unresolved_region_ids=unresolved,
            findings=tuple(findings),
        )

    @staticmethod
    def _path(region: LayoutRegion) -> tuple[int, ...]:
        location = region.location
        return location.shape_path if isinstance(location, PptxShapeLocation) else ()

    def _arrange(
        self,
        regions: tuple[_Box, ...],
        x_gap: float,
        y_gap: float,
        direction: Literal["ltr", "rtl"],
        native: dict[str, int | None],
        *,
        level: int = 0,
    ) -> tuple[list[_Part], list[Basis]]:
        """The regions' parts in order, and what separates each part from the next.

        ``level`` is how many groups the regions are in together.
        """
        together: dict[tuple[int, ...] | str, list[_Box]] = {}
        for region in regions:
            grouped = len(region.path) > level + 1
            key = region.path[: level + 1] if grouped else region.id
            together.setdefault(key, []).append(region)
        members = {boxes[0].id: tuple(boxes) for boxes in together.values()}
        partition = self._partition(
            tuple(self._around(boxes) for boxes in members.values()),
            x_gap,
            y_gap,
            direction,
            depth=0,
        )
        parts: list[_Part] = []
        boundaries: list[Basis] = []
        for index, leaf in enumerate(partition.groups):
            if index:
                boundaries.append(partition.boundaries[index - 1])
            inside = tuple(box for identifier in leaf for box in members[identifier])
            if len(leaf) == 1 and len(inside) > 1:
                inner_parts, inner_boundaries = self._arrange(
                    inside, x_gap, y_gap, direction, native, level=level + 1
                )
                parts.extend(inner_parts)
                boundaries.extend(inner_boundaries)
            elif len(inside) > len(leaf):
                # A group that overlaps other shapes: each shape is placed by itself.
                single = self._partition(inside, x_gap, y_gap, direction, depth=0)
                parts.extend(
                    self._split(group, native, inside) for group in single.groups
                )
                boundaries.extend(single.boundaries)
            else:
                parts.append(self._split(leaf, native, inside))
        return parts, boundaries

    @staticmethod
    def _around(boxes: tuple[_Box, ...]) -> _Box:
        """One box around all of these, under the first one's ID."""
        if len(boxes) == 1:
            return boxes[0]
        lefts, tops, rights, bottoms = zip(*(box.bbox for box in boxes))
        return _Box(boxes[0].id, (min(lefts), min(tops), max(rights), max(bottoms)))

    def _split(
        self,
        group: tuple[str, ...],
        native: dict[str, int | None],
        regions: tuple[_Box, ...],
    ) -> _Part:
        """Chain a leaf's members by native_order where at least two differ.

        Without it, a picture comes before the text inside it.
        """
        if len(group) == 1:
            return group, ()
        boxes = [region for region in regions if region.id in group]
        inside = {
            picture.id: [
                text.id
                for text in boxes
                if text.kind == "text"
                and self._around((picture, text)).bbox == picture.bbox
            ]
            for picture in boxes
            if picture.kind == "image" and native[picture.id] is None
        }
        if len(group) == 2:
            for picture, texts in inside.items():
                if texts:
                    return (picture, *texts), ()
        if not self._policy.native_order_tiebreak:
            return (), group
        counts = Counter(native[member] for member in group)
        positioned = sorted(
            (order, member)
            for member in group
            if (order := native[member]) is not None and counts[order] == 1
        )
        if len(positioned) < 2:
            return (), group
        chain = [member for _, member in positioned]
        for picture, texts in inside.items():
            places = [chain.index(text) for text in texts if text in chain]
            if places:
                chain.insert(min(places), picture)
        return tuple(chain), tuple(member for member in group if member not in chain)

    @staticmethod
    def _links(
        before: _Part, after: _Part, basis: Basis
    ) -> list[tuple[str, str, Basis]]:
        """Link one leaf to the next: chain ends always, loose members as before.

        A chain ends at its last member and starts at its first. Loose members
        link to the neighbouring chain end, and to the neighbouring loose
        members unless both sides have several: no quadratic all-to-all links
        between two unresolved clusters, whose members stay unresolved.
        """
        (before_chain, before_loose), (after_chain, after_loose) = before, after
        tails, heads = before_chain[-1:], after_chain[:1]
        pairs = [(first, second) for first in tails for second in heads]
        pairs += [(first, second) for first in tails for second in after_loose]
        pairs += [(first, second) for first in before_loose for second in heads]
        if len(before_loose) == 1 or len(after_loose) == 1:
            pairs += [
                (first, second) for first in before_loose for second in after_loose
            ]
        return [(first, second, basis) for first, second in pairs]

    def _partition(
        self,
        regions: tuple[_Box, ...],
        x_gap: float,
        y_gap: float,
        direction: Literal["ltr", "rtl"],
        *,
        depth: int,
    ) -> _Partition:
        if len(regions) == 1:
            return _Partition(((regions[0].id,),))
        # Bound recursive splitting; reaching the limit produces an unresolved
        # group, using the same honest partial-result contract as an overlap.
        if depth >= self._policy.max_partition_depth:
            return _Partition((tuple(sorted(region.id for region in regions)),))
        vertical = self._gaps(regions, "x", x_gap)
        if vertical:
            _, start, end = max(vertical, key=lambda gap: (gap[0], -gap[1]))
            axis: Axis = "x"
        else:
            horizontal = self._gaps(regions, "y", y_gap)
            if not horizontal:
                return _Partition((tuple(sorted(region.id for region in regions)),))
            width = max(region.bbox[2] for region in regions) - min(
                region.bbox[0] for region in regions
            )
            spanning = [
                region
                for region in regions
                if region.bbox[2] - region.bbox[0]
                >= width * self._policy.minimum_spanning_width_ratio
            ]
            # A gap touching a broad block can separate a title/table/footer
            # band from columns. No semantic label is assigned to that block.
            band_gaps = [
                gap
                for gap in horizontal
                if any(
                    abs(gap[1] - region.bbox[3]) < 1e-8
                    or abs(gap[2] - region.bbox[1]) < 1e-8
                    for region in spanning
                )
            ]
            _, start, end = (
                min(band_gaps, key=lambda gap: gap[1]) if band_gaps else max(horizontal)
            )
            axis = "y"
        coordinate = (start + end) / 2
        index = 0 if axis == "x" else 1
        first = tuple(
            region for region in regions if region.bbox[index + 2] <= coordinate
        )
        second = tuple(region for region in regions if region.bbox[index] >= coordinate)
        if axis == "x" and direction == "rtl":
            first, second = second, first
        left = self._partition(first, x_gap, y_gap, direction, depth=depth + 1)
        right = self._partition(second, x_gap, y_gap, direction, depth=depth + 1)
        basis: Basis = "vertical_gap" if axis == "x" else "horizontal_gap"
        return _Partition(
            left.groups + right.groups, left.boundaries + (basis,) + right.boundaries
        )

    @staticmethod
    def _gaps(
        regions: tuple[_Box, ...],
        axis: Axis,
        minimum: float,
    ) -> list[tuple[float, float, float]]:
        index = 0 if axis == "x" else 1
        intervals = sorted(
            (region.bbox[index], region.bbox[index + 2]) for region in regions
        )
        end = intervals[0][1]
        gaps = []
        for start, following_end in intervals[1:]:
            if start - end >= minimum:
                gaps.append((start - end, end, start))
            end = max(end, following_end)
        return gaps
