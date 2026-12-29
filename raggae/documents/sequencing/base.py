"""One contract for sequencers."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable
from .models import ContentSequence
from ..image_extractor.models import ImageExtractResult
from ..layout_analysis.map_analysis.reading_order.models import ReadingOrderResult
from ..layout_analysis.map_analysis.relationships.models import RegionRelationshipResult
from ..layout_analysis.map_analysis.repeated_margin.models import RepeatedMarginResult
from ..layout_analysis.report import DocumentLayoutReport
from ..table_extractor.models import TableExtractResult
from ..text_reader.models import TextReadResult

type ContentResult = TextReadResult | ImageExtractResult | TableExtractResult


@runtime_checkable
class Sequencer(Protocol):
    """Put the text, picture and table results of one document into one sequence.

    Layout's analyses come as its whole report (``layout``), or as the parts:
    ``order``, ``relationships`` and ``margins``. ``sequence_async`` gives
    ``sequence``'s result for async callers.
    """

    def sequence(
        self,
        results: Sequence[ContentResult],
        *,
        layout: DocumentLayoutReport | None = None,
        order: ReadingOrderResult | None = None,
        relationships: RegionRelationshipResult | None = None,
        margins: RepeatedMarginResult | None = None,
    ) -> ContentSequence: ...

    async def sequence_async(
        self,
        results: Sequence[ContentResult],
        *,
        layout: DocumentLayoutReport | None = None,
        order: ReadingOrderResult | None = None,
        relationships: RegionRelationshipResult | None = None,
        margins: RepeatedMarginResult | None = None,
    ) -> ContentSequence: ...
