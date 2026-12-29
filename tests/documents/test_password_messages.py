"""Every PDF worker says whether a password is missing or wrong, in its code and in its message."""

from io import BytesIO

import pikepdf
import pytest

from raggae.documents.image_extractor import (
    PdfiumImageExtractor, PikepdfImageExtractor, PyMuPdfImageExtractor, PypdfImageExtractor,
)
from raggae.documents.layout_analysis import NativePdfLayoutAnalyzer
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.table_extractor import PdfplumberTableExtractor
from raggae.documents.text_reader import (
    MarkItDownPdfTextReader, PdfiumTextReader, PdfminerTextReader, PdfplumberTextReader, PyMuPdf4LlmTextReader,
    PyMuPdfTextReader, PypdfTextReader,
)

RUNS = [
    *((worker().read, worker.__name__) for worker in (
        MarkItDownPdfTextReader, PdfiumTextReader, PdfminerTextReader, PdfplumberTextReader, PyMuPdf4LlmTextReader,
        PyMuPdfTextReader, PypdfTextReader,
    )),
    *((worker().extract, worker.__name__) for worker in (
        PdfiumImageExtractor, PikepdfImageExtractor, PyMuPdfImageExtractor, PypdfImageExtractor, PdfplumberTableExtractor,
    )),
    (NativePdfLayoutAnalyzer().analyze, "NativePdfLayoutAnalyzer"),
]


# Workers whose library is an extra of its own; without it, their cases are skipped.
OPTIONAL = {
    "MarkItDownPdfTextReader": "markitdown", "PyMuPdf4LlmTextReader": "pymupdf4llm",
    "PyMuPdfTextReader": "pymupdf", "PyMuPdfImageExtractor": "pymupdf",
}


@pytest.fixture(scope="module")
def locked():
    with pikepdf.Pdf.new() as document, BytesIO() as output:
        document.add_blank_page(page_size=(72, 72))
        document.save(output, encryption=pikepdf.Encryption(owner="owner", user="open-me"))  # ggignore: synthetic fixture password.
        return output.getvalue()


@pytest.mark.parametrize("run,name", RUNS, ids=[name for _, name in RUNS])
@pytest.mark.parametrize("password,code,message", [
    (None, "password_required", "PDF is encrypted; a password is required."),
    ("wrong", "invalid_password", "PDF could not be opened with the supplied password."),
])
def test_the_message_matches_the_code(run, name, locked, password, code, message):
    if name in OPTIONAL:
        pytest.importorskip(OPTIONAL[name])
    result = run(Artifact(data=locked, password=password))
    (finding,) = result.findings
    assert result.outcome == "failed"
    assert (str(getattr(finding.code, "value", finding.code)).split(".")[-1], finding.message) == (code, message)
