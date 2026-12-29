"""One contract for the table stage of a pipeline."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..models import TableExtractResult
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


@runtime_checkable
class DocumentTables(Protocol):
    """Extract the tables of a document of any format, by ``layout`` region when one is given.

    A worker for one format is a ``TableExtractor`` instead. ``extract_async``
    gives ``extract``'s result for async callers.
    """

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TableExtractResult: ...

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TableExtractResult: ...
