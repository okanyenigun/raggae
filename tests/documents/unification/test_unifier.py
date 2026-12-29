"""A sequence's images and tables are captioned, then every item becomes a content."""

import asyncio
import re
from uuid import UUID

import pytest
from pydantic import ValidationError

from raggae.documents.image_extractor.models import ExtractedImage
from raggae.documents.sequencing import ContentSequence, SequenceItem
from raggae.documents.table_extractor.models import ExtractedTable, TableCell
from raggae.documents.text_reader.models import TextBlock
from raggae.documents.unification import (
    ContentUnifier, UnificationFindingCode, UnificationResult, Unifier,
)


class Captioner:
    """Stand-in service: records each call and returns a description, or raises."""

    def __init__(self, failures=(), error: type[Exception] = RuntimeError):
        self.failures = set(failures)
        self.error = error
        self.calls = []

    def describe_image(self, image, *, caption=None):
        return self._answer(("image", picture_region(image)))

    def describe_table(self, table):
        return self._answer(("table", table_region(table)))

    async def describe_image_async(self, image, *, caption=None):
        return self.describe_image(image)

    async def describe_table_async(self, table):
        return self.describe_table(table)

    def describe_columns(self, summary):
        return self._answer(("columns", table_region(summary))), {}

    async def describe_columns_async(self, summary):
        return self.describe_columns(summary)

    def _answer(self, call):
        self.calls.append(call)
        if call[1] in self.failures:
            raise self.error("The model refused to describe it.")
        return f"description of {call[1]}"


def text(words, region, page=0):
    return SequenceItem(kind="text", content=TextBlock(text=words, page_index=page, region_id=region), source="text_reader_test")


def picture(region):
    """A picture's bytes, naming its region, as a stand-in captioner sees it."""
    return b"\x89PNG\r\n\x1a\nphoto:" + region.encode()


def picture_region(data):
    return data.split(b"photo:", 1)[1].decode()


def table_region(text):
    """The region a stand-in table names in its last cell, from the HTML the captioner gets."""
    return re.search(r"\[(.+?)\]", text).group(1)


def image(region, page=0, data=None, alt_text=None):
    return SequenceItem(kind="image", source="image_extractor_test", content=ExtractedImage(
        data=picture(region) if data is None else data, media_type="image/png", width=4, height=3, page_index=page, region_id=region,
        method="original", alt_text=alt_text,
    ))


def table(region, page=0, caption=None):
    return SequenceItem(kind="table", source="table_extractor_test", content=ExtractedTable(
        cells=(TableCell(row=0, column=0, text="Part", header=True), TableCell(row=1, column=0, text=f"Cable [{region}]")),
        row_count=2, column_count=1, page_index=page, region_id=region, method="declared", caption=caption,
    ))


def sequence(*items):
    return ContentSequence(items=items)


def tag(content, words):
    """The text of a picture or table: its asset's kind and ID around the words."""
    (asset,) = content.metadata.assets
    return f'<asset kind="{asset.kind}" id="{asset.id_}">{words}</asset>'


def test_every_item_becomes_a_content_in_sequence_order():
    items = (text("Field report", "r1"), image("r2"), table("r3"), text("Closing note", "r4", page=1))
    result = ContentUnifier(Captioner()).unify(sequence(*items), document_id="field_report.pdf")
    contents = result.contents
    assert [content.text for content in contents] == [
        "Field report",
        tag(contents[1], "description of r2"),
        tag(contents[2], "description of r3"),
        "Closing note",
    ]
    assert [content.metadata.chunk_index for content in contents] == [0, 1, 2, 3]
    assert [(origin.kind, origin.page_index, origin.region_id, origin.source) for content in contents for origin in content.metadata.origins] == [
        ("text", 0, "r1", "text_reader_test"), ("image", 0, "r2", "image_extractor_test"),
        ("table", 0, "r3", "table_extractor_test"), ("text", 1, "r4", "text_reader_test"),
    ]
    assert {content.metadata.document_id for content in contents} == {"field_report.pdf"}
    assert result.findings == ()


def test_neighbours_link_the_contents_in_order():
    contents = ContentUnifier(Captioner()).unify(sequence(text("a", "r1"), text("b", "r2"), text("c", "r3"))).contents
    ids = [content.metadata.id_ for content in contents]
    assert [content.metadata.previous_id for content in contents] == [None, ids[0], ids[1]]
    assert [content.metadata.next_id for content in contents] == [ids[1], ids[2], None]


def test_images_and_tables_are_carried_whole_with_their_descriptions():
    items = (image("r1"), table("r2"))
    contents = ContentUnifier(Captioner()).unify(sequence(*items)).contents
    picture, grid = contents[0].metadata.assets[0], contents[1].metadata.assets[0]
    assert picture.kind == "image" and picture.image is items[0].content and picture.description == "description of r1"
    assert grid.kind == "table" and grid.table is items[1].content and grid.description == "description of r2"
    assert all(content.metadata.assets == () for content in ContentUnifier(Captioner()).unify(sequence(text("a", "r1"))).contents)


def test_everything_is_captioned_in_sequence_order():
    captioner = Captioner()
    ContentUnifier(captioner).unify(sequence(table("t1"), text("x", "r1"), image("i1"), table("t2")))
    assert captioner.calls == [("table", "t1"), ("image", "i1"), ("table", "t2")]


def test_identical_pictures_are_described_once():
    captioner = Captioner()
    items = (image("logo-1", page=0), image("photo"), image("logo-2", page=1, data=picture("logo-1")))
    contents = ContentUnifier(captioner).unify(sequence(*items)).contents
    assert captioner.calls == [("image", "logo-1"), ("image", "photo")]
    # Same words, but each picture is an asset of its own, so the tags name two IDs.
    assert [contents[0].text, contents[2].text] == [tag(contents[0], "description of logo-1"), tag(contents[2], "description of logo-1")]
    assert contents[0].text != contents[2].text


@pytest.mark.parametrize("item,expected", [
    (image("r1", alt_text="  A sun lamp.  "), "A sun lamp."),
    (image("r1"), "There was an image here. Its content is not included in this text."),
    (table("r1", caption="  Spare parts  "), "\nSpare parts\n\n1 row, 1 column:\n- Part: text, always Cable [r1]\n"),
    (table("r1"), "\n1 row, 1 column:\n- Part: text, always Cable [r1]\n"),
])
def test_a_failed_description_falls_back_and_is_reported(item, expected):
    content, = (result := ContentUnifier(Captioner(failures={"r1"})).unify(sequence(item))).contents
    assert content.text == tag(content, expected)
    assert content.metadata.assets[0].description is None
    finding, = result.findings
    assert (finding.code, finding.page_index, finding.region_id) == (UnificationFindingCode.DESCRIPTION_FAILED, 0, "r1")
    assert "refused" in finding.message


def test_a_failed_picture_is_not_asked_again():
    captioner = Captioner(failures={"logo-1"})
    result = ContentUnifier(captioner).unify(sequence(image("logo-1"), image("logo-2", data=picture("logo-1"))))
    assert captioner.calls == [("image", "logo-1")]
    assert [finding.region_id for finding in result.findings] == ["logo-1", "logo-2"]


def test_provider_errors_stop_the_run():
    with pytest.raises(ConnectionError):
        ContentUnifier(Captioner(failures={"r1"}, error=ConnectionError)).unify(sequence(image("r1")))


def test_empty_text_blocks_are_left_out_and_reported():
    result = ContentUnifier(Captioner()).unify(sequence(text("a", "r1"), text("  \n", "r2", page=1), text("b", "r3")))
    assert [content.text for content in result.contents] == ["a", "b"]
    assert [content.metadata.chunk_index for content in result.contents] == [0, 1]
    assert result.contents[0].metadata.next_id == result.contents[1].metadata.id_
    finding, = result.findings
    assert (finding.code, finding.page_index, finding.region_id) == (UnificationFindingCode.EMPTY_TEXT, 1, "r2")


def test_ids_derived_from_the_document_are_stable():
    def ids(document_id):
        result = ContentUnifier(Captioner()).unify(sequence(text("a", "r1"), image("r2")), document_id=document_id)
        return [content.metadata.id_ for content in result.contents] + [result.contents[1].metadata.assets[0].id_]

    first = ids("field_report.pdf")
    assert first == ids("field_report.pdf")
    assert first != ids("other.pdf")
    assert all(UUID(identifier) for identifier in first)


def test_without_a_document_ids_are_random():
    unify = lambda: ContentUnifier(Captioner()).unify(sequence(text("a", "r1"))).contents[0].metadata  # noqa: E731
    first, second = unify(), unify()
    assert first.id_ != second.id_ and first.document_id is None


def test_an_empty_sequence_gives_no_contents():
    assert ContentUnifier(Captioner()).unify(sequence()) == UnificationResult(unifier="unification_content")


def test_result_round_trips_through_json():
    result = ContentUnifier(Captioner(failures={"r3"})).unify(
        sequence(text("a", "r1"), image("r2"), table("r3")), document_id="doc",
    )
    assert UnificationResult.model_validate_json(result.model_dump_json()) == result


def test_the_result_rejects_broken_order_neighbours_ids_and_mixed_documents():
    contents = ContentUnifier(Captioner()).unify(sequence(text("a", "r1"), text("b", "r2")), document_id="doc").contents
    first, second = contents
    with pytest.raises(ValidationError, match="chunk_index"):
        UnificationResult(contents=(second, first))
    with pytest.raises(ValidationError, match="neighbours"):
        UnificationResult(contents=(first,))
    other = ContentUnifier(Captioner()).unify(sequence(text("c", "r1"), text("d", "r2")), document_id="other").contents
    with pytest.raises(ValidationError, match="same document"):
        UnificationResult(contents=(first, other[1]))


@pytest.mark.parametrize("call,error", [
    (lambda: ContentUnifier(object()), TypeError),
    (lambda: ContentUnifier(Captioner()).unify([]), TypeError),
    (lambda: ContentUnifier(Captioner()).unify(sequence(), document_id=1), TypeError),
    (lambda: ContentUnifier(Captioner()).unify(sequence(), document_id=""), ValueError),
])
def test_wrong_arguments_are_caller_errors(call, error):
    with pytest.raises(error):
        call()


def test_without_a_captioner_pictures_and_tables_keep_their_alt_text_or_caption():
    items = (text("Field report", "r1"), image("r2", alt_text="A sun lamp."), table("r3"), image("r4", data=picture("r2")))
    result = ContentUnifier().unify(sequence(*items), document_id="doc")
    # The fallback is each item's own: r4 is the same picture as r2, without alt text.
    first, lamp, parts, copy = result.contents
    assert [content.text for content in result.contents] == [
        first.text,
        tag(lamp, "A sun lamp."),
        tag(parts, "\n1 row, 1 column:\n- Part: text, always Cable [r3]\n"),
        tag(copy, "There was an image here. Its content is not included in this text."),
    ]
    assert first.text == "Field report"
    assert [(finding.code, finding.region_id) for finding in result.findings] == [
        (UnificationFindingCode.NOT_DESCRIBED, "r2"), (UnificationFindingCode.NOT_DESCRIBED, "r3"),
        (UnificationFindingCode.NOT_DESCRIBED, "r4"),
    ]
    assert "no captioner" in result.findings[0].message
    assert asyncio.run(ContentUnifier().unify_async(sequence(*items), document_id="doc")) == result


def test_the_captioner_gets_plain_values():
    captioner = Captioner()
    captioner.describe_image = captioner.describe_table = lambda value, caption=None: captioner.calls.append(value) or "seen"
    ContentUnifier(captioner).unify(sequence(image("r1"), short := table("r2")))
    assert captioner.calls == [picture("r1"), short.content.to_html()]


def test_content_unifier_fits_the_protocol():
    assert isinstance(ContentUnifier(), Unifier) and not isinstance(object(), Unifier)


def with_caption(item, words, region="cap"):
    return item.model_copy(update={"caption": text(words, region)})


class Asked(Captioner):
    """Records what it was given, captions too."""

    def describe_image(self, image, *, caption=None):
        self.calls.append(caption)
        return "a lamp"

    def describe_table(self, table):
        self.calls.append(table)
        return "some parts"


def test_a_caption_goes_to_the_service_and_first_in_the_tag():
    items = sequence(
        with_caption(image("r1"), " Figure 1: Lamp "), with_caption(table("r2"), "Table 1: Parts"),
        with_caption(table("r3", caption="Own title"), "Table 2: Parts"), with_caption(table("r4", caption="Parts"), "Table 3: Parts"),
        table("r5", caption="Own title"), image("r6"),
    )
    result = ContentUnifier(captioner := Asked()).unify(items, document_id="doc")
    pictures, grids = [captioner.calls[index] for index in (0, 5)], captioner.calls[1:5]
    assert pictures == ["Figure 1: Lamp", None]
    assert [grid.split("<caption>")[1].split("</caption>")[0] for grid in grids] == [
        "Table 1: Parts", "Table 2: Parts<br>Own title", "Table 3: Parts", "Own title",
    ]
    assert [content.text for content in result.contents] == [
        tag(content, words) for content, words in zip(result.contents, [
            "\nFigure 1: Lamp\n\na lamp\n", "\nTable 1: Parts\n\nsome parts\n", "\nTable 2: Parts\nOwn title\n\nsome parts\n",
            "\nTable 3: Parts\n\nsome parts\n", "\nOwn title\n\nsome parts\n", "a lamp",
        ])
    ]
    first, second = result.contents[:2]
    assert [origin.region_id for origin in first.metadata.origins] == ["r1", "cap"]
    assert [origin.kind for origin in first.metadata.origins] == ["image", "text"]
    assert first.metadata.assets[0].description == "a lamp" and first.metadata.assets[0].image is items.items[0].content
    assert second.metadata.assets[0].table.caption == "Table 1: Parts"
    assert asyncio.run(ContentUnifier(Asked()).unify_async(items, document_id="doc")) == result


@pytest.mark.parametrize("alt_text,expected,used", [
    ("A sun lamp.", "\nFigure 1: Lamp\n\nA sun lamp.\n", "its caption and alt text were used"),
    ("Figure 1: Lamp", "Figure 1: Lamp", "its caption and alt text were used"),
    (None, "Figure 1: Lamp", "its caption was used"),
])
def test_without_a_description_a_picture_has_its_caption_and_alt_text(alt_text, expected, used):
    result = ContentUnifier().unify(sequence(with_caption(image("r1", alt_text=alt_text), "Figure 1: Lamp")))
    content, = result.contents
    assert content.text == tag(content, expected)
    assert used in result.findings[0].message


def test_identical_pictures_with_different_captions_are_described_apart():
    same = picture("logo")
    items = [with_caption(image(f"r{index}", data=same), words) for index, words in enumerate(["Figure 1", "Figure 2", "Figure 1"])]
    ContentUnifier(captioner := Asked()).unify(sequence(*items))
    assert captioner.calls == ["Figure 1", "Figure 2"]
