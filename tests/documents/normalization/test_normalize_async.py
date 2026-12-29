"""normalize_async gives normalize's result: each worker in a worker thread, the coordinator awaiting its workers."""

import asyncio
import threading

import pikepdf
import pytest
from PIL import Image

from raggae.documents.normalization import (
    CsvFormulaSanitizer, DocumentNormalizer, DocumentToHtmlConverter, HtmlActiveContentSanitizer,
    HtmlMetadataSanitizer, ImageMetadataSanitizer, LibreOfficeToPdfConverter,
    OoxmlActiveContentSanitizer, OoxmlMetadataSanitizer, PdfActiveContentSanitizer, PdfDecryptionNormalizer,
    PdfMetadataSanitizer, PillowImageOrientationNormalizer, PillowImageToPdfConverter, StrictTextEncodingNormalizer,
)

WORKERS = [
    StrictTextEncodingNormalizer, PillowImageOrientationNormalizer, PdfDecryptionNormalizer, PdfActiveContentSanitizer,
    OoxmlActiveContentSanitizer, HtmlActiveContentSanitizer, CsvFormulaSanitizer, PdfMetadataSanitizer,
    OoxmlMetadataSanitizer, HtmlMetadataSanitizer, ImageMetadataSanitizer, PillowImageToPdfConverter,
    DocumentToHtmlConverter, LibreOfficeToPdfConverter,
]


@pytest.mark.parametrize("worker_type", WORKERS)
def test_each_workers_normalize_async_runs_normalize_off_the_event_loop_thread(tmp_path, monkeypatch, worker_type):
    source = tmp_path / "note.txt"
    source.write_text("café\n")
    worker = worker_type()
    threads = []
    original = worker.normalize

    def recording(source, **options):
        threads.append(threading.get_ident())
        return original(source, **options)

    monkeypatch.setattr(worker, "normalize", recording)

    async def main():
        result = await worker.normalize_async(source)
        return threading.get_ident(), result

    loop_thread, result = asyncio.run(main())
    assert len(threads) == 1 and threads[0] != loop_thread
    assert result == original(source)


@pytest.fixture
def samples(tmp_path):
    pdf = tmp_path / "report.pdf"
    with pikepdf.Pdf.new() as document:
        document.add_blank_page()
        document.docinfo["/Title"] = "Report"
        document.save(pdf)
    png = tmp_path / "photo.png"
    Image.new("RGB", (8, 4), "red").save(png)
    html = tmp_path / "page.html"
    html.write_text('<html><head><meta name="author" content="A"></head><body><script>x()</script><p>Hi</p></body></html>')
    csv = tmp_path / "parts.csv"
    csv.write_text("part,total\nlamp,=SUM(A1:A2)\n")
    text = tmp_path / "note.txt"
    text.write_bytes("café\n".encode("utf-16"))
    return {"pdf": pdf, "png": png, "html": html, "csv": csv, "txt": text}


@pytest.mark.parametrize("format_", ["pdf", "png", "html", "csv", "txt"])
def test_the_coordinator_gives_the_same_result_through_its_workers_async_methods(samples, format_, tmp_path):
    request = dict(source=samples[format_], output_path=None, source_format=format_)
    expected = DocumentNormalizer().normalize(**request)
    result = asyncio.run(DocumentNormalizer().normalize_async(**request))
    assert result.report == expected.report
    assert result.read_bytes() == expected.read_bytes()
    published = asyncio.run(DocumentNormalizer().normalize_async(source=samples[format_], output_path=tmp_path / f"out.{format_}", source_format=format_))
    assert published.report.outcome == expected.report.outcome


def test_the_coordinator_awaits_each_workers_normalize_async(samples):
    calls = []

    class AsyncOnly(CsvFormulaSanitizer):
        def normalize(self, *args, **kwargs):
            raise AssertionError("normalize called during normalize_async")

        async def normalize_async(self, source, *, output_path=None):
            calls.append(self.name)
            return CsvFormulaSanitizer.normalize(self, source, output_path=output_path)

    result = asyncio.run(DocumentNormalizer(workers=(AsyncOnly(),)).normalize_async(source=samples["csv"], output_path=None))
    assert calls == ["normalization_csv_formula"] and result.report.outcome == "changed"
