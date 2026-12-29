"""One contract for the text stage of a pipeline."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..models import TextReadResult
from ...layout_analysis.models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


@runtime_checkable
class DocumentText(Protocol):
    """Read the text of a document of any format, by ``layout`` region when one is given.

    A worker for one format is a ``TextReader`` instead. ``read_async`` gives
    ``read``'s result for async callers.
    """

    def read(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TextReadResult: ...

    async def read_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
        layout: LayoutAnalysisResult | None = None,
    ) -> TextReadResult: ...
