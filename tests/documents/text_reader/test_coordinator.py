"""DocumentTextReader reads each format with its default reader, or with the one named in readers."""

from io import BytesIO
from typing import Any, cast

import docx
import openpyxl
import pptx
import pytest
from PIL import Image
from pptx.util import Inches

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.text_reader import CsvTextReader, DocumentTextReader, FindingCode, OcrTextReader, PdfiumTextReader, TextReadResult


def saved(document):
    with BytesIO() as output:
        document.save(output)
        return output.getvalue()


def word():
    document = docx.Document()
    document.add_paragraph("The lamp was installed in March.")
    return saved(document)


def slides():
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "The lamp"
    return saved(presentation)


def workbook():
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Part", "Replaced"])
    sheet.append(["Cable", 1])
    return saved(book)


SAMPLES = {
    "docx": (word, "text_reader_docx"),
    "pptx": (slides, "text_reader_pptx"),
    "xlsx": (workbook, "text_reader_xlsx"),
    "html": (lambda: b"<html><body><p>The lamp.</p></body></html>", "text_reader_html"),
    "md": (lambda: b"# Report\n\nThe lamp.\n", "text_reader_raw_markdown"),
    "json": (lambda: b'{"part": "cable"}', "text_reader_whole_json"),
    "jsonl": (lambda: b'{"part": "cable"}\n', "text_reader_jsonl"),
    "txt": (lambda: b"The lamp.\n", "text_reader_plain"),
}


class Recorder:
    """A stand-in reader: records what it was given and reads nothing."""

    name = "text_reader_recorder"

    def __init__(self):
        self.calls = []

    def read(self, source, *, layout=None, region_ids=None):
        self.calls.append((source, layout))
        return TextReadResult(reader=self.name, outcome="success")

    async def read_async(self, source, *, layout=None, region_ids=None):
        return self.read(source, layout=layout, region_ids=region_ids)


class Recognizer:
    """A stand-in OCR service that recognizes the same words on every image."""

    async def recognize_async(self, image):
        return self.recognize(image)

    def recognize(self, image):
        return "Hello image"


def png(path):
    Image.new("RGB", (40, 20), "white").save(path)
    return path


@pytest.mark.parametrize("format_", SAMPLES)
def test_each_format_is_read_by_its_default_reader(tmp_path, format_):
    sample, reader = SAMPLES[format_]
    path = tmp_path / f"sample.{format_}"
    path.write_bytes(sample())
    result = DocumentTextReader().read(path)
    assert result.reader == reader and result.outcome == "success" and result.blocks


def test_a_csv_is_left_to_the_table_extractor_unless_a_reader_is_given():
    data = b"part,replaced\ncable,1\n"
    result = DocumentTextReader().read(data, source_format="csv")
    assert result.outcome == "not_applicable" and "readers={'csv': CsvTextReader()}" in result.findings[0].message
    given = DocumentTextReader(readers={"csv": CsvTextReader()}).read(data, source_format="csv")
    assert [block.text for block in given.blocks] == ["part: cable\nreplaced: 1"]


def test_a_pdf_is_read_by_pdfplumber(make_reader_pdf):
    result = DocumentTextReader().read(make_reader_pdf(), source_format="pdf")
    assert result.reader == "text_reader_pdfplumber"
    assert [block.text for block in result.blocks] == ["Hello reader"]


def test_source_format_wins_over_the_extension_and_is_normalized(tmp_path):
    path = tmp_path / "note.txt"
    path.write_bytes(b'{"part": "cable"}')
    assert DocumentTextReader().read(path, source_format=".JSON").reader == "text_reader_whole_json"
    assert DocumentTextReader().read(Artifact(data=path.read_bytes()), source_format="json").reader == (
        "text_reader_whole_json"
    )


@pytest.mark.parametrize("source", [b"bytes", "no-extension"])
def test_bytes_and_paths_without_an_extension_need_a_source_format(tmp_path, source):
    if isinstance(source, str):
        source = tmp_path / source
    with pytest.raises(ValueError, match="source_format"):
        DocumentTextReader().read(source)
    with pytest.raises(TypeError, match="source_format"):
        DocumentTextReader().read(b"bytes", source_format=cast(Any, 7))


def test_a_named_reader_replaces_only_its_format(tmp_path, make_reader_pdf):
    recorder = Recorder()
    coordinator = DocumentTextReader(readers={".PDF": recorder})
    assert coordinator.read(make_reader_pdf(), source_format="pdf").reader == "text_reader_recorder"
    assert len(recorder.calls) == 1
    note = tmp_path / "note.txt"
    note.write_text("The lamp.\n")
    assert coordinator.read(note).reader == "text_reader_plain"


def test_readers_can_add_a_format():
    recorder = Recorder()
    result = DocumentTextReader(readers={"rtf": recorder}).read(b"{\\rtf1}", source_format="rtf")
    assert result.reader == "text_reader_recorder" and len(recorder.calls) == 1


def test_the_layout_reaches_the_reader_and_is_read_by_region(make_reader_pdf):
    source = make_reader_pdf()
    layout = DocumentLayoutAnalyzer().analyze(source, source_format="pdf").layout
    recorder = Recorder()
    DocumentTextReader(readers={"pdf": recorder}).read(source, source_format="pdf", layout=layout)
    assert recorder.calls[0][1] is layout
    result = DocumentTextReader().read(source, source_format="pdf", layout=layout)
    assert result.blocks and all(block.region_id is not None for block in result.blocks)


def test_a_reader_that_cannot_read_by_region_reads_the_whole_document(tmp_path, make_reader_pdf):
    layout = DocumentLayoutAnalyzer().analyze(make_reader_pdf(), source_format="pdf").layout
    path = tmp_path / "report.txt"
    path.write_text("Report\n")
    result = DocumentTextReader().read(path, layout=layout)
    assert result.outcome == "success" and [block.text for block in result.blocks] == ["Report\n"]
    assert [finding.code for finding in result.findings] == [FindingCode.LAYOUT_NOT_USED]


def test_an_image_needs_a_reader_with_an_ocr_service(tmp_path):
    path = png(tmp_path / "photo.png")
    without = DocumentTextReader().read(path)
    assert without.reader == "text_reader_document" and without.outcome == "not_applicable"
    assert [finding.code for finding in without.findings] == [FindingCode.NOT_APPLICABLE]
    with_service = DocumentTextReader(readers={"image": OcrTextReader(service=Recognizer())}).read(path)
    assert with_service.reader == "text_reader_ocr"
    assert [block.text for block in with_service.blocks] == ["Hello image"]


def test_a_named_image_format_goes_before_the_image_key(tmp_path):
    recorder = Recorder()
    result = DocumentTextReader(readers={"png": recorder, "image": OcrTextReader(service=Recognizer())}).read(png(tmp_path / "photo.png"))
    assert result.reader == "text_reader_recorder"


def test_a_format_without_a_reader_is_not_applicable():
    result = DocumentTextReader().read(b"{\\rtf1}", source_format="rtf")
    assert result.reader == "text_reader_document" and result.outcome == "not_applicable"
    assert [finding.code for finding in result.findings] == [FindingCode.NOT_APPLICABLE]


@pytest.mark.parametrize("options,error,message", [
    ({"readers": [("pdf", PdfiumTextReader())]}, TypeError, "map formats"),
    ({"readers": {"": PdfiumTextReader()}}, ValueError, "name a format"),
    ({"readers": {".": PdfiumTextReader()}}, ValueError, "name a format"),
    ({"readers": {"pdf": object()}}, TypeError, "TextReader"),
    ({"readers": {"pdf": PdfiumTextReader(), ".PDF": PdfiumTextReader()}}, ValueError, "twice"),
    ({"readers": {"jpg": PdfiumTextReader(), "jpeg": PdfiumTextReader()}}, ValueError, "twice"),
])
def test_bad_configuration_is_rejected_when_the_coordinator_is_created(options, error, message):
    with pytest.raises(error, match=message):
        DocumentTextReader(**options)
