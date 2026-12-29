"""One contract for the workers that find the regions of one kind of document."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..models import LayoutAnalysisResult
from ...shared.artifacts import Artifact


@runtime_checkable
class RegionAnalyzer(Protocol):
    @property
    def name(self) -> str: ...

    async def analyze_async(
        self, source: Path | str | bytes | Artifact
    ) -> LayoutAnalysisResult: ...

    def analyze(
        self, source: Path | str | bytes | Artifact
    ) -> LayoutAnalysisResult: ...
