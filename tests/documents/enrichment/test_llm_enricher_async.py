"""enrich_async gives enrich's result, awaiting each chunk's call, several at a time."""

import asyncio
import json

import pytest

from raggae.documents.enrichment import DocumentEnricher, EnrichmentFindingCode, LLMEnricher
from tests.documents.enrichment.test_llm_enricher import RISK, Model, answers, chunks, hiyal  # noqa: F401

# Every test needs the stand-in hiyal for its Extraction.
pytestmark = pytest.mark.usefixtures("hiyal")


class AsyncModel(Model):
    """The same answers through query_async only, as a hiyal client built for async; each call waits a little."""

    def __init__(self, answer, error=None):
        super().__init__(answer)
        self.error = error
        self.running = 0
        self.most_at_once = 0

    def query(self, system_prompt, user_prompt):
        raise AssertionError("query called during enrich_async")

    async def query_async(self, system_prompt, user_prompt):
        self.running += 1
        self.most_at_once = max(self.most_at_once, self.running)
        try:
            await asyncio.sleep(0.01)
            if self.error is not None:
                raise self.error
            return Model.query(self, system_prompt, user_prompt)
        finally:
            self.running -= 1


def by_chunk(chunk):
    """A different answer per chunk, unreadable for the one about the lawn."""
    if "lawn" in chunk:
        return "not JSON"
    return json.dumps({"keywords": [chunk.split()[1]], "risk": "low"})


def test_enrich_async_gives_the_same_result_as_enrich():
    source = chunks()
    expected = DocumentEnricher(LLMEnricher(fields=("keywords", RISK), llm=Model(by_chunk))).enrich(source)
    model = AsyncModel(by_chunk)
    result = asyncio.run(DocumentEnricher(LLMEnricher(fields=("keywords", RISK), llm=model)).enrich_async(source))
    assert result == expected
    assert [finding.code for finding in result.findings] == [EnrichmentFindingCode.FAILED]
    assert len(model.requests) == len(source.contents) == 3


def test_the_calls_run_together_up_to_max_concurrency():
    everything = AsyncModel(answers(keywords=["lamp"]))
    asyncio.run(DocumentEnricher(LLMEnricher(fields=("keywords",), llm=everything)).enrich_async(chunks()))
    assert everything.most_at_once == 3
    limited = AsyncModel(answers(keywords=["lamp"]))
    asyncio.run(DocumentEnricher(LLMEnricher(fields=("keywords",), llm=limited, max_concurrency=1)).enrich_async(chunks()))
    assert limited.most_at_once == 1
    # Started in chunk order.
    assert [request[1]["text"] for request in limited.requests] == [content.text for content in chunks().contents]


def test_a_provider_error_is_raised_as_is_not_turned_into_a_finding():
    with pytest.raises(ConnectionError, match="no network"):
        asyncio.run(DocumentEnricher(LLMEnricher(fields=("keywords",), llm=AsyncModel(str, ConnectionError("no network")))).enrich_async(chunks()))


def test_bad_input_fails_as_in_enrich():
    with pytest.raises(TypeError, match="ChunkingResult"):
        asyncio.run(DocumentEnricher(LLMEnricher(fields=("keywords",), llm=AsyncModel(str))).enrich_async(chunks().contents))
