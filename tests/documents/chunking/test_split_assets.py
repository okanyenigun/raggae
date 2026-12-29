"""The tag that stands for a picture or table is never cut in two, unless split_assets=True."""

import asyncio
import re

import pytest

from raggae.documents.chunking import (
    CharacterChunker, ChunkingResult, DocumentChunker, JsonChunker, LLMChunker, PageChunker, RecursiveCharacterChunker, SemanticChunker,
    SentenceChunker, TextTilingChunker, TokenChunker,
)
from raggae.documents.sequencing import ContentSequence
from raggae.documents.shared.content import ASSET_TAG, asset_tag
from raggae.documents.unification import ContentUnifier
from tests.documents.chunking.conftest import Captioner, OneMore, Words, image, regions, text
from tests.documents.chunking.test_plain_text import BothReader
from tests.documents.chunking.test_semantic import Topics


class LongCaptioner(Captioner):
    """Describes a picture in several sentences and two paragraphs, full of places to cut."""

    def describe_image(self, image, *, caption=None):
        return "The lamp stands on a lawn. Rain fell on it.\n\nIts cable is new. The wind was strong."


SOURCE = ContentUnifier(LongCaptioner()).unify(ContentSequence(items=(
    text("The lamp was installed in March. It works.", "r1"),
    image("r2"),
    text("Rain fell twice. The cable was replaced since.", "r3"),
    image("r4", page=1),
    image("r5", page=1),
    text("The wind was strong. The bulb is bright.", "r6", page=1),
)), document_id="field_report.pdf")
TAGS = [content.text for content in SOURCE.contents if content.metadata.assets]

# Every chunker, and the ways it cuts: at breaks, by count alone, by characters and by tokens.
CHUNKERS = {
    "character": CharacterChunker,
    "recursive": RecursiveCharacterChunker,
    "recursive at sentences": lambda size, overlap, **options: RecursiveCharacterChunker(size, overlap, (". ", " "), **options),
    "tokens": lambda size, overlap, **options: TokenChunker(Words(), size, overlap, **options),
    "tokens by count": lambda size, overlap, **options: TokenChunker(Words(), size, overlap, (), **options),
    "tokens, one more alone": lambda size, overlap, **options: TokenChunker(OneMore(), size, overlap, **options),
    "sentences": SentenceChunker,
    "sentences in tokens": lambda size, overlap, **options: SentenceChunker(size, overlap, tokenizer=OneMore(), **options),
    "pages": PageChunker,
    "pages in tokens": lambda size, overlap, **options: PageChunker(size, overlap, tokenizer=OneMore(), **options),
    "topics": lambda size, overlap, **options: SemanticChunker(Topics(), size, overlap=overlap, **options),
    "topics in tokens": lambda size, overlap, **options: SemanticChunker(Topics(), size, overlap=overlap, tokenizer=OneMore(), **options),
    "vocabulary": lambda size, overlap, **options: TextTilingChunker(size, overlap=overlap, sentence_words=5, block=2, **options),
    # The texts are not JSON, so it cuts them as plain text; it has no overlap.
    "json": lambda size, overlap, **options: JsonChunker(size, **options),
    "llm": lambda size, overlap, **options: LLMChunker(llm=BothReader(), size=size, overlap=overlap, **options),
    "llm in tokens": lambda size, overlap, **options: LLMChunker(llm=BothReader(), size=size, overlap=overlap, tokenizer=OneMore(), **options),
}
WINDOWS = [(2, 0), (7, 3), (20, 5), (45, 44), (90, 0), (150, 60), (400, 150)]


def words(texts):
    """The texts without whitespace, which chunkers trim."""
    return re.sub(r"\s+", "", "".join(texts))


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
@pytest.mark.parametrize("size,overlap", WINDOWS)
def test_no_chunk_holds_a_part_of_a_tag(make, size, overlap):
    chunks = DocumentChunker(make(size, overlap)).chunk(SOURCE).contents
    for chunk in chunks:
        assert "asset" not in ASSET_TAG.sub("", chunk.text)
        # The tags of a chunk name exactly the assets in its metadata.
        assert [match[2] for match in ASSET_TAG.finditer(chunk.text)] == [asset.id_ for asset in chunk.metadata.assets]
    assert {match[0] for chunk in chunks for match in ASSET_TAG.finditer(chunk.text)} == set(TAGS)


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
@pytest.mark.parametrize("size", [size for size, _ in WINDOWS])
def test_no_text_is_lost_and_none_is_repeated_without_overlap(make, size):
    chunks = DocumentChunker(make(size, 0)).chunk(SOURCE).contents
    assert words(chunk.text for chunk in chunks) == words(content.text for content in SOURCE.contents)


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
def test_a_tag_longer_than_size_is_a_chunk_of_its_own(make):
    chunks = DocumentChunker(make(8, 0)).chunk(SOURCE).contents
    assert [chunk.text for chunk in chunks if chunk.metadata.assets] == TAGS
    assert [regions(chunk) for chunk in chunks if chunk.metadata.assets] == [["r2"], ["r4"], ["r5"]]


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
def test_split_assets_true_cuts_a_tag_like_any_text(make):
    chunks = DocumentChunker(make(8, 0, split_assets=True)).chunk(SOURCE).contents
    assert not any(ASSET_TAG.search(chunk.text) for chunk in chunks)
    assert words(chunk.text for chunk in chunks) == words(content.text for content in SOURCE.contents)
    picture = SOURCE.contents[1].metadata.assets[0]
    assert sum(picture in chunk.metadata.assets for chunk in chunks) > 1


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
@pytest.mark.parametrize("split_assets", [False, True])
def test_the_async_twin_cuts_in_the_same_places(make, split_assets):
    chunk = lambda: DocumentChunker(make(45, 10, split_assets=split_assets))  # noqa: E731
    assert asyncio.run(chunk().chunk_async(SOURCE)) == chunk().chunk(SOURCE)


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
@pytest.mark.parametrize("size,overlap", WINDOWS)
def test_text_without_a_tag_is_cut_the_same_either_way(make, size, overlap):
    plain = ["The lamp was installed in March. It works.", "Rain fell twice.\nThe cable was replaced since.", "\fThe <b>wind</b> was strong."]
    assert make(size, overlap).chunk(plain) == make(size, overlap, split_assets=True).chunk(plain)


@pytest.mark.parametrize("make", CHUNKERS.values(), ids=CHUNKERS)
@pytest.mark.parametrize("value", [None, 1, "no"])
def test_split_assets_is_true_or_false(make, value):
    with pytest.raises(TypeError, match="split_assets"):
        make(45, 0, split_assets=value)


def test_a_cut_moves_before_the_tag_and_the_overlap_does_not_start_inside_it():
    tag = asset_tag("image", "a-1", "A sun lamp.")
    assert len(tag) == 48
    text = f"one two three {tag} four five six"
    assert [chunk.text for chunk in CharacterChunker(50, 0).chunk(text).contents] == ["one two three", f"{tag} f", "our five six"]
    # Ten shared characters would start inside the tag, so the next chunk starts after it.
    assert [chunk.text for chunk in CharacterChunker(62, 10).chunk(text).contents] == [f"one two three {tag}", "four five six"]


def test_a_tag_is_kept_whole_in_plain_text_too():
    # As when a stored text, tags included, is chunked again by a worker on its own.
    tag = asset_tag("table", "t1", "Parts of the lamp. Two rows.")
    chunks = RecursiveCharacterChunker(30, 0).chunk(f"The parts are below. {tag} They were replaced in March.").contents
    assert [chunk.text for chunk in chunks] == ["The parts are below.", tag, "They were replaced in March."]


def test_an_empty_document_gives_no_chunks():
    for make in CHUNKERS.values():
        assert make(45, 0).chunk([]) == ChunkingResult(chunker=make(45, 0).name)
