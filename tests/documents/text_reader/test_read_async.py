"""read_async gives read's result: readers in a worker thread, the OCR reader awaiting its service."""

import asyncio
import threading

import pytest

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
from raggae.documents.text_reader import (
    CsvTextReader, DocumentTextReader, FindingCode, HtmlTextReader, JsonLinesTextReader, OcrTextReader,
    LLMOcrService, OllamaOcrService, PaddleOcrService, PdfiumTextReader, PdfplumberTextReader, PlainTextReader,
    RawMarkdownTextReader, TesseractOcrService, TextReader, WholeJsonTextReader,
)
from tests.documents.text_reader.test_ocr import Recorder, picture, png, tiff

SAMPLES = [
    (PlainTextReader, "txt", b"The lamp.\n"),
    (RawMarkdownTextReader, "md", b"# Report\n\nThe lamp.\n"),
    (CsvTextReader, "csv", b"part,replaced\ncable,1\n"),
    (WholeJsonTextReader, "json", b'{"part": "cable"}'),
    (JsonLinesTextReader, "jsonl", b'{"part": "cable"}\n'),
    (HtmlTextReader, "html", b"<html><body><p>The lamp.</p></body></html>"),
]


@pytest.mark.parametrize("reader,format_,data", SAMPLES)
def test_read_async_runs_read_off_the_event_loop_thread(tmp_path, reader, format_, data):
    path = tmp_path / f"sample.{format_}"
    path.write_bytes(data)
    worker = reader()
    threads = []
    original = worker.read
    worker.read = lambda *a, **k: threads.append(threading.get_ident()) or original(*a, **k)

    async def main():
        return await worker.read_async(path), threading.get_ident()

    result, loop_thread = asyncio.run(main())
    assert len(threads) == 1 and threads[0] != loop_thread
    assert result == reader().read(path) and result.blocks


@pytest.mark.parametrize("reader", [PdfplumberTextReader, PdfiumTextReader])
def test_pdf_readers_read_by_region_the_same_way(make_reader_pdf, reader):
    source = make_reader_pdf()
    layout = DocumentLayoutAnalyzer().analyze(source, source_format="pdf").layout
    assert asyncio.run(reader().read_async(source, layout=layout)) == reader().read(source, layout=layout)


def test_every_reader_and_ocr_service_has_an_async_twin():
    import raggae.documents.text_reader as package

    readers = [getattr(package, name) for name in package.__all__ if name.endswith("Reader")]
    assert all(asyncio.iscoroutinefunction(reader.read_async) for reader in readers)
    for service in (LLMOcrService, OllamaOcrService, PaddleOcrService, TesseractOcrService):
        assert asyncio.iscoroutinefunction(service.recognize_async)
    assert "read_async" in TextReader.__protocol_attrs__


class RemoteRecognizer(Recorder):
    """Text through recognize_async only, as a model behind a network call."""

    def __init__(self, texts=None, fail_on=None):
        super().__init__(texts, fail_on)
        self.awaited = 0

    def recognize(self, image):
        raise AssertionError("recognize called during read_async")

    async def recognize_async(self, image):
        self.awaited += 1
        await asyncio.sleep(0)
        return Recorder.recognize(self, image)


def test_the_ocr_reader_awaits_its_service():
    source = tiff(picture("First"), picture("Second"))
    expected = OcrTextReader(service=Recorder(texts=["first", "second"])).read(source)
    service = RemoteRecognizer(texts=["first", "second"])
    result = asyncio.run(OcrTextReader(service=service).read_async(source))
    assert result == expected and service.awaited == 2


def test_a_failing_recognize_async_is_a_finding_like_a_failing_recognize():
    class Failing(RemoteRecognizer):
        async def recognize_async(self, image):
            raise RuntimeError("model crashed")

    result = asyncio.run(OcrTextReader(service=Failing()).read_async(png(picture("x"))))
    assert [finding.code for finding in result.findings] == [FindingCode.OCR_FAILED]


def test_the_coordinator_awaits_the_chosen_readers_read_async(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("The lamp.\n")
    calls = []

    class Recording(PlainTextReader):
        async def read_async(self, source, *, layout=None, region_ids=None):
            calls.append("read_async")
            return await super().read_async(source, layout=layout, region_ids=region_ids)

    coordinator = DocumentTextReader(readers={"txt": Recording()})
    assert asyncio.run(coordinator.read_async(path)) == DocumentTextReader().read(path)
    assert calls == ["read_async"]
    assert asyncio.run(DocumentTextReader().read_async(b"x", source_format="rtf")).outcome == "not_applicable"
    with pytest.raises(ValueError, match="source_format"):
        asyncio.run(DocumentTextReader().read_async(b"x"))
