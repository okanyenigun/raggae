"""DocumentImageExtractor extracts each format's pictures with its default extractor, or the one named."""

import base64
from io import BytesIO
from typing import Any, cast

import docx
import openpyxl
import pptx
import pytest
from openpyxl.drawing.image import Image as SheetImage
from PIL import Image
from pptx.util import Inches

from raggae.documents.image_extractor import (
    DocumentImageExtractor, ImageExtractResult, ImageFindingCode, PikepdfImageExtractor,
)
from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
from raggae.documents.shared.artifacts import Artifact


def png_bytes():
    with BytesIO() as output:
        Image.new("RGB", (20, 10), "red").save(output, "PNG")
        return output.getvalue()


def saved(document):
    with BytesIO() as output:
        document.save(output)
        return output.getvalue()


def word():
    document = docx.Document()
    document.add_picture(BytesIO(png_bytes()))
    return saved(document)


def slides():
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_picture(BytesIO(png_bytes()), Inches(1), Inches(1))
    return saved(presentation)


def workbook():
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.add_image(SheetImage(BytesIO(png_bytes())), "B2")
    return saved(book)


DATA_URL = "data:image/png;base64," + base64.b64encode(png_bytes()).decode("ascii")
SAMPLES = {
    "docx": (word, "image_extractor_docx"),
    "pptx": (slides, "image_extractor_pptx"),
    "xlsx": (workbook, "image_extractor_xlsx"),
    "html": (lambda: f'<html><body><img src="{DATA_URL}"></body></html>'.encode(), "image_extractor_html"),
    "md": (lambda: f"![red]({DATA_URL})\n".encode(), "image_extractor_markdown"),
    "png": (png_bytes, "image_extractor_pillow"),
}


class Recorder:
    """A stand-in extractor: records what it was given and extracts nothing."""

    name = "image_extractor_recorder"

    def __init__(self):
        self.calls = []

    def extract(self, source, *, layout=None, region_ids=None):
        self.calls.append((source, layout))
        return ImageExtractResult(extractor=self.name, outcome="success")

    async def extract_async(self, source, *, layout=None, region_ids=None):
        return self.extract(source, layout=layout, region_ids=region_ids)


@pytest.mark.parametrize("format_", SAMPLES)
def test_each_format_is_extracted_by_its_default_extractor(tmp_path, format_):
    sample, extractor = SAMPLES[format_]
    path = tmp_path / f"sample.{format_}"
    path.write_bytes(sample())
    result = DocumentImageExtractor().extract(path)
    assert result.extractor == extractor and result.outcome == "success" and len(result.images) == 1


def test_a_pdf_is_extracted_by_pdfium(jpeg_pdf):
    data, _ = jpeg_pdf
    result = DocumentImageExtractor().extract(data, source_format="pdf")
    assert result.extractor == "image_extractor_pdfium" and len(result.images) == 1


@pytest.mark.parametrize("format_", ["jpg", "jpeg", "tif", "tiff"])
def test_every_image_format_goes_to_pillow(format_):
    with BytesIO() as output:
        Image.new("RGB", (20, 10), "red").save(output, "JPEG" if format_.startswith("jp") else "TIFF")
        data = output.getvalue()
    assert DocumentImageExtractor().extract(data, source_format=format_).extractor == "image_extractor_pillow"


def test_source_format_wins_over_the_extension_and_is_normalized(tmp_path):
    path = tmp_path / "picture.txt"
    path.write_bytes(png_bytes())
    assert DocumentImageExtractor().extract(path, source_format=".PNG").extractor == "image_extractor_pillow"
    assert DocumentImageExtractor().extract(Artifact(data=png_bytes()), source_format="png").images


@pytest.mark.parametrize("source", [b"bytes", "no-extension"])
def test_bytes_and_paths_without_an_extension_need_a_source_format(tmp_path, source):
    if isinstance(source, str):
        source = tmp_path / source
    with pytest.raises(ValueError, match="source_format"):
        DocumentImageExtractor().extract(source)
    with pytest.raises(TypeError, match="source_format"):
        DocumentImageExtractor().extract(b"bytes", source_format=cast(Any, 7))


def test_a_named_extractor_replaces_only_its_format(jpeg_pdf):
    data, _ = jpeg_pdf
    recorder = Recorder()
    coordinator = DocumentImageExtractor(extractors={".PDF": recorder})
    assert coordinator.extract(data, source_format="pdf").extractor == "image_extractor_recorder"
    assert len(recorder.calls) == 1
    assert coordinator.extract(png_bytes(), source_format="png").extractor == "image_extractor_pillow"
    other = DocumentImageExtractor(extractors={"pdf": PikepdfImageExtractor()})
    assert other.extract(data, source_format="pdf").extractor == "image_extractor_pikepdf"


@pytest.mark.parametrize("format_", ["png", "jpg", "jpeg", "tif", "tiff", "webp", "bmp", "gif"])
def test_the_image_key_covers_every_image_format_and_a_named_format_goes_first(format_):
    every, png = Recorder(), Recorder()
    coordinator = DocumentImageExtractor(extractors={"image": every, "png": png})
    coordinator.extract(b"image", source_format=format_)
    assert bool(png.calls) is (format_ == "png") and bool(every.calls) is (format_ != "png")


@pytest.mark.parametrize("key,source_format", [("jpg", "jpeg"), (".JPEG ", "jpg"), ("tif", "tiff")])
def test_format_names_and_their_aliases_match(key, source_format):
    recorder = Recorder()
    DocumentImageExtractor(extractors={key: recorder}).extract(b"image", source_format=source_format)
    assert len(recorder.calls) == 1
    with pytest.raises(ValueError, match="twice"):
        DocumentImageExtractor(extractors={"jpg": recorder, "jpeg": recorder})


def test_extractors_can_add_a_format():
    recorder = Recorder()
    result = DocumentImageExtractor(extractors={"webp": recorder}).extract(b"RIFF", source_format="webp")
    assert result.extractor == "image_extractor_recorder" and len(recorder.calls) == 1


def test_the_layout_reaches_the_extractor_and_is_read_by_region(jpeg_pdf):
    data, _ = jpeg_pdf
    layout = DocumentLayoutAnalyzer().analyze(data, source_format="pdf").layout
    recorder = Recorder()
    DocumentImageExtractor(extractors={"pdf": recorder}).extract(data, source_format="pdf", layout=layout)
    assert recorder.calls[0][1] is layout
    result = DocumentImageExtractor().extract(data, source_format="pdf", layout=layout)
    assert result.images and all(image.region_id is not None for image in result.images)


def test_an_extractor_that_cannot_extract_by_region_uses_the_whole_document(jpeg_pdf):
    data, _ = jpeg_pdf
    layout = DocumentLayoutAnalyzer().analyze(data, source_format="pdf").layout
    whole = DocumentImageExtractor(extractors={"pdf": PikepdfImageExtractor()})
    result = whole.extract(data, source_format="pdf", layout=layout)
    assert result.outcome == "success" and len(result.images) == 1
    assert [finding.code for finding in result.findings] == [ImageFindingCode.LAYOUT_NOT_USED]


@pytest.mark.parametrize("format_", ["txt", "csv", "json", "jsonl", "rtf"])
def test_a_format_without_an_extractor_is_not_applicable(format_):
    result = DocumentImageExtractor().extract(b"plain", source_format=format_)
    assert result.extractor == "image_extractor_document" and result.outcome == "not_applicable"
    assert [finding.code for finding in result.findings] == [ImageFindingCode.NOT_APPLICABLE]


@pytest.mark.parametrize("extractors,error,message", [
    ([("pdf", PikepdfImageExtractor())], TypeError, "map formats"),
    ({"": PikepdfImageExtractor()}, ValueError, "name a format"),
    ({".": PikepdfImageExtractor()}, ValueError, "name a format"),
    ({"pdf": object()}, TypeError, "ImageExtractor"),
    ({"pdf": PikepdfImageExtractor(), ".PDF": PikepdfImageExtractor()}, ValueError, "twice"),
])
def test_bad_configuration_is_rejected_when_the_coordinator_is_created(extractors, error, message):
    with pytest.raises(error, match=message):
        DocumentImageExtractor(extractors=extractors)
