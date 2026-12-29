"""Pictures in placeholders are pictures, the shapes of a group are read together, and a slide's order can be drawn."""

from io import BytesIO

import pytest
from PIL import Image
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.util import Pt

from raggae.documents.layout_analysis import (
    DocumentReadingOrderRenderer,
    GeometricReadingOrderResolver,
    PptxLayoutAnalyzer,
)
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.shared.artifacts import Artifact

PICTURE_WITH_CAPTION, BLANK = 8, 6


def save(presentation):
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def photo(color="green"):
    image = BytesIO()
    Image.new("RGB", (60, 40), color).save(image, "PNG")
    image.seek(0)
    return image


def deck():
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = Pt(960), Pt(540)
    return presentation


def text(slide, value, left, top, width, height=30):
    box = slide.shapes.add_textbox(Pt(left), Pt(top), Pt(width), Pt(height))
    box.text_frame.text = value
    return box


def order(data):
    """The texts of the first slide, by the resolver's links; every region must have its place."""
    layout = PptxLayoutAnalyzer().analyze(data)
    result = GeometricReadingOrderResolver().resolve_order(layout)
    assert not result.unresolved_region_ids
    following = {edge.before_region_id: edge.after_region_id for edge in result.edges}
    region, = {r.id for r in layout.regions} - set(following.values())
    shapes = Presentation(BytesIO(data)).slides[0].shapes
    paths = {r.id: r.location.shape_path for r in layout.regions}
    texts = []
    while region is not None:
        shape, members = None, shapes
        for index in paths[region]:
            shape = members[index]
            members = getattr(shape, "shapes", ())
        texts.append(shape.text_frame.text)
        region = following.get(region)
    return texts


# Pictures in placeholders


def test_a_picture_in_a_placeholder_is_extracted_as_any_other(tmp_path):
    presentation = deck()
    slide = presentation.slides.add_slide(presentation.slide_layouts[PICTURE_WITH_CAPTION])
    title, holder, words = slide.placeholders
    title.text_frame.text, words.text_frame.text = "Our lamp", "It works at night."
    filled = holder.insert_picture(photo())
    assert filled.shape_type == MSO_SHAPE_TYPE.PLACEHOLDER
    path = tmp_path / "lamp.pptx"
    path.write_bytes(save(presentation))
    result = DocumentPipeline().run(path)
    region, = (r for r in result.layout.layout.regions if r.kind == "image")
    assert result.layout.layout.outcome == "success"
    assert [image.region_id for image in result.images.images] == [region.id]
    asset, = result.contents[0].metadata.assets
    assert asset.kind == "image" and asset.image.region_id == region.id


@pytest.mark.parametrize("in_placeholder", [False, True])
def test_a_video_is_still_not_a_picture(in_placeholder):
    presentation = deck()
    slide = presentation.slides.add_slide(presentation.slide_layouts[PICTURE_WITH_CAPTION])
    movie = slide.shapes.add_movie(BytesIO(b"not played"), Pt(10), Pt(10), Pt(90), Pt(60), photo(), "video/mp4")
    if in_placeholder:
        empty = slide.placeholders[1]._element
        movie._element.xpath("./p:nvPicPr/p:nvPr")[0].insert(0, empty.xpath("./p:nvSpPr/p:nvPr/p:ph")[0])
        empty.getparent().remove(empty)
    layout = PptxLayoutAnalyzer().analyze(save(presentation))
    assert [region.kind for region in layout.regions if region.location.shape_id == movie.shape_id] == ["unknown"]


# Groups


def columns_over_a_timeline(grouped):
    """Two columns, and under them a row of steps, with one empty gap from the top to the bottom."""
    presentation = deck()
    slide = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    text(slide, "left", 40, 100, 400, 200)
    text(slide, "right", 520, 100, 400, 200)
    steps = [text(slide, name, left, 400, 180) for name, left in (("one", 40), ("two", 260), ("three", 520), ("four", 740))]
    if grouped:
        slide.shapes.add_group_shape(steps)
    return presentation


def test_a_group_is_read_together():
    assert order(save(columns_over_a_timeline(grouped=False))) == ["left", "one", "two", "right", "three", "four"]
    data = save(columns_over_a_timeline(grouped=True))
    assert order(data) == ["left", "right", "one", "two", "three", "four"]
    rtl = GeometricReadingOrderResolver(direction="rtl").resolve_order(PptxLayoutAnalyzer().analyze(data))
    assert len(rtl.edges) == 5 and not rtl.unresolved_region_ids


def test_a_group_in_a_group_is_read_together_too():
    presentation = deck()
    slide = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    text(slide, "side", 700, 40, 200, 400)
    inner = slide.shapes.add_group_shape([text(slide, "b1", 40, 200, 180), text(slide, "b2", 400, 200, 180)])
    slide.shapes.add_group_shape([text(slide, "a1", 40, 40, 180), text(slide, "a2", 400, 40, 180), inner])
    assert order(save(presentation)) == ["a1", "a2", "b1", "b2", "side"]


def test_a_group_that_is_not_apart_from_other_shapes_changes_nothing():
    def slide_with(grouped):
        presentation = deck()
        slide = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
        steps = [text(slide, "one", 40, 100, 180), text(slide, "two", 700, 100, 180)]
        text(slide, "between", 350, 60, 200, 200)
        if grouped:
            slide.shapes.add_group_shape(steps)
        return save(presentation)

    assert order(slide_with(True)) == order(slide_with(False)) == ["one", "between", "two"]


# The order displayer


def test_a_slides_order_is_drawn_on_the_slide():
    presentation = columns_over_a_timeline(grouped=True)
    slide = presentation.slides[0]
    line = slide.shapes.add_connector(1, Pt(40), Pt(480), Pt(900), Pt(480))  # It has no height, so no box.
    second = presentation.slides.add_slide(presentation.slide_layouts[BLANK])
    text(second, "over", 40, 40, 200, 100)
    text(second, "lapping", 60, 60, 200, 100)
    data = save(presentation)
    layout = PptxLayoutAnalyzer().analyze(data)
    assert any(region.bbox is None and region.location.shape_id == line.shape_id for region in layout.regions)
    result = GeometricReadingOrderResolver().resolve_order(layout)
    images = DocumentReadingOrderRenderer(dpi=72).render(Artifact(data=data), layout, result)
    plain = DocumentReadingOrderRenderer(dpi=72, show_labels=False).render(data, layout, result)
    try:
        assert {number: image.size for number, image in images.items()} == {1: (960, 540), 2: (960, 540)}
        arrow, unclear = (148, 163, 184), (220, 38, 38)
        colours = {number: {colour for _, colour in image.getcolors(1 << 20)} for number, image in plain.items()}
        assert arrow in colours[1] and unclear not in colours[1]
        assert unclear in colours[2]
        assert images[1].tobytes() != plain[1].tobytes()
    finally:
        for image in (*images.values(), *plain.values()):
            image.close()
