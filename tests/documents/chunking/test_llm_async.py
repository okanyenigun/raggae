"""chunk_async gives chunk's result, awaiting each call to the LLM; the calls still go one after another."""

import asyncio

import pytest

from raggae.documents.chunking import ChunkingFindingCode, ChunkingResult, LLMChunker, DocumentChunker
from tests.documents.chunking.conftest import Words, unified
from tests.documents.chunking.test_llm import Reader, document, response


class AsyncReader(Reader):
    """The same answers through query_async only, as a hiyal client built for async; records overlapping calls."""

    def __init__(self, replies=None, error=None):
        super().__init__(replies)
        self.error = error
        self.running = 0
        self.most_at_once = 0

    def query(self, user_prompt):
        raise AssertionError("query called during chunk_async")

    async def query_async(self, user_prompt):
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            await asyncio.sleep(0)
            if self.error is not None:
                raise self.error
            return Reader.query(self, user_prompt)
        finally:
            self.running -= 1


@pytest.mark.parametrize("labels,options", [
    ("LLLWWWLLLL", {"window": 4}),
    ("L" * 10, {"window": 4}),
    ("LLWW", {}),
    ("L" * 6, {"size": 50}),
    ("L" * 6, {"size": 8, "tokenizer": Words()}),
])
def test_chunk_async_gives_the_same_result_and_asks_the_same_windows(labels, options):
    source, _ = document(labels)
    sync, concurrent = Reader(), AsyncReader()
    expected = DocumentChunker(LLMChunker(llm=sync, **options)).chunk(source)
    result = asyncio.run(DocumentChunker(LLMChunker(llm=concurrent, **options)).chunk_async(source))
    assert result == expected
    assert concurrent.requests == sync.requests
    assert concurrent.most_at_once == 1  # each window waits for the answer before it


def test_a_failed_window_is_a_finding_as_in_chunk():
    source, _ = document("LLLWWWLLLL")
    refused = {0: response("", refusal="I can't help with that.")}
    expected = DocumentChunker(LLMChunker(llm=Reader(replies=refused), window=4)).chunk(source)
    result = asyncio.run(DocumentChunker(LLMChunker(llm=AsyncReader(replies=refused), window=4)).chunk_async(source))
    assert result == expected
    assert [finding.code for finding in result.findings] == [ChunkingFindingCode.BOUNDARIES_FAILED]


def test_a_runtime_error_from_the_call_is_a_failed_window_and_other_errors_stop_the_run():
    source, _ = document("LLWW")
    result = asyncio.run(DocumentChunker(LLMChunker(llm=AsyncReader(error=RuntimeError("incomplete")))).chunk_async(source))
    assert len(result.contents) == 1
    assert [finding.code for finding in result.findings] == [ChunkingFindingCode.BOUNDARIES_FAILED]
    with pytest.raises(ConnectionError):
        asyncio.run(DocumentChunker(LLMChunker(llm=AsyncReader(error=ConnectionError("no network")))).chunk_async(source))


def test_an_empty_document_asks_nothing_and_bad_input_fails_as_in_chunk():
    reader = AsyncReader()
    assert asyncio.run(DocumentChunker(LLMChunker(llm=reader)).chunk_async(unified())) == ChunkingResult(chunker="chunking_llm")
    assert reader.requests == []
    with pytest.raises(TypeError, match="UnificationResult"):
        asyncio.run(DocumentChunker(LLMChunker(llm=reader)).chunk_async(unified().contents))
