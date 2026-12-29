"""One contract for the image stage of a pipeline."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..models import ImageExtractResult
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


@runtime_checkable
class DocumentImages(Protocol):
    """Extract the pictures of a document of any format, by ``layout`` region when one is given.

    A worker for one format is an ``ImageExtractor`` instead. ``extract_async``
    gives ``extract``'s result for async callers.
    """

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> ImageExtractResult: ...

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> ImageExtractResult: ...
