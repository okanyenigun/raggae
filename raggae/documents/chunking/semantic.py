"""Chunks cut where the topic changes, judged by the embeddings of neighbouring sentences."""

import asyncio
from collections.abc import Callable, Sequence
from math import floor, sqrt, sumprod
from .models import Stream, ChunkingResult
from .utils import (
    build,
    check_split_assets,
    check_window,
    counting,
    group_ranges,
    join,
    sentence_units,
)
from .sentence_splitter import RuleSentenceSplitter, SentenceSplitter
from ..shared.content import plain_contents
from ...llm.embedder import Embedder
from ...llm.tokenizer import Tokenizer


# What chunking works on: the stream, its sentences, how lengths are measured, and the windows to embed.
type _Prepared = tuple[
    Stream, list[tuple[int, int]], Callable[[int, int], int], list[int], list[str]
]


class SemanticChunker:
    """Cut a document's contents where the topic changes.

    As LangChain's ``SemanticChunker`` and LlamaIndex's
    ``SemanticSplitterNodeParser`` do:

    1. The contents are split into sentences by ``splitter`` (by default
       ``RuleSentenceSplitter``); a sentence longer than ``size`` is cut
       between words first.
    2. Each sentence is embedded together with ``window`` sentences on each
       side, so a short sentence ("Yes.") still says something.
    3. The distance between each window and the next is 1 − cosine similarity.
    4. A cut falls wherever the distance is above the document's
       ``percentile``-th percentile (95 by default): the largest gaps,
       judged against the document itself.

    A cut can fall at any sentence end, between contents or pages too. A part
    longer than ``size`` is packed into chunks at sentence ends, as
    ``SentenceChunker`` does. Lengths are characters by default
    (``size=4000``), or tokens with a ``tokenizer`` (``size=1000``), with every
    chunk at most ``size`` tokens on its own. By default chunks do not overlap,
    since a cut marks a topic change; with ``overlap`` (same unit as ``size``),
    each chunk but the first starts with whole sentences from the end of the one
    before, as many as fit in ``overlap`` without the chunk passing ``size``. The embedder is called once per chunking, with one text per
    sentence; provider errors stop the run. Origins, assets, IDs and neighbours
    are set as by the other chunkers.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.
    """

    def __init__(
        self,
        embedder: Embedder,
        size: int | None = None,
        *,
        overlap: int = 0,
        window: int = 1,
        percentile: float = 95,
        splitter: SentenceSplitter | None = None,
        tokenizer: Tokenizer | None = None,
        split_assets: bool = False,
    ) -> None:
        if not isinstance(embedder, Embedder):
            raise TypeError(
                "embedder must provide embed, such as OpenAIEmbedder or SentenceTransformerEmbedder"
            )
        if tokenizer is not None and not isinstance(tokenizer, Tokenizer):
            raise TypeError(
                "tokenizer must provide token_starts and count, such as TiktokenTokenizer or HuggingFaceTokenizer"
            )
        if splitter is None:
            splitter = RuleSentenceSplitter()
        elif not isinstance(splitter, SentenceSplitter):
            raise TypeError("splitter must provide sentence_starts")
        if not isinstance(window, int) or isinstance(window, bool):
            raise TypeError("window must be an integer")
        if window < 0:
            raise ValueError("window must be at least 0")
        if not isinstance(percentile, int | float) or isinstance(percentile, bool):
            raise TypeError("percentile must be a number")
        if not 0 <= percentile <= 100:
            raise ValueError("percentile must be between 0 and 100")
        if size is None:
            size = 4000 if tokenizer is None else 1000
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._embedder = embedder
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets
        self._window = window
        self._percentile = float(percentile)
        self._splitter: SentenceSplitter = splitter
        self._tokenizer = tokenizer

    @property
    def name(self) -> str:
        return "chunking_semantic"

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        prepared = self._windows(texts)
        if prepared is None:
            return ChunkingResult(chunker=self.name)
        return self._result(prepared, self._embedder.embed(prepared[-1]))

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, awaiting the embedder's ``embed_async``; splitting and cutting run in a worker thread."""
        prepared = await asyncio.to_thread(self._windows, texts)
        if prepared is None:
            return ChunkingResult(chunker=self.name)
        vectors = await self._embedder.embed_async(prepared[-1])
        return await asyncio.to_thread(self._result, prepared, vectors)

    def _windows(self, texts: Sequence[str] | str) -> _Prepared | None:
        """The stream, its sentences and how lengths are measured, and each sentence's window to embed."""
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        text = stream.text
        starts, measure, cut = counting(stream, self._size, 0, self._tokenizer)
        units = sentence_units(stream, self._splitter, self._size, measure, cut)
        if not units:
            return None
        windows = [
            text[
                units[max(0, index - self._window)][0] : units[
                    min(len(units) - 1, index + self._window)
                ][1]
            ]
            for index in range(len(units))
        ]
        return stream, units, measure, starts, windows

    def _result(
        self, prepared: _Prepared, vectors: list[list[float]]
    ) -> ChunkingResult:
        """The chunks: a new one where neighbouring windows' meaning is far apart."""
        stream, units, measure, starts, windows = prepared
        if len(vectors) != len(windows):
            raise RuntimeError(
                f"the embedder returned {len(vectors)} vectors for {len(windows)} texts"
            )
        distances = [
            self._distance(vectors[index], vectors[index + 1])
            for index in range(len(units) - 1)
        ]
        threshold = (
            self._nth_percentile(distances, self._percentile) if distances else 0.0
        )
        groups: list[list[tuple[int, int]]] = [[units[0]]]
        for unit, distance in zip(units[1:], distances):
            if distance > threshold:
                groups.append([unit])
            else:
                groups[-1].append(unit)
        ranges = group_ranges(
            stream,
            groups,
            self._size,
            measure,
            starts,
            self._tokenizer,
            self._overlap,
        )
        return ChunkingResult(chunker=self.name, contents=build(stream, ranges))

    @staticmethod
    def _distance(first: list[float], second: list[float]) -> float:
        """1 − cosine similarity; 0 when either vector is all zeros."""
        norms = sqrt(sumprod(first, first)) * sqrt(sumprod(second, second))
        if not norms:
            return 0.0
        return 1.0 - sumprod(first, second) / norms

    @staticmethod
    def _nth_percentile(values: list[float], percentile: float) -> float:
        """The percentile with linear interpolation between the closest ranks, as numpy's default."""
        ordered = sorted(values)
        position = (len(ordered) - 1) * percentile / 100
        low = floor(position)
        high = min(low + 1, len(ordered) - 1)
        return ordered[low] + (ordered[high] - ordered[low]) * (position - low)
