"""Chunks cut where an LLM says the topic changes, reading windows of numbered sentences."""

import json
import re
from bisect import bisect_right
from collections.abc import Callable, Generator, Sequence
from typing import Any
from .models import ChunkingFinding, ChunkingFindingCode, ChunkingResult, Stream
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
from ...llm import hiyal
from ...prompts import PromptHub
from ...llm.tokenizer import Tokenizer

# The window loop: yields each window's prompt, is sent the model's answer, returns the cuts.
type _Windows = Generator[str, Any, tuple[set[int], list[ChunkingFinding]]]
# What chunking works on: the joined stream, its sentences, and how lengths are measured.
type _Units = tuple[Stream, list[tuple[int, int]], Callable[[int, int], int], list[int]]


class LLMChunker:
    """Cut a document's contents where an LLM says the topic changes.

    The contents are split into sentences by ``splitter`` (by default
    ``RuleSentenceSplitter``). The LLM reads ``window`` numbered sentences at a
    time and answers with the numbers of those that start a new topic, as a
    JSON array (``[12, 31]``, or ``[]``). The next window starts at the last cut
    the LLM made, since that topic may run past the window, but always at
    least half a window further on; cuts after that start are asked again. A
    document of N sentences takes between N/window and 2N/window calls, one
    after another.

    The LLM is reached through hiyal (``pip install 'raggae[llm-hiyal]'``),
    as by ``LLMCaptioner``: every keyword the chunker does not use goes
    unchanged to hiyal's ``LLM``, for example
    ``LLMChunker(provider="openai", model="gpt-5-mini", thinking_effort="low")``;
    or pass a hiyal client as ``llm=``. The prompt is the prompt hub's
    ``chunk.boundaries`` version ``v1``, pinned; ``prompt=`` replaces it.

    ``chunk_async`` gives the same result for async callers, awaiting each call
    natively. The calls still go one after another, since each window starts
    where the answer before it cut. A hiyal client is either synchronous or
    asynchronous: use ``chunk`` with a synchronous one (the default) and
    ``chunk_async`` with one built with ``asynchronous=True``.

    A refusal, an incomplete answer, or one that is not a JSON array of
    integers leaves that window uncut, with a ``chunking.boundaries_failed``
    finding; numbers out of range are ignored. Provider errors stop the run.

    A part longer than ``size`` is packed into chunks at sentence ends. Lengths
    are characters by default (``size=4000``), or tokens with a ``tokenizer``
    (``size=1000``), with every chunk at most ``size`` tokens on its own. By
    default chunks do not overlap; with ``overlap`` (same unit as ``size``), each
    chunk but the first starts with whole sentences from the end of the one
    before, as many as fit in ``overlap`` without the chunk passing ``size``. Origins, assets, IDs and neighbours are set as by the other
    chunkers.

    An asset tag (``<asset ...>...</asset>``, which stands for a picture or table) is
    never cut, unless ``split_assets=True``: a cut that would fall inside one falls
    before or after it, and a tag longer than ``size`` is one chunk, over the limit.
    """

    # The first JSON array in an answer, which may come with words around it.
    _ARRAY = re.compile(r"\[[^\[\]]*\]")

    def __init__(
        self,
        *,
        llm: Any = None,
        size: int | None = None,
        overlap: int = 0,
        window: int = 40,
        prompt: str | None = None,
        splitter: SentenceSplitter | None = None,
        tokenizer: Tokenizer | None = None,
        split_assets: bool = False,
        **settings: Any,
    ) -> None:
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
        if window < 2:
            raise ValueError("window must be at least 2 sentences")
        if prompt is None:
            prompt = PromptHub().get("chunk.boundaries", "v1").text
        elif not isinstance(prompt, str):
            raise TypeError("prompt must be a string or None")
        elif not prompt.strip():
            raise ValueError("prompt must not be blank")
        if size is None:
            size = 4000 if tokenizer is None else 1000
        check_window(size, overlap)
        check_split_assets(split_assets)
        self._llm = hiyal.client(llm, settings)
        self._size = size
        self._overlap = overlap
        self._split_assets = split_assets
        self._window = window
        self._prompt = prompt
        self._splitter: SentenceSplitter = splitter
        self._tokenizer = tokenizer

    @property
    def name(self) -> str:
        return "chunking_llm"

    def chunk(self, texts: Sequence[str] | str) -> ChunkingResult:
        stream, units, measure, starts = self._units(texts)
        if not units:
            return ChunkingResult(chunker=self.name)
        windows = self._windows(stream, units)
        try:
            prompt = next(windows)
            while True:
                try:
                    reply = self._llm.query(user_prompt=prompt)
                except RuntimeError as error:
                    # Back into its window, which records it as a failed window.
                    prompt = windows.throw(error)
                else:
                    prompt = windows.send(reply)
        except StopIteration as done:
            cuts, findings = done.value
        finally:
            windows.close()
        return self._result(stream, units, measure, starts, cuts, findings)

    async def chunk_async(self, texts: Sequence[str] | str) -> ChunkingResult:
        """``chunk`` for async callers, awaiting each call to the LLM natively."""
        stream, units, measure, starts = self._units(texts)
        if not units:
            return ChunkingResult(chunker=self.name)
        windows = self._windows(stream, units)
        try:
            prompt = next(windows)
            while True:
                try:
                    reply = await self._llm.query_async(user_prompt=prompt)
                except RuntimeError as error:
                    prompt = windows.throw(error)
                else:
                    prompt = windows.send(reply)
        except StopIteration as done:
            cuts, findings = done.value
        finally:
            windows.close()
        return self._result(stream, units, measure, starts, cuts, findings)

    def _units(self, texts: Sequence[str] | str) -> _Units:
        """The contents joined into one stream, split into sentences no longer than ``size``."""
        stream = join(plain_contents(texts), split_assets=self._split_assets)
        starts, measure, cut = counting(stream, self._size, 0, self._tokenizer)
        units = sentence_units(stream, self._splitter, self._size, measure, cut)
        return stream, units, measure, starts

    def _result(
        self,
        stream: Stream,
        units: list[tuple[int, int]],
        measure: Callable[[int, int], int],
        starts: list[int],
        cuts: set[int],
        findings: list[ChunkingFinding],
    ) -> ChunkingResult:
        """The chunks: a new one at each cut, longer ones packed at sentence ends."""
        groups: list[list[tuple[int, int]]] = [[units[0]]]
        for index, unit in enumerate(units[1:], start=1):
            if index in cuts:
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
        return ChunkingResult(
            chunker=self.name, contents=build(stream, ranges), findings=tuple(findings)
        )

    def _windows(self, stream: Stream, units: list[tuple[int, int]]) -> _Windows:
        """The window loop, written once for both methods: the sentences that start a new chunk, and the windows that failed."""
        cuts: set[int] = set()
        findings: list[ChunkingFinding] = []
        start = 0
        while True:
            end = min(start + self._window, len(units))
            window = units[start:end]
            try:
                reply = yield self._request(stream.text, window)
                found = [start + index for index in self._numbers(reply, len(window))]
            except RuntimeError as error:
                found = []
                findings.append(self._finding(stream, units, start, end, error))
            if end == len(units):
                cuts.update(found)
                return cuts, findings
            following = max([start + self._window // 2, *found])
            cuts.update(index for index in found if index <= following)
            start = following

    def _request(self, text: str, window: list[tuple[int, int]]) -> str:
        """The prompt for one window: its sentences, numbered from 1."""
        numbered = "\n".join(
            f"[{number}] {' '.join(text[start:end].split())}"
            for number, (start, end) in enumerate(window, start=1)
        )
        return f"{self._prompt}\n\n{numbered}"

    def _numbers(self, reply: Any, length: int) -> list[int]:
        """The window-relative indexes of the sentences the LLM says start a new topic."""
        answer = hiyal.answer(reply, task="find the topic changes", nothing="no answer")
        match = self._ARRAY.search(answer)
        try:
            numbers = json.loads(match.group()) if match else None
        except json.JSONDecodeError:
            numbers = None
        if not isinstance(numbers, list) or not all(
            isinstance(number, int) and not isinstance(number, bool)
            for number in numbers
        ):
            raise RuntimeError(
                f"The model's answer was not a list of sentence numbers: {answer[:80]!r}"
            )
        return sorted({number - 1 for number in numbers if 2 <= number <= length})

    @staticmethod
    def _finding(
        stream: Stream,
        units: list[tuple[int, int]],
        start: int,
        end: int,
        error: RuntimeError,
    ) -> ChunkingFinding:
        """A finding for a window that failed, placed at its first sentence's content."""
        content = stream.contents[bisect_right(stream.starts, units[start][0]) - 1]
        origin = content.metadata.origins[0]
        return ChunkingFinding(
            code=ChunkingFindingCode.BOUNDARIES_FAILED,
            message=f"Sentences {start + 1}–{end} were not cut: {error}",
            page_index=origin.page_index,
            region_id=origin.region_id,
        )
