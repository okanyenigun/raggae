"""The boundary between unification and whatever model writes the descriptions."""

from collections.abc import Mapping
from typing import Protocol, runtime_checkable


@runtime_checkable
class CaptioningService(Protocol):
    """Describe pictures and tables in plain text, so they can be found by text search.

    It takes plain values: a picture as its file's bytes, a short table as text
    (``ContentUnifier`` sends HTML), a long one as a summary of its columns. A description comes from a model behind a
    network call, so each method has an ``_async`` version that awaits it
    natively, with the same result and failures: ``ContentUnifier.unify`` uses
    the plain methods, ``unify_async`` the ``_async`` ones.
    """

    def describe_image(self, image: bytes, *, caption: str | None = None) -> str:
        """Describe one picture, given as its file's bytes (PNG, JPEG, ...).

        ``caption`` is the picture's caption in the document, when it has one.
        Return a non-empty description. Failures (a refusal, an incomplete
        answer, a provider error) must raise, never pass as an empty result.
        """
        ...

    def describe_table(self, table: str) -> str:
        """Describe one table, given as text (HTML, Markdown, CSV).

        Return a non-empty description. Failures must raise, never pass as an
        empty result.
        """
        ...

    def describe_columns(self, summary: str) -> tuple[str, Mapping[str, str]]:
        """Describe a table too long to send, given as a summary of its columns and a few rows.

        Return what the table is about, not empty, and what each column holds, by
        the column's name as the summary writes it. Failures must raise, as above.
        """
        ...

    async def describe_image_async(
        self, image: bytes, *, caption: str | None = None
    ) -> str:
        """``describe_image`` for async callers, awaiting the model natively."""
        ...

    async def describe_table_async(self, table: str) -> str:
        """``describe_table`` for async callers, awaiting the model natively."""
        ...

    async def describe_columns_async(
        self, summary: str
    ) -> tuple[str, Mapping[str, str]]:
        """``describe_columns`` for async callers, awaiting the model natively."""
        ...
