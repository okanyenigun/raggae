"""One contract for chunkers."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable
from .models import ChunkingResult


@runtime_checkable
class Chunker(Protocol):
    """Cut plain texts, a list of strings or one string, into chunks.

    Each text is one piece of the document, in reading order; a form feed
    (``\\f``) starts a new page. Each chunk's origins name the texts it took text
    from (``region_id="text-<index>"``), which is how ``DocumentChunker`` gives it
    the document's own origins and assets.

    ``chunk_async`` gives ``chunk``'s result for async callers: a chunker that
    calls a model (``LLMChunker``, ``SemanticChunker``) awaits it natively, the
    others run ``chunk`` in a worker thread.
    """

    @property
    def name(self) -> str: ...

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult: ...

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult: ...
