"""One interface for standalone and layout-guided text readers."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable
from .models import TextReadResult
from ..layout_analysis.models import LayoutAnalysisResult
from ..shared.artifacts import Artifact


@runtime_checkable
class TextReader(Protocol):
    @property
    def name(self) -> str: ...

    async def read_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TextReadResult: ...

    def read(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TextReadResult: ...
