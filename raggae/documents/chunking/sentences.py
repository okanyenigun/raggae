"""Chunks that end where a sentence ends: contents first, then sentences, then words."""

from collections.abc import Sequence
import asyncio
from .models import ChunkingResult
from .utils import (
    around,
    build,
    check_split_assets,
    check_window,
    counting,
    fit,
    join,
    sentence_level,
    separator_level,
    split,
    tidy,
)
from .sentence_splitter import RuleSentenceSplitter, SentenceSplitter
from ..shared.content import plain_contents
from ...llm.tokenizer import Tokenizer


class SentenceChunker:
    """Cut a document's contents into chunks that end where a sentence ends.

    The contents' texts are joined in reading order with a blank line between
    them, and cut, as LlamaIndex's ``SentenceSplitter`` does, at four levels:

    1. blank lines, which include every boundary between two contents, so a
       chunk ends where a content ends when the contents fit;
    2. sentence ends, found by ``splitter`` (by default ``RuleSentenceSplitter``,
       punctuation rules with no dependency), for a content too long to fit;
    3. spaces, only for a sentence longer than ``size``;
    4. a cut by count, only for a word longer than ``size``.

    Pieces are packed into chunks of at most ``size``, and the next chunk starts
    with whole pieces, usually whole sentences, from the end of the previous
    one, at most ``overlap``. A single line break is not a sentence end.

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
        splitter: SentenceSplitter | None = None,
        tokenizer: Tokenizer | None = None,
        split_assets: bool = False,
    ) -> None:
        if tokenizer is not None and not isinstance(tokenizer, Tokenizer):
            raise TypeError(
                "tokenizer must provide token_starts and count, such as TiktokenTokenizer or HuggingFaceTokenizer"
            )
        if splitter is None:
            splitter = RuleSentenceSplitter()
        elif not isinstance(splitter, SentenceSplitter):
            raise TypeError("splitter must provide sentence_starts")
        if size is None:
            size = 4000 if tokenizer is None else 1000
        if overlap is None:
            overlap = 600 if tokenizer is None else 150
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets
        self._splitter: SentenceSplitter = splitter
        self._tokenizer = tokenizer

    @property
    def name(self) -> str:
        return "chunking_sentence"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        text = stream.text
        levels = tuple(
            around(level, stream.tags)
            for level in (
                separator_level("\n\n"),
                sentence_level(self._splitter),
                separator_level(" "),
            )
        )
        starts, measure, cut = counting(
            stream, self._size, self._overlap, self._tokenizer
        )
        ranges = tidy(
            text,
            split(
                text,
                0,
                len(text),
                levels,
                size=self._size,
                overlap=self._overlap,
                measure=measure,
                cut=cut,
            ),
        )
        if self._tokenizer is not None:
            ranges = fit(text, ranges, starts, self._tokenizer, self._size, stream.tags)
        return ChunkingResult(chunker=self.name, contents=build(stream, ranges))
