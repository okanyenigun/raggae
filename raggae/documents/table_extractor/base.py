"""One interface for standalone and layout-guided table extractors."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable
from .models import TableExtractResult
from ..layout_analysis.models import LayoutAnalysisResult
from ..shared.artifacts import Artifact


@runtime_checkable
class TableExtractor(Protocol):
    @property
    def name(self) -> str: ...

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TableExtractResult: ...

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TableExtractResult: ...
