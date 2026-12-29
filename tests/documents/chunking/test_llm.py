"""Chunks cut where an LLM says the topic changes, with a stand-in hiyal client and mocked HTTP."""

import json
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from raggae.documents.chunking import ChunkingFindingCode, ChunkingResult, LLMChunker, DocumentChunker
from raggae.llm import hiyal as adapter
from raggae.prompts import PromptHub
from tests.documents.chunking.conftest import LAMP, Words, text, unified


def response(reply, *, status="completed", refusal=None):
    messages = [] if refusal is None else [SimpleNamespace(content=SimpleNamespace(content_type="refusal", text=refusal))]
    return SimpleNamespace(text=reply, status=status, messages=messages)


def topic(sentence):
    return "weather" if "rain" in sentence.lower() else "lamp"


class Reader:
    """Stand-in hiyal client: answers with the numbers of sentences whose topic differs from the one before.

    ``replies`` overrides the answer of a given call (0-based) with a fixed response.
    """

    def __init__(self, replies=None):
        self.requests = []
        self.replies = replies or {}

    def query(self, user_prompt):
        self.requests.append(user_prompt)
        if len(self.requests) - 1 in self.replies:
            return self.replies[len(self.requests) - 1]
        lines = re.findall(r"^\[(\d+)\] (.*)$", user_prompt, re.MULTILINE)
        numbers = [
            int(number)
            for (number, sentence), (_, before) in zip(lines[1:], lines)
            if topic(sentence) != topic(before)
        ]
        return response(json.dumps(numbers))

    def first_sentences(self):
        return [re.search(r"^\[1\] (.*)$", request, re.MULTILINE).group(1) for request in self.requests]


def document(labels):
    """One content of sentences; L is about the lamp, W about the rain, numbered from 1."""
    sentences = [
        f"The lamp works {index} times." if label == "L" else f"The rain fell {index} times."
        for index, label in enumerate(labels, start=1)
    ]
    return unified(text(" ".join(sentences), "r1")), sentences


def texts(result):
    return [chunk.text for chunk in result.contents]


def test_windows_restart_at_the_last_cut_and_cuts_fall_where_the_topic_changes():
    source, sentences = document("LLLWWWLLLL")
    reader = Reader()
    result = DocumentChunker(LLMChunker(llm=reader, window=4)).chunk(source)
    assert texts(result) == [" ".join(sentences[:3]), " ".join(sentences[3:6]), " ".join(sentences[6:])]
    # Windows start at sentence 1, then at each window's last cut (4, then 7).
    assert reader.first_sentences() == [sentences[0], sentences[3], sentences[6]]
    assert result.findings == ()


def test_without_cuts_each_window_moves_half_a_window():
    source, sentences = document("L" * 10)
    reader = Reader()
    assert texts(DocumentChunker(LLMChunker(llm=reader, window=4)).chunk(source)) == [" ".join(sentences)]
    assert reader.first_sentences() == [sentences[0], sentences[2], sentences[4], sentences[6]]


def test_the_request_is_the_pinned_prompt_and_numbered_sentences_on_one_line_each():
    reader = Reader()
    DocumentChunker(LLMChunker(llm=reader)).chunk(unified(text("The lamp\nworks. It is new.", "r1")))
    assert reader.requests == [f"{PromptHub().get('chunk.boundaries', 'v1').text}\n\n[1] The lamp works.\n[2] It is new."]
    custom = Reader()
    DocumentChunker(LLMChunker(llm=custom, prompt="Where does the topic change?")).chunk(unified(text("One here. Two here.", "r1")))
    assert custom.requests[0].startswith("Where does the topic change?\n\n[1] One here.")


def test_a_failed_window_is_left_uncut_with_a_finding_and_the_next_window_covers_it_again():
    source, sentences = document("LLLWWWLLLL")
    reader = Reader(replies={0: response("", refusal="I can't help with that.")})
    result = DocumentChunker(LLMChunker(llm=reader, window=4)).chunk(source)
    # The refused window (1-4) is read again from its middle, so the change at 4 is still found.
    assert texts(result) == [" ".join(sentences[:3]), " ".join(sentences[3:6]), " ".join(sentences[6:])]
    finding, = result.findings
    assert (finding.code, finding.page_index, finding.region_id) == (ChunkingFindingCode.BOUNDARIES_FAILED, 0, "r1")
    assert "Sentences 1–4" in finding.message and "refused" in finding.message


@pytest.mark.parametrize("reply", [
    response("I am not sure."),
    response("[2.5]"),
    response("[true]"),
    response("[2", status="incomplete"),
    response("   "),
])
def test_unreadable_answers_are_findings_not_cuts(reply):
    source, _ = document("LLWW")
    result = DocumentChunker(LLMChunker(llm=Reader(replies={0: reply}), window=40)).chunk(source)
    assert len(result.contents) == 1
    assert [finding.code for finding in result.findings] == [ChunkingFindingCode.BOUNDARIES_FAILED]


def test_numbers_out_of_range_and_words_around_the_array_are_ignored():
    source, sentences = document("LLWW")
    result = DocumentChunker(LLMChunker(llm=Reader(replies={0: response("Sure: [1, 3, 99]")}))).chunk(source)
    assert texts(result) == [" ".join(sentences[:2]), " ".join(sentences[2:])]
    assert result.findings == ()


def test_provider_errors_stop_the_run():
    class Down:
        def query(self, user_prompt):
            raise ConnectionError("no network")

    with pytest.raises(ConnectionError):
        DocumentChunker(LLMChunker(llm=Down())).chunk(unified(text("One here. Two here.", "r1")))


def test_a_topic_longer_than_size_is_packed_at_sentence_ends_in_characters_or_tokens():
    source, sentences = document("L" * 6)
    assert texts(DocumentChunker(LLMChunker(llm=Reader(), size=50)).chunk(source)) == [" ".join(sentences[i:i + 2]) for i in (0, 2, 4)]
    in_tokens = DocumentChunker(LLMChunker(llm=Reader(), size=8, tokenizer=Words())).chunk(source)
    assert all(Words().count(chunk) <= 8 for chunk in texts(in_tokens))


def test_assets_follow_their_description_and_an_empty_document_asks_nothing():
    reader = Reader()
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    result = DocumentChunker(LLMChunker(llm=reader)).chunk(source)
    assert [chunk.metadata.assets for chunk in result.contents] == [(picture,)]
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result
    assert DocumentChunker(LLMChunker(llm=reader)).chunk(unified()) == ChunkingResult(chunker="chunking_llm")
    assert len(reader.requests) == 1


def test_the_client_is_built_from_hiyal_settings(monkeypatch):
    built = []

    def build(**settings):
        built.append(settings)
        return Reader()

    monkeypatch.setattr(adapter, "import_module", lambda name: SimpleNamespace(LLM=build))
    LLMChunker(provider="openai", model="gpt-5-mini", thinking_effort="low", size=500, window=10)
    # An async client, for chunk_async, is built the same way.
    LLMChunker(provider="openai", model="gpt-5-mini", asynchronous=True)
    assert built == [
        {"provider": "openai", "model": "gpt-5-mini", "thinking_effort": "low"},
        {"provider": "openai", "model": "gpt-5-mini", "asynchronous": True},
    ]


@pytest.mark.parametrize("arguments,error,message", [
    ({}, TypeError, "LLM's settings"),
    ({"llm": Reader(), "model": "gpt-5-mini"}, TypeError, "not both"),
    ({"llm": object()}, TypeError, "hiyal client"),
    ({"llm": Reader(), "window": 1}, ValueError, "window"),
    ({"llm": Reader(), "window": True}, TypeError, "window"),
    ({"llm": Reader(), "prompt": "  "}, ValueError, "prompt"),
    ({"llm": Reader(), "size": 0}, ValueError, "size"),
    ({"llm": Reader(), "tokenizer": object()}, TypeError, "token_starts"),
    ({"llm": Reader(), "splitter": object()}, TypeError, "sentence_starts"),
])
def test_bad_arguments_are_caller_errors(arguments, error, message):
    with pytest.raises(error, match=message):
        LLMChunker(**arguments)


def test_a_missing_hiyal_names_its_extra(monkeypatch):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(adapter, "import_module", missing)
    with pytest.raises(ImportError, match="llm-hiyal"):
        LLMChunker(provider="openai", model="gpt-5-mini")


def test_only_a_unification_result_can_be_chunked_and_importing_loads_no_hiyal():
    assert LLMChunker(llm=Reader()).name == "chunking_llm"
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(LLMChunker(llm=Reader())).chunk(unified(*LAMP).contents)
    code = '''
import sys
from raggae.documents.chunking import LLMChunker
assert not any(name.split('.')[0] in ('hiyal', 'openai', 'anthropic') for name in sys.modules)
'''
    subprocess.run([sys.executable, "-c", code], check=True)


def test_through_real_hiyal_with_the_openai_http_mocked():
    """The client hiyal builds and the OpenAI SDK, with only the HTTP layer replaced."""
    httpx2 = pytest.importorskip("httpx2")
    pytest.importorskip("hiyal.models")
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json={
            "id": "resp_1", "object": "response", "created_at": 0, "status": "completed", "model": "gpt-5.5",
            "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": "[3]", "annotations": []}]}],
            "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
            "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12,
                      "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
        })

    chunker = LLMChunker(
        provider="openai", model="gpt-5.5", api_key="test", max_retries=0,
        client_options={"http_client": httpx2.Client(transport=httpx2.MockTransport(answer))},
    )
    source, sentences = document("LLWW")
    assert texts(DocumentChunker(chunker).chunk(source)) == [" ".join(sentences[:2]), " ".join(sentences[2:])]
    request = json.dumps(sent[0])
    assert "[1] The lamp works 1 times." in request and "[4] The rain fell 4 times." in request


def test_overlap_starts_each_topic_with_the_last_sentence_of_the_one_before():
    source, sentences = document("LLLWWW")
    chunks = texts(DocumentChunker(LLMChunker(llm=Reader(), overlap=24)).chunk(source))
    assert chunks == [" ".join(sentences[:3]), " ".join(sentences[2:])]


def test_a_bad_overlap_is_a_caller_error():
    with pytest.raises(ValueError, match="overlap"):
        LLMChunker(llm=Reader(), size=100, overlap=100)
