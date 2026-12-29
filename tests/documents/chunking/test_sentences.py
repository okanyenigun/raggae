"""Sentences found by rules, and chunks that end where a sentence ends."""

import pytest

from raggae.documents.chunking import (
    DocumentChunker,
    ChunkingResult, RecursiveCharacterChunker, RuleSentenceSplitter, SentenceChunker, SentenceSplitter,
)
from tests.documents.chunking.conftest import LAMP, Words, regions, text, unified


def sentences(text):
    starts = RuleSentenceSplitter().sentence_starts(text)
    return [text[start:end].strip() for start, end in zip(starts, starts[1:] + [len(text)])]


def texts(result):
    return [chunk.text for chunk in result.contents]


def test_rules_find_sentences_around_abbreviations_quotes_and_chinese():
    line = (
        'Dr. Smith arrived at 3.15 p.m. on Monday. Was the lamp on? "Yes!" he said. See Fig. 2 for details. '
        "灯具已安装。它很好用。The U.S. team agreed. It cost $3.5 million (approx.). J. R. Smith wrote it."
    )
    assert sentences(line) == [
        "Dr. Smith arrived at 3.15 p.m. on Monday.",
        "Was the lamp on?",
        '"Yes!" he said.',
        "See Fig. 2 for details.",
        "灯具已安装。",
        "它很好用。",
        "The U.S. team agreed.",
        "It cost $3.5 million (approx.).",
        "J. R. Smith wrote it.",
    ]


def test_list_numbers_are_not_sentence_ends_but_years_are():
    assert sentences("Steps:\n1. Open the box.\n2. Plug it in. It happened in 2020. Then it broke.") == [
        "Steps:\n1. Open the box.", "2. Plug it in.", "It happened in 2020.", "Then it broke.",
    ]


@pytest.mark.parametrize("line,expected", [
    ("Figure 1. The lamp in the field.", ["Figure 1. The lamp in the field."]),
    ("Some text here.\n  Table 2.1. Parts and repairs.\nIt has two rows.", [
        "Some text here.", "Table 2.1. Parts and repairs.", "It has two rows.",
    ]),
    ("See Table 2. It lists parts.", ["See Table 2.", "It lists parts."]),
])
def test_a_labelled_number_opening_a_line_is_a_caption_not_a_sentence_end(line, expected):
    assert sentences(line) == expected


@pytest.mark.parametrize("line,expected", [
    ("Notes board\nA wide note follows", ["Notes board\nA wide note follows"]),   # a line break alone
    ("It was on. then it was off.", ["It was on. then it was off."]),               # a lowercase word follows
    ("I live in the U.S. It is big.", ["I live in the U.S. It is big."]),           # known miss
    ("No end", ["No end"]),
])
def test_what_does_not_end_a_sentence(line, expected):
    assert sentences(line) == expected


def test_whitespace_stays_with_the_sentence_before_it():
    assert RuleSentenceSplitter().sentence_starts("  One here.  Two here.") == [0, 13]
    assert RuleSentenceSplitter().sentence_starts(" \n ") == []


def test_a_long_paragraph_is_cut_at_sentence_ends_not_mid_sentence():
    paragraph = unified(text('Dr. Smith arrived at 3.15 p.m. on Monday. Was the lamp on? "Yes!" he said.', "r1"))
    assert texts(DocumentChunker(SentenceChunker(size=50, overlap=0)).chunk(paragraph)) == [
        "Dr. Smith arrived at 3.15 p.m. on Monday.", 'Was the lamp on? "Yes!" he said.',
    ]
    assert texts(DocumentChunker(RecursiveCharacterChunker(size=50, overlap=0)).chunk(paragraph)) == [
        "Dr. Smith arrived at 3.15 p.m. on Monday. Was the", 'lamp on? "Yes!" he said.',
    ]


def test_contents_stay_whole_when_they_fit_and_carry_their_assets():
    source = unified(*LAMP)
    picture = source.contents[1].metadata.assets[0]
    chunks = DocumentChunker(SentenceChunker(size=140, overlap=110)).chunk(source).contents
    assert [chunk.text for chunk in chunks] == [
        f"The lamp was installed in March.\n\n{source.contents[1].text}",
        f"{source.contents[1].text}\n\nIt has needed one new cable since.",
    ]
    assert [regions(chunk) for chunk in chunks] == [["r1", "r2"], ["r2", "r3"]]
    assert [chunk.metadata.assets for chunk in chunks] == [(picture,), (picture,)]


def test_overlap_is_whole_sentences_and_can_be_none():
    # Sentences of 9, 9, 10 and 9 characters: "Bob two. " fits in the 9 shared, "Cy three. " does not.
    result = DocumentChunker(SentenceChunker(size=20, overlap=9)).chunk(unified(text("Ann one. Bob two. Cy three. Dee four.", "r1")))
    assert texts(result) == ["Ann one. Bob two.", "Bob two. Cy three.", "Dee four."]


def test_a_sentence_longer_than_size_is_cut_between_words():
    result = DocumentChunker(SentenceChunker(size=10, overlap=0)).chunk(unified(text("One two three four five six.", "r1")))
    assert texts(result) == ["One two", "three", "four five", "six."]


def test_with_a_tokenizer_lengths_are_tokens_and_the_limit_holds():
    result = DocumentChunker(SentenceChunker(size=4, overlap=0, tokenizer=Words())).chunk(
        unified(text("One two three. Four five. Six seven eight nine ten.", "r1"))
    )
    assert texts(result) == ["One two three.", "Four five.", "Six seven eight nine", "ten."]
    assert all(Words().count(chunk) <= 4 for chunk in texts(result))


def test_the_defaults_are_4000_characters_or_1000_tokens():
    document = unified(text("Word. " * 3000, "r1"))
    in_tokens = texts(DocumentChunker(SentenceChunker(tokenizer=Words())).chunk(document))
    assert [Words().count(chunk) for chunk in in_tokens] == [1000, 1000, 1000, 450]
    in_characters = texts(DocumentChunker(SentenceChunker()).chunk(document))
    assert len(in_characters) == 6 and len(in_characters[0]) == 3995
    assert all(len(chunk) <= 4000 for chunk in in_characters)


def test_any_splitter_can_find_the_sentences():
    class Pipes:
        """Stand-in splitter: a sentence ends at each "| "."""

        def sentence_starts(self, text):
            return [0] + [index + 2 for index in range(len(text)) if text.startswith("| ", index)]

    assert isinstance(Pipes(), SentenceSplitter)
    result = DocumentChunker(SentenceChunker(size=5, overlap=0, splitter=Pipes())).chunk(unified(text("a a| b b| c c", "r1")))
    assert texts(result) == ["a a|", "b b|", "c c"]


def test_chunks_are_numbered_and_linked_and_results_round_trip():
    result = DocumentChunker(SentenceChunker(size=60, overlap=0)).chunk(unified(*LAMP))
    ids = [chunk.metadata.id_ for chunk in result.contents]
    assert [chunk.metadata.chunk_index for chunk in result.contents] == [0, 1, 2]
    assert [chunk.metadata.next_id for chunk in result.contents] == [ids[1], ids[2], None]
    assert ChunkingResult.model_validate_json(result.model_dump_json()) == result
    assert DocumentChunker(SentenceChunker()).chunk(unified()) == ChunkingResult(chunker="chunking_sentence")


@pytest.mark.parametrize("arguments,error,message", [
    ({"splitter": object()}, TypeError, "sentence_starts"),
    ({"tokenizer": object()}, TypeError, "token_starts"),
    ({"size": 0}, ValueError, "size"),
    ({"size": 10, "overlap": 10}, ValueError, "smaller than size"),
    ({"size": 100, "tokenizer": Words()}, ValueError, "smaller than size"),
])
def test_bad_arguments_are_caller_errors(arguments, error, message):
    with pytest.raises(error, match=message):
        SentenceChunker(**arguments)


def test_only_a_unification_result_can_be_chunked():
    assert SentenceChunker().name == "chunking_sentence"
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker(SentenceChunker()).chunk(unified(*LAMP).contents)
