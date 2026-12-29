"""The inspector of a pipeline that skips validation finds the format, and nothing else."""

import asyncio
import zipfile

import pytest

from raggae.documents.validation import Decision, DocumentInspector, DocumentValidationReport, Inspector
from raggae.documents.validation.coordinators import PassThroughDocumentInspector


@pytest.mark.parametrize("name,content,submitted,expected", [
    ("report.pdf", b"%PDF-1.7\n", None, "pdf"),
    ("upload", b"%PDF-1.7\n", None, "pdf"),
    ("wrong.docx", b"%PDF-1.7\n", None, "pdf"),  # The bytes win over the extension.
    ("notes.md", b"# Title\n", None, "md"),  # Text has no signature: the extension decides.
    ("upload", b"a,b\n1,2\n", "parts.CSV", "csv"),
    ("upload", b"plain words\n", None, "txt"),
    ("photo.jpg", b"\x00\x01", None, "jpeg"),  # Unknown bytes: the extension.
    ("upload", b"\x00\x01", None, None),
    ("tool.exe", b"\x00\x01", None, None),
])
def test_the_report_holds_only_the_format(tmp_path, name, content, submitted, expected):
    path = tmp_path / name
    path.write_bytes(content)
    report = PassThroughDocumentInspector().validate(str(path), submitted_filename=submitted, password="unused")
    facts = {} if expected is None else {"detected_format": expected}
    assert report == DocumentValidationReport(decision=Decision.ACCEPT, facts=facts)
    assert asyncio.run(PassThroughDocumentInspector().validate_async(path, submitted)) == report


def test_an_office_file_not_recognized_from_its_first_bytes_takes_its_extension(tmp_path):
    path = tmp_path / "report.docx"
    with zipfile.ZipFile(path, "w") as package:
        package.writestr("padding.bin", b"x" * 20_000)
        package.writestr("word/document.xml", b"<document/>")
    assert PassThroughDocumentInspector().validate(path).facts["detected_format"] == "docx"


def test_both_inspectors_fit_the_protocol():
    assert isinstance(DocumentInspector(), Inspector)
    assert isinstance(PassThroughDocumentInspector(), Inspector)
    assert not isinstance(object(), Inspector)


def test_the_path_must_be_a_path():
    with pytest.raises(TypeError, match="path must be a Path or str"):
        PassThroughDocumentInspector().validate(b"bytes")  # type: ignore[arg-type]
