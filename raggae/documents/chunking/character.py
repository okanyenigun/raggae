"""Fixed-size chunks: cut the document's text every N characters."""

import asyncio
from collections.abc import Sequence
from .models import ChunkingResult
from .utils import build, check_split_assets, check_window, counting, join, tidy
from ..shared.content import plain_contents


class CharacterChunker:
    """Cut a document's contents into chunks of at most ``size`` characters.

    The contents' texts are joined in reading order with a blank line between
    them, across contents and pages, into one text. A window of ``size``
    characters moves along it; each next window starts ``size - overlap``
    characters after the previous one, so neighbouring chunks share ``overlap``
    characters. The last window ends at the end of the text. A cut falls wherever
    the count says, also inside a word.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.

    Whitespace at a chunk's edges is removed; a window that is only whitespace,
    or that adds no text the previous chunk didn't have, makes no chunk.

    Each chunk carries the origins of every content it took text from, and the
    assets of those contents: a picture whose tag is in two chunks goes with
    both, under its own ID. ``chunk_index`` runs 0, 1, 2, … and
    neighbours are linked. A chunk's ID is a UUID of the document ID and the
    chunk's text (and, for repeated text, how often it came before), so a re-run
    gives the same IDs. ``custom_metadata`` starts empty.

    The defaults, 4,000 characters with 600 shared (15%), sit in the range other
    RAG libraries use: about 1,000 tokens, with 10-25% overlap.
    """

    def __init__(
        self, size: int = 4000, overlap: int = 600, *, split_assets: bool = False
    ) -> None:
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets

    @property
    def name(self) -> str:
        return "chunking_character"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        _, _, cut = counting(stream, self._size, self._overlap, None)
        ranges = cut(0, len(stream.text))
        return ChunkingResult(
            chunker=self.name, contents=build(stream, tidy(stream.text, ranges))
        )
