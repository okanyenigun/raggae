"""Repeated-margin detection is a separate job from file layout analysis."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from .models import RepeatedMarginResult
from ...models import LayoutAnalysisResult
from ....shared.artifacts import Artifact


@runtime_checkable
class RepeatedMarginDetector(Protocol):
    @property
    def name(self) -> str: ...

    async def detect_async(
        self, layout: LayoutAnalysisResult, source: Path | str | bytes | Artifact
    ) -> RepeatedMarginResult: ...

    def detect(
        self, layout: LayoutAnalysisResult, source: Path | str | bytes | Artifact
    ) -> RepeatedMarginResult: ...
