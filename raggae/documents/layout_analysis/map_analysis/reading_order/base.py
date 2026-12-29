"""Ordering operates on a document map, not on a source-file request."""

from typing import Protocol, runtime_checkable
from .models import ReadingOrderResult
from ...models import LayoutAnalysisResult


@runtime_checkable
class ReadingOrderResolver(Protocol):
    @property
    def name(self) -> str: ...

    async def resolve_order_async(
        self, layout: LayoutAnalysisResult
    ) -> ReadingOrderResult: ...

    def resolve_order(self, layout: LayoutAnalysisResult) -> ReadingOrderResult: ...
