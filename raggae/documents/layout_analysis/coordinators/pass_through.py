"""The layout stage of a pipeline that skips layout analysis: an empty report."""

from pathlib import Path
from ..models import LayoutAnalysisResult, LayoutFinding
from ..report import DocumentLayoutReport
from ...shared.artifacts import Artifact


class PassThroughDocumentLayoutAnalyzer:
    """Report that layout was skipped, without opening the document.

    ``DocumentPipeline(layout_analyzer=False)`` uses it. The later stages then
    take the document as a whole, in page order: repeated headers and footers
    stay, captions are not moved to their pictures, and a table's contents
    appear twice, once as text and once as a table.
    """

    def analyze(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
    ) -> DocumentLayoutReport:
        return DocumentLayoutReport(
            layout=LayoutAnalysisResult(
                outcome="not_applicable",
                findings=(
                    LayoutFinding(
                        code="layout.skipped", message="Layout analysis was skipped."
                    ),
                ),
            )
        )

    async def analyze_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
    ) -> DocumentLayoutReport:
        """``analyze`` for async callers, awaited directly: it opens no file."""
        return self.analyze(source, source_format=source_format)
