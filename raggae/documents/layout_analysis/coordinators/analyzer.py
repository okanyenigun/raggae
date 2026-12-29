"""Find a document's regions with the analyzer for its format, then study that map."""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Literal
from ..region_discovery.base import RegionAnalyzer
from ..models import LayoutAnalysisResult, LayoutFinding, PdfPageLocation
from ..report import DocumentLayoutReport
from ..utils import resolve_source
from ..region_discovery.pdf import NativePdfLayoutAnalyzer
from ..region_discovery.docx import DocxLayoutAnalyzer
from ..region_discovery.pptx import PptxLayoutAnalyzer
from ..region_discovery.xlsx import XlsxLayoutAnalyzer
from ..region_discovery.html import HtmlLayoutAnalyzer
from ..region_discovery.markdown import MarkdownLayoutAnalyzer
from ..map_analysis.reading_order import (
    GeometricReadingOrderResolver,
    NativeReadingOrderResolver,
    ReadingOrderResolver,
)
from ..map_analysis.relationships import (
    RegionRelationshipDetector,
    RuleBasedRegionRelationshipDetector,
)
from ..map_analysis.repeated_margin import (
    PdfRepeatedMarginDetector,
    RepeatedMarginDetector,
)
from ...shared.artifacts import Artifact
from ...shared.formats import (
    IMAGE_FORMATS,
    document_format,
    worker_for,
    workers_by_format,
)


class DocumentLayoutAnalyzer:
    """Map a document's regions with the analyzer for its format, then study that map.

    ``analyzers`` replaces the analyzer for the formats it names, or adds formats;
    every other format keeps its default
    (``DocumentLayoutAnalyzer(analyzers={"pdf": NativePdfLayoutAnalyzer(...)})``).
    The key ``"image"`` stands for every image format (png, jpeg, tiff, webp, bmp,
    gif); a key naming one of them goes first. Images have no default analyzer,
    because finding their regions takes a model: give
    ``{"image": VisualLayoutAnalyzer(service=...)}``. The defaults:

    - pdf: ``NativePdfLayoutAnalyzer``; docx: ``DocxLayoutAnalyzer``; pptx:
      ``PptxLayoutAnalyzer``; xlsx: ``XlsxLayoutAnalyzer``; html: ``HtmlLayoutAnalyzer``;
      md: ``MarkdownLayoutAnalyzer``

    Three analyses then study the map. None means the default worker, ``False``
    turns the analysis off:

    - ``reading_order_resolvers``, by format as ``analyzers``: the order to read the
      regions in. A format not named gets ``GeometricReadingOrderResolver`` when its
      pages have a size (PDF, slides, images), and ``NativeReadingOrderResolver``
      otherwise (Word, HTML, Markdown, Excel).
    - ``relationship_detector``: which regions belong together, such as a caption
      and its picture (``RuleBasedRegionRelationshipDetector``).
    - ``repeated_margin_detector``: headers and footers repeated across PDF pages
      (``PdfRepeatedMarginDetector``); it runs for PDF pages only.
    """

    # Each format's default analyzer. Images have none: they need a model.
    _DEFAULT_ANALYZERS: dict[str, Callable[[], RegionAnalyzer]] = {
        "pdf": NativePdfLayoutAnalyzer,
        "docx": DocxLayoutAnalyzer,
        "pptx": PptxLayoutAnalyzer,
        "xlsx": XlsxLayoutAnalyzer,
        "html": HtmlLayoutAnalyzer,
        "md": MarkdownLayoutAnalyzer,
    }

    def __init__(
        self,
        *,
        analyzers: Mapping[str, RegionAnalyzer] | None = None,
        reading_order_resolvers: Mapping[str, ReadingOrderResolver]
        | Literal[False]
        | None = None,
        relationship_detector: RegionRelationshipDetector
        | Literal[False]
        | None = None,
        repeated_margin_detector: RepeatedMarginDetector | Literal[False] | None = None,
    ) -> None:
        self._analyzers = workers_by_format("analyzers", analyzers, RegionAnalyzer)
        self._resolvers = (
            None
            if reading_order_resolvers is False
            else workers_by_format(
                "reading_order_resolvers", reading_order_resolvers, ReadingOrderResolver
            )
        )
        self._page_resolver = GeometricReadingOrderResolver()
        self._native_resolver = NativeReadingOrderResolver()
        message = "must provide name, detect and detect_async, or be False or None"
        if not (
            relationship_detector is None
            or relationship_detector is False
            or isinstance(relationship_detector, RegionRelationshipDetector)
        ):
            raise TypeError(f"relationship_detector {message}")
        if not (
            repeated_margin_detector is None
            or repeated_margin_detector is False
            or isinstance(repeated_margin_detector, RepeatedMarginDetector)
        ):
            raise TypeError(f"repeated_margin_detector {message}")
        self._relationship_detector: RegionRelationshipDetector | None
        if relationship_detector is False:
            self._relationship_detector = None
        else:
            self._relationship_detector = (
                relationship_detector
                if relationship_detector is not None
                else RuleBasedRegionRelationshipDetector()
            )
        self._repeated_margin_detector: RepeatedMarginDetector | None
        if repeated_margin_detector is False:
            self._repeated_margin_detector = None
        else:
            self._repeated_margin_detector = (
                repeated_margin_detector
                if repeated_margin_detector is not None
                else PdfRepeatedMarginDetector()
            )

    def analyze(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
    ) -> DocumentLayoutReport:
        """Discover once and return each applicable analysis alongside that map.

        ``source_format`` names the format of bytes or of a path without an
        extension. Results marked failed or not_applicable by discovery stop the
        flow. A failed refinement keeps the usable map and does not stop the
        other independent analyses. Worker configuration, missing dependencies
        and unexpected exceptions propagate.
        """
        source = resolve_source(source)
        format_ = document_format(source, source_format)
        analyzer = self._route(format_)
        if isinstance(analyzer, DocumentLayoutReport):
            return analyzer
        layout = analyzer.analyze(source)
        if layout.outcome in ("failed", "not_applicable"):
            return DocumentLayoutReport(analyzer=analyzer.name, layout=layout)
        resolver = self._resolver(format_, layout)
        relationships = self._relationship_detector
        margins = self._margin_detector(layout)
        order_result = None if resolver is None else resolver.resolve_order(layout)
        relationship_result = (
            None if relationships is None else relationships.detect(layout)
        )
        margin_result = None if margins is None else margins.detect(layout, source)
        return DocumentLayoutReport(
            analyzer=analyzer.name,
            layout=layout,
            reading_order=order_result,
            relationships=relationship_result,
            repeated_margins=margin_result,
        )

    async def analyze_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
    ) -> DocumentLayoutReport:
        """``analyze`` for async callers, awaiting each worker's async method: the same workers, order and report."""
        source = resolve_source(source)
        format_ = document_format(source, source_format)
        analyzer = self._route(format_)
        if isinstance(analyzer, DocumentLayoutReport):
            return analyzer
        layout = await analyzer.analyze_async(source)
        if layout.outcome in ("failed", "not_applicable"):
            return DocumentLayoutReport(analyzer=analyzer.name, layout=layout)
        resolver = self._resolver(format_, layout)
        relationships = self._relationship_detector
        margins = self._margin_detector(layout)
        order_result = (
            None if resolver is None else await resolver.resolve_order_async(layout)
        )
        relationship_result = (
            None if relationships is None else await relationships.detect_async(layout)
        )
        margin_result = (
            None if margins is None else await margins.detect_async(layout, source)
        )
        return DocumentLayoutReport(
            analyzer=analyzer.name,
            layout=layout,
            reading_order=order_result,
            relationships=relationship_result,
            repeated_margins=margin_result,
        )

    def _route(self, format_: str) -> RegionAnalyzer | DocumentLayoutReport:
        """The analyzer for this format, or the report that ends the run first."""
        analyzer = worker_for(self._analyzers, format_)
        if analyzer is not None:
            return analyzer
        if format_ in self._DEFAULT_ANALYZERS:
            return self._DEFAULT_ANALYZERS[format_]()
        if format_ in IMAGE_FORMATS:
            return self._stopped(
                "failed",
                "layout.coordinator.image_analyzer_required",
                "Images need an analyzer with a model: analyzers={'image': VisualLayoutAnalyzer(service=...)}.",
            )
        return self._stopped(
            "not_applicable",
            "layout.coordinator.unsupported_format",
            "No layout analyzer is configured for this source format.",
        )

    @staticmethod
    def _stopped(
        outcome: Literal["failed", "not_applicable"], code: str, message: str
    ) -> DocumentLayoutReport:
        return DocumentLayoutReport(
            layout=LayoutAnalysisResult(
                outcome=outcome, findings=(LayoutFinding(code=code, message=message),)
            )
        )

    def _resolver(
        self, format_: str, layout: LayoutAnalysisResult
    ) -> ReadingOrderResolver | None:
        """The resolver given for this format, or the default for the map: by position when its surfaces have a size."""
        if self._resolvers is None:
            return None
        given = worker_for(self._resolvers, format_)
        if given is not None:
            return given
        sized = any(
            surface.width is not None and surface.height is not None
            for surface in layout.surfaces
        )
        return self._page_resolver if sized else self._native_resolver

    def _margin_detector(
        self, layout: LayoutAnalysisResult
    ) -> RepeatedMarginDetector | None:
        """The margin detector, for a map with PDF pages."""
        applies = any(
            surface.kind == "page" and isinstance(surface.location, PdfPageLocation)
            for surface in layout.surfaces
        )
        return self._repeated_margin_detector if applies else None
