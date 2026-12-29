"""extract_async gives extract's result for every image and table extractor; img2table awaits its OCR service."""

import asyncio
import threading

import pytest

import raggae.documents.image_extractor as images
import raggae.documents.table_extractor as tables
from raggae.documents.image_extractor import DocumentImageExtractor, PillowImageExtractor
from raggae.documents.table_extractor import (
    CsvTableExtractor, DocumentTableExtractor, Img2TableExtractor, PdfplumberTableExtractor, TableFindingCode,
)
from tests.documents.image_extractor.test_coordinator import png_bytes
from tests.documents.table_extractor.conftest import RULED, make_pdf
from tests.documents.table_extractor.test_img2table import Counter, page_image


def test_every_extractor_has_an_async_twin():
    for package, protocol in ((images, images.ImageExtractor), (tables, tables.TableExtractor)):
        extractors = [getattr(package, name) for name in package.__all__ if name.endswith("Extractor")]
        assert all(asyncio.iscoroutinefunction(extractor.extract_async) for extractor in extractors)
        assert "extract_async" in protocol.__protocol_attrs__


@pytest.mark.parametrize("extractor,source", [
    (PillowImageExtractor, png_bytes()),
    (CsvTableExtractor, b"part,replaced\ncable,1\n"),
    (PdfplumberTableExtractor, make_pdf(RULED)),
])
def test_extract_async_runs_extract_off_the_event_loop_thread(extractor, source):
    worker = extractor()
    threads = []
    original = worker.extract
    worker.extract = lambda *a, **k: threads.append(threading.get_ident()) or original(*a, **k)

    async def main():
        return await worker.extract_async(source), threading.get_ident()

    result, loop_thread = asyncio.run(main())
    assert len(threads) == 1 and threads[0] != loop_thread and result == extractor().extract(source)


class RemoteCounter(Counter):
    """Cell text through recognize_async only, as a model behind a network call."""

    def recognize(self, image):
        raise AssertionError("recognize called during extract_async")

    async def recognize_async(self, image):
        await asyncio.sleep(0)
        return Counter.recognize(self, image)


def test_img2table_awaits_its_ocr_service_for_each_cell():
    pytest.importorskip("img2table", reason="Install raggae[table-ocr]")
    image = page_image(RULED)
    expected = Img2TableExtractor(service=Counter()).extract(image)
    service = RemoteCounter()
    result = asyncio.run(Img2TableExtractor(service=service).extract_async(image))
    assert result == expected and result.tables and service.calls == len(result.tables[0].cells)

    class Failing(RemoteCounter):
        async def recognize_async(self, image):
            raise RuntimeError("model crashed")

    failed = asyncio.run(Img2TableExtractor(service=Failing()).extract_async(image))
    assert TableFindingCode.OCR_FAILED in {finding.code for finding in failed.findings}


@pytest.mark.parametrize("coordinator,source,source_format", [
    (DocumentImageExtractor(), png_bytes(), "png"),
    (DocumentImageExtractor(), b"x", "txt"),
    (DocumentTableExtractor(), make_pdf(RULED), "pdf"),
    (DocumentTableExtractor(), b"x", "json"),
])
def test_the_coordinators_give_the_same_result(coordinator, source, source_format):
    expected = coordinator.extract(source, source_format=source_format)
    assert asyncio.run(coordinator.extract_async(source, source_format=source_format)) == expected
    with pytest.raises(ValueError, match="source_format"):
        asyncio.run(coordinator.extract_async(b"x"))
