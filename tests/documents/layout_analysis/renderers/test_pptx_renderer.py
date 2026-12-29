"""A PowerPoint layout drawn as one image per slide, each region's content in place and boxed."""

import sys
from io import BytesIO
from zipfile import ZipFile

import pytest
from PIL import Image, ImageColor

from raggae.documents.layout_analysis import DocxLayoutAnalyzer, PptxLayoutAnalyzer, PptxRegionRenderer
from raggae.documents.layout_analysis.renderers.flow_html import LAYOUT_COLORS

pptx = pytest.importorskip("pptx")
from pptx.util import Inches  # noqa: E402


def png(color="orange"):
    output = BytesIO()
    Image.new("RGB", (40, 20), color).save(output, format="PNG")
    output.seek(0)
    return output


def deck(*builders):
    presentation = pptx.Presentation()
    for build in builders:
        build(presentation.slides.add_slide(presentation.slide_layouts[5]))
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def lamp(slide):
    slide.shapes.title.text = "Installation"
    slide.shapes.add_textbox(Inches(0.5), Inches(2), Inches(4), Inches(1)).text_frame.text = "The lamp was installed in March."
    slide.shapes.add_picture(png(), Inches(5), Inches(2), Inches(4), Inches(2))


def parts(slide):
    slide.shapes.title.text = "Parts"
    table = slide.shapes.add_table(2, 2, Inches(0.5), Inches(2), Inches(4), Inches(1)).table
    for row, (part, replaced) in enumerate([("Part", "Replaced"), ("Cable", "Once")]):
        table.cell(row, 0).text = part
        table.cell(row, 1).text = replaced


def render(data, **options):
    return PptxRegionRenderer(**options).render(data, PptxLayoutAnalyzer().analyze(data))


def region(layout, region_id):
    return next(region for region in layout.regions if region.id == region_id)


def at(image, point):
    return image.getpixel((round(point[0]), round(point[1])))


def test_every_slide_becomes_an_image_at_its_size():
    slides = render(deck(lamp, parts))
    assert sorted(slides) == [1, 2]
    assert all(image.size == (960, 720) for image in slides.values())  # 10 × 7.5 inches at 96 dpi
    assert render(deck(lamp), dpi=48)[1].size == (480, 360)


def test_regions_are_filled_with_their_content_and_boxed_in_their_kind_color():
    data = deck(lamp)
    layout = PptxLayoutAnalyzer().analyze(data)
    image = PptxRegionRenderer().render(data, layout)[1]
    scale = 96 / 72
    picture = region(layout, "slide-1-s2")
    left, top, right, bottom = (value * scale for value in picture.bbox)
    assert at(image, ((left + right) / 2, (top + bottom) / 2)) == ImageColor.getrgb("orange")
    assert at(image, (left, (top + bottom) / 2)) == ImageColor.getrgb(LAYOUT_COLORS["image"])
    text = region(layout, "slide-1-s1")
    left, top, right, bottom = (value * scale for value in text.bbox)
    inside = image.crop((round(left) + 3, round(top) + 3, round(right) - 3, round(bottom) - 3))
    assert inside.getextrema() != ((255, 255), (255, 255), (255, 255))  # text was drawn
    heading = region(layout, "slide-1-s0")
    assert at(image, (heading.bbox[0] * scale, (heading.bbox[1] + heading.bbox[3]) / 2 * scale)) == ImageColor.getrgb(LAYOUT_COLORS["heading"])


def test_a_table_is_drawn_as_a_grid_in_its_box():
    data = deck(parts)
    layout = PptxLayoutAnalyzer().analyze(data)
    image = PptxRegionRenderer().render(data, layout)[1]
    left, top, right, bottom = (value * 96 / 72 for value in region(layout, "slide-1-s1").bbox)
    assert at(image, (left, (top + bottom) / 2)) == ImageColor.getrgb(LAYOUT_COLORS["table"])
    assert at(image, ((left + right) / 2, (top + bottom) / 2)) != (255, 255, 255)  # the middle grid lines


def test_only_the_slides_asked_for_are_drawn():
    data = deck(lamp, parts)
    assert sorted(PptxRegionRenderer().render(data, PptxLayoutAnalyzer().analyze(data), slides=[2])) == [2]


def test_a_shape_inside_a_group_is_drawn_where_it_sits():
    def grouped(slide):
        group = slide.shapes.add_group_shape()
        group.shapes.add_picture(png("blue"), Inches(1), Inches(1), Inches(2), Inches(2))

    data = deck(grouped)
    layout = PptxLayoutAnalyzer().analyze(data)
    picture = next(region for region in layout.regions if region.kind == "image")
    left, top, right, bottom = (value * 96 / 72 for value in picture.bbox)
    assert at(PptxRegionRenderer().render(data, layout)[1], ((left + right) / 2, (top + bottom) / 2)) == ImageColor.getrgb("blue")


def test_a_picture_pillow_cannot_open_becomes_a_note():
    data = deck(lamp)
    damaged = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(damaged, "w") as target:
        for entry in source.infolist():
            target.writestr(entry, b"not a picture" if entry.filename.startswith("ppt/media/") else source.read(entry))
    layout = PptxLayoutAnalyzer().analyze(damaged.getvalue())
    image = PptxRegionRenderer().render(damaged.getvalue(), layout)[1]
    left, top, right, bottom = (value * 96 / 72 for value in region(layout, "slide-1-s2").bbox)
    assert at(image, ((left + right) / 2, (top + bottom) / 2)) != ImageColor.getrgb("orange")


def test_a_layout_of_another_deck_is_rejected():
    layout = PptxLayoutAnalyzer().analyze(deck(lamp))
    with pytest.raises(ValueError, match="does not match"):
        PptxRegionRenderer().render(deck(parts), layout)


def test_only_a_powerpoint_layout_can_be_rendered():
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Text.")
    output = BytesIO()
    document.save(output)
    with pytest.raises(TypeError):
        PptxRegionRenderer().render(deck(lamp), object())
    with pytest.raises(ValueError, match="PowerPoint layout"):
        PptxRegionRenderer().render(deck(lamp), DocxLayoutAnalyzer().analyze(output.getvalue()))


def test_too_many_pixels_and_bad_settings_are_errors():
    with pytest.raises(ValueError, match="max_pixels_per_slide"):
        render(deck(lamp), max_pixels_per_slide=1000)
    for settings, error in (({"dpi": 0}, ValueError), ({"dpi": True}, TypeError), ({"max_pixels_per_slide": "1"}, TypeError)):
        with pytest.raises(error):
            PptxRegionRenderer(**settings)


def test_a_missing_python_pptx_names_its_extra(monkeypatch):
    data = deck(lamp)
    layout = PptxLayoutAnalyzer().analyze(data)
    monkeypatch.setitem(sys.modules, "pptx", None)
    with pytest.raises(ImportError, match="layout-pptx"):
        PptxRegionRenderer().render(data, layout)
