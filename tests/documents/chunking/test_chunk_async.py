"""chunk_async gives chunk's result for every chunker; the semantic chunker awaits its embedder."""

import asyncio
import threading

import pytest

from raggae.documents.chunking import (
    DocumentChunker,
    CharacterChunker, Chunker, JsonChunker, OpenAIEmbedder, PageChunker, RecursiveCharacterChunker, SemanticChunker,
    SentenceChunker, SentenceTransformerEmbedder, TextTilingChunker, TokenChunker,
)
from raggae.documents.sequencing import ContentSequencer
from tests.documents.chunking.conftest import LAMP, Words, text, unified
from tests.documents.chunking.test_semantic import LAMP_SENTENCES, WEATHER_SENTENCES, Topics

CHUNKERS = [
    lambda: CharacterChunker(40, 5), lambda: RecursiveCharacterChunker(40, 5), lambda: TokenChunker(Words(), 8, 2, ("\n\n", " ")),
    lambda: SentenceChunker(40, 0), lambda: PageChunker(40, 0), lambda: TextTilingChunker(40),
    lambda: JsonChunker(40),
]


@pytest.mark.parametrize("make", CHUNKERS)
def test_chunk_async_runs_chunk_off_the_event_loop_thread(make):
    chunker = make()
    assert isinstance(chunker, Chunker)
    source = unified(*LAMP)
    threads = []
    original = chunker.chunk
    chunker.chunk = lambda result: threads.append(threading.get_ident()) or original(result)

    async def main():
        return await DocumentChunker(chunker).chunk_async(source), threading.get_ident()

    result, loop_thread = asyncio.run(main())
    assert len(threads) == 1 and threads[0] != loop_thread and result == DocumentChunker(make()).chunk(source)


class RemoteTopics(Topics):
    """Vectors through embed_async only, as a model behind a network call."""

    def embed(self, texts):
        raise AssertionError("embed called during chunk_async")

    async def embed_async(self, texts):
        await asyncio.sleep(0)
        return Topics.embed(self, texts)


def test_the_semantic_chunker_awaits_its_embedder():
    source = unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1"))
    expected = DocumentChunker(SemanticChunker(Topics())).chunk(source)
    embedder = RemoteTopics()
    assert asyncio.run(DocumentChunker(SemanticChunker(embedder)).chunk_async(source)) == expected
    assert len(embedder.calls) == 1
    with pytest.raises(TypeError, match="UnificationResult"):
        asyncio.run(DocumentChunker(SemanticChunker(Topics())).chunk_async(source.contents))


def test_the_embedders_and_the_sequencer_have_async_twins():
    for embedder in (OpenAIEmbedder, SentenceTransformerEmbedder):
        assert asyncio.iscoroutinefunction(embedder.embed_async)
    assert asyncio.iscoroutinefunction(ContentSequencer.sequence_async)
