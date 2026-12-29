"""Chunks cut where the vocabulary changes: Hearst's TextTiling, with no model."""

import asyncio
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Sequence
from math import sqrt
from statistics import fmean, pstdev
from .models import ChunkingResult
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
from ...llm.tokenizer import Tokenizer

# Common English words, left out of the comparison: they say nothing about the topic.
ENGLISH_STOPWORDS = frozenset(
    """
a about above after again against all am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further
had has have having he her here hers herself him himself his how i if in into is it its itself
just me more most my myself no nor not now of off on once only or other our ours ourselves out
over own same she should so some such than that the their theirs them themselves then there
these they this those through to too under until up very was we were what when where which
while who whom why will with would you your yours yourself yourselves also may might must shall
upon us one two many much every within without
""".split()
)


class TextTilingChunker:
    """Cut a document's contents where the vocabulary changes, as Hearst's TextTiling does.

    1. The words (lowercase runs of letters and digits) are grouped into
       pseudo-sentences of ``sentence_words`` words.
    2. At every gap between two pseudo-sentences, the words of the ``block``
       pseudo-sentences before it and after it, ``stopwords`` left out, are
       compared by the cosine similarity of their counts. The scores are
       smoothed by a moving average of 3.
    3. At each valley of the scores, the depth is how far the score rises to the
       highest point on each side. A cut falls at every valley deeper than
       mean − σ/2 of all the depths (NLTK's default).
    4. A cut moves to the nearest sentence end, found by ``splitter`` (by default
       ``RuleSentenceSplitter``).

    It needs no model and gives the same chunks for the same text; it misses a
    topic change that keeps the same words, and synonyms. Text in a language
    written without spaces counts as one word per run. Under two
    pseudo-sentences there is no cut.

    A part longer than ``size`` is packed into chunks at sentence ends.
    Lengths are characters by default (``size=4000``), or tokens with a
    ``tokenizer`` (``size=1000``), with every chunk at most ``size`` tokens on
    its own. By default chunks do not overlap; with ``overlap`` (same unit as
    ``size``), each chunk but the first starts with whole sentences from the end
    of the one before, as many as fit in ``overlap`` without the chunk passing
    ``size``. Origins, assets, IDs and neighbours are set as by the other chunkers.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.
    """

    _WORD = re.compile(r"\w+")  # a word: a run of letters and digits

    def __init__(
        self,
        size: int | None = None,
        *,
        overlap: int = 0,
        sentence_words: int = 20,
        block: int = 10,
        stopwords: Iterable[str] | None = None,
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
        for name, value in (("sentence_words", sentence_words), ("block", block)):
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{name} must be an integer")
            if value < 1:
                raise ValueError(f"{name} must be at least 1")
        if stopwords is None:
            stopwords = ENGLISH_STOPWORDS
        elif isinstance(stopwords, str):
            raise TypeError("stopwords must be a collection of words, not one string")
        words = frozenset(stopwords)
        if not all(isinstance(word, str) for word in words):
            raise TypeError("stopwords must be strings")
        if size is None:
            size = 4000 if tokenizer is None else 1000
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets
        self._sentence_words = sentence_words
        self._block = block
        self._stopwords = frozenset(word.lower() for word in words)
        self._splitter: SentenceSplitter = splitter
        self._tokenizer = tokenizer

    @property
    def name(self) -> str:
        return "chunking_texttiling"

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.chunk, texts)

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        text = stream.text
        starts, measure, cut = counting(stream, self._size, 0, self._tokenizer)
        units = sentence_units(stream, self._splitter, self._size, measure, cut)
        if not units:
            return ChunkingResult(chunker=self.name)
        unit_starts = [start for start, _ in units]
        cuts: set[int] = set()
        for position in self._boundaries(text):
            # The nearest sentence start after the first one.
            index = bisect_left(unit_starts, position)
            nearest = min(
                (
                    candidate
                    for candidate in (index - 1, index)
                    if 1 <= candidate < len(units)
                ),
                key=lambda candidate: abs(unit_starts[candidate] - position),
                default=None,
            )
            if nearest is not None:
                cuts.add(nearest)
        groups: list[list[tuple[int, int]]] = [[units[0]]]
        for index, unit in enumerate(units[1:], start=1):
            if index in cuts:
                groups.append([unit])
            else:
                groups[-1].append(unit)
        ranges = group_ranges(
            stream, groups, self._size, measure, starts, self._tokenizer, self._overlap
        )
        return ChunkingResult(chunker=self.name, contents=build(stream, ranges))

    def _boundaries(self, text: str) -> list[int]:
        """Where TextTiling cuts: the character position of the pseudo-sentence after each cut gap."""
        matches = list(self._WORD.finditer(text))
        size = self._sentence_words
        positions = [matches[index].start() for index in range(0, len(matches), size)]
        counts = [
            Counter(
                word
                for match in matches[index : index + size]
                if (word := match.group().lower()) not in self._stopwords
            )
            for index in range(0, len(matches), size)
        ]
        if len(counts) < 2:
            return []
        scores = [
            self._similarity(
                self._total(counts[max(0, gap - self._block) : gap]),
                self._total(counts[gap : gap + self._block]),
            )
            for gap in range(1, len(counts))
        ]
        smooth = [
            fmean(scores[max(0, index - 1) : index + 2]) for index in range(len(scores))
        ]
        depths = [self._depth(smooth, index) for index in range(len(smooth))]
        cutoff = fmean(depths) - pstdev(depths) / 2
        return [
            positions[index + 1]
            for index, depth in enumerate(depths)
            if depth > cutoff and self._valley(smooth, index)
        ]

    @staticmethod
    def _total(counts: list[Counter[str]]) -> Counter[str]:
        total: Counter[str] = Counter()
        for count in counts:
            total.update(count)
        return total

    @staticmethod
    def _similarity(first: Counter[str], second: Counter[str]) -> float:
        """Cosine similarity of two word counts; 0 when either is empty."""
        if len(first) > len(second):
            first, second = second, first
        dot = sum(value * second[word] for word, value in first.items())
        norms = sqrt(sum(value * value for value in first.values())) * sqrt(
            sum(value * value for value in second.values())
        )
        return dot / norms if norms else 0.0

    @staticmethod
    def _depth(scores: list[float], index: int) -> float:
        """How far the score rises from ``index`` to the highest point on each side."""
        left = index
        while left > 0 and scores[left - 1] >= scores[left]:
            left -= 1
        right = index
        while right < len(scores) - 1 and scores[right + 1] >= scores[right]:
            right += 1
        return (scores[left] - scores[index]) + (scores[right] - scores[index])

    @staticmethod
    def _valley(scores: list[float], index: int) -> bool:
        """A local minimum: lower than the score before it, and not higher than the one after (first of a plateau)."""
        before = index == 0 or scores[index] < scores[index - 1]
        after = index == len(scores) - 1 or scores[index] <= scores[index + 1]
        return before and after
