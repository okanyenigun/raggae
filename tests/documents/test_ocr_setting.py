"""DocumentTextReader(ocr=...) reads image files and scanned PDF pages; what it reads is not described as a picture too."""

import asyncio
from io import BytesIO
from typing import Any, cast

import pytest
from PIL import Image
from pptx import Presentation

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer, LayoutDetection, NativePdfLayoutAnalyzer, VisualLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.text_reader import DocumentTextReader, FindingCode, OcrTextReader, PdfiumTextReader
from raggae.documents.unification import ContentUnifier

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
utils = pytest.importorskip("reportlab.lib.utils")
WORDS = "The boat was charged at night and it lasted for the whole day."

# A picture's colour says what is on it, for the stand-in services below.
SCAN, PHOTO, UNREADABLE = "white", "red", "blue"
WHOLE = (0, 0, 400, 400)


class Recognizer:
    """Stand-in OCR service: reads white pictures, finds nothing on red ones, and fails on blue ones."""

    def __init__(self):
        self.sizes = []

    def recognize(self, image):
        self.sizes.append(image.size)
        red, _, blue = image.convert("RGB").getpixel((image.width // 2, image.height // 2))
        if red > 200 and blue > 200:
            return f"Scanned words {len(self.sizes)}"
        if red > 200:
            return ""
        raise RuntimeError("no answer")

    async def recognize_async(self, image):
        return self.recognize(image)


class Captioner:
    """Stand-in captioner: counts the pictures it describes."""

    def __init__(self):
        self.count = 0

    def describe_image(self, image, *, caption=None):
        self.count += 1
        return "A description."

    async def describe_image_async(self, image, *, caption=None):
        return self.describe_image(image)

    def describe_table(self, table):
        return "A table."

    async def describe_table_async(self, table):
        return "A table."

    def describe_columns(self, summary):
        return "A table.", {}

    async def describe_columns_async(self, summary):
        return "A table.", {}


def picture(color):
    return utils.ImageReader(Image.new("RGB", (200, 200), color))


def pdf(*pages):
    """Pages of 400 x 400 points: a text at the top or None, then pictures as (colour, (left, bottom, width, height))."""
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(400, 400))
    for text, *pictures in pages:
        for color, (left, bottom, width, height) in pictures:
            page.drawImage(picture(color), left, bottom, width, height)
        if text:
            page.setFont("Helvetica", 10)
            page.drawString(40, 360, text)
        page.showPage()
    page.save()
    return output.getvalue()


def saved(path, data):
    path.write_bytes(data)
    return path


def run(path, *, asynchronous=False, service=None, **stages):
    """The pipeline's result with the ``ocr`` setting, the OCR service, and how many pictures were described."""
    service, captioner = service or Recognizer(), Captioner()
    stages.setdefault("text_reader", DocumentTextReader(ocr=OcrTextReader(service=service)))
    pipeline = DocumentPipeline(unifier=ContentUnifier(captioner), **stages)
    result = asyncio.run(pipeline.run_async(path)) if asynchronous else pipeline.run(path)
    return result, service, captioner.count


def items(result):
    return [(item.kind, item.content.page_index) for item in result.sequence.items]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_each_scanned_page_is_read_once_and_not_described(tmp_path, asynchronous):
    path = saved(tmp_path / "scan.pdf", pdf((None, (SCAN, WHOLE)), (None, (SCAN, (10, 10, 380, 380)))))
    result, service, described = run(path, asynchronous=asynchronous)
    assert result.text.reader == "text_reader_ocr" and result.text.outcome == "success" and not result.text.findings
    assert [(b.text, b.page_index, b.method) for b in result.text.blocks] == [
        ("Scanned words 1", 0, "ocr"), ("Scanned words 2", 1, "ocr"),
    ]
    # The whole page is read, not only its picture; its block has the picture's region.
    assert len(set(service.sizes)) == 1 and len(service.sizes) == 2
    assert [b.region_id for b in result.text.blocks] == [region.id for region in result.layout.layout.regions]
    assert described == 0 and items(result) == [("text", 0), ("text", 1)]
    # Image extraction's own result keeps what it extracted.
    assert len(result.images.images) == 2
    assert "Scanned words 1" in result.contents[0].text and "asset" not in result.contents[0].text


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_file_with_stored_and_scanned_pages(tmp_path, asynchronous):
    small = (150, 100, 100, 100)
    path = saved(
        tmp_path / "mixed.pdf",
        pdf((WORDS, (PHOTO, small)), (None, (SCAN, WHOLE)), (WORDS,), (None, (PHOTO, WHOLE)), (None, (SCAN, small))),
    )
    result, service, described = run(path, asynchronous=asynchronous)
    assert [(b.page_index, b.method) for b in result.text.blocks] == [(0, "native"), (1, "ocr"), (2, "native")]
    # Only the pages under one large picture are sent to the service: the scan, and the photo.
    assert len(service.sizes) == 2
    assert result.text.reader == "text_reader_document" and result.text.outcome == "success"
    assert [(f.code, f.page_index) for f in result.text.findings] == [(FindingCode.EMPTY, 3)]
    # The photo, and the small pictures, are still described.
    assert described == 3
    assert items(result) == [("text", 0), ("image", 0), ("text", 1), ("text", 2), ("image", 3), ("image", 4)]


def test_a_page_the_service_fails_on_is_still_described(tmp_path):
    path = saved(tmp_path / "scan.pdf", pdf((None, (UNREADABLE, WHOLE)), (None, (SCAN, WHOLE))))
    result, _, described = run(path)
    assert result.text.outcome == "partial"
    assert [(f.code, f.page_index) for f in result.text.findings] == [(FindingCode.OCR_FAILED, 0)]
    assert described == 1 and items(result) == [("image", 0), ("text", 1)]


def test_a_scan_in_several_layers_is_read_once(tmp_path):
    path = saved(tmp_path / "layers.pdf", pdf((None, (PHOTO, WHOLE), (SCAN, (20, 20, 360, 360)))))
    result, service, described = run(path)
    assert len(service.sizes) == 1 and [b.text for b in result.text.blocks] == ["Scanned words 1"]
    assert described == 0 and items(result) == [("text", 0)]


def test_a_scan_with_stored_text_is_read_without_ocr(tmp_path):
    path = saved(tmp_path / "searchable.pdf", pdf((WORDS, (SCAN, WHOLE))))
    result, service, _ = run(path)
    assert not service.sizes and [b.method for b in result.text.blocks] == ["native"]


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("color, kind, count", [(SCAN, "text", 0), (PHOTO, "image", 1), (UNREADABLE, "image", 1)])
def test_an_image_file_is_read_or_described(tmp_path, color, kind, count, asynchronous):
    path = tmp_path / "picture.png"
    Image.new("RGB", (80, 60), color).save(path)
    result, service, described = run(path, asynchronous=asynchronous)
    assert service.sizes == [(80, 60)]
    assert described == count and items(result) == [(kind, 0)]


def test_each_frame_of_an_image_file_is_read_or_described(tmp_path):
    path = tmp_path / "pages.tiff"
    frames = [Image.new("RGB", (80, 60), color) for color in (SCAN, PHOTO, SCAN)]
    frames[0].save(path, save_all=True, append_images=frames[1:])
    result, _, described = run(path)
    assert described == 1 and items(result) == [("text", 0), ("image", 1), ("text", 2)]


class Detector:
    """Stand-in layout model: the regions it is given, as parts of the image."""

    def __init__(self, *regions):
        self.regions = regions

    def detect(self, image):
        return tuple(
            LayoutDetection(kind=kind, bbox=(0, top * image.height, image.width, bottom * image.height))
            for kind, top, bottom in self.regions
        )

    async def detect_async(self, image):
        return self.detect(image)


@pytest.mark.parametrize(
    "regions, sizes, expected",
    [
        ([("image", 0, 1)], [(80, 60)], [("text", 0)]),
        # The model found the text's own region: only that is read, and the picture beside it is described.
        ([("text", 0, 0.5), ("image", 0.5, 1)], [(80, 30)], [("text", 0), ("image", 0)]),
    ],
)
def test_an_image_file_with_a_layout_model(tmp_path, regions, sizes, expected):
    path = tmp_path / "picture.png"
    Image.new("RGB", (80, 60), SCAN).save(path)
    analyzer = DocumentLayoutAnalyzer(analyzers={"image": VisualLayoutAnalyzer(service=Detector(*regions))})
    result, service, _ = run(path, layout_analyzer=analyzer)
    assert service.sizes == sizes and items(result) == expected


@pytest.mark.parametrize("asynchronous", [False, True])
def test_without_a_layout_only_a_pdf_without_any_text_is_read_by_ocr(tmp_path, asynchronous):
    scan = saved(tmp_path / "scan.pdf", pdf((None, (SCAN, WHOLE)), (None, (PHOTO, WHOLE))))
    result, _, described = run(scan, asynchronous=asynchronous, layout_analyzer=False)
    assert [(b.text, b.region_id) for b in result.text.blocks] == [("Scanned words 1", None)]
    assert described == 1 and items(result) == [("text", 0), ("image", 1)]
    mixed = saved(tmp_path / "mixed.pdf", pdf((WORDS,), (None, (SCAN, WHOLE))))
    result, service, described = run(mixed, asynchronous=asynchronous, layout_analyzer=False)
    assert not service.sizes and described == 1


def test_a_slide_under_one_picture_is_not_a_scanned_page(tmp_path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    image = tmp_path / "picture.png"
    Image.new("RGB", (80, 60), SCAN).save(image)
    slide.shapes.add_picture(str(image), 0, 0, presentation.slide_width, presentation.slide_height)
    path = tmp_path / "slides.pptx"
    presentation.save(str(path))
    result, service, described = run(path)
    assert result.text.reader == "text_reader_pptx" and result.text.outcome == "success"
    assert not service.sizes and described == 1 and items(result) == [("image", 0)]


def test_the_reader_alone_gives_the_same_with_and_without_async():
    data = pdf((WORDS,), (None, (SCAN, WHOLE)))
    layout = NativePdfLayoutAnalyzer().analyze(data)
    readers = [DocumentTextReader(ocr=OcrTextReader(service=Recognizer())) for _ in range(2)]
    result = readers[0].read(data, source_format="pdf", layout=layout)
    assert [b.method for b in result.blocks] == ["native", "ocr"]
    assert asyncio.run(readers[1].read_async(data, source_format="pdf", layout=layout)) == result


def test_readers_go_before_ocr(tmp_path):
    path = tmp_path / "picture.png"
    Image.new("RGB", (80, 60), SCAN).save(path)
    first, second = Recognizer(), Recognizer()
    reader = DocumentTextReader(readers={"image": OcrTextReader(service=first)}, ocr=OcrTextReader(service=second))
    assert reader.read(path).blocks and first.sizes and not second.sizes
    data = pdf((WORDS,), (None, (SCAN, WHOLE)))
    layout = NativePdfLayoutAnalyzer().analyze(data)
    reader = DocumentTextReader(readers={"pdf": PdfiumTextReader()}, ocr=OcrTextReader(service=second))
    assert [b.method for b in reader.read(data, source_format="pdf", layout=layout).blocks] == ["native", "ocr"]


def test_without_the_setting_nothing_changes(tmp_path):
    scan = saved(tmp_path / "scan.pdf", pdf((None, (SCAN, WHOLE))))
    result, _, described = run(scan, text_reader=DocumentTextReader())
    assert not result.text.blocks and described == 1 and items(result) == [("image", 0)]
    # A reader given for images reads the text, and the picture is described as well.
    path = tmp_path / "picture.png"
    Image.new("RGB", (80, 60), SCAN).save(path)
    reader = DocumentTextReader(readers={"image": OcrTextReader(service=Recognizer())})
    result, _, described = run(path, text_reader=reader)
    assert described == 1 and items(result) == [("text", 0), ("image", 0)]


def test_ocr_is_a_reader_not_a_service():
    with pytest.raises(TypeError, match=r"OcrTextReader\(service=...\)"):
        DocumentTextReader(ocr=cast(Any, Recognizer()))
    assert DocumentTextReader().ocr is None
