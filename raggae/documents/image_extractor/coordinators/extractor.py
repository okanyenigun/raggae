"""Pick an image extractor for each document by its format, then extract its pictures."""

from collections.abc import Callable, Mapping
from pathlib import Path
from ..base import ImageExtractor
from ..docx import DocxImageExtractor
from ..html import HtmlImageExtractor
from ..image import PillowImageExtractor
from ..markdown import MarkdownImageExtractor
from ..models import ImageExtractFinding, ImageExtractResult, ImageFindingCode
from ..pdf import PdfiumImageExtractor
from ..pptx import PptxImageExtractor
from ..xlsx import XlsxImageExtractor
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact
from ...shared.formats import document_format, worker_for, workers_by_format
from ...shared.sources import as_artifact


class DocumentImageExtractor:
    """Extract a document's pictures with the extractor for its format.

    The format comes from ``source_format``, or else the path's extension. Each
    format has a default extractor:

    - pdf: ``PdfiumImageExtractor``; docx: ``DocxImageExtractor``; pptx:
      ``PptxImageExtractor``; xlsx: ``XlsxImageExtractor``
    - html: ``HtmlImageExtractor``; md: ``MarkdownImageExtractor``
    - images (png, jpg, jpeg, tif, tiff): ``PillowImageExtractor``

    ``extractors`` replaces the extractor for the formats it names, or adds
    formats; every other format keeps its default
    (``DocumentImageExtractor(extractors={"pdf": PyMuPdfImageExtractor()})``).
    The key ``"image"`` stands for every image format (png, jpeg, tiff, webp,
    bmp, gif); a key naming one of them goes first. ``jpg`` and ``jpeg`` are one
    format, as are ``tif`` and ``tiff``. A format with no extractor, such as
    plain text, gives a ``not_applicable`` result. With a layout, the extractor
    reads its regions; one that only extracts from whole documents does so, with
    a ``layout_not_used`` finding.
    """

    # Each format's default extractor. Where a layout exists, the extractor can read it region by region.
    _DEFAULT_EXTRACTORS: dict[str, Callable[[], ImageExtractor]] = {
        "pdf": PdfiumImageExtractor,
        "docx": DocxImageExtractor,
        "pptx": PptxImageExtractor,
        "xlsx": XlsxImageExtractor,
        "html": HtmlImageExtractor,
        "md": MarkdownImageExtractor,
        "png": PillowImageExtractor,
        "jpeg": PillowImageExtractor,
        "tiff": PillowImageExtractor,
    }
    # Named on the results the coordinator gives itself, when no extractor ran.
    _NAME = "image_extractor_document"

    def __init__(
        self, *, extractors: Mapping[str, ImageExtractor] | None = None
    ) -> None:
        self._extractors = workers_by_format("extractors", extractors, ImageExtractor)

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> ImageExtractResult:
        """Extract the pictures of ``source`` with its format's extractor, by ``layout`` region when one is given.

        ``source_format`` names the format of bytes or of a path without an
        extension.
        """
        source = as_artifact(source)
        extractor = self._route(source, source_format)
        if isinstance(extractor, ImageExtractResult):
            return extractor
        return extractor.extract(source, layout=layout)

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> ImageExtractResult:
        """``extract`` for async callers, awaiting the chosen extractor's ``extract_async``."""
        source = as_artifact(source)
        extractor = self._route(source, source_format)
        if isinstance(extractor, ImageExtractResult):
            return extractor
        return await extractor.extract_async(source, layout=layout)

    def _route(
        self, source: Artifact, source_format: str | None
    ) -> ImageExtractor | ImageExtractResult:
        """The extractor for this source's format, or the result saying there is none."""
        format_ = document_format(source, source_format)
        extractor = worker_for(self._extractors, format_)
        if extractor is not None:
            return extractor
        if format_ in self._DEFAULT_EXTRACTORS:
            return self._DEFAULT_EXTRACTORS[format_]()
        return ImageExtractResult(
            extractor=self._NAME,
            outcome="not_applicable",
            findings=(
                ImageExtractFinding(
                    code=ImageFindingCode.NOT_APPLICABLE,
                    message="No image extractor is configured for this source format.",
                ),
            ),
        )
