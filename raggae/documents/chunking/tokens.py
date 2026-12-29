"""Chunks of at most a number of tokens, cut at the most natural break that fits."""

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
    separator_level,
    split,
    tidy,
)
from ..shared.content import plain_contents
from ...llm.tokenizer import Tokenizer


class TokenChunker:
    """Cut a document's contents into chunks of at most ``size`` tokens.

    It cuts as ``RecursiveCharacterChunker`` does, with every length counted in
    tokens of the given tokenizer: blank lines first (every boundary between
    two contents is one), then line breaks, then spaces, then a cut by count.
    Pieces are packed into chunks of at most ``size``, and neighbouring
    chunks share whole pieces, at most ``overlap`` tokens. With
    ``separators=()`` it cuts plain windows of ``size`` tokens, sharing
    exactly ``overlap``.

    The joined text is tokenized once, and a piece counts the tokens starting
    inside it. Each finished chunk is then counted again on its own text; if it
    is over, which a word at its edge tokenizing differently alone can cause,
    its end moves back and the rest goes to the next chunk. So every chunk has
    at most ``size`` tokens on its own; only an asset tag, or a single
    character with more tokens than that, possible with a tiny ``size``, can exceed it.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.

    Counts leave out special tokens (``[CLS]``, ``[SEP]``, …) that the
    embedding model adds itself. Origins, assets, IDs and neighbours are set as
    by the other chunkers.
    """

    def __init__(
        self,
        tokenizer: Tokenizer,
        size: int = 1000,
        overlap: int = 150,
        separators: Sequence[str] = ("\n\n", "\n", " "),
        *,
        split_assets: bool = False,
    ) -> None:
        if not isinstance(tokenizer, Tokenizer):
            raise TypeError(
                "tokenizer must provide token_starts and count, such as TiktokenTokenizer or HuggingFaceTokenizer"
            )
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._tokenizer = tokenizer
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets
        self._separators = check_separators(separators)

    @property
    def name(self) -> str:
        return "chunking_token"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        text = stream.text
        starts, measure, cut = counting(
            stream, self._size, self._overlap, self._tokenizer
        )
        ranges = split(
            text,
            0,
            len(text),
            tuple(
                around(separator_level(separator), stream.tags)
                for separator in self._separators
            ),
            size=self._size,
            overlap=self._overlap,
            measure=measure,
            cut=cut,
        )
        ranges = fit(
            text, tidy(text, ranges), starts, self._tokenizer, self._size, stream.tags
        )
        return ChunkingResult(chunker=self.name, contents=build(stream, ranges))
