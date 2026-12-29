"""One contract for the enrichment stage of a pipeline."""

from typing import Protocol, runtime_checkable
from ..models import EnrichmentResult
from ...chunking.models import ChunkingResult


@runtime_checkable
class DocumentEnrichment(Protocol):
    """Extract metadata about each of a document's chunks, by chunk ID.

    A worker that describes plain texts is an ``Enricher`` instead: its
    ``enrich`` takes ``texts``, this one's takes the chunking ``result``.
    ``enrich_async`` gives ``enrich``'s result for async callers.
    """

    def enrich(self, result: ChunkingResult) -> EnrichmentResult: ...

    async def enrich_async(self, result: ChunkingResult) -> EnrichmentResult: ...
