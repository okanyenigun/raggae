"""Chunks cut at the most natural break that fits: blank lines, then lines, then spaces."""

import asyncio
from collections.abc import Sequence
from .models import ChunkingResult
from .utils import (
    around,
    build,
    check_separators,
    check_split_assets,
    check_window,
    counting,
    join,
    separator_level,
    split,
    tidy,
)
from ..shared.content import plain_contents


class RecursiveCharacterChunker:
    """Cut a document's contents into chunks of at most ``size`` characters, at natural breaks.

    The contents' texts are joined in reading order with a blank line between
    them, across contents and pages, into one text. Then, as LangChain's
    ``RecursiveCharacterTextSplitter`` does:

    1. The text is split after each occurrence of the first separator that
       occurs in it; by default blank lines, which include every boundary
       between two contents. A separator stays with the piece before it.
    2. A piece still longer than ``size`` is split the same way with the next
       separators: line breaks, then spaces. A piece no separator can split is
       cut every ``size`` characters, so ``size`` is a hard limit for text.
    3. Neighbouring pieces are packed into one chunk while they fit in ``size``.
    4. The next chunk starts with whole pieces from the end of the previous one,
       at most ``overlap`` characters of them: less, or none, when the last
       piece is longer.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.

    A chunk is always one continuous slice of the joined text. Whitespace at its
    edges is removed. Origins, assets, IDs and neighbours are set as by
    ``CharacterChunker``: a picture goes with every chunk holding its tag,
    overlap included.
    """

    def __init__(
        self,
        size: int = 8000,
        overlap: int = 800,
        separators: Sequence[str] = ("\n\n", "\n", " "),
        *,
        split_assets: bool = False,
    ) -> None:
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._separators = check_separators(separators)
        if not self._separators:
            raise ValueError(
                "separators must not be empty; CharacterChunker cuts by count alone"
            )
        self._size = size
        self._split_assets = split_assets
        self._overlap = overlap

    @property
    def name(self) -> str:
        return "chunking_recursive_character"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        _, measure, cut = counting(stream, self._size, self._overlap, None)
        ranges = split(
            stream.text,
            0,
            len(stream.text),
            tuple(
                around(separator_level(separator), stream.tags)
                for separator in self._separators
            ),
            size=self._size,
            overlap=self._overlap,
            measure=measure,
            cut=cut,
        )
        return ChunkingResult(
            chunker=self.name, contents=build(stream, tidy(stream.text, ranges))
        )
