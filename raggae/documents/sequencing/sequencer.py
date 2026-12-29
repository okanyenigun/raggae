"""Put reader and extractor outputs into one sequence, following a reading order."""

import asyncio
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from heapq import heapify, heappop, heappush
from .models import (
    ContentSequence,
    Entry,
    SequenceFinding,
    SequenceFindingCode,
    SequenceItem,
    SequenceItemKind,
)
from ..image_extractor.models import ExtractedImage, ImageExtractResult
from ..layout_analysis.map_analysis.reading_order.models import ReadingOrderResult
from ..layout_analysis.map_analysis.relationships.models import RegionRelationshipResult
from ..layout_analysis.map_analysis.repeated_margin.models import RepeatedMarginResult
from ..layout_analysis.report import DocumentLayoutReport
from ..table_extractor.models import ExtractedTable, TableExtractResult
from ..text_reader.models import TextBlock, TextReadResult
from .base import ContentResult


class ContentSequencer:
    """Order layout-aware reader and extractor outputs by a reading order.

    Layout's analyses come as its whole report (``layout=report``), or as the
    parts, for callers who ran layout's workers themselves: ``order``,
    ``relationships`` and ``margins``. Without an order, items follow page and
    input order, and a finding says so.

    The reading order links regions; each text block, image or table names its
    region with region_id. Regions follow the order's links. Where nothing
    links them, the region whose first item is on the lowest page comes first,
    then the one that came first in the input (results in list order, items in
    result order). Several items in one region keep their input order. Items
    without a region_id go after their page's other items. Every guess is
    reported in the sequence's findings; document problems never raise.

    With ``margins`` (layout analysis's repeated-margin result), the items of
    headers and footers repeated across pages are left out, one finding per
    header or footer. With ``relationships``, a caption becomes the ``caption`` of
    its picture or table, and is no longer an item of its own. A text that is only
    near a picture or table (the link's basis is ``proximity``) stays an item, moved
    to right after it. A caption whose picture or table is not in the sequence stays
    where the order put it. Without them, nothing is dropped and no text is moved.

    A picture in a table's cell (``TableCell.image_region_ids``) comes right after its
    table, where the order may have put it before, or after another text.

    The order and the results must come from the same layout: the sequencer
    never sees the layout, so it cannot check this.
    """

    @property
    def name(self) -> str:
        return "sequencing_content"

    async def sequence_async(
        self,
        results: Sequence[ContentResult],
        *,
        layout: DocumentLayoutReport | None = None,
        order: ReadingOrderResult | None = None,
        relationships: RegionRelationshipResult | None = None,
        margins: RepeatedMarginResult | None = None,
    ) -> ContentSequence:
        """``sequence``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(
            self.sequence,
            results,
            layout=layout,
            order=order,
            relationships=relationships,
            margins=margins,
        )

    def sequence(
        self,
        results: Sequence[ContentResult],
        *,
        layout: DocumentLayoutReport | None = None,
        order: ReadingOrderResult | None = None,
        relationships: RegionRelationshipResult | None = None,
        margins: RepeatedMarginResult | None = None,
    ) -> ContentSequence:
        if layout is not None:
            if not isinstance(layout, DocumentLayoutReport):
                raise TypeError("layout must be a DocumentLayoutReport or None")
            if order is not None or relationships is not None or margins is not None:
                raise TypeError(
                    "give layout's report, or its order, relationships and margins, not both"
                )
            order = layout.reading_order
            relationships = layout.relationships
            margins = layout.repeated_margins
        if isinstance(results, (str, bytes)) or not isinstance(results, Sequence):
            raise TypeError("results must be a sequence of reader or extractor results")
        if order is not None and not isinstance(order, ReadingOrderResult):
            raise TypeError("order must be a ReadingOrderResult or None")
        if relationships is not None and not isinstance(
            relationships, RegionRelationshipResult
        ):
            raise TypeError("relationships must be a RegionRelationshipResult or None")
        if margins is not None and not isinstance(margins, RepeatedMarginResult):
            raise TypeError("margins must be a RepeatedMarginResult or None")

        entries: list[Entry] = []
        for index, result in enumerate(results):
            kind, contents, source = self._unpack(result)
            entries.extend(
                Entry(
                    index,
                    position,
                    SequenceItem(kind=kind, content=content, source=source),
                )
                for position, content in enumerate(contents)
            )
        # Repeated headers and footers go first, so no other finding is about them.
        entries, findings = self._drop_margins(entries, margins)

        by_region: dict[str, list[Entry]] = {}
        loose: list[Entry] = []
        for entry in entries:
            region = entry.item.content.region_id
            if region is None:
                loose.append(entry)
            else:
                by_region.setdefault(region, []).append(entry)

        usable = order is not None and order.outcome not in ("failed", "not_applicable")
        if not usable and entries:
            findings.append(
                SequenceFinding(
                    code=SequenceFindingCode.NO_READING_ORDER,
                    message="There is no reading order, or it failed or did not apply; items follow page and input order.",
                )
            )

        regions = self._regions(order if usable else None, by_region)
        placed = [entry for region in regions for entry in by_region[region]]

        if order is not None and usable:
            linked = {
                region
                for edge in order.edges
                for region in (edge.before_region_id, edge.after_region_id)
            }
            unresolved = set(order.unresolved_region_ids)
            guessed = [
                region
                for region in regions
                if region in unresolved or (region not in linked and len(by_region) > 1)
            ]
            findings.extend(
                SequenceFinding(
                    code=SequenceFindingCode.ORDER_GUESSED,
                    message="The reading order left this region unordered; it was placed by page and input order.",
                    region_id=region,
                    page_index=min(entry.page for entry in by_region[region]),
                )
                for region in guessed
            )

        sequence = self._insert_loose(placed, loose)
        if relationships is not None and relationships.outcome not in (
            "failed",
            "not_applicable",
        ):
            sequence = self._place_captions(sequence, relationships)
        sequence = self._place_pictures(sequence)
        findings.extend(
            SequenceFinding(
                code=SequenceFindingCode.NO_REGION,
                message="This item has no region_id; it was placed after its page's other items.",
                page_index=entry.page,
            )
            for entry in loose
        )
        return ContentSequence(
            sequencer=self.name,
            items=tuple(entry.item for entry in sequence),
            findings=tuple(findings),
        )

    @staticmethod
    def _drop_margins(
        entries: list[Entry], margins: RepeatedMarginResult | None
    ) -> tuple[list[Entry], list[SequenceFinding]]:
        """The entries outside repeated headers and footers, and one finding per group dropped."""
        if margins is None or margins.outcome in ("failed", "not_applicable"):
            return entries, []
        group_of = {
            region: index
            for index, group in enumerate(margins.groups)
            for region in group.region_ids
        }
        kept: list[Entry] = []
        dropped: dict[int, list[Entry]] = defaultdict(list)
        for entry in entries:
            group = group_of.get(entry.item.content.region_id or "")
            if group is None:
                kept.append(entry)
            else:
                dropped[group].append(entry)
        findings = []
        for index in sorted(dropped):
            group, items = margins.groups[index], dropped[index]
            pages = len({entry.page for entry in items})
            findings.append(
                SequenceFinding(
                    code=SequenceFindingCode.MARGIN_DROPPED,
                    message=(
                        f"A {group.kind} repeated across pages was left out: "
                        f"{len(items)} item{'s' if len(items) != 1 else ''} on {pages} page{'s' if pages != 1 else ''}."
                    ),
                )
            )
        return kept, findings

    @staticmethod
    def _place_captions(
        sequence: list[Entry], relationships: RegionRelationshipResult
    ) -> list[Entry]:
        """Each caption put on its picture or table, or a likely one moved to right after it, when both are there."""
        by_region: dict[str | None, list[int]] = defaultdict(list)
        for index, entry in enumerate(sequence):
            by_region[entry.item.content.region_id].append(index)
        placed: list[Entry | None] = list(sequence)
        likely = []
        for link in relationships.relationships:
            if link.kind != "caption_candidate":
                continue
            captions = by_region[link.source_region_id]
            targets = by_region[link.target_region_id]
            if not (captions and targets):
                continue
            caption, target = placed[captions[0]], placed[targets[0]]
            if (
                link.basis == "proximity"
                or len(captions) > 1
                or caption is None
                or target is None
                or caption.item.kind != "text"
                or target.item.kind == "text"
                or target.item.caption is not None
            ):
                likely.append(link)
                continue
            item = target.item.model_copy(update={"caption": caption.item})
            placed[targets[0]] = replace(target, item=item)
            placed[captions[0]] = None
        sequence = [entry for entry in placed if entry is not None]
        for link in likely:
            captions = [
                entry
                for entry in sequence
                if entry.item.content.region_id == link.source_region_id
            ]
            rest = [
                entry
                for entry in sequence
                if entry.item.content.region_id != link.source_region_id
            ]
            targets = [
                index
                for index, entry in enumerate(rest)
                if entry.item.content.region_id == link.target_region_id
            ]
            if captions and targets:
                sequence = rest[: targets[-1] + 1] + captions + rest[targets[-1] + 1 :]
        return sequence

    @staticmethod
    def _place_pictures(sequence: list[Entry]) -> list[Entry]:
        """Each picture that is in a table's cell moved to right after the table, cell by cell."""
        place: dict[str, tuple[int, int]] = {}  # The table's place, then the picture's.
        for index, entry in enumerate(sequence):
            if isinstance(entry.item.content, ExtractedTable):
                for regions in entry.item.content.image_cells().values():
                    for region in regions:
                        place.setdefault(region, (index, len(place) + 1))
        if not place:
            return sequence

        def key(numbered: tuple[int, Entry]) -> tuple[int, int]:
            index, entry = numbered
            region = entry.item.content.region_id
            if entry.item.kind == "image" and region is not None:
                return place.get(region, (index, 0))
            return index, 0

        return [entry for _, entry in sorted(enumerate(sequence), key=key)]

    @staticmethod
    def _unpack(
        result: ContentResult,
    ) -> tuple[
        SequenceItemKind, tuple[TextBlock | ExtractedImage | ExtractedTable, ...], str
    ]:
        if isinstance(result, TextReadResult):
            return "text", result.blocks, result.reader
        if isinstance(result, ImageExtractResult):
            return "image", result.images, result.extractor
        if isinstance(result, TableExtractResult):
            return "table", result.tables, result.extractor
        raise TypeError(
            "results must be TextReadResult, ImageExtractResult or TableExtractResult"
        )

    @staticmethod
    def _regions(
        order: ReadingOrderResult | None,
        by_region: dict[str, list[Entry]],
    ) -> list[str]:
        """Regions with items, sorted along the order's links, ties by page then input."""
        following: dict[str, list[str]] = defaultdict(list)
        waiting: dict[str, int] = {region: 0 for region in by_region}
        for edge in order.edges if order is not None else ():
            following[edge.before_region_id].append(edge.after_region_id)
            waiting.setdefault(edge.before_region_id, 0)
            waiting[edge.after_region_id] = waiting.get(edge.after_region_id, 0) + 1

        def priority(region: str) -> tuple[int, int, int, int]:
            # A region without items only passes the order on, so it goes first.
            if region not in by_region:
                return (-1, 0, 0, 0)
            first = by_region[region][0]
            page = min(entry.page for entry in by_region[region])
            return (0, page, first.result, first.position)

        ready = [
            (priority(region), region) for region, count in waiting.items() if not count
        ]
        heapify(ready)
        ordered: list[str] = []
        while ready:
            _, region = heappop(ready)
            if region in by_region:
                ordered.append(region)
            for after in following[region]:
                waiting[after] -= 1
                if not waiting[after]:
                    heappush(ready, (priority(after), after))
        return ordered

    @staticmethod
    def _insert_loose(placed: list[Entry], loose: list[Entry]) -> list[Entry]:
        """Put each item without a region after the last item of its page."""
        sequence = list(placed)
        by_page: dict[int, list[Entry]] = defaultdict(list)
        for entry in loose:
            by_page[entry.page].append(entry)
        for page in sorted(by_page):
            same = [index for index, entry in enumerate(sequence) if entry.page == page]
            earlier = [
                index for index, entry in enumerate(sequence) if entry.page < page
            ]
            at = (same or earlier or [-1])[-1] + 1
            sequence[at:at] = by_page[page]
        return sequence
