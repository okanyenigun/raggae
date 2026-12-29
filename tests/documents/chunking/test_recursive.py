"""A document's contents cut into chunks at the most natural break that fits."""

import pytest

from raggae.documents.chunking import ChunkingResult, RecursiveCharacterChunker, DocumentChunker
from tests.documents.chunking.conftest import LAMP, regions, text, unified


def texts(result):
    return [chunk.text for chunk in result.contents]


def test_contents_are_packed_together_and_shared_whole_through_overlap():
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    chunks = DocumentChunker(RecursiveCharacterChunker(size=140, overlap=110)).chunk(source).contents
    assert [chunk.text for chunk in chunks] == [
        f"The lamp was installed in March.\n\n{source.contents[1].text}",
        f"{source.contents[1].text}\n\nIt has needed one new cable since.",
    ]
    assert [regions(chunk) for chunk in chunks] == [["r1", "r2"], ["r2", "r3"]]
    assert [chunk.metadata.assets for chunk in chunks] == [(picture,), (picture,)]


def test_blank_lines_come_first_so_no_word_is_cut():
    source = unified(*LAMP)
    result = DocumentChunker(RecursiveCharacterChunker(size=110, overlap=0)).chunk(source)
    assert texts(result) == [
        "The lamp was installed in March.",
        source.contents[1].text,
        "It has needed one new cable since.",
    ]


def test_a_long_paragraph_is_split_at_line_breaks():
    paragraph = "alpha beta gamma\ndelta epsilon zeta\neta theta"
    result = DocumentChunker(RecursiveCharacterChunker(size=20, overlap=0)).chunk(unified(text(paragraph, "r1")))
    assert texts(result) == ["alpha beta gamma", "delta epsilon zeta", "eta theta"]


def test_a_long_line_is_split_at_spaces():
    result = DocumentChunker(RecursiveCharacterChunker(size=10, overlap=0)).chunk(unified(text("one two three four five six", "r1")))
    assert texts(result) == ["one two", "three", "four five", "six"]


def test_overlap_is_whole_pieces_and_can_be_less_or_none():
    result = DocumentChunker(RecursiveCharacterChunker(size=10, overlap=5)).chunk(unified(text("one two three four five six", "r1")))
    # "three " is 6 characters, more than 5: nothing of "two three" carries into "four five".
    assert texts(result) == ["one two", "two three", "four five", "five six"]


@pytest.mark.parametrize("overlap,expected", [
    (0, ["abcde", "fghij", "klmno", "p"]),
    (2, ["abcde", "defgh", "ghijk", "jklmn", "mnop"]),
])
def test_a_word_longer_than_size_is_cut_by_count(overlap, expected):
    result = DocumentChunker(RecursiveCharacterChunker(size=5, overlap=overlap)).chunk(unified(text("abcdefghijklmnop", "r1")))
    assert texts(result) == expected


def test_size_is_a_hard_limit_with_the_defaults():
    result = DocumentChunker(RecursiveCharacterChunker()).chunk(unified(text("a" * 20_000, "r1")))
    assert [len(chunk) for chunk in texts(result)] == [8000, 8000, 5600]


def test_custom_separators_keep_sentences_whole():
    paragraph = "First sentence here. Second one is here. Third."
    default = DocumentChunker(RecursiveCharacterChunker(size=30, overlap=0)).chunk(unified(text(paragraph, "r1")))
    sentences = DocumentChunker(RecursiveCharacterChunker(size=30, overlap=0, separators=["\n\n", ". ", " "])).chunk(unified(text(paragraph, "r1")))
    assert texts(default) == ["First sentence here. Second", "one is here. Third."]
    assert texts(sentences) == ["First sentence here.", "Second one is here. Third."]


def test_whitespace_only_pieces_make_no_chunk():
    result = DocumentChunker(RecursiveCharacterChunker(size=6, overlap=0)).chunk(unified(text("aaaa\n\n\n\n\n\nbbbb", "r1")))
    assert texts(result) == ["aaaa", "bbbb"]


def test_chunks_are_numbered_linked_and_identified_like_the_character_chunker():
    first = DocumentChunker(RecursiveCharacterChunker(size=60, overlap=0)).chunk(unified(*LAMP))
    again = DocumentChunker(RecursiveCharacterChunker(size=60, overlap=0)).chunk(unified(*LAMP))
    ids = [chunk.metadata.id_ for chunk in first.contents]
    assert ids == [chunk.metadata.id_ for chunk in again.contents]
    assert [chunk.metadata.chunk_index for chunk in first.contents] == [0, 1, 2]
    assert [chunk.metadata.next_id for chunk in first.contents] == [ids[1], ids[2], None]
    assert {chunk.metadata.document_id for chunk in first.contents} == {"field_report.pdf"}


def test_an_empty_document_gives_no_chunks_and_results_round_trip():
    assert DocumentChunker(RecursiveCharacterChunker()).chunk(unified()) == ChunkingResult(chunker="chunking_recursive_character")
    result = DocumentChunker(RecursiveCharacterChunker(size=80, overlap=40)).chunk(unified(*LAMP))
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("arguments,error", [
    ({"separators": "\n\n"}, TypeError),
    ({"separators": ()}, ValueError),
    ({"separators": ("\n\n", "")}, ValueError),
    ({"separators": ("\n\n", 1)}, TypeError),
    ({"size": 10, "overlap": 10}, ValueError),
    ({"size": "10"}, TypeError),
])
def test_bad_arguments_are_caller_errors(arguments, error):
    with pytest.raises(error):
        RecursiveCharacterChunker(**arguments)


def test_only_a_unification_result_can_be_chunked():
    assert RecursiveCharacterChunker().name == "chunking_recursive_character"
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(RecursiveCharacterChunker()).chunk(unified(*LAMP).contents)
