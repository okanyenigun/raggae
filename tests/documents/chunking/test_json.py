"""JSON cut along its structure: whole values, each chunk inside the keys above it."""

import asyncio
import json
import time

import pytest

from raggae.documents.chunking import (
    ChunkingFindingCode, CharacterChunker, DocumentChunker, JsonChunker, RecursiveCharacterChunker,
)
from raggae.documents.shared.content import asset_tag
from tests.documents.chunking.conftest import text, unified

API = {
    "title": "Lamp API",
    "paths": {
        "/lamps": {"get": {"summary": "List the lamps"}, "post": {"summary": "Add a lamp"}},
        "/lamps/{id}": {"delete": {"summary": "Remove a lamp"}},
    },
}


def texts(result):
    return [chunk.text for chunk in result.contents]


def cut(value, size, **options):
    """The chunks of a value written with indentation, as a file would have it."""
    return texts(JsonChunker(size, **options).chunk(json.dumps(value, indent=4, ensure_ascii=False)))


def test_json_that_fits_is_one_chunk_on_one_line():
    assert cut(API, 2000) == [json.dumps(API)]


def test_a_long_object_is_cut_between_its_members_and_each_chunk_repeats_the_keys_above():
    assert cut(API, 80) == [
        '{"title": "Lamp API"}',
        '{"paths": {"/lamps": {"get": {"summary": "List the lamps"}}}}',
        '{"paths": {"/lamps": {"post": {"summary": "Add a lamp"}}}}',
        '{"paths": {"/lamps/{id}": {"delete": {"summary": "Remove a lamp"}}}}',
    ]


def test_neighbouring_members_are_packed_together_while_they_fit():
    assert cut(API, 105) == [
        '{"title": "Lamp API"}',
        '{"paths": {"/lamps": {"get": {"summary": "List the lamps"}, "post": {"summary": "Add a lamp"}}}}',
        '{"paths": {"/lamps/{id}": {"delete": {"summary": "Remove a lamp"}}}}',
    ]


@pytest.mark.parametrize("size,expected", [
    (23, ['{"lamps": [{"id": 1}]}', '{"lamps": [{"id": 2}]}', '{"lamps": [{"id": 3}]}']),
    (32, ['{"lamps": [{"id": 1}]}', '{"lamps": [{"id": 2}]}', '{"lamps": [{"id": 3}]}']),
    (33, ['{"lamps": [{"id": 1}, {"id": 2}]}', '{"lamps": [{"id": 3}]}']),
])
def test_a_list_is_cut_between_its_items_at_exactly_size(size, expected):
    assert cut({"lamps": [{"id": 1}, {"id": 2}, {"id": 3}]}, size) == expected


def test_values_stay_as_the_source_writes_them():
    source = '{"a": 1.0, "b": 1e400, "c": 12345678901234567890, "d": -0, "a": null, "e": [true, {}, [], ""], "f": "灯 é \\n \\ud83d"}'
    (chunk,) = texts(JsonChunker().chunk(source))
    assert chunk[:-1].rsplit(", ", 1)[0] == source[:-1].rsplit(", ", 1)[0]
    # Half of a surrogate pair stays an escape: it cannot be written as text.
    assert json.loads(chunk)["f"] == json.loads(source)["f"]


def test_a_long_string_is_cut_at_spaces_into_strings_under_the_same_keys():
    assert cut({"lamp": {"note": "one two three four five six"}}, 40) == [
        '{"lamp": {"note": "one two three"}}', '{"lamp": {"note": "four five six"}}',
    ]


def test_a_string_that_escapes_make_longer_still_fits():
    note = 'the "lamp"\n' * 60
    chunks = cut({"note": note}, 100)
    assert all(len(chunk) <= 100 for chunk in chunks)
    # As in every chunker, whitespace where it cuts is removed.
    assert " ".join(json.loads(chunk)["note"] for chunk in chunks).split() == note.split()


@pytest.mark.parametrize("value", [12345678901234567890, "", "   ", None, True, {}, []])
def test_what_cannot_be_cut_is_kept_whole_over_the_limit(value):
    assert cut({"a long key above it": [value, 1]}, 5) == [
        json.dumps({"a long key above it": [value]}), json.dumps({"a long key above it": [1]}),
    ]


def test_keys_longer_than_size_do_not_cut_a_string_into_single_characters():
    chunks = cut({"k" * 100: "word " * 40}, 80)
    assert len(chunks) == 20 and all(json.loads(chunk) for chunk in chunks)


def test_a_text_that_is_not_json_is_cut_as_plain_text_and_reported():
    result = JsonChunker(20).chunk(['{"id": 1}', "The lamp was installed in March."])
    assert texts(result) == ['{"id": 1}', "The lamp was", "installed in March."]
    (finding,) = result.findings
    assert finding.code == ChunkingFindingCode.NOT_JSON and finding.region_id == "text-1"


def test_json_nested_too_deeply_is_cut_as_plain_text_and_reported():
    deep = "[" * 50_000 + "]" * 50_000
    result = JsonChunker(8000).chunk(deep)
    assert "".join(texts(result)) == deep
    assert [finding.code for finding in result.findings] == ["chunking.not_json"]


def test_an_asset_tag_inside_a_string_is_kept_whole_unless_told_otherwise():
    tag = asset_tag("image", "a-1", "A sun lamp on a lawn.")
    note = {"note": f"Before it. {tag} After it."}
    assert tag in [json.loads(chunk)["note"] for chunk in cut(note, 40)]
    assert not any(tag in json.loads(chunk)["note"] for chunk in cut(note, 40, split_assets=True))


def test_texts_are_not_packed_together_and_keep_their_origins():
    source = unified(text('{"id": 1}', "r1"), text('{"id": 2}', "r2"))
    chunks = DocumentChunker(JsonChunker()).chunk(source).contents
    assert [(chunk.text, chunk.metadata.origins[0].region_id) for chunk in chunks] == [('{"id": 1}', "r1"), ('{"id": 2}', "r2")]


def test_a_large_file_is_cut_quickly():
    # Measuring every value again at each level took minutes for a file like this.
    records = {"groups": [{"rows": [{"id": index, "name": f"Lamp {index}"} for index in range(2000)]} for _ in range(10)]}
    source, started = json.dumps(records), time.perf_counter()
    chunks = JsonChunker().chunk(source).contents
    assert time.perf_counter() - started < 5
    assert sum(chunk.text.count('"id"') for chunk in chunks) == 20_000


@pytest.mark.parametrize("arguments,error", [
    ({"size": 0}, ValueError), ({"size": True}, TypeError), ({"size": "2000"}, TypeError), ({"split_assets": None}, TypeError),
])
def test_bad_arguments_are_caller_errors(arguments, error):
    with pytest.raises(error):
        JsonChunker(**arguments)


def test_the_format_chooses_the_default_chunker_and_a_given_one_is_used_for_every_format():
    source = unified(text(json.dumps(API, indent=4), "r1"))
    json_chunks = DocumentChunker(JsonChunker()).chunk(source)
    plain_chunks = DocumentChunker(RecursiveCharacterChunker()).chunk(source)
    assert json_chunks != plain_chunks
    assert DocumentChunker().chunk(source, source_format="json") == json_chunks
    assert asyncio.run(DocumentChunker().chunk_async(source, source_format="json")) == json_chunks
    for source_format in (None, "txt", "jsonl", "pdf", "docx"):
        assert DocumentChunker().chunk(source, source_format=source_format) == plain_chunks
    given = CharacterChunker(50, 0)
    assert DocumentChunker(given).chunk(source, source_format="json") == DocumentChunker(given).chunk(source)
    with pytest.raises(TypeError, match="source_format"):
        DocumentChunker().chunk(source, source_format=1)  # type: ignore[arg-type]
