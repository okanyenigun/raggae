"""The coordinator: plain texts to the chunker, the contents' origins, assets and IDs back on the chunks."""

import asyncio

import pytest

from raggae.documents.chunking import (
    CharacterChunker, ChunkingFinding, ChunkingFindingCode, ChunkingResult, DocumentChunker, PageChunker,
    RecursiveCharacterChunker,
)
from raggae.documents.sequencing import SequenceItem
from raggae.documents.shared.content import plain_contents
from raggae.documents.table_extractor.models import ExtractedTable, TableCell
from tests.documents.chunking.conftest import LAMP, image, regions, text, unified


class Recorder(RecursiveCharacterChunker):
    """The recursive chunker, recording the texts it was given."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.texts = []

    def chunk(self, texts):
        self.texts.append(texts)
        return super().chunk(texts)


def test_the_chunker_gets_the_contents_texts_with_a_form_feed_where_the_page_changes():
    recorder = Recorder()
    source = unified(*LAMP)
    DocumentChunker(recorder).chunk(source)
    first, picture, last = (content.text for content in source.contents)
    assert recorder.texts == [[first, picture, "\f" + last]]


def test_chunks_carry_the_contents_origins_assets_document_and_stable_ids():
    source = unified(*LAMP)
    chunks = DocumentChunker(CharacterChunker(size=80, overlap=0, split_assets=True)).chunk(source).contents
    picture = source.contents[1].metadata.assets[0]
    assert [regions(chunk) for chunk in chunks] == [["r1", "r2"], ["r2", "r3"], ["r3"]]
    assert [chunk.metadata.assets for chunk in chunks] == [(picture,), (picture,), ()]
    assert {chunk.metadata.document_id for chunk in chunks} == {"field_report.pdf"}
    again = DocumentChunker(CharacterChunker(size=80, overlap=0, split_assets=True)).chunk(source).contents
    assert [chunk.metadata.id_ for chunk in chunks] == [chunk.metadata.id_ for chunk in again]


def test_pages_reach_a_page_aware_chunker():
    chunks = DocumentChunker(PageChunker(500, 0)).chunk(unified(*LAMP)).contents
    assert [regions(chunk) for chunk in chunks] == [["r1", "r2"], ["r3"]]


def test_the_default_chunker_is_recursive_and_async_gives_the_same_result():
    source = unified(*LAMP)
    assert DocumentChunker().chunk(source) == DocumentChunker(RecursiveCharacterChunker()).chunk(source)
    assert asyncio.run(DocumentChunker().chunk_async(source)) == DocumentChunker().chunk(source)


class Custom:
    """A custom chunker: one chunk per text, with whatever origins and findings it is told to give."""

    name = "custom"

    def __init__(self, origins=None, finding_region=None):
        self.origins = origins
        self.finding_region = finding_region

    def chunk(self, texts):
        contents = plain_contents(texts)
        if self.origins is not None:
            contents = tuple(
                content.model_copy(update={"metadata": content.metadata.model_copy(update={"origins": self.origins})})
                for content in contents
            )
        findings = () if self.finding_region is None else (ChunkingFinding(
            code=ChunkingFindingCode.BOUNDARIES_FAILED, message="Not cut.", page_index=0, region_id=self.finding_region,
        ),)
        return ChunkingResult(contents=contents, findings=findings)

    async def chunk_async(self, texts):
        return self.chunk(texts)


def test_a_finding_is_placed_on_the_page_and_region_of_the_content_it_names():
    result = DocumentChunker(Custom(finding_region="text-2")).chunk(unified(*LAMP))
    (finding,) = result.findings
    assert (finding.page_index, finding.region_id) == (1, "r3")


def test_a_chunk_whose_origins_do_not_name_the_texts_is_rejected():
    origin = unified(*LAMP).contents[0].metadata.origins[0]
    with pytest.raises(ValueError, match="do not name the texts"):
        DocumentChunker(Custom(origins=(origin,))).chunk(unified(*LAMP))


def test_wrong_types_are_rejected():
    with pytest.raises(TypeError, match="chunk\\(texts\\)"):
        DocumentChunker(object())  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="UnificationResult"):
        DocumentChunker().chunk("plain text")  # type: ignore[arg-type]


def test_the_pass_through_keeps_each_content_as_one_chunk():
    from raggae.documents.chunking import DocumentChunks
    from raggae.documents.chunking.coordinators import PassThroughDocumentChunker

    source = unified(*LAMP)
    result = PassThroughDocumentChunker().chunk(source)
    assert result.contents == source.contents
    assert [finding.code for finding in result.findings] == [ChunkingFindingCode.SKIPPED]
    assert asyncio.run(PassThroughDocumentChunker().chunk_async(source)) == result
    assert isinstance(PassThroughDocumentChunker(), DocumentChunks) and isinstance(DocumentChunker(), DocumentChunks)
    with pytest.raises(TypeError, match="UnificationResult"):
        PassThroughDocumentChunker().chunk("plain text")  # type: ignore[arg-type]


def on_sheets(*names):
    """The lamp's three contents, each on the sheet named for it."""
    source = unified(*LAMP)
    contents = tuple(
        content.model_copy(update={"metadata": content.metadata.model_copy(update={
            "origins": tuple(origin.model_copy(update={"sheet_name": name}) for origin in content.metadata.origins)})})
        for content, name in zip(source.contents, names, strict=True)
    )
    return source.model_copy(update={"contents": contents})


def test_no_chunk_mixes_two_sheets_and_a_sheets_contents_still_share_one():
    recorder = Recorder(8000, 800)
    source = on_sheets("Parts", "Parts", "Notes")
    result = DocumentChunker(recorder).chunk(source, source_format="xlsx")
    assert [regions(chunk) for chunk in result.contents] == [["r1", "r2"], ["r3"]]
    assert [{origin.sheet_name for origin in chunk.metadata.origins} for chunk in result.contents] == [{"Parts"}, {"Notes"}]
    assert [len(texts) for texts in recorder.texts] == [2, 1]
    # One document still: numbered through, linked, with the ids of a re-run.
    assert [chunk.metadata.chunk_index for chunk in result.contents] == [0, 1]
    assert result.contents[1].metadata.previous_id == result.contents[0].metadata.id_
    assert DocumentChunker(Recorder(8000, 800)).chunk(source) == result
    assert asyncio.run(DocumentChunker(Recorder(8000, 800)).chunk_async(source)) == result


def on_sheet(item, name="March"):
    """The item, on the worksheet of this name."""
    return item.model_copy(update={"content": item.content.model_copy(update={"sheet_name": name})})


def table(region, columns=2):
    """A table of twelve rows, long enough to be described by its columns."""
    cells = tuple(
        TableCell(row=row, column=column, text=f"c{column}" if row == 0 else str(row * column), header=row == 0)
        for row in range(13) for column in range(columns)
    )
    return SequenceItem(kind="table", source="table_extractor_test", content=ExtractedTable(
        cells=cells, row_count=13, column_count=columns, method="declared", region_id=region,
    ))


def test_each_table_of_a_sheet_is_chunked_alone_and_what_surrounds_them_together():
    items = [text("Shop report.", "title"), table("sales"), image("logo"), table("staff"), text("In euros.", "note")]
    source = unified(*(on_sheet(item) for item in items))
    result = DocumentChunker(Recorder(8000, 800)).chunk(source)
    assert [regions(chunk) for chunk in result.contents] == [["title", "logo", "note"], ["sales"], ["staff"]]
    assert "".join(result.contents[0].text.split()).startswith("Shopreport.") and "In euros." in result.contents[0].text
    assert asyncio.run(DocumentChunker(Recorder(8000, 800)).chunk_async(source)) == result
    # Outside a workbook, a table shares its chunk with the text around it.
    (chunk,) = DocumentChunker(Recorder(8000, 800)).chunk(unified(*items)).contents
    assert regions(chunk) == ["title", "sales", "logo", "staff", "note"]


def test_the_parts_of_a_wide_table_share_a_chunk_when_they_fit():
    source = unified(on_sheet(table("wide", 120)), on_sheet(table("small")))
    parts = [content for content in source.contents if regions(content) == ["wide"]]
    assert len(parts) > 1
    recorder = Recorder(100_000, 0)
    result = DocumentChunker(recorder).chunk(source)
    assert [len(texts) for texts in recorder.texts] == [len(parts), 1]
    assert [set(regions(chunk)) for chunk in result.contents] == [{"wide"}, {"small"}]
    assert [len(chunk.metadata.assets) for chunk in result.contents] == [1, 1]


def test_findings_are_placed_on_their_own_sheets_contents():
    class Noting(Custom):
        def __init__(self):
            pass

        def chunk(self, texts):
            finding = ChunkingFinding(code=ChunkingFindingCode.NOT_JSON, message="Not JSON.", region_id="text-0")
            return ChunkingResult(chunker=self.name, contents=RecursiveCharacterChunker().chunk(texts).contents, findings=(finding,))

    result = DocumentChunker(Noting()).chunk(on_sheets("A", "B", "C"))
    assert [finding.region_id for finding in result.findings] == ["r1", "r2", "r3"]


def test_a_document_without_contents_gives_no_chunks():
    result = DocumentChunker().chunk(unified())
    assert result.contents == () and result.chunker == "chunking_recursive_character"
