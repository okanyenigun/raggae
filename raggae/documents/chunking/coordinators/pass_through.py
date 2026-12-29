"""The chunking stage of a pipeline that skips chunking: each content is one chunk."""

from ..models import ChunkingFinding, ChunkingFindingCode, ChunkingResult
from ...unification.models import UnificationResult


class PassThroughDocumentChunker:
    """Keep each content as one chunk, unchanged: a paragraph, a picture, a table.

    ``DocumentPipeline(chunker=False)`` uses it, for documents whose contents are
    already the size to embed. A long section stays as long as it is, and short
    ones are not merged.
    """

    def chunk(
        self, result: UnificationResult, *, source_format: str | None = None
    ) -> ChunkingResult:
        if not isinstance(result, UnificationResult):
            raise TypeError("result must be a UnificationResult")
        return ChunkingResult(
            chunker="chunking_pass_through",
            contents=result.contents,
            findings=(
                ChunkingFinding(
                    code=ChunkingFindingCode.SKIPPED,
                    message="Chunking was skipped: each content is one chunk.",
                ),
            ),
        )

    async def chunk_async(
        self, result: UnificationResult, *, source_format: str | None = None
    ) -> ChunkingResult:
        """``chunk`` for async callers, awaited directly: it only copies the contents."""
        return self.chunk(result)
