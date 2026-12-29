"""Chunks that never hold more than one page."""

import pytest

from raggae.documents.chunking import ChunkingResult, PageChunker, RecursiveCharacterChunker, DocumentChunker
from tests.documents.chunking.conftest import LAMP, OneMore, Words, text, unified


def texts(result):
    return [chunk.text for chunk in result.contents]


def pages(result):
    return [sorted({origin.page_index for origin in chunk.metadata.origins}) for chunk in result.contents]


def test_each_page_becomes_one_chunk_with_its_assets():
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    result = DocumentChunker(PageChunker()).chunk(source)
    assert texts(result) == [
        f"The lamp was installed in March.\n\n{source.contents[1].text}",
        "It has needed one new cable since.",
    ]
    assert pages(result) == [[0], [1]]
    assert [chunk.metadata.assets for chunk in result.contents] == [(picture,), ()]


def test_a_page_longer_than_size_is_split_within_itself():
    source = unified(*LAMP)
    result = DocumentChunker(PageChunker(size=110, overlap=0)).chunk(source)
    assert texts(result) == [
        "The lamp was installed in March.", source.contents[1].text, "It has needed one new cable since.",
    ]
    assert pages(result) == [[0], [0], [1]]


def test_small_pages_are_never_merged():
    source = unified(text("Title", "r1", page=0), text("Body", "r2", page=1), text("End", "r3", page=2))
    assert texts(DocumentChunker(PageChunker()).chunk(source)) == ["Title", "Body", "End"]
    assert texts(DocumentChunker(RecursiveCharacterChunker()).chunk(source)) == ["Title\n\nBody\n\nEnd"]


def test_overlap_stays_inside_a_page():
    source = unified(text("one two three four five six", "r1", page=0), text("seven", "r2", page=1))
    result = DocumentChunker(PageChunker(size=10, overlap=5)).chunk(source)
    assert texts(result) == ["one two", "two three", "four five", "five six", "seven"]
    assert pages(result) == [[0], [0], [0], [0], [1]]


def test_a_page_the_reading_order_comes_back_to_starts_a_new_chunk():
    source = unified(text("main text", "r1", page=0), text("a footnote", "r2", page=1), text("more main text", "r3", page=0))
    result = DocumentChunker(PageChunker()).chunk(source)
    assert texts(result) == ["main text", "a footnote", "more main text"]
    assert pages(result) == [[0], [1], [0]]


def test_a_document_without_pages_is_chunked_as_the_recursive_chunker_does():
    source = unified(text("alpha beta gamma\ndelta epsilon zeta", "r1"), text("eta theta iota kappa", "r2"))
    recursive = DocumentChunker(RecursiveCharacterChunker(size=20, overlap=8)).chunk(source)
    assert DocumentChunker(PageChunker(size=20, overlap=8)).chunk(source).contents == recursive.contents


def test_without_separators_each_page_is_cut_in_plain_windows():
    source = unified(text("a" * 10, "r1", page=0), text("b" * 10, "r2", page=1))
    result = DocumentChunker(PageChunker(size=4, overlap=0, separators=())).chunk(source)
    assert texts(result) == ["aaaa", "aaaa", "aa", "bbbb", "bbbb", "bb"]


def test_with_a_tokenizer_the_limit_holds_without_moving_text_to_another_page():
    # "a b c" is 3 tokens in the document but 4 on its own: shortening leaves "c"
    # on page 0 as a chunk of its own instead of moving it into page 1's.
    tokenizer = OneMore()
    source = unified(text("a b c", "r1", page=0), text("e f", "r2", page=1))
    result = DocumentChunker(PageChunker(size=3, overlap=0, tokenizer=tokenizer)).chunk(source)
    assert texts(result) == ["a b", "c", "e f"]
    assert pages(result) == [[0], [0], [1]]
    assert all(tokenizer.count(chunk) <= 3 for chunk in texts(result))


def test_the_defaults_are_4000_characters_or_1000_tokens():
    assert [len(chunk) for chunk in texts(DocumentChunker(PageChunker()).chunk(unified(text("a" * 10_000, "r1"))))] == [4000, 4000, 3200]
    in_tokens = DocumentChunker(PageChunker(tokenizer=Words(), separators=())).chunk(unified(text("w " * 5000, "r1")))
    assert [Words().count(chunk) for chunk in texts(in_tokens)] == [1000] * 5 + [750]


def test_chunks_are_numbered_and_linked_across_pages_and_results_round_trip():
    result = DocumentChunker(PageChunker(size=60, overlap=0)).chunk(unified(*LAMP))
    ids = [chunk.metadata.id_ for chunk in result.contents]
    assert [chunk.metadata.chunk_index for chunk in result.contents] == [0, 1, 2]
    assert [chunk.metadata.next_id for chunk in result.contents] == [ids[1], ids[2], None]
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result
    assert DocumentChunker(PageChunker()).chunk(unified()) == ChunkingResult(chunker="chunking_page")


@pytest.mark.parametrize("arguments,error,message", [
    ({"tokenizer": object()}, TypeError, "token_starts"),
    ({"size": 0}, ValueError, "size"),
    ({"size": 10, "overlap": 10}, ValueError, "smaller than size"),
    ({"separators": "\n\n"}, TypeError, "separators"),
    ({"separators": ("",)}, ValueError, "separators"),
])
def test_bad_arguments_are_caller_errors(arguments, error, message):
    with pytest.raises(error, match=message):
        PageChunker(**arguments)


def test_only_a_unification_result_can_be_chunked():
    assert PageChunker().name == "chunking_page"
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(PageChunker()).chunk(unified(*LAMP).contents)
