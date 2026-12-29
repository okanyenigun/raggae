"""One interface for standalone and layout-guided image extractors."""

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable
from .models import ImageExtractResult
from ..layout_analysis.models import LayoutAnalysisResult
from ..shared.artifacts import Artifact


@runtime_checkable
class ImageExtractor(Protocol):
    @property
    def name(self) -> str: ...

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> ImageExtractResult: ...

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> ImageExtractResult: ...
