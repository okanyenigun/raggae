"""One contract for unifiers."""

from typing import Protocol, runtime_checkable
from .models import UnificationResult
from ..sequencing import ContentSequence


@runtime_checkable
class Unifier(Protocol):
    """Turn a sequence of text, pictures and tables into one ``Content`` per item.

    ``document_id`` names the document on its contents. ``unify_async`` gives
    ``unify``'s result for async callers.
    """

    def unify(
        self, sequence: ContentSequence, *, document_id: str | None = None
    ) -> UnificationResult: ...

    async def unify_async(
        self, sequence: ContentSequence, *, document_id: str | None = None
    ) -> UnificationResult: ...
