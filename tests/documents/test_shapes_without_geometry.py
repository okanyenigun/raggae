"""A PowerPoint shape stored without a geometry, which python-pptx has no type for, stops no stage."""

from io import BytesIO

import pytest
from PIL import Image
from pptx import Presentation
from pptx.util import Pt

from raggae.documents.image_extractor import PptxImageExtractor
from raggae.documents.layout_analysis import PptxLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline


def slide_with(words, *, grouped=False):
    """A text box, a shape without a geometry, and a picture after it."""
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Pt(20), Pt(20), Pt(300), Pt(30)).text_frame.text = "Plain text."
    shape = slide.shapes.add_shape(1, Pt(20), Pt(100), Pt(300), Pt(40))
    shape.text_frame.text = words
    geometry = shape._element.spPr.prstGeom
    geometry.getparent().remove(geometry)
    with pytest.raises(NotImplementedError):
        shape.shape_type
    image = BytesIO()
    Image.new("RGB", (60, 40), "green").save(image, "PNG")
    picture = slide.shapes.add_picture(image, Pt(20), Pt(200), Pt(120), Pt(80))
    if grouped:
        slide.shapes.add_group_shape([shape, picture])
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("words, kind", [("", "unknown"), ("Words in it.", "text")])
def test_the_shape_is_a_region_and_the_picture_after_it_is_found(words, kind, grouped):
    data = slide_with(words, grouped=grouped)
    layout = PptxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["text", kind, "image"]
    assert layout.regions[1].bbox == pytest.approx((20, 100, 320, 140))
    unknown = [f.region_id for f in layout.findings if f.code == "layout.pptx.unsupported_shape"]
    assert unknown == ([layout.regions[1].id] if kind == "unknown" else [])
    assert len(PptxImageExtractor().extract(data).images) == 1
    picture, = PptxImageExtractor().extract(data, layout=layout).images
    assert picture.region_id == layout.regions[2].id


def test_the_pipeline_reads_the_slide(tmp_path):
    path = tmp_path / "slides.pptx"
    path.write_bytes(slide_with("Words in it."))
    result = DocumentPipeline().run(path)
    content, = result.contents
    assert content.text.index("Plain text.") < content.text.index("Words in it.")
    assert [asset.kind for asset in content.metadata.assets] == ["image"]
