"""A document's contents cut into fixed-size chunks of characters."""

from uuid import UUID

import pytest
from pydantic import ValidationError

from raggae.documents.chunking import CharacterChunker, ChunkingResult, DocumentChunker
from tests.documents.chunking.conftest import LAMP, image, regions, text, unified


def test_the_contents_are_joined_and_cut_every_size_characters():
    source = unified(*LAMP)
    joined = "\n\n".join(content.text for content in source.contents)
    chunks = DocumentChunker(CharacterChunker(size=80, overlap=0, split_assets=True)).chunk(source).contents
    assert [chunk.text for chunk in chunks] == [joined[:80], joined[80:160].strip(), joined[160:].strip()]
    assert [regions(chunk) for chunk in chunks] == [["r1", "r2"], ["r2", "r3"], ["r3"]]
    assert [chunk.metadata.origins[0].page_index for chunk in chunks] == [0, 0, 1]


def test_a_cut_description_takes_its_picture_into_both_chunks():
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    chunks = DocumentChunker(CharacterChunker(size=80, overlap=0, split_assets=True)).chunk(source).contents
    assert [chunk.metadata.assets for chunk in chunks] == [(picture,), (picture,), ()]


def test_a_short_document_becomes_one_chunk():
    source = unified(*LAMP)
    chunk, = DocumentChunker(CharacterChunker()).chunk(source).contents
    assert chunk.text == "\n\n".join(content.text for content in source.contents)
    assert regions(chunk) == ["r1", "r2", "r3"]
    assert chunk.metadata.assets == source.contents[1].metadata.assets


def test_neighbouring_chunks_share_the_overlap_and_the_last_ends_with_the_text():
    chunks = DocumentChunker(CharacterChunker(size=10, overlap=3)).chunk(unified(text("abcdefghijklmnopqrstuvwxyz", "r1"))).contents
    assert [chunk.text for chunk in chunks] == ["abcdefghij", "hijklmnopq", "opqrstuvwx", "vwxyz"]


def test_the_defaults_are_4000_characters_with_600_shared():
    chunks = DocumentChunker(CharacterChunker()).chunk(unified(text("a" * 10_000, "r1"))).contents
    assert [len(chunk.text) for chunk in chunks] == [4000, 4000, 3200]


def test_whitespace_at_the_edges_is_trimmed_and_blank_windows_make_no_chunk():
    chunks = DocumentChunker(CharacterChunker(size=4, overlap=0)).chunk(unified(text("aaaa" + " " * 6 + "bbbb", "r1"))).contents
    assert [chunk.text for chunk in chunks] == ["aaaa", "bb", "bb"]
    cut_on_the_separator = DocumentChunker(CharacterChunker(size=5, overlap=0)).chunk(unified(text("aaaa", "r1"), text("bbbb", "r2")))
    assert [chunk.text for chunk in cut_on_the_separator.contents] == ["aaaa", "bbbb"]


def test_a_window_with_nothing_new_makes_no_chunk():
    chunks = DocumentChunker(CharacterChunker(size=10, overlap=4)).chunk(unified(text("a" * 10 + "\n\n\n", "r1"))).contents
    assert [chunk.text for chunk in chunks] == ["a" * 10]


def test_chunks_are_numbered_linked_and_keep_the_document():
    chunks = DocumentChunker(CharacterChunker(size=50, overlap=0)).chunk(unified(*LAMP)).contents
    ids = [chunk.metadata.id_ for chunk in chunks]
    assert [chunk.metadata.chunk_index for chunk in chunks] == [0, 1, 2]
    assert [chunk.metadata.previous_id for chunk in chunks] == [None, ids[0], ids[1]]
    assert [chunk.metadata.next_id for chunk in chunks] == [ids[1], ids[2], None]
    assert {chunk.metadata.document_id for chunk in chunks} == {"field_report.pdf"}
    assert all(chunk.metadata.custom_metadata == {} for chunk in chunks)


def test_ids_come_from_the_document_and_the_text():
    def ids(*items, document_id: str | None = "report.pdf", size=10):
        result = DocumentChunker(CharacterChunker(size=size, overlap=0)).chunk(unified(*items, document_id=document_id))
        return [chunk.metadata.id_ for chunk in result.contents]

    first = ids(text("x" * 10, "r1"), text("tail one", "r2"))
    assert first == ids(text("x" * 10, "r1"), text("tail one", "r2"))
    assert all(UUID(identifier) for identifier in first)
    # The same first chunk keeps its ID when later text changes; another document gives another ID.
    assert ids(text("x" * 10, "r1"), text("tail two", "r2"))[0] == first[0]
    assert ids(text("x" * 10, "r1"), text("tail one", "r2"), document_id="other.pdf")[0] != first[0]
    # Repeated text still gets distinct IDs; without a document the text alone decides.
    repeated = ids(text("same text.", "r1"), text("same text.", "r2"), size=12)
    assert len(set(repeated)) == 2
    assert ids(text("x" * 10, "r1"), document_id=None) == ids(text("x" * 10, "r1"), document_id=None)


def test_chunk_ids_never_take_a_unified_contents_id():
    source = unified(text("one paragraph", "r1"))
    chunk, = DocumentChunker(CharacterChunker()).chunk(source).contents
    assert chunk.text == source.contents[0].text
    assert chunk.metadata.id_ != source.contents[0].metadata.id_


def test_an_empty_document_gives_no_chunks():
    assert DocumentChunker(CharacterChunker()).chunk(unified()) == ChunkingResult(chunker="chunking_character")


def test_the_result_round_trips_through_json():
    result = DocumentChunker(CharacterChunker(size=42, overlap=5)).chunk(unified(*LAMP))
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result


def test_the_result_rejects_broken_order_and_conflicting_ids():
    first, second, third = DocumentChunker(CharacterChunker(size=80, overlap=0, split_assets=True)).chunk(unified(*LAMP)).contents
    with pytest.raises(ValidationError, match="chunk_index"):
        ChunkingResult(contents=(second, first, third))
    with pytest.raises(ValidationError, match="neighbours"):
        ChunkingResult(contents=(first, third))
    other = unified(image("r9"), document_id="field_report.pdf").contents[0].metadata.assets[0]
    clash = other.model_copy(update={"id_": first.metadata.assets[0].id_})
    changed = second.model_copy(update={"metadata": second.metadata.model_copy(update={"assets": (clash,)})})
    with pytest.raises(ValidationError, match="same asset"):
        ChunkingResult(contents=(first, changed, third))


@pytest.mark.parametrize("arguments,error", [
    ({"size": 0}, ValueError),
    ({"size": 10, "overlap": 10}, ValueError),
    ({"overlap": -1}, ValueError),
    ({"size": True}, TypeError),
    ({"overlap": 1.5}, TypeError),
])
def test_bad_sizes_are_caller_errors(arguments, error):
    with pytest.raises(error):
        CharacterChunker(**arguments)


def test_only_a_unification_result_can_be_chunked():
    assert CharacterChunker().name == "chunking_character"
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(CharacterChunker()).chunk(unified(*LAMP).contents)
