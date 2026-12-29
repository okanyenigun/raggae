"""Pick a text reader for each document by its format, then read it, with OCR where it has no text."""

from collections.abc import Callable, Mapping
from pathlib import Path
from ..base import TextReader
from ..docx import DocxTextReader
from ..html import HtmlTextReader
from ..json import JsonLinesTextReader, WholeJsonTextReader
from ..markdown import RawMarkdownTextReader
from ..models import FindingCode, TextReadFinding, TextReadResult
from ..pdf import PdfplumberTextReader
from ..plain import PlainTextReader
from ..pptx import PptxTextReader
from ..xlsx import XlsxTextReader
from ...layout_analysis.models import LayoutAnalysisResult, LayoutRegion
from ...shared.artifacts import Artifact
from ...shared.formats import (
    IMAGE_FORMATS,
    document_format,
    worker_for,
    workers_by_format,
)
from ...shared.scans import page_picture
from ...shared.sources import as_artifact


class DocumentTextReader:
    """Read a document's text with the reader for its format.

    The format comes from ``source_format``, or else the path's extension. Each
    format has a default reader:

    - pdf: ``PdfplumberTextReader``; docx: ``DocxTextReader``; pptx:
      ``PptxTextReader``, which reads the speaker notes too: give
      ``{"pptx": PptxTextReader(notes=False)}`` to leave them out; xlsx:
      ``XlsxTextReader``; html: ``HtmlTextReader``
    - md: ``RawMarkdownTextReader``; json: ``WholeJsonTextReader``; jsonl:
      ``JsonLinesTextReader``; txt: ``PlainTextReader``
    - csv: none, because the file is a table, which ``DocumentTableExtractor``
      extracts whole. For one text per row, as for a list of questions and
      answers, give ``{"csv": CsvTextReader()}``
    - images: ``ocr``, or none without it

    ``ocr`` reads what has no stored text: image files, and the scanned pages of a
    PDF (``DocumentTextReader(ocr=OcrTextReader(service=...))``). A page is scanned
    when its layout has nothing but pictures and one covers at least 80% of it; the
    whole page is read, as one block under that picture's region. When the layout has the
    tables of a scanned page (``NativePdfLayoutAnalyzer(scanned_tables=True)``), the parts of
    the page around them are read instead, a block each. The other pages
    are read by the PDF reader, so one file can have both. Without a layout, OCR reads
    a PDF only when the PDF reader finds no text in the whole file. A reader for images
    in ``readers`` goes before ``ocr``.

    ``readers`` replaces the reader for the formats it names, or adds formats;
    every other format keeps its default
    (``DocumentTextReader(readers={"pdf": PdfiumTextReader()})``). The key
    ``"image"`` stands for every image format (png, jpeg, tiff, webp, bmp, gif);
    a key naming one of them goes first. A format with no reader gives a
    ``not_applicable`` result. With a layout, the reader reads its regions; one
    that only reads whole documents does so, with a ``layout_not_used`` finding.
    """

    # Each format's default reader. Where a layout exists, the reader can read it region by region.
    _DEFAULT_READERS: dict[str, Callable[[], TextReader]] = {
        "pdf": PdfplumberTextReader,
        "docx": DocxTextReader,
        "pptx": PptxTextReader,
        "xlsx": XlsxTextReader,
        "html": HtmlTextReader,
        "md": RawMarkdownTextReader,
        "json": WholeJsonTextReader,
        "jsonl": JsonLinesTextReader,
        "txt": PlainTextReader,
    }
    # Named on the results the coordinator gives itself: when no reader ran, or two did.
    _NAME = "text_reader_document"

    def __init__(
        self,
        *,
        readers: Mapping[str, TextReader] | None = None,
        ocr: TextReader | None = None,
    ) -> None:
        if ocr is not None and not isinstance(ocr, TextReader):
            raise TypeError(
                "ocr must be a text reader, such as OcrTextReader(service=...), or None"
            )
        self._readers = workers_by_format("readers", readers, TextReader)
        self._ocr = ocr

    @property
    def ocr(self) -> TextReader | None:
        """The reader for image files and scanned pages, when one was given."""
        return self._ocr

    def read(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TextReadResult:
        """Read ``source`` with its format's reader, by ``layout`` region when one is given.

        ``source_format`` names the format of bytes or of a path without an
        extension.
        """
        source = as_artifact(source)
        reader = self._route(source, source_format)
        if isinstance(reader, TextReadResult):
            return reader
        result = reader.read(source, layout=layout)
        scope = self._ocr_scope(reader, source, source_format, layout, result)
        if self._ocr is None or scope is None:
            return result
        pages, regions = scope
        read = self._ocr.read(source, layout=pages, region_ids=regions)
        return read if pages is None else self._merged(result, read, regions)

    async def read_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TextReadResult:
        """``read`` for async callers, awaiting the chosen reader's ``read_async``."""
        source = as_artifact(source)
        reader = self._route(source, source_format)
        if isinstance(reader, TextReadResult):
            return reader
        result = await reader.read_async(source, layout=layout)
        scope = self._ocr_scope(reader, source, source_format, layout, result)
        if self._ocr is None or scope is None:
            return result
        pages, regions = scope
        read = await self._ocr.read_async(source, layout=pages, region_ids=regions)
        return read if pages is None else self._merged(result, read, regions)

    def _ocr_scope(
        self,
        reader: TextReader,
        source: Artifact,
        source_format: str | None,
        layout: LayoutAnalysisResult | None,
        result: TextReadResult,
    ) -> tuple[LayoutAnalysisResult | None, list[str] | None] | None:
        """The layout and region IDs for ``ocr`` to read: the scanned pages, or None and None for the whole file.

        None when it has nothing to read.
        """
        is_pdf = document_format(source, source_format) == "pdf"
        if self._ocr is None or not (is_pdf or reader is self._ocr):
            return None
        if layout is None:
            # An image file has just been read whole.
            unread = is_pdf and not result.blocks and result.outcome != "failed"
            return (None, None) if unread else None
        found: dict[str, list[LayoutRegion]] = {}
        for region in layout.regions:
            found.setdefault(region.surface_id, []).append(region)
        read = {block.region_id for block in result.blocks}
        surfaces, scans = [], []
        for surface in layout.surfaces:
            regions = found.get(surface.id_, [])
            picture = page_picture(surface, regions)
            if picture is None:
                continue
            surfaces.append(surface)
            if all(region.kind == "image" for region in regions):
                page = (0.0, 0.0, surface.width, surface.height)
                scans.append(picture.model_copy(update={"bbox": page}))
            elif is_pdf:
                scans.extend(
                    region
                    for region in regions
                    if region.kind == "unknown" and region.id not in read
                )
        if not scans:
            return None
        pages = LayoutAnalysisResult(
            outcome="success", surfaces=tuple(surfaces), regions=tuple(scans)
        )
        return pages, [region.id for region in scans]

    @classmethod
    def _merged(
        cls, stored: TextReadResult, read: TextReadResult, regions: list[str] | None
    ) -> TextReadResult:
        """The stored text and the text read by OCR as one result, page by page."""
        findings = tuple(
            finding
            for finding in stored.findings
            if finding.code != FindingCode.NOTHING_SELECTED
            and finding.region_id not in (regions or ())
        )
        if not stored.blocks and not findings:
            return read
        blocks = sorted(stored.blocks + read.blocks, key=lambda b: b.page_index)
        outcomes = {stored.outcome, read.outcome}
        return TextReadResult(
            reader=cls._NAME,
            outcome="success"
            if outcomes == {"success"}
            else "partial"
            if outcomes & {"success", "partial"}
            else "failed",
            blocks=tuple(blocks),
            findings=findings + read.findings,
        )

    def _route(
        self, source: Artifact, source_format: str | None
    ) -> TextReader | TextReadResult:
        """The reader for this source's format, or the result saying there is none."""
        format_ = document_format(source, source_format)
        reader = worker_for(self._readers, format_)
        if reader is not None:
            return reader
        if format_ in self._DEFAULT_READERS:
            return self._DEFAULT_READERS[format_]()
        if format_ in IMAGE_FORMATS:
            if self._ocr is not None:
                return self._ocr
            return self._not_applicable(
                "Images need a reader with an OCR service: ocr=OcrTextReader(service=...)."
            )
        if format_ == "csv":
            return self._not_applicable(
                "A CSV file is a table, for the table extractor; to read each row as a text: readers={'csv': CsvTextReader()}."
            )
        return self._not_applicable(
            "No text reader is configured for this source format."
        )

    @classmethod
    def _not_applicable(cls, message: str) -> TextReadResult:
        return TextReadResult(
            reader=cls._NAME,
            outcome="not_applicable",
            findings=(
                TextReadFinding(code=FindingCode.NOT_APPLICABLE, message=message),
            ),
        )
