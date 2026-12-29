"""Chunks cut where the vocabulary changes, by Hearst's TextTiling."""

import re

import pytest

from raggae.documents.chunking import ChunkingResult, TextTilingChunker, DocumentChunker
from tests.documents.chunking.conftest import LAMP, Words, regions, text, unified

LAMP_TEXT = (
    "The lamp was installed in March by the field team. The lamp uses a solar panel and a battery. "
    "Its cable was replaced once after a cleaning crew damaged the cable. The bulb holder is original. "
    "Output of the lamp fell by five percent after the first winter, as the maker predicted for the battery. "
) * 3
WEATHER_TEXT = (
    "Rain fell for most of the week and the wind was strong near the coast. Clouds covered the sun until Friday. "
    "Farmers waited for the rain to stop before the harvest. Temperatures stayed low at night and frost formed on the fields. "
    "By Sunday the wind dropped and the sky cleared. "
) * 3


def texts(result):
    return [chunk.text for chunk in result.contents]


def mixed(chunk):
    """Whether a chunk holds sentences of both topics."""
    return "lamp" in chunk.lower() and bool(re.search(r"\b(rain|wind|clouds)\b", chunk.lower()))


def test_the_cut_falls_at_the_sentence_where_the_vocabulary_changes():
    result = DocumentChunker(TextTilingChunker()).chunk(unified(text(LAMP_TEXT + WEATHER_TEXT, "r1")))
    assert texts(result) == [LAMP_TEXT.strip(), WEATHER_TEXT.strip()]


def test_the_cut_can_fall_between_contents_and_keeps_their_origins():
    result = DocumentChunker(TextTilingChunker()).chunk(unified(text(LAMP_TEXT, "r1"), text(WEATHER_TEXT, "r2", page=1)))
    assert texts(result) == [LAMP_TEXT.strip(), WEATHER_TEXT.strip()]
    assert [regions(chunk) for chunk in result.contents] == [["r1"], ["r2"]]


def test_smaller_units_and_blocks_find_the_same_change():
    result = DocumentChunker(TextTilingChunker(sentence_words=10, block=4)).chunk(unified(text(LAMP_TEXT + WEATHER_TEXT, "r1")))
    assert not any(mixed(chunk) for chunk in texts(result))
    assert "".join(texts(result)).replace(" ", "") == (LAMP_TEXT + WEATHER_TEXT).replace(" ", "")


def test_a_short_text_is_not_cut():
    assert texts(DocumentChunker(TextTilingChunker()).chunk(unified(text("The lamp works. Rain fell all week.", "r1")))) == [
        "The lamp works. Rain fell all week."
    ]


def test_without_any_word_to_compare_there_is_no_cut():
    every_word = set(re.findall(r"\w+", (LAMP_TEXT + WEATHER_TEXT).lower()))
    result = DocumentChunker(TextTilingChunker(stopwords=every_word)).chunk(unified(text(LAMP_TEXT + WEATHER_TEXT, "r1")))
    assert texts(result) == [(LAMP_TEXT + WEATHER_TEXT).strip()]


def test_a_topic_longer_than_size_is_packed_at_sentence_ends():
    result = DocumentChunker(TextTilingChunker(size=300)).chunk(unified(text(LAMP_TEXT + WEATHER_TEXT, "r1")))
    assert all(len(chunk) <= 300 for chunk in texts(result))
    assert not any(mixed(chunk) for chunk in texts(result))
    assert all(chunk.endswith(".") for chunk in texts(result))


def test_with_a_tokenizer_size_counts_tokens():
    result = DocumentChunker(TextTilingChunker(size=60, tokenizer=Words())).chunk(unified(text(LAMP_TEXT + WEATHER_TEXT, "r1")))
    assert all(Words().count(chunk) <= 60 for chunk in texts(result))
    assert not any(mixed(chunk) for chunk in texts(result))


def test_assets_follow_their_description_and_results_round_trip():
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    result = DocumentChunker(TextTilingChunker()).chunk(source)
    assert [chunk.metadata.assets for chunk in result.contents] == [(picture,)]
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result
    assert DocumentChunker(TextTilingChunker()).chunk(source) == result
    assert DocumentChunker(TextTilingChunker()).chunk(unified()) == ChunkingResult(chunker="chunking_texttiling")


@pytest.mark.parametrize("arguments,error,message", [
    ({"sentence_words": 0}, ValueError, "sentence_words"),
    ({"block": True}, TypeError, "block"),
    ({"stopwords": "the"}, TypeError, "stopwords"),
    ({"stopwords": ["the", 1]}, TypeError, "stopwords"),
    ({"size": 0}, ValueError, "size"),
    ({"tokenizer": object()}, TypeError, "token_starts"),
    ({"splitter": object()}, TypeError, "sentence_starts"),
])
def test_bad_arguments_are_caller_errors(arguments, error, message):
    with pytest.raises(error, match=message):
        TextTilingChunker(**arguments)


def test_only_a_unification_result_can_be_chunked():
    assert TextTilingChunker().name == "chunking_texttiling"
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(TextTilingChunker()).chunk(unified(*LAMP).contents)


def test_overlap_starts_the_second_topic_with_the_last_sentence_of_the_first():
    first, second = texts(DocumentChunker(TextTilingChunker(overlap=120)).chunk(unified(text(LAMP_TEXT + WEATHER_TEXT, "r1"))))
    assert first == LAMP_TEXT.strip()
    assert second.startswith("Output of the lamp fell by five percent") and second.endswith(WEATHER_TEXT.strip())


def test_a_bad_overlap_is_a_caller_error():
    with pytest.raises(ValueError, match="overlap"):
        TextTilingChunker(size=100, overlap=100)
