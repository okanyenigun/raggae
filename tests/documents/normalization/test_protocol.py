"""One structural interface, with precise reports on concrete workers."""

from pathlib import Path
from typing import get_args, get_origin, get_protocol_members, get_type_hints

import pytest

from raggae.documents import normalization
from raggae.documents.normalization import (
    CsvFormulaReport,
    CsvFormulaSanitizer,
    DocumentToHtmlReport,
    HtmlActiveContentReport,
    HtmlActiveContentSanitizer,
    HtmlMetadataReport,
    HtmlMetadataSanitizer,
    ImageMetadataReport,
    ImageMetadataSanitizer,
    ImageOrientationReport,
    ImageToPdfReport,
    LibreOfficeToPdfConverter,
    NormalizationResult,
    NormalizationWorker,
    OfficeToPdfReport,
    OoxmlActiveContentReport,
    OoxmlActiveContentSanitizer,
    OoxmlMetadataReport,
    OoxmlMetadataSanitizer,
    DocumentToHtmlConverter,
    PdfAccessReport,
    PdfActiveContentReport,
    PdfActiveContentSanitizer,
    PdfMetadataReport,
    PdfMetadataSanitizer,
    PdfDecryptionNormalizer,
    PillowImageOrientationNormalizer,
    PillowImageToPdfConverter,
    StrictTextEncodingNormalizer,
    TextEncodingReport,
)
from raggae.documents.normalization.base import NormalizationWorker as BaseWorker
from raggae.documents.normalization.models import NormalizationSource


@pytest.mark.parametrize("worker_type,report_type", [
    (StrictTextEncodingNormalizer, TextEncodingReport),
    (PillowImageOrientationNormalizer, ImageOrientationReport),
    (PdfDecryptionNormalizer, PdfAccessReport),
    (PdfActiveContentSanitizer, PdfActiveContentReport),
    (OoxmlActiveContentSanitizer, OoxmlActiveContentReport),
    (HtmlActiveContentSanitizer, HtmlActiveContentReport),
    (CsvFormulaSanitizer, CsvFormulaReport),
    (PdfMetadataSanitizer, PdfMetadataReport),
    (OoxmlMetadataSanitizer, OoxmlMetadataReport),
    (HtmlMetadataSanitizer, HtmlMetadataReport),
    (ImageMetadataSanitizer, ImageMetadataReport),
    (PillowImageToPdfConverter, ImageToPdfReport),
    (DocumentToHtmlConverter, DocumentToHtmlReport),
    (LibreOfficeToPdfConverter, OfficeToPdfReport),
])
def test_every_worker_matches_shared_protocol_and_keeps_precise_report(
    worker_type, report_type
):
    worker = worker_type()
    assert isinstance(worker, NormalizationWorker)
    assert NormalizationWorker not in worker_type.__mro__
    # Every built-in worker takes the document as a path or bytes, with an optional output path.
    for method in (worker_type.normalize, worker_type.normalize_async):
        annotations = get_type_hints(method)
        assert annotations["source"] is NormalizationSource and NormalizationSource.__value__ == Path | str | bytes
        assert annotations["output_path"] == Path | str | None
        assert get_origin(annotations["return"]) is NormalizationResult
        assert get_args(annotations["return"]) == (report_type,)


def test_shared_protocol_requires_name_normalize_and_normalize_async():
    assert get_protocol_members(NormalizationWorker) == {"name", "normalize", "normalize_async"}
    for method in (NormalizationWorker.normalize, NormalizationWorker.normalize_async):
        annotations = get_type_hints(method)
        assert annotations["source"] is NormalizationSource and NormalizationSource.__value__ == Path | str | bytes
        assert annotations["return"] is NormalizationResult


def test_custom_worker_needs_no_inheritance_or_extra_metadata():
    class CustomWorker:
        name = "custom_text_worker"

        def normalize(
            self, source: Path | str | bytes, *, output_path: Path | str | None = None
        ) -> NormalizationResult[TextEncodingReport]:
            assert isinstance(source, bytes)
            return NormalizationResult(
                report=TextEncodingReport(outcome="no_change", source_encoding="utf-8"),
                data=source,
            )

        async def normalize_async(
            self, source: Path | str | bytes, *, output_path: Path | str | None = None
        ) -> NormalizationResult[TextEncodingReport]:
            return self.normalize(source, output_path=output_path)

    worker: NormalizationWorker = CustomWorker()
    assert isinstance(worker, NormalizationWorker)
    source = b"Already UTF-8"
    result = worker.normalize(source)
    assert result.data is source
    assert result.outcome == "no_change"


def test_objects_missing_required_members_do_not_match():
    class NameOnly:
        name = "incomplete"

    class NormalizeOnly:
        def normalize(self, request):
            raise NotImplementedError

    assert not isinstance(NameOnly(), NormalizationWorker)
    assert not isinstance(NormalizeOnly(), NormalizationWorker)

    class WithoutAsync(NormalizeOnly):
        name = "sync only"

    assert not isinstance(WithoutAsync(), NormalizationWorker)
    assert not isinstance(object(), NormalizationWorker)


def test_shared_protocol_is_exported_and_all_exports_resolve():
    assert NormalizationWorker is BaseWorker
    assert "NormalizationWorker" in normalization.__all__
    assert len(normalization.__all__) == len(set(normalization.__all__))
    for name in normalization.__all__:
        assert hasattr(normalization, name)
