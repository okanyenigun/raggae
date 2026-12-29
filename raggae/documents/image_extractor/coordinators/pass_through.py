"""The image stage of a pipeline that skips image extraction: an empty result."""

from pathlib import Path
from ..models import ImageExtractFinding, ImageExtractResult, ImageFindingCode
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


class PassThroughDocumentImageExtractor:
    """Report that image extraction was skipped, without opening the document.

    ``DocumentPipeline(image_extractor=False)`` uses it. The later stages then
    work on the document's text and tables only, and no picture is captioned.
    """

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> ImageExtractResult:
        return ImageExtractResult(
            extractor="image_extractor_pass_through",
            outcome="not_applicable",
            findings=(
                ImageExtractFinding(
                    code=ImageFindingCode.SKIPPED,
                    message="Image extraction was skipped.",
                ),
            ),
        )

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> ImageExtractResult:
        """``extract`` for async callers, awaited directly: it opens no file."""
        return self.extract(source, source_format=source_format, layout=layout)
