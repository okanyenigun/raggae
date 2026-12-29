"""Every chunker takes plain texts, a list or one string."""

import asyncio

import pytest

from raggae.documents.chunking import (
    CharacterChunker, DocumentChunker, JsonChunker, LLMChunker, PageChunker, RecursiveCharacterChunker, SemanticChunker, SentenceChunker,
    TextTilingChunker, TokenChunker,
)
from raggae.documents.shared.content import plain_contents
from raggae.documents.unification import UnificationResult
from tests.documents.chunking.conftest import Words
from tests.documents.chunking.test_llm import Reader
from tests.documents.chunking.test_semantic import LAMP_SENTENCES, WEATHER_SENTENCES, Topics
from tests.documents.enrichment.test_llm_enricher import Model, answers, hiyal  # noqa: F401



class BothReader(Reader):
    """The stand-in LLM client, answering through query and query_async alike."""

    async def query_async(self, user_prompt):
        return self.query(user_prompt)


TEXT = f"{LAMP_SENTENCES}\n\n{WEATHER_SENTENCES}"
CHUNKERS = [
    lambda: CharacterChunker(40, 5), lambda: RecursiveCharacterChunker(60, 10), lambda: SentenceChunker(60, 0),
    lambda: TokenChunker(Words(), 8, 2), lambda: PageChunker(500, 0), lambda: TextTilingChunker(size=500),
    lambda: SemanticChunker(Topics(), size=500), lambda: LLMChunker(llm=BothReader(), size=500),
    lambda: JsonChunker(60),
]


@pytest.mark.parametrize("make", CHUNKERS)
def test_a_string_is_chunked_as_one_content(make):
    expected = DocumentChunker(make()).chunk(UnificationResult(contents=plain_contents(TEXT)))
    result = make().chunk(TEXT)
    assert [chunk.text for chunk in result.contents] == [chunk.text for chunk in expected.contents]
    assert result.contents and {origin.source for chunk in result.contents for origin in chunk.metadata.origins} == {"plain_text"}
    assert [chunk.text for chunk in asyncio.run(make().chunk_async(TEXT)).contents] == [chunk.text for chunk in result.contents]


@pytest.mark.parametrize("make", CHUNKERS)
def test_blank_text_gives_no_chunks_and_other_types_are_rejected(make):
    assert make().chunk("  \n ").contents == ()
    with pytest.raises(TypeError, match="string or a sequence of strings"):
        make().chunk(42)  # type: ignore[arg-type]


def test_a_string_is_one_content_named_text_0_on_page_0():
    (content,) = plain_contents("The lamp works.")
    origin = content.metadata.origins[0]
    assert (content.text, origin.kind, origin.page_index, origin.region_id, origin.source) == (
        "The lamp works.", "text", 0, "text-0", "plain_text"
    )
    assert content.metadata.chunk_index == 0 and content.metadata.document_id is None
    with pytest.raises(TypeError, match="string"):
        plain_contents(b"bytes")  # type: ignore[arg-type]


SLIDES = "Slide one. The lamp.\fSlide two. The panel.\f\fSlide four. The warranty."


def test_a_form_feed_starts_a_new_page():
    result = PageChunker(500, 0).chunk(SLIDES)
    assert [(chunk.text, [origin.page_index for origin in chunk.metadata.origins]) for chunk in result.contents] == [
        ("Slide one. The lamp.", [0]), ("Slide two. The panel.", [1]), ("Slide four. The warranty.", [3]),
    ]


def test_other_chunkers_keep_the_pages_as_origins_but_may_cross_them():
    (chunk,) = RecursiveCharacterChunker(500, 0).chunk(SLIDES).contents
    assert [origin.page_index for origin in chunk.metadata.origins] == [0, 1, 3]


def test_a_list_of_texts_is_one_content_per_text_named_by_its_place():
    (chunk,) = RecursiveCharacterChunker(500, 0).chunk(["The lamp.", "  ", "The panel."]).contents
    assert chunk.text == "The lamp.\n\nThe panel."
    # The blank text gives no content but keeps its place: the panel is text 2.
    assert [origin.region_id for origin in chunk.metadata.origins] == ["text-0", "text-2"]


def test_a_form_feed_in_a_list_starts_a_new_page_across_the_texts():
    chunks = PageChunker(500, 0).chunk(["Slide one.", "Still one.", "\fSlide two."]).contents
    assert [(chunk.text, [origin.region_id for origin in chunk.metadata.origins]) for chunk in chunks] == [
        ("Slide one.\n\nStill one.", ["text-0", "text-1"]), ("Slide two.", ["text-2"]),
    ]
