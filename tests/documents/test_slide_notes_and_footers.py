"""Speaker notes are read after their slide, and a slide's own footer, date and number are left out."""

import asyncio
from copy import deepcopy
from io import BytesIO

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from raggae.documents.layout_analysis import PptxLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.text_reader import DocumentTextReader, PptxTextReader

TITLE_ONLY, BLANK = 5, 6


def save(presentation):
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def textbox(slide, text, top=2):
    slide.shapes.add_textbox(Inches(1), Inches(top), Inches(4), Inches(1)).text_frame.text = text


def footers(slide, **texts):
    """The layout's footer, date and number placeholders, put on the slide as PowerPoint does."""
    for shape in slide.slide_layout.placeholders:
        kind = shape.element.xpath("./p:nvSpPr/p:nvPr/p:ph/@type")
        if kind and kind[0] in texts:
            slide.shapes._spTree.append(deepcopy(shape.element))
            slide.shapes[-1].text_frame.text = texts[kind[0]]


def picture(slide):
    image = BytesIO()
    Image.new("RGB", (40, 40), "green").save(image, "PNG")
    image.seek(0)
    shape = slide.shapes.add_picture(image, Inches(5), Inches(2), Inches(2), Inches(2))
    shape._element.xpath("./p:nvPicPr/p:cNvPr")[0].set("descr", "a lamp")


def talk():
    presentation = Presentation()
    first = presentation.slides.add_slide(presentation.slide_layouts[TITLE_ONLY])
    footers(first, ftr="Solar lamps", dt="14 January", sldNum="1")  # Stored before the text.
    first.shapes.title.text = "Sales went up"
    textbox(first, "By a third.")
    first.notes_slide.notes_text_frame.text = "Thank the team.\nThen the prices."
    second = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    footers(second, ftr="Solar lamps", sldNum="2")
    picture(second)
    second.notes_slide.notes_text_frame.text = "Show the lamp."
    third = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    textbox(third, "Questions?")
    third.notes_slide.notes_text_frame.text = "  "
    return save(presentation)


READ = [(0, "Sales went up"), (0, "By a third."), (0, "Thank the team.\nThen the prices."), (1, "Show the lamp."), (2, "Questions?")]


def pages(result):
    return [(block.page_index, block.text) for block in result.blocks]


def codes(result):
    return [(finding.code.value, finding.page_index) for finding in result.findings]


def test_the_layout_has_no_regions_for_footers_or_notes():
    layout = PptxLayoutAnalyzer().analyze(talk())
    assert layout.outcome == "success" and not layout.findings
    assert [(region.surface_id, region.kind) for region in layout.regions] == [
        ("slide-1", "heading"), ("slide-1", "text"), ("slide-2", "image"), ("slide-3", "text"),
    ]


def test_notes_follow_their_slide_with_a_layout_and_without():
    data = talk()
    layout = PptxLayoutAnalyzer().analyze(data)
    whole = PptxTextReader().read(data)
    assert pages(whole) == [*READ[:3], (1, "a lamp"), *READ[3:]]  # Alone, the reader takes a picture's words too.
    mapped = PptxTextReader().read(data, layout=layout)
    assert pages(mapped) == READ
    assert [block.region_id is None for block in mapped.blocks] == [False, False, True, True, False]
    for result in (whole, mapped):
        assert result.outcome == "success" and codes(result) == [("other_parts_unread", None)]
    assert asyncio.run(PptxTextReader().read_async(data, layout=layout)) == mapped
    assert DocumentTextReader().read(data, source_format="pptx", layout=layout) == mapped


def test_notes_can_be_left_out():
    data = talk()
    layout = PptxLayoutAnalyzer().analyze(data)
    reader = DocumentTextReader(readers={"pptx": PptxTextReader(notes=False)})
    result = reader.read(data, source_format="pptx", layout=layout)
    assert pages(result) == [READ[0], READ[1], READ[4]] and result.outcome == "success"
    assert codes(result) == [("notes_unread", 0), ("notes_unread", 1), ("other_parts_unread", None)]
    assert "Thank" not in result.model_dump_json()


def test_named_regions_come_without_notes():
    data = talk()
    layout = PptxLayoutAnalyzer().analyze(data)
    title = layout.regions[0].id
    result = PptxTextReader().read(data, layout=layout, region_ids=[title])
    assert pages(result) == [READ[0]] and not result.findings
    nothing = PptxTextReader().read(data, layout=layout, region_ids=[])
    assert not nothing.blocks and codes(nothing) == [("nothing_selected", None)]


@pytest.mark.parametrize("notes", [True, False])
def test_slides_with_only_pictures_still_have_their_notes(notes):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    picture(slide)
    data = save(presentation)
    layout = PptxLayoutAnalyzer().analyze(data)
    empty = PptxTextReader(notes=notes).read(data, layout=layout)
    assert (empty.outcome, empty.blocks, codes(empty)) == ("success", (), [("nothing_selected", None)])
    slide.notes_slide.notes_text_frame.text = "Show the lamp."
    slide._element.set("show", "0")
    data = save(presentation)
    result = PptxTextReader(notes=notes).read(data, layout=PptxLayoutAnalyzer().analyze(data))
    assert result.outcome == "success"
    assert pages(result) == ([(0, "Show the lamp.")] if notes else [])
    assert codes(result) == ([("hidden_slide", 0)] if notes else [("notes_unread", 0), ("nothing_selected", None)])


def test_slides_past_the_layouts_limit_give_no_notes_either():
    data = talk()
    layout = PptxLayoutAnalyzer(max_slides=1).analyze(data)
    assert pages(PptxTextReader().read(data, layout=layout)) == READ[:3]


@pytest.mark.parametrize("layout_analyzer", [None, False])
def test_the_pipeline_puts_notes_after_everything_on_their_slide(tmp_path, layout_analyzer):
    path = tmp_path / "talk.pptx"
    path.write_bytes(talk())
    pipeline = DocumentPipeline(layout_analyzer=layout_analyzer, chunker=False)
    result = pipeline.run(path)
    texts = [content.text for content in result.contents]
    assert texts.index("Thank the team.\nThen the prices.") == 2
    lamp = next(index for index, text in enumerate(texts) if "<asset" in text)
    notes, questions = texts.index("Show the lamp."), texts.index("Questions?")
    assert notes < questions and (layout_analyzer is False or lamp < notes)
    assert not any("Solar lamps" in text or text in ("1", "2", "14 January") for text in texts)
    assert asyncio.run(pipeline.run_async(path)).contents == result.contents
