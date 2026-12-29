"""One contract for enrichers."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable
from pydantic import JsonValue


@runtime_checkable
class Enricher(Protocol):
    """Extract metadata about plain texts, as plain dictionaries.

    ``enrich`` takes a list of texts and returns one dictionary per text, in the
    same order: the field names and their JSON values, or None for a text it got
    no metadata for. ``DocumentEnricher`` matches them to a document's chunks.
    ``enrich_async`` gives ``enrich``'s result for async callers.
    """

    @property
    def name(self) -> str: ...

    def enrich(self, texts: list[str]) -> Sequence[dict[str, JsonValue] | None]: ...

    async def enrich_async(
        self, texts: list[str]
    ) -> Sequence[dict[str, JsonValue] | None]: ...
