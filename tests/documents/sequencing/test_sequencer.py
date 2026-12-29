"""Reader and extractor outputs put into one sequence by a reading order."""

import asyncio
from io import BytesIO
from itertools import permutations
import subprocess
import sys

import pytest

from raggae.documents.image_extractor.models import ExtractedImage, ImageExtractResult
from raggae.documents.layout_analysis import (
    LayoutFinding, ReadingOrderEdge, ReadingOrderResult, RegionRelationship, RegionRelationshipResult,
    RepeatedMarginGroup, RepeatedMarginResult,
)
from raggae.documents.layout_analysis import DocumentLayoutReport, LayoutAnalysisResult
from raggae.documents.sequencing import ContentSequence, ContentSequencer, SequenceFinding, SequenceFindingCode, SequenceItem, Sequencer
from raggae.documents.table_extractor.models import ExtractedTable, TableCell, TableExtractResult
from raggae.documents.text_reader.models import TextBlock, TextReadResult

GAP = LayoutFinding(code="layout.order.unresolved", message="Some regions are unresolved.")


def order(*links, unresolved=(), outcome=None):
    """A reading order from (before, after) pairs."""
    outcome = outcome or ("partial" if unresolved else "success")
    return ReadingOrderResult(
        outcome=outcome,
        edges=tuple(ReadingOrderEdge(before_region_id=a, after_region_id=b, basis="horizontal_gap") for a, b in links),
        unresolved_region_ids=tuple(unresolved),
        findings=(GAP,) if outcome != "success" else (),
    )


def texts(*blocks):
    """blocks: (text, region, page)."""
    return TextReadResult(
        reader="text_reader_test", outcome="success",
        blocks=tuple(TextBlock(text=text, region_id=region, page_index=page) for text, region, page in blocks),
    )


def images(*placements):
    """placements: (region, page)."""
    return ImageExtractResult(
        extractor="image_extractor_test", outcome="success",
        images=tuple(
            ExtractedImage(data=b"\x89PNG\r\n\x1a\nfake", media_type="image/png", width=2, height=2,
                           page_index=page, region_id=region, method="original")
            for region, page in placements
        ),
    )


def tables(*placements):
    """placements: (region, page)."""
    return TableExtractResult(
        extractor="table_extractor_test", outcome="success",
        tables=tuple(
            ExtractedTable(cells=(TableCell(row=0, column=0, text=f"table {region}"),), row_count=1, column_count=1,
                           page_index=page, region_id=region, method="declared")
            for region, page in placements
        ),
    )


def regions(sequence):
    return [item.content.region_id for item in sequence.items]


def codes(sequence):
    return [(finding.code.value, finding.region_id, finding.page_index) for finding in sequence.findings]


def test_items_follow_the_reading_order_across_results():
    # The example of section 19: the order says r1, r2, r3, r4.
    sequence = ContentSequencer().sequence(
        [texts(("Field report", "r1", 0), ("The lamp was installed", "r2", 0)), tables(("r4", 0)), images(("r3", 0))], order=order(("r1", "r2"), ("r2", "r3"), ("r3", "r4")),
    )
    assert regions(sequence) == ["r1", "r2", "r3", "r4"]
    assert [item.kind for item in sequence.items] == ["text", "text", "image", "table"]
    assert [item.source for item in sequence.items] == [
        "text_reader_test", "text_reader_test", "image_extractor_test", "table_extractor_test",
    ]
    assert sequence.findings == ()


def test_a_complete_order_does_not_depend_on_input_order():
    results = [texts(("a", "r1", 0), ("b", "r3", 0)), images(("r2", 0)), tables(("r4", 0))]
    complete = order(("r1", "r2"), ("r2", "r3"), ("r3", "r4"))
    for arrangement in permutations(results):
        assert regions(ContentSequencer().sequence(list(arrangement), order=complete)) == ["r1", "r2", "r3", "r4"]


def test_items_are_passed_on_unchanged():
    result = texts(("a", "r1", 0))
    sequence = ContentSequencer().sequence([result], order=order())
    assert sequence.items[0].content is result.blocks[0]


def test_unresolved_regions_keep_their_links_and_follow_input_order_between_them():
    # The way a resolver reports a cluster: the title before each member, each member
    # before the footer, nothing between the members.
    sequence = ContentSequencer().sequence(
        [texts(("Title", "title", 0), ("Footer", "footer", 0)), tables(("table", 0)), images(("image", 0))], order=order(("title", "image"), ("title", "table"), ("image", "footer"), ("table", "footer"), unresolved=("image", "table")),
    )
    assert regions(sequence) == ["title", "table", "image", "footer"]
    assert codes(sequence) == [("sequence.order_guessed", "table", 0), ("sequence.order_guessed", "image", 0)]


def test_unlinked_regions_follow_page_then_input_order():
    sequence = ContentSequencer().sequence(
        [texts(("second page", "p2", 1), ("a", "r1", 0), ("b", "r2", 0)), images(("x", 0))], order=order(("r1", "r2")),
    )
    assert regions(sequence) == ["r1", "r2", "x", "p2"]
    assert codes(sequence) == [("sequence.order_guessed", "x", 0), ("sequence.order_guessed", "p2", 1)]


def test_regions_without_items_still_pass_the_order_on():
    # r2 was not read (an image region, say, with no image extractor run).
    sequence = ContentSequencer().sequence(
        [texts(("third", "r3", 0), ("first", "r1", 0))], order=order(("r1", "r2"), ("r2", "r3")),
    )
    assert regions(sequence) == ["r1", "r3"] and sequence.findings == ()


def test_several_items_in_one_region_keep_input_order():
    sequence = ContentSequencer().sequence(
        [texts(("intro", "r1", 0), ("as text", "r2", 0), ("end", "r3", 0)), images(("r2", 0), ("r2", 0))], order=order(("r1", "r2"), ("r2", "r3")),
    )
    assert [(item.kind, item.content.region_id) for item in sequence.items] == [
        ("text", "r1"), ("text", "r2"), ("image", "r2"), ("image", "r2"), ("text", "r3"),
    ]


def test_items_without_a_region_go_after_their_pages_items():
    sequence = ContentSequencer().sequence(
        [
            texts(("one", "r1", 0), ("two", "r2", 0), ("loose on page 0", None, 0), ("three", "r3", 2)),
            texts(("loose on page 1", None, 1), ("loose on page 5", None, 5)),
        ], order=order(("r1", "r2"), ("r2", "r3")),
    )
    assert [item.content.text for item in sequence.items] == [
        "one", "two", "loose on page 0", "loose on page 1", "three", "loose on page 5",
    ]
    assert codes(sequence) == [
        ("sequence.no_region", None, 0), ("sequence.no_region", None, 1), ("sequence.no_region", None, 5),
    ]


@pytest.mark.parametrize("outcome", ["failed", "not_applicable"])
def test_without_a_usable_order_everything_follows_page_then_input(outcome):
    sequence = ContentSequencer().sequence(
        [texts(("page 1", "a", 1), ("page 0", "b", 0)), images(("c", 0))], order=ReadingOrderResult(outcome=outcome, findings=(GAP,)),
    )
    assert regions(sequence) == ["b", "c", "a"]
    assert codes(sequence) == [("sequence.no_reading_order", None, None)]


def test_one_region_alone_is_not_a_guess():
    assert ContentSequencer().sequence([texts(("only", "r1", 0))], order=order()).findings == ()


def test_nothing_to_sequence():
    assert ContentSequencer().sequence([], order=ReadingOrderResult(outcome="failed", findings=(GAP,))) == ContentSequence(sequencer="sequencing_content")


def test_sequence_round_trips_through_json():
    sequence = ContentSequencer().sequence(
        [texts(("a", "r1", 0)), images(("r2", 0)), tables(("r3", 0)), texts(("x", None, 0))], order=order(("r1", "r2"), ("r2", "r3")),
    )
    assert ContentSequence.model_validate_json(sequence.model_dump_json()) == sequence
    assert isinstance(sequence.findings[0], SequenceFinding)


@pytest.mark.parametrize("call", [
    lambda sequencer: sequencer.sequence([], order=object()),
    lambda sequencer: sequencer.sequence("results", order=order()),
    lambda sequencer: sequencer.sequence([object()], order=order()),
])
def test_wrong_argument_types_are_caller_errors(call):
    with pytest.raises(TypeError):
        call(ContentSequencer())


def test_package_import_does_not_load_optional_backends():
    code = '''
import sys
from raggae.documents.sequencing import ContentSequencer
assert not any(name in sys.modules for name in ('pdfplumber', 'pandas', 'torch', 'transformers', 'bs4'))
'''
    subprocess.run([sys.executable, "-c", code], check=True)


def test_layout_reader_and_extractor_outputs_end_to_end():
    pytest.importorskip("pdfplumber")
    pikepdf = pytest.importorskip("pikepdf")
    from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
    from raggae.documents.table_extractor import PdfplumberTableExtractor
    from raggae.documents.text_reader import PdfplumberTextReader

    with pikepdf.Pdf.new() as document, BytesIO() as output:
        page = document.add_blank_page(page_size=(300, 400))
        font = document.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page.Contents = document.make_stream(b"""
BT /F1 14 Tf 30 380 Td (Report overview) Tj ET
40 200 m 240 200 l S 40 240 m 240 240 l S 40 280 m 240 280 l S
40 200 m 40 280 l S 140 200 m 140 280 l S 240 200 m 240 280 l S
BT /F1 12 Tf 50 260 Td (A) Tj 100 0 Td (B) Tj ET
BT /F1 12 Tf 50 220 Td (C) Tj 100 0 Td (D) Tj ET
BT /F1 12 Tf 30 100 Td (Closing note) Tj ET
""")
        document.save(output)
        source = output.getvalue()

    report = DocumentLayoutAnalyzer(relationship_detector=False, repeated_margin_detector=False).analyze(source, source_format="pdf")
    text_regions = [region.id for region in report.layout.regions if region.kind != "table"]
    text = PdfplumberTextReader().read(source, layout=report.layout, region_ids=text_regions)
    found = PdfplumberTableExtractor().extract(source, layout=report.layout)
    sequence = ContentSequencer().sequence([found, text], order=report.reading_order)

    assert [item.kind for item in sequence.items] == ["text", "table", "text"]
    assert sequence.items[0].content.text == "Report overview"
    assert sequence.items[2].content.text == "Closing note"
    assert sequence.findings == ()


def margins(*groups):
    """groups: (kind, region IDs)."""
    return RepeatedMarginResult(outcome="success", groups=tuple(
        RepeatedMarginGroup(kind=kind, basis="repeated_text", region_ids=tuple(ids)) for kind, ids in groups
    ))


def captions(*links, contains=(), basis="proximity"):
    """links: (caption region, picture or table region)."""
    return RegionRelationshipResult(outcome="success", relationships=tuple(
        [RegionRelationship(kind="caption_candidate", source_region_id=caption, target_region_id=target, basis=basis)
         for caption, target in links]
        + [RegionRelationship(kind="contains", source_region_id=outer, target_region_id=inner, basis="bbox_containment")
           for outer, inner in contains]
    ))


TWO_PAGES = (
    order(("h1", "a"), ("a", "f1"), ("f1", "h2"), ("h2", "b"), ("b", "f2")),
    [texts(("Report", "h1", 0), ("First page.", "a", 0), ("Page 1", "f1", 0),
           ("Report", "h2", 1), ("Second page.", "b", 1), ("Page 2", "f2", 1))],
)


def test_repeated_headers_and_footers_are_left_out_with_one_finding_each():
    sequence = ContentSequencer().sequence(TWO_PAGES[1], order=TWO_PAGES[0], margins=margins(("header", ("h1", "h2")), ("footer", ("f1", "f2"))))
    assert regions(sequence) == ["a", "b"]
    assert [(finding.code.value, finding.message) for finding in sequence.findings] == [
        ("sequence.margin_dropped", "A header repeated across pages was left out: 2 items on 2 pages."),
        ("sequence.margin_dropped", "A footer repeated across pages was left out: 2 items on 2 pages."),
    ]


def test_without_margins_nothing_is_left_out():
    assert regions(ContentSequencer().sequence(TWO_PAGES[1], order=TWO_PAGES[0])) == ["h1", "a", "f1", "h2", "b", "f2"]


def test_a_dropped_header_gets_no_other_finding():
    sequence = ContentSequencer().sequence(
        [texts(("Report", "h1", 0), ("First.", "a", 0), ("Report", "h2", 1), ("Second.", "b", 1))], order=order(("a", "b"), unresolved=("h1", "h2")),
        margins=margins(("header", ("h1", "h2"))),
    )
    assert regions(sequence) == ["a", "b"]
    assert [finding.code.value for finding in sequence.findings] == ["sequence.margin_dropped"]


def test_a_caption_above_its_picture_moves_right_after_it():
    sequence = ContentSequencer().sequence(
        [texts(("Figure 1. The lamp.", "cap", 0), ("Body.", "text", 0)), images(("pic", 0))], order=order(("cap", "pic"), ("pic", "text")),
        relationships=captions(("cap", "pic")),
    )
    assert regions(sequence) == ["pic", "cap", "text"]


def test_a_caption_moves_whole_after_the_last_item_of_its_table():
    sequence = ContentSequencer().sequence(
        [texts(("Table 1.", "cap", 0), ("parts", "cap", 0), ("Intro.", "intro", 0), ("After.", "after", 0)),
         tables(("grid", 0), ("grid", 0))], order=order(("cap", "intro"), ("intro", "grid"), ("grid", "after")),
        relationships=captions(("cap", "grid")),
    )
    assert regions(sequence) == ["intro", "grid", "grid", "cap", "cap", "after"]


def test_a_caption_already_after_its_target_or_without_one_stays():
    sequence = ContentSequencer().sequence(
        [texts(("Figure 1.", "cap", 0), ("Figure 2.", "lone", 0), ("Body.", "text", 0)), images(("pic", 0))], order=order(("pic", "cap"), ("cap", "lone"), ("lone", "text")),
        relationships=captions(("cap", "pic"), ("lone", "missing")),
    )
    assert regions(sequence) == ["pic", "cap", "lone", "text"]


@pytest.mark.parametrize("basis", ["marked_caption", "shared_parent"])
def test_a_marked_caption_goes_on_its_picture_or_table(basis):
    read = texts(("Table 1: Hours", "cap-1", 0), ("Body.", "text", 0), ("Figure 1: Lamp", "cap-2", 0))
    results = [read, images(("pic", 0)), tables(("grid", 0))]
    sequence = ContentSequencer().sequence(
        results, order=order(("cap-1", "grid"), ("grid", "text"), ("text", "pic"), ("pic", "cap-2")),
        relationships=captions(("cap-1", "grid"), ("cap-2", "pic"), basis=basis),
    )
    assert regions(sequence) == ["grid", "text", "pic"]
    grid, body, picture = sequence.items
    assert grid.caption is not None and grid.caption.content is read.blocks[0] and grid.caption.source == "text_reader_test"
    assert picture.caption is not None and picture.caption.content is read.blocks[2]
    assert body.caption is None and grid.content is results[2].tables[0]
    assert ContentSequence.model_validate_json(sequence.model_dump_json()) == sequence


def test_a_marked_caption_stays_text_without_its_picture_or_when_that_has_one():
    read = texts(("Figure 1: Lamp", "cap-1", 0), ("Figure 2: Desk", "cap-2", 0), ("Figure 3: Gone", "cap-3", 0))
    sequence = ContentSequencer().sequence(
        [read, images(("pic", 0))], order=order(("cap-1", "cap-2"), ("cap-2", "cap-3"), ("cap-3", "pic")),
        relationships=captions(("cap-1", "pic"), ("cap-2", "pic"), ("cap-3", "missing"), basis="marked_caption"),
    )
    assert regions(sequence) == ["cap-3", "pic", "cap-2"]
    assert sequence.items[1].caption is not None and sequence.items[1].caption.content is read.blocks[0]


def test_only_a_text_can_be_a_caption_and_only_of_a_picture_or_table():
    words = SequenceItem(kind="text", content=TextBlock(text="Figure 1", page_index=0), source="reader")
    grid = SequenceItem(kind="table", content=tables(("grid", 0)).tables[0], source="extractor")
    with pytest.raises(ValueError, match="caption"):
        SequenceItem(kind="text", content=words.content, source="reader", caption=words)
    with pytest.raises(ValueError, match="caption"):
        SequenceItem(kind="table", content=grid.content, source="extractor", caption=grid)


def test_contains_links_move_nothing():
    sequence = ContentSequencer().sequence(
        [texts(("Outer.", "outer", 0), ("Middle.", "middle", 0)), images(("inner", 0))], order=order(("outer", "middle"), ("middle", "inner")),
        relationships=captions(contains=(("outer", "inner"),)),
    )
    assert regions(sequence) == ["outer", "middle", "inner"]


@pytest.mark.parametrize("arguments", [{"relationships": object()}, {"margins": "header"}])
def test_wrong_relationship_or_margin_arguments_are_caller_errors(arguments):
    with pytest.raises(TypeError):
        ContentSequencer().sequence(TWO_PAGES[1], order=TWO_PAGES[0], **arguments)


def test_sequence_async_gives_the_same_sequence_off_the_event_loop_thread():
    import asyncio
    import threading

    from raggae.documents.layout_analysis import ReadingOrderResult

    sequencer = ContentSequencer()
    order = ReadingOrderResult(outcome="success")
    threads = []
    original = sequencer.sequence
    sequencer.sequence = lambda *a, **k: threads.append(threading.get_ident()) or original(*a, **k)

    async def main():
        return await sequencer.sequence_async([], order=order), threading.get_ident()

    result, loop_thread = asyncio.run(main())
    assert len(threads) == 1 and threads[0] != loop_thread
    assert result == ContentSequencer().sequence([], order=order)


def two_pages():
    """A PDF of two pages, with the same header and a page number on each."""
    import pikepdf

    with pikepdf.Pdf.new() as document, BytesIO() as output:
        font = document.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica))
        for number, body in ((1, b"First body"), (2, b"Second body")):
            page = document.add_blank_page(page_size=(300, 400))
            page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
            page.Contents = document.make_stream(
                b"BT /F1 12 Tf 30 380 Td (Shared report header) Tj ET BT /F1 12 Tf 30 220 Td (" + body + b") Tj ET "
                b"BT /F1 9 Tf 30 20 Td (Page " + str(number).encode() + b" of 2) Tj ET"
            )
        document.save(output)
        return output.getvalue()


def test_the_whole_layout_report_gives_the_same_sequence_as_its_parts():
    from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
    from raggae.documents.text_reader import PdfplumberTextReader

    source = two_pages()
    report = DocumentLayoutAnalyzer().analyze(source, source_format="pdf")
    text = PdfplumberTextReader().read(source, layout=report.layout)
    whole = ContentSequencer().sequence([text], layout=report)
    parts = ContentSequencer().sequence(
        [text], order=report.reading_order, relationships=report.relationships, margins=report.repeated_margins,
    )
    assert whole == parts
    # The repeated header and the page numbers are left out.
    assert [item.content.text for item in whole.items] == ["First body", "Second body"]
    assert asyncio.run(ContentSequencer().sequence_async([text], layout=report)) == whole


def test_without_an_order_items_follow_page_and_input_order():
    sequence = ContentSequencer().sequence([texts(("second", "r2", 1), ("first", "r1", 0))])
    assert regions(sequence) == ["r1", "r2"]
    assert [finding.code for finding in sequence.findings] == [SequenceFindingCode.NO_READING_ORDER]
    assert ContentSequencer().sequence([]) == ContentSequence(sequencer="sequencing_content")


@pytest.mark.parametrize("parts", [{"order": "order"}, {"relationships": "relationships"}, {"margins": "margins"}])
def test_the_report_and_its_parts_are_not_given_together(parts):
    report = DocumentLayoutReport(layout=LayoutAnalysisResult(outcome="not_applicable", findings=(GAP,)))
    values = {"order": order(), "relationships": RegionRelationshipResult(outcome="success"), "margins": margins()}
    with pytest.raises(TypeError, match="not both"):
        ContentSequencer().sequence([], layout=report, **{name: values[name] for name in parts})
    with pytest.raises(TypeError, match="DocumentLayoutReport"):
        ContentSequencer().sequence([], layout=object())  # type: ignore[arg-type]


def test_content_sequencer_fits_the_protocol():
    assert isinstance(ContentSequencer(), Sequencer) and not isinstance(object(), Sequencer)
