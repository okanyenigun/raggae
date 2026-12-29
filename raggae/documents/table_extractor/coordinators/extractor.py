"""Pick a table extractor for each document by its format, then extract its tables."""

import asyncio
from collections.abc import Callable, Mapping
from pathlib import Path
from .page_breaks import join_over_pages
from ..base import TableExtractor
from ..csv import CsvTableExtractor
from ..docx import DocxTableExtractor
from ..html import HtmlTableExtractor
from ..markdown import MarkdownTableExtractor
from ..models import TableExtractFinding, TableExtractResult, TableFindingCode
from ..pdf import PdfplumberTableExtractor
from ..pptx import PptxTableExtractor
from ..xlsx import XlsxTableExtractor
from ...layout_analysis.map_analysis.repeated_margin.models import RepeatedMarginResult
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact
from ...shared.formats import (
    IMAGE_FORMATS,
    document_format,
    worker_for,
    workers_by_format,
)
from ...shared.scans import scanned_regions
from ...shared.sources import as_artifact
from ...text_reader.pdf import PdfplumberTextReader


class DocumentTableExtractor:
    """Extract a document's tables with the extractor for its format.

    The format comes from ``source_format``, or else the path's extension. Each
    format has a default extractor:

    - pdf: ``PdfplumberTableExtractor``; docx: ``DocxTableExtractor``; pptx:
      ``PptxTableExtractor``; xlsx: ``XlsxTableExtractor``
    - html: ``HtmlTableExtractor``; md: ``MarkdownTableExtractor``; csv:
      ``CsvTableExtractor``
    - images: none, because an image has no stored text: give
      ``{"image": Img2TableExtractor(service=...)}``, whose OCR service reads each cell

    ``extractors`` replaces the extractor for the formats it names, or adds
    formats; every other format keeps its default
    (``DocumentTableExtractor(extractors={"pdf": DoclingTableExtractor()})``). A
    format with no extractor, such as plain text, gives a ``not_applicable``
    result. The key ``"image"`` stands for every image format (png, jpeg, tiff,
    webp, bmp, gif); a key naming one of them goes first. With a layout, the
    extractor reads its regions; one that only extracts from whole documents
    does so, with a ``layout_not_used`` finding.

    ``ocr`` reads the tables of a PDF's scanned pages, which have no stored text
    (``DocumentTableExtractor(ocr=Img2TableExtractor(service=...))``). It is given the table
    regions of those pages where the extractor for PDF found nothing, so it needs a layout
    that has them: ``NativePdfLayoutAnalyzer(scanned_tables=True)``, which
    ``DocumentPipeline`` uses by itself when ``ocr`` is set. Image files are not read by it.

    With a layout, a PDF table that continues on the next page is one table, on the page
    and in the region where it starts. Its parts have only the page break between them,
    the same width and number of columns, and no different headers. Rows that every part
    starts with become its header, once. ``margins``, layout analysis's repeated headers
    and footers, do not count as something between them; without ``margins``, a page
    number under the table keeps its parts apart. ``DocumentPipeline`` gives both.
    """

    # Each format's default extractor. Where a layout exists, the extractor can read it region by region.
    _DEFAULT_EXTRACTORS: dict[str, Callable[[], TableExtractor]] = {
        "pdf": PdfplumberTableExtractor,
        "docx": DocxTableExtractor,
        "pptx": PptxTableExtractor,
        "xlsx": XlsxTableExtractor,
        "html": HtmlTableExtractor,
        "md": MarkdownTableExtractor,
        "csv": CsvTableExtractor,
    }
    # Named on the results the coordinator gives itself, when no extractor ran.
    _NAME = "table_extractor_document"

    def __init__(
        self,
        *,
        extractors: Mapping[str, TableExtractor] | None = None,
        ocr: TableExtractor | None = None,
    ) -> None:
        if ocr is not None and not isinstance(ocr, TableExtractor):
            raise TypeError(
                "ocr must be a table extractor, such as Img2TableExtractor(service=...), or None"
            )
        self._extractors = workers_by_format("extractors", extractors, TableExtractor)
        self._ocr = ocr

    @property
    def ocr(self) -> TableExtractor | None:
        """The extractor for tables on scanned pages, when one was given."""
        return self._ocr

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
        margins: RepeatedMarginResult | None = None,
    ) -> TableExtractResult:
        """Extract the tables of ``source`` with its format's extractor, by ``layout`` region when one is given.

        ``source_format`` names the format of bytes or of a path without an
        extension. ``margins`` are the repeated headers and footers of the same layout.
        """
        self._check(margins)
        source = as_artifact(source)
        extractor = self._route(source, source_format)
        if isinstance(extractor, TableExtractResult):
            return extractor
        result = extractor.extract(source, layout=layout)
        regions = self._ocr_scope(source, source_format, layout, result)
        if self._ocr is not None and regions:
            read = self._ocr.extract(source, layout=layout, region_ids=regions)
            result = self._merged(result, read, regions)
        return self._joined(result, source, layout, margins)

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
        margins: RepeatedMarginResult | None = None,
    ) -> TableExtractResult:
        """``extract`` for async callers, awaiting the chosen extractor's ``extract_async``."""
        self._check(margins)
        source = as_artifact(source)
        extractor = self._route(source, source_format)
        if isinstance(extractor, TableExtractResult):
            return extractor
        result = await extractor.extract_async(source, layout=layout)
        regions = self._ocr_scope(source, source_format, layout, result)
        if self._ocr is not None and regions:
            read = await self._ocr.extract_async(
                source, layout=layout, region_ids=regions
            )
            result = self._merged(result, read, regions)
        return await asyncio.to_thread(self._joined, result, source, layout, margins)

    @staticmethod
    def _check(margins: object) -> None:
        if margins is not None and not isinstance(margins, RepeatedMarginResult):
            raise TypeError("margins must be a RepeatedMarginResult or None")

    def _ocr_scope(
        self,
        source: Artifact,
        source_format: str | None,
        layout: LayoutAnalysisResult | None,
        result: TableExtractResult,
    ) -> list[str]:
        """The table regions for ``ocr`` to read: those on scanned pages that have no table yet."""
        if self._ocr is None or layout is None:
            return []
        if document_format(source, source_format) != "pdf":
            return []
        read = {table.region_id for table in result.tables}
        return [
            region.id
            for region in scanned_regions(layout)
            if region.kind == "table" and region.id not in read
        ]

    @classmethod
    def _merged(
        cls, stored: TableExtractResult, read: TableExtractResult, regions: list[str]
    ) -> TableExtractResult:
        """The stored tables and those read by OCR as one result, page by page."""
        findings = tuple(
            finding for finding in stored.findings if finding.region_id not in regions
        )
        if not stored.tables and not findings:
            return read
        outcomes = {stored.outcome, read.outcome}
        return TableExtractResult(
            extractor=cls._NAME,
            outcome="success"
            if outcomes == {"success"}
            else "partial"
            if outcomes & {"success", "partial"}
            else "failed",
            tables=tuple(
                sorted(stored.tables + read.tables, key=lambda t: t.page_index or 0)
            ),
            findings=findings + read.findings,
        )

    @staticmethod
    def _joined(
        result: TableExtractResult,
        source: Artifact,
        layout: LayoutAnalysisResult | None,
        margins: RepeatedMarginResult | None,
    ) -> TableExtractResult:
        """The result with the tables that continue on the next page as one."""
        if layout is None or len(result.tables) < 2:
            return result

        def read(regions: tuple[str, ...]) -> dict[str, str]:
            texts = PdfplumberTextReader().read(
                source, layout=layout, region_ids=regions
            )
            return {block.region_id or "": block.text for block in texts.blocks}

        tables = join_over_pages(result.tables, layout, margins, read)
        if len(tables) == len(result.tables):
            return result
        return result.model_copy(update={"tables": tables})

    def _route(
        self, source: Artifact, source_format: str | None
    ) -> TableExtractor | TableExtractResult:
        """The extractor for this source's format, or the result saying there is none."""
        format_ = document_format(source, source_format)
        extractor = worker_for(self._extractors, format_)
        if extractor is not None:
            return extractor
        if format_ in self._DEFAULT_EXTRACTORS:
            return self._DEFAULT_EXTRACTORS[format_]()
        if format_ in IMAGE_FORMATS:
            return self._not_applicable(
                "Images need an extractor with an OCR service: extractors={'image': Img2TableExtractor(service=...)}."
            )
        return self._not_applicable(
            "No table extractor is configured for this source format."
        )

    @classmethod
    def _not_applicable(cls, message: str) -> TableExtractResult:
        return TableExtractResult(
            extractor=cls._NAME,
            outcome="not_applicable",
            findings=(
                TableExtractFinding(
                    code=TableFindingCode.NOT_APPLICABLE, message=message
                ),
            ),
        )
