"""Every Excel reader's blocks name the worksheet they are on; other formats' blocks name none."""

from io import BytesIO

import pytest
from openpyxl import Workbook

from raggae.documents.layout_analysis import XlsxLayoutAnalyzer
from raggae.documents.text_reader import (
    DocumentTextReader, PandasExcelTextReader, UnstructuredExcelTextReader, XlsxJsonTextReader, XlsxTextReader,
    XlsxXmlTextReader,
)


@pytest.fixture(scope="module")
def workbook():
    """Notes on two sheets, neither of them a table."""
    book = Workbook()
    book.active.title = "March 2026"
    for row in (["Notes"], ["Counted twice."]):
        book.active.append(row)
    april = book.create_sheet("April")
    for row in (["Notes"], ["Not counted."]):
        april.append(row)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


@pytest.mark.parametrize("reader", [
    XlsxTextReader, XlsxJsonTextReader, XlsxXmlTextReader, PandasExcelTextReader, UnstructuredExcelTextReader,
])
def test_blocks_name_their_sheet(reader, workbook):
    if reader is UnstructuredExcelTextReader:
        pytest.importorskip("unstructured", reason="Install raggae[text-unstructured]")
    blocks = reader().read(workbook).blocks
    assert {(block.page_index, block.sheet_name) for block in blocks} == {(0, "March 2026"), (1, "April")}


@pytest.mark.parametrize("reader", [XlsxTextReader, XlsxJsonTextReader, XlsxXmlTextReader])
def test_blocks_read_by_region_name_their_sheet(reader, workbook):
    blocks = reader().read(workbook, layout=XlsxLayoutAnalyzer().analyze(workbook)).blocks
    assert {block.sheet_name for block in blocks} == {"March 2026", "April"}


def test_a_document_that_is_not_a_workbook_names_no_sheet():
    (block,) = DocumentTextReader().read(b"The lamp.", source_format="txt").blocks
    assert block.sheet_name is None
