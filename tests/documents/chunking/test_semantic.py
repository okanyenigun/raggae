"""Chunks cut where the topic changes, with stand-in and mocked embedders."""

import json
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from raggae.documents.chunking import (
    DocumentChunker,
    ChunkingResult, Embedder, OpenAIEmbedder, SemanticChunker, SentenceTransformerEmbedder,
)
from raggae.llm import utils as adapter
from tests.documents.chunking.conftest import LAMP, Words, regions, text, unified

LAMP_WORDS = {"lamp", "cable", "bulb"}
WEATHER_WORDS = {"rain", "wind", "sun"}
LAMP_SENTENCES = "The lamp works. The cable is new. The bulb is bright."
WEATHER_SENTENCES = "Rain fell today. Wind was strong. Sun came later."


class Topics:
    """Stand-in embedder: a text's vector counts its lamp words and its weather words."""

    def __init__(self):
        self.calls = []

    async def embed_async(self, texts):
        return self.embed(texts)

    def embed(self, texts):
        self.calls.append(list(texts))
        vectors = []
        for passage in texts:
            words = re.findall(r"[a-z]+", passage.lower())
            vectors.append([sum(word in LAMP_WORDS for word in words), sum(word in WEATHER_WORDS for word in words)])
        return vectors


def texts(result):
    return [chunk.text for chunk in result.contents]


def test_the_cut_falls_where_the_topic_changes_inside_a_content():
    embedder = Topics()
    result = DocumentChunker(SemanticChunker(embedder)).chunk(unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1")))
    assert texts(result) == [LAMP_SENTENCES, WEATHER_SENTENCES]
    # One call, one window per sentence: each sentence with one neighbour on each side.
    window, = embedder.calls
    assert len(window) == 6
    assert window[0] == "The lamp works. The cable is new."
    assert window[2] == "The cable is new. The bulb is bright. Rain fell today."


def test_the_cut_can_fall_between_contents_and_keeps_their_origins():
    result = DocumentChunker(SemanticChunker(Topics())).chunk(unified(text(LAMP_SENTENCES, "r1"), text(WEATHER_SENTENCES, "r2", page=1)))
    assert texts(result) == [LAMP_SENTENCES, WEATHER_SENTENCES]
    assert [regions(chunk) for chunk in result.contents] == [["r1"], ["r2"]]


def test_window_zero_embeds_each_sentence_alone():
    embedder = Topics()
    result = DocumentChunker(SemanticChunker(embedder, window=0)).chunk(unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1")))
    assert texts(result) == [LAMP_SENTENCES, WEATHER_SENTENCES]
    assert embedder.calls[0][:2] == ["The lamp works.", "The cable is new."]


def test_percentile_100_never_cuts_and_assets_follow_their_description():
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    chunk, = DocumentChunker(SemanticChunker(Topics(), percentile=100)).chunk(source).contents
    assert chunk.metadata.assets == (picture,)
    assert regions(chunk) == ["r1", "r2", "r3"]


def test_a_topic_longer_than_size_is_packed_at_sentence_ends():
    result = DocumentChunker(SemanticChunker(Topics(), size=40)).chunk(unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1")))
    assert texts(result) == [
        "The lamp works. The cable is new.", "The bulb is bright.",
        "Rain fell today. Wind was strong.", "Sun came later.",
    ]
    assert all(len(chunk) <= 40 for chunk in texts(result))


def test_a_sentence_longer_than_size_is_cut_between_words_before_embedding():
    embedder = Topics()
    result = DocumentChunker(SemanticChunker(embedder, size=12)).chunk(unified(text("alpha beta gamma delta epsilon.", "r1")))
    assert embedder.calls == [["alpha beta gamma delta", "alpha beta gamma delta epsilon.", "gamma delta epsilon."]]
    assert texts(result) == ["alpha beta", "gamma delta", "epsilon."]


def test_with_a_tokenizer_size_counts_tokens():
    result = DocumentChunker(SemanticChunker(Topics(), size=7, tokenizer=Words())).chunk(
        unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1"))
    )
    assert texts(result) == [
        "The lamp works. The cable is new.", "The bulb is bright.",
        "Rain fell today. Wind was strong.", "Sun came later.",
    ]
    assert all(Words().count(chunk) <= 7 for chunk in texts(result))


def test_one_sentence_is_one_chunk_and_an_empty_document_calls_nothing():
    embedder = Topics()
    assert texts(DocumentChunker(SemanticChunker(embedder)).chunk(unified(text("Only one.", "r1")))) == ["Only one."]
    assert embedder.calls == [["Only one."]]
    assert DocumentChunker(SemanticChunker(embedder)).chunk(unified()) == ChunkingResult(chunker="chunking_semantic")
    assert len(embedder.calls) == 1


def test_a_wrong_number_of_vectors_is_an_error_and_provider_errors_propagate():
    class Short(Topics):
        async def embed_async(self, texts):
            return self.embed(texts)

        def embed(self, texts):
            return super().embed(texts)[:-1]

    class Down:
        async def embed_async(self, texts):
            return self.embed(texts)

        def embed(self, texts):
            raise ConnectionError("no network")

    source = unified(text(LAMP_SENTENCES, "r1"))
    with pytest.raises(RuntimeError, match="2 vectors for 3 texts"):
        DocumentChunker(SemanticChunker(Short())).chunk(source)
    with pytest.raises(ConnectionError):
        DocumentChunker(SemanticChunker(Down())).chunk(source)


def test_chunks_are_numbered_and_linked_and_results_round_trip():
    result = DocumentChunker(SemanticChunker(Topics())).chunk(unified(text(LAMP_SENTENCES, "r1"), text(WEATHER_SENTENCES, "r2")))
    ids = [chunk.metadata.id_ for chunk in result.contents]
    assert [chunk.metadata.chunk_index for chunk in result.contents] == [0, 1]
    assert [chunk.metadata.next_id for chunk in result.contents] == [ids[1], None]
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("arguments,error,message", [
    ({"embedder": object()}, TypeError, "embed"),
    ({"tokenizer": object()}, TypeError, "token_starts"),
    ({"splitter": object()}, TypeError, "sentence_starts"),
    ({"window": -1}, ValueError, "window"),
    ({"window": True}, TypeError, "window"),
    ({"percentile": 101}, ValueError, "percentile"),
    ({"percentile": "95"}, TypeError, "percentile"),
    ({"size": 0}, ValueError, "size"),
])
def test_bad_arguments_are_caller_errors(arguments, error, message):
    with pytest.raises(error, match=message):
        SemanticChunker(**{"embedder": Topics(), **arguments})


def test_only_a_unification_result_can_be_chunked():
    assert SemanticChunker(Topics()).name == "chunking_semantic"
    assert isinstance(Topics(), Embedder)
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(SemanticChunker(Topics())).chunk(unified(*LAMP).contents)


def test_openai_embedder_through_the_real_sdk_with_the_http_mocked():
    """The real OpenAI SDK, with only the HTTP layer replaced; answers come back out of order."""
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("openai")
    sent = []

    def answer(request):
        body = json.loads(request.content)
        sent.append(body)
        data = [
            {"object": "embedding", "index": index, "embedding": [float(len(passage)), 1.0, 0.0]}
            for index, passage in enumerate(body["input"])
        ]
        return httpx2.Response(200, json={
            "object": "list", "data": data[::-1], "model": body["model"],
            "usage": {"prompt_tokens": 3, "total_tokens": 3},
        })

    embedder = OpenAIEmbedder(
        "text-embedding-3-small", dimensions=3, batch_size=2,
        api_key="test", max_retries=0, http_client=httpx2.Client(transport=httpx2.MockTransport(answer)),
    )
    assert embedder.embed(["a", "bb", "ccc"]) == [[1.0, 1.0, 0.0], [2.0, 1.0, 0.0], [3.0, 1.0, 0.0]]
    assert [body["input"] for body in sent] == [["a", "bb"], ["ccc"]]
    assert {(body["model"], body["dimensions"]) for body in sent} == {("text-embedding-3-small", 3)}
    assert embedder.embed([]) == [] and len(sent) == 2


def test_openai_embedder_takes_a_client_built_elsewhere():
    requests = []
    client = SimpleNamespace(embeddings=SimpleNamespace(create=lambda **request: (
        requests.append(request) or SimpleNamespace(data=[SimpleNamespace(index=0, embedding=(0.5, 0.5))])
    )))
    assert OpenAIEmbedder("text-embedding-3-large", client=client).embed(["x"]) == [[0.5, 0.5]]
    assert requests == [{"model": "text-embedding-3-large", "input": ["x"]}]
    with pytest.raises(TypeError, match="not both"):
        OpenAIEmbedder("text-embedding-3-large", client=client, api_key="test")
    with pytest.raises(TypeError, match="OpenAI client"):
        OpenAIEmbedder("text-embedding-3-large", client=object())


def test_sentence_transformer_embedder_passes_settings_and_returns_floats(monkeypatch):
    built = []

    class Model:
        def __init__(self, name, **settings):
            built.append((name, settings))
            self.encoded = []

        def encode(self, texts, **options):
            self.encoded.append((texts, options))
            return [[1, 2], [3, 4]]

    monkeypatch.setattr(adapter, "import_module", lambda name: SimpleNamespace(SentenceTransformer=Model))
    embedder = SentenceTransformerEmbedder("sentence-transformers/all-MiniLM-L6-v2", batch_size=8, device="cpu")
    assert built == [("sentence-transformers/all-MiniLM-L6-v2", {"device": "cpu"})]
    vectors = embedder.embed(["a", "b"])
    assert vectors == [[1.0, 2.0], [3.0, 4.0]] and all(isinstance(value, float) for vector in vectors for value in vector)
    assert embedder._model.encoded == [(["a", "b"], {"batch_size": 8, "show_progress_bar": False, "convert_to_numpy": True})]
    assert embedder.embed([]) == []


@pytest.mark.parametrize("make,extra", [
    (lambda: OpenAIEmbedder("text-embedding-3-small"), "embed-openai"),
    (lambda: SentenceTransformerEmbedder("sentence-transformers/all-MiniLM-L6-v2"), "embed-sentence-transformers"),
])
def test_a_missing_library_names_its_extra(monkeypatch, make, extra):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(adapter, "import_module", missing)
    with pytest.raises(ImportError, match=extra):
        make()


@pytest.mark.parametrize("make,error", [
    (lambda: OpenAIEmbedder(""), ValueError),
    (lambda: OpenAIEmbedder("m", client=SimpleNamespace(), batch_size=0), ValueError),
    (lambda: OpenAIEmbedder("m", dimensions=True), TypeError),
    (lambda: SentenceTransformerEmbedder(1), TypeError),
])
def test_bad_embedder_arguments_are_caller_errors(make, error):
    with pytest.raises(error):
        make()


def test_package_import_does_not_load_the_embedding_libraries():
    code = '''
import sys
from raggae.documents.chunking import SemanticChunker
assert not any(name.split('.')[0] in ('openai', 'sentence_transformers', 'torch') for name in sys.modules)
'''
    subprocess.run([sys.executable, "-c", code], check=True)


def test_overlap_starts_each_chunk_with_whole_sentences_of_the_one_before():
    source = unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1"))
    first, second = texts(DocumentChunker(SemanticChunker(Topics(), overlap=20)).chunk(source))
    assert first == LAMP_SENTENCES
    assert second == f"The bulb is bright. {WEATHER_SENTENCES}"  # 20 characters shared; the next sentence would pass 20


def test_overlap_never_pushes_a_chunk_past_size():
    source = unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1"))
    assert texts(DocumentChunker(SemanticChunker(Topics(), size=60, overlap=20)).chunk(source)) == [LAMP_SENTENCES, WEATHER_SENTENCES]


def test_overlap_in_tokens_with_a_tokenizer():
    source = unified(text(f"{LAMP_SENTENCES} {WEATHER_SENTENCES}", "r1"))
    chunks = texts(DocumentChunker(SemanticChunker(Topics(), size=20, overlap=4, tokenizer=Words())).chunk(source))
    assert chunks == [LAMP_SENTENCES, f"The bulb is bright. {WEATHER_SENTENCES}"]
    assert all(Words().count(chunk) <= 20 for chunk in chunks)


@pytest.mark.parametrize("arguments", [{"overlap": -1}, {"size": 100, "overlap": 100}])
def test_a_bad_overlap_is_a_caller_error(arguments):
    with pytest.raises(ValueError, match="overlap"):
        SemanticChunker(Topics(), **arguments)
