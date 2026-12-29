"""Conservative map-only links using geometry, reading sequence and explicit native locators."""

import asyncio
from collections.abc import Iterable
from typing import Any
from .models import CaptionOption, RegionRelationship, RegionRelationshipResult
from .policy import RegionRelationshipPolicy
from ...models import (
    DocxElementLocation,
    HtmlElementLocation,
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutRegion,
    MarkdownLinesLocation,
    PptxShapeLocation,
    XlsxRangeLocation,
)
from ...utils import cell_bounds


class RuleBasedRegionRelationshipDetector:
    """Return evidence-labelled suggestions, not semantic matches or merged text.

    On pages and slides, a caption is linked to the nearest table or picture above
    or below it. A Word, HTML or Markdown document has no positions, so there a
    ``caption`` region is linked to the table or picture right before or after it.
    One between two of them belongs to the one that has no other caption; when
    that does not decide it, nothing is linked and a finding says so. A plain text that
    could belong to two of them does not stop a ``caption`` region from being linked. A
    text outside a table is never the caption of a picture in one of its cells, and a text
    inside a picture, such as a chart's words, is never the caption of another one.

    Configure it with a ``RegionRelationshipPolicy``, or with the policy's fields as keywords
    (``RuleBasedRegionRelationshipDetector(maximum_caption_gap_ratio=0.06)``), not both.
    """

    _AMBIGUOUS = "Several caption/target neighbours are similarly plausible; affected links were not selected."

    def __init__(
        self, policy: RegionRelationshipPolicy | None = None, **settings: Any
    ) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a RegionRelationshipPolicy or its fields as keywords, not both"
            )
        self._policy = (
            policy if policy is not None else RegionRelationshipPolicy(**settings)
        )

    @property
    def policy(self) -> RegionRelationshipPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_rule_based_region_relationships"

    async def detect_async(
        self, layout: LayoutAnalysisResult
    ) -> RegionRelationshipResult:
        """``detect``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.detect, layout)

    def detect(self, layout: LayoutAnalysisResult) -> RegionRelationshipResult:
        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        if layout.outcome in ("failed", "not_applicable"):
            return RegionRelationshipResult(
                outcome=layout.outcome, findings=layout.findings
            )
        by_surface: dict[str, list[LayoutRegion]] = {
            surface.id_: [] for surface in layout.surfaces
        }
        for region in layout.regions:
            by_surface[region.surface_id].append(region)
        findings = list(layout.findings)
        links: list[RegionRelationship] = []
        unresolved: set[str] = set()
        comparisons = 0

        def finding(code: str, message: str, surface_id: str | None = None) -> None:
            if not any(
                item.code == f"layout.relationship.{code}"
                and item.surface_id == surface_id
                for item in findings
            ):
                findings.append(
                    LayoutFinding(
                        code=f"layout.relationship.{code}",
                        surface_id=surface_id,
                        message=message,
                    )
                )

        def add(link: RegionRelationship) -> bool:
            if len(links) >= self._policy.max_relationships:
                finding(
                    "relationship_limit",
                    "Further links were not returned: relationship limit reached.",
                )
                unresolved.update((link.source_region_id, link.target_region_id))
                return False
            links.append(link)
            return True

        for surface in layout.surfaces:
            regions = sorted(by_surface[surface.id_], key=lambda region: region.id)
            if len(regions) > self._policy.max_regions_per_surface:
                unresolved.update(
                    region.id
                    for region in regions[self._policy.max_regions_per_surface :]
                )
                regions = regions[: self._policy.max_regions_per_surface]
                finding(
                    "region_limit",
                    "Remaining regions were not compared: per-surface limit reached.",
                    surface.id_,
                )
            for region in regions:
                path_location = isinstance(
                    region.location,
                    (
                        DocxElementLocation,
                        HtmlElementLocation,
                        MarkdownLinesLocation,
                        PptxShapeLocation,
                        XlsxRangeLocation,
                    ),
                )
                if (region.bbox is None and not path_location) or (
                    surface.kind in ("page", "slide") and region.bbox is None
                ):
                    unresolved.add(region.id)
                    finding(
                        "missing_geometry",
                        "Some regions lack enough geometry for spatial relationships; available native containment can still be returned.",
                        surface.id_,
                    )
            options: list[CaptionOption] = []
            tables = {region.id for region in regions if region.kind == "table"}
            pictures = {region.id for region in regions if region.kind == "image"}
            holders: dict[str, set[str]] = {}  # The tables that a region is in.
            around: dict[str, set[str]] = {}  # The pictures that a region is in.
            incomplete = False
            for index, first in enumerate(regions):
                for second in regions[index + 1 :]:
                    if comparisons >= self._policy.max_comparisons:
                        incomplete = True
                        break
                    comparisons += 1
                    link = self._containment(first, second)
                    if link is not None and link.source_region_id in tables:
                        holders.setdefault(link.target_region_id, set()).add(
                            link.source_region_id
                        )
                    if link is not None and link.source_region_id in pictures:
                        around.setdefault(link.target_region_id, set()).add(
                            link.source_region_id
                        )
                    if link is not None and not add(link):
                        incomplete = True
                        break
                    for caption, target in ((first, second), (second, first)):
                        if caption.kind not in (
                            "caption",
                            "text",
                        ) or target.kind not in ("image", "table"):
                            continue
                        if self._shared_html_parent(caption, target):
                            options.append(
                                CaptionOption(
                                    caption.id, target.id, 0, 0, "shared_parent"
                                )
                            )
                        elif surface.height is not None:
                            gap = self._caption_gap(
                                caption,
                                target,
                                height=surface.height,
                                maximum_gap_ratio=self._policy.maximum_caption_gap_ratio,
                                maximum_height_ratio=self._policy.maximum_caption_height_ratio,
                                minimum_horizontal_overlap=self._policy.minimum_horizontal_overlap,
                            )
                            if gap is not None:
                                options.append(
                                    CaptionOption(
                                        caption.id,
                                        target.id,
                                        gap,
                                        1 if caption.kind == "caption" else 2,
                                        "marked_caption"
                                        if caption.kind == "caption"
                                        else "proximity",
                                    )
                                )
                if incomplete:
                    break
            options = [
                option
                for option in options
                if holders.get(option.target_id, set())
                <= holders.get(option.caption_id, set())
                and around.get(option.caption_id, set())
                <= around.get(option.target_id, set())
            ]
            if surface.kind == "flow":
                claimed = {
                    identifier
                    for option in options
                    for identifier in (option.caption_id, option.target_id)
                }
                neighbours, unclear = self._neighbours(by_surface[surface.id_], claimed)
                if unclear:
                    unresolved.update(unclear)
                    finding("ambiguous_caption", self._AMBIGUOUS, surface.id_)
                if not all([add(link) for link in neighbours]):
                    incomplete = True
            if (
                incomplete
                or len(by_surface[surface.id_]) > self._policy.max_regions_per_surface
            ):
                # Do not select a nearest caption from only a subset of its
                # possible competitors. Containment found so far remains useful.
                unresolved.update(region.id for region in by_surface[surface.id_])
                if comparisons >= self._policy.max_comparisons:
                    finding(
                        "comparison_limit",
                        "Captions were not compared by distance on this surface: pair-comparison limit reached.",
                        surface.id_,
                    )
                continue
            caption_links, ambiguous = self._caption_links(options)
            if ambiguous:
                unresolved.update(ambiguous)
                finding("ambiguous_caption", self._AMBIGUOUS, surface.id_)
            for link in caption_links:
                if not add(link):
                    unresolved.update(region.id for region in regions)
                    break
        return RegionRelationshipResult(
            outcome="partial" if findings or unresolved else "success",
            relationships=tuple(links),
            unresolved_region_ids=tuple(sorted(unresolved)),
            findings=tuple(findings),
        )

    def _neighbours(
        self, regions: Iterable[LayoutRegion], claimed: set[str]
    ) -> tuple[list[RegionRelationship], set[str]]:
        """Links between captions and the tables and pictures next to them, where there are no positions.

        ``claimed`` regions have been matched already. Also returns the regions of
        captions that could belong to either neighbour.
        """
        links: list[RegionRelationship] = []
        unclear: set[str] = set()
        row: list[LayoutRegion] = []  # Captions and targets, by turns.

        def close() -> None:
            # As many captions as targets: each caption's own is on the same side.
            if len(row) % 2 == 0:
                for pair in zip(row[::2], row[1::2]):
                    caption, target = sorted(pair, key=lambda r: r.kind != "caption")
                    links.append(
                        RegionRelationship(
                            kind="caption_candidate",
                            source_region_id=caption.id,
                            target_region_id=target.id,
                            basis="marked_caption",
                        )
                    )
            elif len(row) > 1:
                unclear.update(region.id for region in row)
            row.clear()

        table: LayoutRegion | None = None
        for region in sorted(regions, key=lambda region: region.native_order or 0):
            if table is not None:
                inside = self._containment(table, region)
                if inside is not None and inside.source_region_id == table.id:
                    continue  # A picture in a cell is not next to what follows the table.
            if region.kind == "table":
                table = region
            if region.kind not in ("caption", "image", "table") or region.id in claimed:
                close()
                continue
            if row and (row[-1].kind == "caption") == (region.kind == "caption"):
                close()
            row.append(region)
        close()
        return links, unclear

    def _caption_links(
        self, options: list[CaptionOption]
    ) -> tuple[list[RegionRelationship], set[str]]:
        by_caption: dict[str, list[CaptionOption]] = {}
        by_target: dict[str, list[CaptionOption]] = {}
        for option in options:
            by_caption.setdefault(option.caption_id, []).append(option)
            by_target.setdefault(option.target_id, []).append(option)
        ambiguous: set[str] = set()
        best_for = {
            target: min(option.priority for option in candidates)
            for target, candidates in by_target.items()
        }

        def choose(
            groups: dict[str, list[CaptionOption]],
        ) -> dict[str, CaptionOption]:
            selected = {}
            for identifier, candidates in groups.items():
                best = min(candidates, key=lambda item: (item.priority, item.gap))
                close = [
                    item
                    for item in candidates
                    if item.priority == best.priority
                    and item.gap - best.gap <= self._policy.ambiguity_gap_ratio
                ]
                if len(close) > 1:
                    ambiguous.update(item.caption_id for item in close)
                    # A target with a better kind of caption stays clear.
                    ambiguous.update(
                        item.target_id
                        for item in close
                        if item.priority == best_for[item.target_id]
                    )
                else:
                    selected[identifier] = best
            return selected

        captions, targets = choose(by_caption), choose(by_target)
        links = [
            RegionRelationship(
                kind="caption_candidate",
                source_region_id=option.caption_id,
                target_region_id=option.target_id,
                basis=option.basis,
            )
            for option in captions.values()
            if targets.get(option.target_id) == option
            and option.caption_id not in ambiguous
            and option.target_id not in ambiguous
        ]
        return links, ambiguous

    @staticmethod
    def _containment(
        first: LayoutRegion, second: LayoutRegion
    ) -> RegionRelationship | None:
        for outer, inner in ((first, second), (second, first)):
            a, b = outer.location, inner.location
            if isinstance(
                a, (DocxElementLocation, HtmlElementLocation, PptxShapeLocation)
            ) and type(a) is type(b):
                if isinstance(a, DocxElementLocation) and isinstance(
                    b, DocxElementLocation
                ):
                    first_path, second_path = a.child_indexes, b.child_indexes
                    same_root = a.part == b.part
                elif isinstance(a, PptxShapeLocation) and isinstance(
                    b, PptxShapeLocation
                ):
                    first_path, second_path = a.shape_path, b.shape_path
                    same_root = a.part == b.part
                elif isinstance(a, HtmlElementLocation) and isinstance(
                    b, HtmlElementLocation
                ):
                    first_path, second_path, same_root = (
                        a.child_indexes,
                        b.child_indexes,
                        True,
                    )
                else:
                    continue
                if (
                    same_root
                    and len(first_path) < len(second_path)
                    and second_path[: len(first_path)] == first_path
                ):
                    return RegionRelationship(
                        kind="contains",
                        source_region_id=outer.id,
                        target_region_id=inner.id,
                        basis="native_ancestry",
                    )
            if (
                isinstance(a, XlsxRangeLocation)
                and isinstance(b, XlsxRangeLocation)
                and a.sheet_name == b.sheet_name
            ):
                a_parts, b_parts = a.cell_range.split(":"), b.cell_range.split(":")
                a1, a2 = cell_bounds(a_parts[0]), cell_bounds(a_parts[-1])
                b1, b2 = cell_bounds(b_parts[0]), cell_bounds(b_parts[-1])
                if (
                    (a1, a2) != (b1, b2)
                    and a1[0] <= b1[0]
                    and a1[1] <= b1[1]
                    and a2[0] >= b2[0]
                    and a2[1] >= b2[1]
                ):
                    return RegionRelationship(
                        kind="contains",
                        source_region_id=outer.id,
                        target_region_id=inner.id,
                        basis="cell_range_containment",
                    )
            if (
                isinstance(a, MarkdownLinesLocation)
                and isinstance(b, MarkdownLinesLocation)
                and a != b
                and a.image_index is None
                and a.first_line <= b.first_line
                and b.last_line <= a.last_line
            ):
                return RegionRelationship(
                    kind="contains",
                    source_region_id=outer.id,
                    target_region_id=inner.id,
                    basis="line_containment",
                )
        for outer, inner in ((first, second), (second, first)):
            a_box, b_box = outer.bbox, inner.bbox
            if (
                a_box is not None
                and b_box is not None
                and a_box != b_box
                and a_box[0] <= b_box[0]
                and a_box[1] <= b_box[1]
                and a_box[2] >= b_box[2]
                and a_box[3] >= b_box[3]
            ):
                return RegionRelationship(
                    kind="contains",
                    source_region_id=outer.id,
                    target_region_id=inner.id,
                    basis="bbox_containment",
                )
        return None

    @staticmethod
    def _caption_gap(
        caption: LayoutRegion,
        target: LayoutRegion,
        *,
        height: float,
        maximum_gap_ratio: float,
        maximum_height_ratio: float,
        minimum_horizontal_overlap: float,
    ) -> float | None:
        a, b = caption.bbox, target.bbox
        if a is None or b is None or a[3] - a[1] > height * maximum_height_ratio:
            return None
        overlap = min(a[2], b[2]) - max(a[0], b[0])
        if overlap < min(a[2] - a[0], b[2] - b[0]) * minimum_horizontal_overlap:
            return None
        if a[1] >= b[3]:
            gap = a[1] - b[3]
        elif b[1] >= a[3]:
            gap = b[1] - a[3]
        else:
            return None
        return gap / height if gap <= height * maximum_gap_ratio else None

    @staticmethod
    def _shared_html_parent(caption: LayoutRegion, target: LayoutRegion) -> bool:
        a, b = caption.location, target.location
        return (
            caption.kind == "caption"
            and isinstance(a, HtmlElementLocation)
            and a.tag == "figcaption"
            and isinstance(b, HtmlElementLocation)
            and len(a.child_indexes) > 1
            and a.child_indexes[:-1] == b.child_indexes[:-1]
        )
