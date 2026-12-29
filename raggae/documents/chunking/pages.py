"""Chunks that each hold one page: a page that fits is one chunk, a longer one is split within itself."""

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
    fit,
    join,
    page_ranges,
    separator_level,
    split,
    tidy,
)
from ..shared.content import plain_contents
from ...llm.tokenizer import Tokenizer


class PageChunker:
    """Cut a document's contents into chunks that never hold more than one page.

    A page is a run of consecutive contents, in reading order, with the same
    ``page_index``: a PDF page, a slide, a sheet. A document without pages is
    all page 0. A page that fits in ``size`` becomes one chunk, however small;
    pages are never merged. A longer page is split within itself as
    ``RecursiveCharacterChunker`` splits: blank lines (content boundaries),
    then line breaks, then spaces, then by count; ``separators`` changes that
    order, and ``separators=()`` cuts plain windows. Neighbouring chunks of the
    same page share whole pieces, at most ``overlap``; the first chunk of a page
    starts at the page's start.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.

    Lengths are characters by default (``size=4000``, ``overlap=600``). With a
    ``tokenizer`` they are tokens instead (``size=1000``, ``overlap=150``), and
    every chunk has at most ``size`` tokens on its own, as with
    ``TokenChunker``. Origins, assets, IDs and neighbours are set as by the
    other chunkers.
    """

    def __init__(
        self,
        size: int | None = None,
        overlap: int | None = None,
        *,
        separators: Sequence[str] = ("\n\n", "\n", " "),
        tokenizer: Tokenizer | None = None,
        split_assets: bool = False,
    ) -> None:
        if tokenizer is not None and not isinstance(tokenizer, Tokenizer):
            raise TypeError(
                "tokenizer must provide token_starts and count, such as TiktokenTokenizer or HuggingFaceTokenizer"
            )
        if size is None:
            size = 4000 if tokenizer is None else 1000
        if overlap is None:
            overlap = 600 if tokenizer is None else 150
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets
        self._separators = check_separators(separators)
        self._tokenizer = tokenizer

    @property
    def name(self) -> str:
        return "chunking_page"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        text = stream.text
        levels = tuple(
            around(separator_level(separator), stream.tags)
            for separator in self._separators
        )
        starts, measure, cut = counting(
            stream, self._size, self._overlap, self._tokenizer
        )
        ranges: list[tuple[int, int]] = []
        # Each page is split on its own, so neither overlap nor the token limit's
        # shortening ever moves text into another page's chunk.
        for start, end in page_ranges(stream):
            pieces = tidy(
                text,
                split(
                    text,
                    start,
                    end,
                    levels,
                    size=self._size,
                    overlap=self._overlap,
                    measure=measure,
                    cut=cut,
                ),
            )
            if self._tokenizer is not None:
                pieces = fit(
                    text, pieces, starts, self._tokenizer, self._size, stream.tags
                )
            ranges.extend(pieces)
        return ChunkingResult(chunker=self.name, contents=build(stream, ranges))
