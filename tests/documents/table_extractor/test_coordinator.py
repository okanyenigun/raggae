"""DocumentTableExtractor extracts each format's tables with its default extractor, or the one named."""

from io import BytesIO
from typing import Any, cast

import docx
import openpyxl
import pptx
import pytest
from openpyxl.worksheet.table import Table
from pptx.util import Inches

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.table_extractor import (
    DocumentTableExtractor, Img2TableExtractor, TableExtractResult, TableFindingCode, PdfplumberTableExtractor,
)
from tests.documents.table_extractor.conftest import RULED, make_pdf
from tests.documents.table_extractor.test_img2table import Counter, page_image


def saved(document):
    with BytesIO() as output:
        document.save(output)
        return output.getvalue()


def word():
    document = docx.Document()
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Part", "Replaced"
    table.cell(1, 0).text, table.cell(1, 1).text = "Cable", "1"
    return saved(document)


def slides():
    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    table = slide.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(4), Inches(1)).table
    table.cell(0, 0).text, table.cell(1, 0).text = "Part", "Cable"
    return saved(presentation)


def workbook():
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Part", "Replaced"])
    sheet.append(["Cable", 1])
    sheet.add_table(Table(displayName="Parts", ref="A1:B2"))
    return saved(book)


SAMPLES = {
    "docx": (word, "table_extractor_docx"),
    "pptx": (slides, "table_extractor_pptx"),
    "xlsx": (workbook, "table_extractor_xlsx"),
    "html": (lambda: b"<table><tr><th>Part</th></tr><tr><td>Cable</td></tr></table>", "table_extractor_html"),
    "md": (lambda: b"| Part | Replaced |\n| --- | --- |\n| Cable | 1 |\n", "table_extractor_markdown"),
    "csv": (lambda: b"part,replaced\ncable,1\n", "table_extractor_csv"),
}


class Recorder:
    """A stand-in extractor: records what it was given and extracts nothing."""

    name = "table_extractor_recorder"

    def __init__(self):
        self.calls = []

    def extract(self, source, *, layout=None, region_ids=None):
        self.calls.append((source, layout))
        return TableExtractResult(extractor=self.name, outcome="success")

    async def extract_async(self, source, *, layout=None, region_ids=None):
        return self.extract(source, layout=layout, region_ids=region_ids)


@pytest.mark.parametrize("format_", SAMPLES)
def test_each_format_is_extracted_by_its_default_extractor(tmp_path, format_):
    sample, extractor = SAMPLES[format_]
    path = tmp_path / f"sample.{format_}"
    path.write_bytes(sample())
    result = DocumentTableExtractor().extract(path)
    assert result.extractor == extractor and result.outcome == "success" and len(result.tables) == 1


def test_a_pdf_is_extracted_by_pdfplumber():
    result = DocumentTableExtractor().extract(make_pdf(RULED), source_format="pdf")
    assert result.extractor == "table_extractor_pdfplumber" and len(result.tables) == 1


def test_source_format_wins_over_the_extension_and_is_normalized(tmp_path):
    path = tmp_path / "parts.txt"
    path.write_bytes(b"part,replaced\ncable,1\n")
    assert DocumentTableExtractor().extract(path, source_format=".CSV").extractor == "table_extractor_csv"
    assert DocumentTableExtractor().extract(Artifact(data=path.read_bytes()), source_format="csv").tables


@pytest.mark.parametrize("source", [b"bytes", "no-extension"])
def test_bytes_and_paths_without_an_extension_need_a_source_format(tmp_path, source):
    if isinstance(source, str):
        source = tmp_path / source
    with pytest.raises(ValueError, match="source_format"):
        DocumentTableExtractor().extract(source)
    with pytest.raises(TypeError, match="source_format"):
        DocumentTableExtractor().extract(b"bytes", source_format=cast(Any, 7))


def test_a_named_extractor_replaces_only_its_format():
    recorder = Recorder()
    coordinator = DocumentTableExtractor(extractors={".PDF": recorder})
    assert coordinator.extract(make_pdf(RULED), source_format="pdf").extractor == "table_extractor_recorder"
    assert len(recorder.calls) == 1
    assert coordinator.extract(b"part\ncable\n", source_format="csv").extractor == "table_extractor_csv"


def test_extractors_can_add_a_format():
    recorder = Recorder()
    result = DocumentTableExtractor(extractors={"ods": recorder}).extract(b"PK", source_format="ods")
    assert result.extractor == "table_extractor_recorder" and len(recorder.calls) == 1


def test_the_layout_reaches_the_extractor_and_is_read_by_region():
    source = make_pdf(RULED)
    layout = DocumentLayoutAnalyzer().analyze(source, source_format="pdf").layout
    recorder = Recorder()
    DocumentTableExtractor(extractors={"pdf": recorder}).extract(source, source_format="pdf", layout=layout)
    assert recorder.calls[0][1] is layout
    result = DocumentTableExtractor().extract(source, source_format="pdf", layout=layout)
    assert result.tables and all(table.region_id is not None for table in result.tables)


def test_an_extractor_that_cannot_extract_by_region_uses_the_whole_document():
    layout = DocumentLayoutAnalyzer().analyze(make_pdf(RULED), source_format="pdf").layout
    result = DocumentTableExtractor().extract(b"part\ncable\n", source_format="csv", layout=layout)
    assert result.outcome == "success" and len(result.tables) == 1
    assert [finding.code for finding in result.findings] == [TableFindingCode.LAYOUT_NOT_USED]


def test_an_image_needs_an_extractor_with_an_ocr_service():
    image = page_image(RULED)
    without = DocumentTableExtractor().extract(image, source_format="png")
    assert without.extractor == "table_extractor_document" and without.outcome == "not_applicable"
    assert [finding.code for finding in without.findings] == [TableFindingCode.NOT_APPLICABLE]
    pytest.importorskip("img2table", reason="Install raggae[table-ocr]")
    service = Counter()
    with_service = DocumentTableExtractor(extractors={"image": Img2TableExtractor(service=service)}).extract(image, source_format="png")
    assert with_service.extractor == "table_extractor_img2table" and with_service.tables and service.calls


@pytest.mark.parametrize("format_", ["png", "jpg", "jpeg", "tif", "tiff", "webp", "bmp", "gif"])
def test_the_image_key_covers_every_image_format_and_a_named_format_goes_first(format_):
    every, png = Recorder(), Recorder()
    DocumentTableExtractor(extractors={"image": every, "png": png}).extract(b"image", source_format=format_)
    assert bool(png.calls) is (format_ == "png") and bool(every.calls) is (format_ != "png")


@pytest.mark.parametrize("format_", ["txt", "json", "jsonl", "rtf"])
def test_a_format_without_an_extractor_is_not_applicable(format_):
    result = DocumentTableExtractor().extract(b"plain", source_format=format_)
    assert result.extractor == "table_extractor_document" and result.outcome == "not_applicable"
    assert [finding.code for finding in result.findings] == [TableFindingCode.NOT_APPLICABLE]


@pytest.mark.parametrize("options,error,message", [
    ({"extractors": [("pdf", PdfplumberTableExtractor())]}, TypeError, "map formats"),
    ({"extractors": {"": PdfplumberTableExtractor()}}, ValueError, "name a format"),
    ({"extractors": {".": PdfplumberTableExtractor()}}, ValueError, "name a format"),
    ({"extractors": {"pdf": object()}}, TypeError, "TableExtractor"),
    ({"extractors": {"pdf": PdfplumberTableExtractor(), ".PDF": PdfplumberTableExtractor()}}, ValueError, "twice"),
    ({"extractors": {"jpg": PdfplumberTableExtractor(), "jpeg": PdfplumberTableExtractor()}}, ValueError, "twice"),
])
def test_bad_configuration_is_rejected_when_the_coordinator_is_created(options, error, message):
    with pytest.raises(error, match=message):
        DocumentTableExtractor(**options)
