"""A document's contents cut into chunks of at most a number of tokens."""

import subprocess
import sys
from types import SimpleNamespace

import pytest

from raggae.documents.chunking import (
    DocumentChunker,
    ChunkingResult, HuggingFaceTokenizer, TiktokenTokenizer, TokenChunker, Tokenizer,
)
from raggae.llm import utils as adapter
from tests.documents.chunking.conftest import LAMP, OneMore, Words, regions, text, unified


def texts(result):
    return [chunk.text for chunk in result.contents]


def test_contents_are_packed_by_tokens_and_shared_whole_through_overlap():
    # 6, 9 and 7 words: the first two fit in 16, and the picture's tag is within the 9 shared.
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    chunks = DocumentChunker(TokenChunker(Words(), size=16, overlap=9)).chunk(source).contents
    assert [chunk.text for chunk in chunks] == [
        f"The lamp was installed in March.\n\n{source.contents[1].text}",
        f"{source.contents[1].text}\n\nIt has needed one new cable since.",
    ]
    assert [regions(chunk) for chunk in chunks] == [["r1", "r2"], ["r2", "r3"]]
    assert [chunk.metadata.assets for chunk in chunks] == [(picture,), (picture,)]


def test_a_long_line_is_split_at_spaces_by_token_count():
    result = DocumentChunker(TokenChunker(Words(), size=2, overlap=0)).chunk(unified(text("one two three four five six", "r1")))
    assert texts(result) == ["one two", "three four", "five six"]


def test_without_separators_it_cuts_plain_windows_sharing_exactly_the_overlap():
    result = DocumentChunker(TokenChunker(Words(), size=3, overlap=1, separators=())).chunk(unified(text("a b c d e f g", "r1")))
    assert texts(result) == ["a b c", "c d e", "e f g"]


def test_the_defaults_are_1000_tokens_with_150_shared():
    result = DocumentChunker(TokenChunker(Words(), separators=())).chunk(unified(text("w " * 5000, "r1")))
    assert [Words().count(chunk) for chunk in texts(result)] == [1000] * 5 + [750]


def test_a_chunk_over_the_limit_on_its_own_is_shortened_and_nothing_is_lost():
    tokenizer = OneMore()
    result = DocumentChunker(TokenChunker(tokenizer, size=3, overlap=0, separators=())).chunk(unified(text("a b c d e f", "r1")))
    assert texts(result) == ["a b", "c d", "e f"]
    assert all(tokenizer.count(chunk) <= 3 for chunk in texts(result))


def test_chunks_are_numbered_and_linked_and_results_round_trip():
    result = DocumentChunker(TokenChunker(Words(), size=8, overlap=0)).chunk(unified(*LAMP))
    ids = [chunk.metadata.id_ for chunk in result.contents]
    assert [chunk.metadata.chunk_index for chunk in result.contents] == [0, 1, 2]
    assert [chunk.metadata.previous_id for chunk in result.contents] == [None, ids[0], ids[1]]
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result
    assert DocumentChunker(TokenChunker(Words())).chunk(unified()) == ChunkingResult(chunker="chunking_token")


@pytest.mark.parametrize("arguments,error,message", [
    ({"tokenizer": object()}, TypeError, "token_starts"),
    ({"size": 0}, ValueError, "size"),
    ({"size": 10, "overlap": 10}, ValueError, "smaller than size"),
    ({"separators": "\n\n"}, TypeError, "separators"),
    ({"separators": ("",)}, ValueError, "separators"),
])
def test_bad_arguments_are_caller_errors(arguments, error, message):
    with pytest.raises(error, match=message):
        TokenChunker(**{"tokenizer": Words(), **arguments})


def test_only_a_unification_result_can_be_chunked():
    assert TokenChunker(Words()).name == "chunking_token"
    assert isinstance(Words(), Tokenizer)
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(TokenChunker(Words())).chunk(unified(*LAMP).contents)


def tiny_encoding(tiktoken):
    """A real tiktoken encoding, built offline: single bytes plus merges for "one" and " two"."""
    ranks = {bytes([byte]): byte for byte in range(256)}
    for rank, merged in enumerate((b"on", b"one", b" t", b" tw", b" two"), start=256):
        ranks[merged] = rank
    return tiktoken.Encoding(
        name="tiny", pat_str=r" ?\w+| ?[^\s\w]+|\s+", mergeable_ranks=ranks,
        special_tokens={"<|endoftext|>": 300},
    )


def test_tiktoken_counts_with_its_encodings_offsets(monkeypatch):
    tiktoken = pytest.importorskip("tiktoken")
    encoding = tiny_encoding(tiktoken)

    def get_encoding(name):
        if name != "tiny":
            raise ValueError(f"Unknown encoding {name}")
        return encoding

    def encoding_for_model(name):
        if name != "tiny-model":
            raise KeyError(name)
        return encoding

    fake = SimpleNamespace(get_encoding=get_encoding, encoding_for_model=encoding_for_model)
    monkeypatch.setattr(adapter, "import_module", lambda name: fake)
    for name in ("tiny", "tiny-model"):
        tokenizer = TiktokenTokenizer(name)
        assert tokenizer.token_starts("one two") == [0, 3]
        assert tokenizer.count("one two") == 2
    assert TiktokenTokenizer("tiny").count("<|endoftext|>") > 1
    with pytest.raises(ValueError, match="no encoding or model"):
        TiktokenTokenizer("unknown")
    # "one two one two" is 5 tokens on its own: the space before the second "one" is a token of its own.
    tokenizer = TiktokenTokenizer("tiny")
    result = DocumentChunker(TokenChunker(tokenizer, size=4, overlap=0)).chunk(unified(text("one two one two one two", "r1")))
    assert texts(result) == ["one two", "one two", "one two"]
    assert tokenizer.count("one two one two") == 5


@pytest.fixture
def tokenizer_file(tmp_path):
    """A real word-level tokenizer.json with [CLS]/[SEP] and truncation at 3 tokens."""
    tokenizers = pytest.importorskip("tokenizers")
    vocabulary = {word: index for index, word in enumerate(["[UNK]", "[CLS]", "[SEP]", "one", "two", "three", "four"])}
    tokenizer = tokenizers.Tokenizer(tokenizers.models.WordLevel(vocabulary, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tokenizer.post_processor = tokenizers.processors.TemplateProcessing(
        single="[CLS] $A [SEP]", special_tokens=[("[CLS]", 1), ("[SEP]", 2)],
    )
    tokenizer.enable_truncation(max_length=3)
    path = tmp_path / "tokenizer.json"
    tokenizer.save(str(path))
    return path


def test_hugging_face_counts_without_special_tokens_or_truncation(tokenizer_file):
    for source in (tokenizer_file, str(tokenizer_file), tokenizer_file.parent):
        tokenizer = HuggingFaceTokenizer(source)
        assert tokenizer.count("one two three four") == 4
        assert tokenizer.token_starts("one two three four") == [0, 4, 8, 14]


def test_hugging_face_loads_a_hub_name_through_from_pretrained(tokenizer_file, monkeypatch):
    tokenizers = pytest.importorskip("tokenizers")
    asked = []

    def from_pretrained(name):
        asked.append(name)
        return tokenizers.Tokenizer.from_file(str(tokenizer_file))

    fake = SimpleNamespace(Tokenizer=SimpleNamespace(from_pretrained=from_pretrained))
    monkeypatch.setattr(adapter, "import_module", lambda name: fake)
    assert HuggingFaceTokenizer("BAAI/bge-small-en-v1.5").count("one two") == 2
    assert asked == ["BAAI/bge-small-en-v1.5"]


def test_a_folder_without_a_tokenizer_file_is_an_error(tmp_path):
    pytest.importorskip("tokenizers")
    with pytest.raises(FileNotFoundError, match="tokenizer.json"):
        HuggingFaceTokenizer(tmp_path)


@pytest.mark.parametrize("make,extra", [
    (lambda: TiktokenTokenizer("cl100k_base"), "chunk-tiktoken"),
    (lambda: HuggingFaceTokenizer("BAAI/bge-small-en-v1.5"), "chunk-huggingface"),
])
def test_a_missing_library_names_its_extra(monkeypatch, make, extra):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(adapter, "import_module", missing)
    with pytest.raises(ImportError, match=extra):
        make()


def test_package_import_does_not_load_the_tokenizer_libraries():
    code = '''
import sys
from raggae.documents.chunking import TokenChunker
assert not any(name.split('.')[0] in ('tiktoken', 'tokenizers') for name in sys.modules)
'''
    subprocess.run([sys.executable, "-c", code], check=True)
