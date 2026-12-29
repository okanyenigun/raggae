"""The table stage of a pipeline that skips table extraction: an empty result."""

from pathlib import Path
from ..models import TableExtractFinding, TableExtractResult, TableFindingCode
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


class PassThroughDocumentTableExtractor:
    """Report that table extraction was skipped, without opening the document.

    ``DocumentPipeline(table_extractor=False)`` uses it. The later stages then
    work on the document's text and pictures only, and no table is captioned.
    """

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TableExtractResult:
        return TableExtractResult(
            extractor="table_extractor_pass_through",
            outcome="not_applicable",
            findings=(
                TableExtractFinding(
                    code=TableFindingCode.SKIPPED,
                    message="Table extraction was skipped.",
                ),
            ),
        )

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TableExtractResult:
        """``extract`` for async callers, awaited directly: it opens no file."""
        return self.extract(source, source_format=source_format, layout=layout)
