"""Workers and the coordinator take a path or bytes, and only their own keywords."""

from io import BytesIO

import pikepdf
import pytest

from raggae.documents.normalization import (
    CsvFormulaSanitizer,
    DocumentNormalizer,
    DocumentToHtmlConverter,
    HtmlActiveContentSanitizer,
    HtmlMetadataSanitizer,
    ImageMetadataSanitizer,
    LibreOfficeToPdfConverter,
    OoxmlActiveContentSanitizer,
    OoxmlMetadataSanitizer,
    PdfActiveContentSanitizer,
    PdfDecryptionNormalizer,
    PdfMetadataSanitizer,
    PillowImageOrientationNormalizer,
    PillowImageToPdfConverter,
    SharedInputOutputHandler,
    StrictTextEncodingNormalizer,
)
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.normalization.format_conversion import pandoc

from .test_coordinator import RecordingWorker
from .test_image_orientation import encoded as encoded_image
from .test_ooxml_active_content import package, parts
from .test_pdf_active_content import add_all_features, encoded_pdf


WORKERS = (
    StrictTextEncodingNormalizer,
    PillowImageOrientationNormalizer,
    PdfDecryptionNormalizer,
    PdfActiveContentSanitizer,
    OoxmlActiveContentSanitizer,
    HtmlActiveContentSanitizer,
    CsvFormulaSanitizer,
    PdfMetadataSanitizer,
    OoxmlMetadataSanitizer,
    HtmlMetadataSanitizer,
    ImageMetadataSanitizer,
    PillowImageToPdfConverter,
    DocumentToHtmlConverter,
    LibreOfficeToPdfConverter,
)

CASES = (
    (StrictTextEncodingNormalizer, lambda: b"caf\xe9", {"declared_encoding": "cp1252"}),
    (PillowImageOrientationNormalizer, encoded_image, {}),
    (PdfDecryptionNormalizer, lambda: encoded_pdf(encrypted="open-me"), {"password": "open-me"}),   # ggignore: synthetic PDF fixture password.
    (PdfActiveContentSanitizer, lambda: encoded_pdf(add_all_features), {}),
    (OoxmlActiveContentSanitizer, lambda: package(parts(active=True)), {}),
    (HtmlActiveContentSanitizer, lambda: b"<script>example</script><p>keep</p>", {}),
    (CsvFormulaSanitizer, lambda: b"value\n=1+1\n", {}),
    (PdfMetadataSanitizer, encoded_pdf, {}),
    (OoxmlMetadataSanitizer, lambda: package(parts()), {}),
    (HtmlMetadataSanitizer, lambda: b'<meta name="author" content="Alice"><p>keep</p>', {}),
    (ImageMetadataSanitizer, lambda: encoded_image(orientation=1), {}),
    (PillowImageToPdfConverter, lambda: encoded_image(orientation=1), {}),
    (DocumentToHtmlConverter, lambda: b"opaque native-converter input", {}),
    (LibreOfficeToPdfConverter, lambda: b"opaque native-converter input", {}),
)
PDF_OUTPUT = (PdfDecryptionNormalizer, PdfActiveContentSanitizer, PdfMetadataSanitizer, PillowImageToPdfConverter)


def same_pdf_pages(first, second):
    """Separate saves may differ in identifiers or timestamps: compare page contents instead."""
    with pikepdf.Pdf.open(BytesIO(first)) as first_pdf, pikepdf.Pdf.open(BytesIO(second)) as second_pdf:
        assert not first_pdf.is_encrypted and not second_pdf.is_encrypted
        assert len(first_pdf.pages) == len(second_pdf.pages)
        for first_page, second_page in zip(first_pdf.pages, second_pdf.pages):
            assert list(first_page.MediaBox) == list(second_page.MediaBox)
            assert first_page.Contents.read_bytes() == second_page.Contents.read_bytes()
            first_images, second_images = first_page.get_images(), second_page.get_images()
            assert set(first_images) == set(second_images)
            for name in first_images:
                assert first_images[name].read_raw_bytes() == second_images[name].read_raw_bytes()


@pytest.mark.parametrize("worker_type,source_factory,settings", CASES, ids=[case[0].__name__ for case in CASES])
@pytest.mark.parametrize("disk", [False, True])
def test_every_worker_gives_the_same_result_from_a_path_or_bytes(
    worker_type, source_factory, settings, disk, fake_native_tools, tmp_path
):
    original = source_factory()
    original_path = tmp_path / "original.bin"
    original_path.write_bytes(original)
    worker = worker_type()
    from_bytes = worker.normalize(original, output_path=tmp_path / "from-bytes.bin" if disk else None, **settings)
    from_path = worker.normalize(original_path, output_path=tmp_path / "from-path.bin" if disk else None, **settings)

    assert from_bytes.outcome == from_path.outcome == "changed"
    assert from_bytes.report == from_path.report
    assert from_path.path == (tmp_path / "from-path.bin" if disk else None)
    assert (from_path.data is None) == disk
    if worker_type in PDF_OUTPUT:
        same_pdf_pages(from_bytes.read_bytes(), from_path.read_bytes())
    else:
        assert from_bytes.read_bytes() == from_path.read_bytes()
    assert original_path.read_bytes() == original
    assert not list(tmp_path.glob(".raggae-*.part"))
    if worker_type in (DocumentToHtmlConverter, LibreOfficeToPdfConverter):
        assert len(fake_native_tools) == 2


@pytest.mark.parametrize("worker_type", WORKERS)
@pytest.mark.parametrize("source", [Artifact(data=b"text"), {}, None])
def test_every_worker_rejects_an_artifact_or_another_type_before_io(worker_type, source, monkeypatch):
    def forbidden_io(*args, **kwargs):
        pytest.fail("a wrong source must be rejected before I/O")

    monkeypatch.setattr(SharedInputOutputHandler, "_open_source", forbidden_io)
    with pytest.raises(TypeError, match="source must be a path"):
        worker_type().normalize(source)


@pytest.mark.parametrize("worker_type", WORKERS)
def test_every_worker_rejects_keywords_it_does_not_take(worker_type):
    with pytest.raises(TypeError, match="source_format"):
        worker_type().normalize(b"text", source_format="txt")


def test_the_coordinator_rejects_unknown_keywords(monkeypatch):
    def forbidden_io(*args, **kwargs):
        pytest.fail("unknown keywords must be rejected before I/O")

    monkeypatch.setattr(SharedInputOutputHandler, "execute", forbidden_io)
    with pytest.raises(TypeError, match="declared_encodng"):
        DocumentNormalizer().normalize(source=b"text", output_path=None, declared_encodng="cp1252")


@pytest.mark.parametrize("field,value", [("target_encoding", "UTF8"), ("source_format", ""), ("source_format", 123), ("password", 123)])
def test_the_coordinator_checks_its_arguments_before_io(field, value, monkeypatch):
    def forbidden_io(*args, **kwargs):
        pytest.fail("invalid configuration must be rejected before I/O")

    monkeypatch.setattr(SharedInputOutputHandler, "execute", forbidden_io)
    with pytest.raises((TypeError, ValueError), match=field):
        DocumentNormalizer().normalize(source=b"text", output_path=None, **{field: value})


@pytest.mark.parametrize("disk", [False, True])
def test_automatic_coordinator_gives_the_same_result_from_a_path_or_bytes(disk, tmp_path):
    original = '<meta name="author" content="Alice"><script>example</script><p>Café</p>'.encode("cp1252")
    path = tmp_path / "original.html"
    path.write_bytes(original)
    normalizer = DocumentNormalizer()
    from_path = normalizer.normalize(
        path, declared_encoding="cp1252", output_path=tmp_path / "from-path.html" if disk else None,
    )
    from_bytes = normalizer.normalize(
        original, source_format="html", declared_encoding="cp1252",
        output_path=tmp_path / "from-bytes.html" if disk else None,
    )
    assert from_path.report == from_bytes.report
    assert from_path.outcome == "changed"
    assert len(from_path.report.steps) == 3
    assert from_path.read_bytes() == from_bytes.read_bytes() == "<p>Café</p>".encode("utf-8")
    assert path.read_bytes() == original


def test_automatic_coordinator_opens_an_encrypted_pdf_in_memory():
    original = encoded_pdf(add_all_features, encrypted="open-me")
    result = DocumentNormalizer().normalize(
        original, source_format="pdf", password="open-me",  # ggignore: synthetic PDF fixture password.
    )
    assert result.outcome == "changed"
    assert [step.report.outcome for step in result.report.steps] == ["changed"] * 3
    with pikepdf.Pdf.open(BytesIO(result.read_bytes())) as actual:
        assert not actual.is_encrypted
        assert "/OpenAction" not in actual.Root
        assert "/Info" not in actual.trailer
        assert len(actual.pages) == 2


def test_custom_workers_get_the_plain_document_and_no_settings_they_do_not_name(tmp_path):
    first = RecordingWorker("first", suffix=b"!")
    last = RecordingWorker("last", "no_change")
    destination = tmp_path / "final.bin"
    result = DocumentNormalizer(workers=(first, last)).normalize(
        b"original", password="secret", output_path=destination,  # ggignore: synthetic fixture password.
        declared_encoding="cp1252", target_encoding="utf-16", source_format="custom",
    )
    assert result.outcome == "changed"
    assert destination.read_bytes() == b"original!"
    assert len(result.report.steps) == 2
    for worker in (first, last):
        call = worker.calls[0]
        # No destination of their own, and none of the settings they do not name.
        assert call.output_path is None and call.options == {}
    assert first.calls[0].source == b"original"
    assert last.calls[0].source is first.results[0].data


def test_empty_explicit_coordinator_accepts_keywords_without_format():
    source = b"original"
    result = DocumentNormalizer(workers=()).normalize(source)
    assert result.outcome == "no_change"
    assert result.data is source
    assert result.report.steps == ()


@pytest.mark.parametrize("worker_type", [DocumentToHtmlConverter, LibreOfficeToPdfConverter])
def test_native_converter_without_its_tool_fails_without_output(worker_type, monkeypatch, tmp_path):
    monkeypatch.setattr(pandoc.shutil, "which", lambda name: None)
    result = worker_type().normalize(b"input", output_path=tmp_path / "output")
    assert result.outcome == "failed"
    assert result.data is result.path is None
    assert not list(tmp_path.iterdir())
