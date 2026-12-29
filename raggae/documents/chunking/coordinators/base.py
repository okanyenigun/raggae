"""One contract for the chunking stage of a pipeline."""

from typing import Protocol, runtime_checkable
from ..models import ChunkingResult
from ...unification.models import UnificationResult


@runtime_checkable
class DocumentChunks(Protocol):
    """Cut a document's unified contents into chunks.

    A worker that cuts plain texts is a ``Chunker`` instead: its ``chunk`` takes
    ``texts``, this one's takes the unification ``result``. ``source_format`` is the
    document's format (``"json"``), to choose a chunker by. ``chunk_async`` gives
    ``chunk``'s result for async callers.
    """

    def chunk(
        self, result: UnificationResult, *, source_format: str | None = None
    ) -> ChunkingResult: ...

    async def chunk_async(
        self, result: UnificationResult, *, source_format: str | None = None
    ) -> ChunkingResult: ...
