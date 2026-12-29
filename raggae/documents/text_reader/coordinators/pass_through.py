"""The text stage of a pipeline that skips text reading: an empty result."""

from pathlib import Path
from ..models import FindingCode, TextReadFinding, TextReadResult
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


class PassThroughDocumentTextReader:
    """Report that text reading was skipped, without opening the document.

    ``DocumentPipeline(text_reader=False)`` uses it. The later stages then work
    on the document's pictures and tables only.
    """

    def read(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TextReadResult:
        return TextReadResult(
            reader="text_reader_pass_through",
            outcome="not_applicable",
            findings=(
                TextReadFinding(
                    code=FindingCode.SKIPPED, message="Text reading was skipped."
                ),
            ),
        )

    async def read_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TextReadResult:
        """``read`` for async callers, awaited directly: it opens no file."""
        return self.read(source, source_format=source_format, layout=layout)
