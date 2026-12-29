"""The normalizer of a pipeline that skips normalization: text becomes plain UTF-8, the rest stays as it is."""

import asyncio
import codecs

import pytest

from raggae.documents.normalization import DocumentNormalizer, Normalizer
from raggae.documents.normalization.coordinators import PassThroughDocumentNormalizer

from .test_image_orientation import encoded as encoded_image
from .test_ooxml_active_content import package, parts
from .test_pdf_active_content import add_all_features, encoded_pdf


@pytest.mark.parametrize("source_format,make", [
    ("pdf", lambda: encoded_pdf(add_all_features)), ("pdf", lambda: encoded_pdf(encrypted="open-me")),
    ("docx", lambda: package(parts(active=True))), ("png", encoded_image),
    ("html", lambda: b"<script>run()</script><p onclick='run()'>Keep</p>"), ("csv", lambda: b"value\n=1+1\n"),
    ("txt", lambda: "Café".encode()), (None, lambda: b"anything"),
])
def test_everything_but_the_text_encoding_stays_as_it_is(source_format, make, tmp_path):
    source = make()
    result = PassThroughDocumentNormalizer().normalize(source, source_format=source_format, password="open-me")  # ggignore: synthetic fixture password.
    assert result.outcome == "no_change"
    assert result.data is source
    path = tmp_path / "upload"
    path.write_bytes(source)
    from_path = PassThroughDocumentNormalizer().normalize(path, source_format=source_format)
    assert from_path.path == path and from_path.report == result.report


@pytest.mark.parametrize("source_format", ["txt", "md", "json", "jsonl", "csv", "html"])
@pytest.mark.parametrize("encoding", ["utf-16", "utf-8-sig"])
def test_text_files_become_plain_utf8(source_format, encoding):
    source = "Café".encode(encoding)
    result = PassThroughDocumentNormalizer().normalize(source, source_format=source_format)
    assert result.outcome == "changed"
    assert result.data == "Café".encode("utf-8") and not result.data.startswith(codecs.BOM_UTF8)
    assert [step.worker for step in result.report.steps] == ["normalization_strict_text_encoding"]
    assert asyncio.run(PassThroughDocumentNormalizer().normalize_async(source, source_format=source_format)) == result


def test_text_in_an_unknown_encoding_fails_unless_it_is_declared():
    source = "Café".encode("cp1252")
    assert PassThroughDocumentNormalizer().normalize(source, source_format="txt").outcome == "failed"
    declared = PassThroughDocumentNormalizer().normalize(source, source_format="txt", declared_encoding="cp1252")
    assert declared.data == "Café".encode("utf-8")


def test_both_normalizers_fit_the_protocol():
    assert isinstance(DocumentNormalizer(), Normalizer)
    assert isinstance(PassThroughDocumentNormalizer(), Normalizer)
    assert not isinstance(object(), Normalizer)
