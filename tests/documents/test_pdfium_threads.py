"""PDFium crashes when two threads use it at once, so every call to it is made while holding one lock."""

import asyncio
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from raggae.documents.image_extractor import PdfiumImageExtractor
from raggae.documents.layout_analysis import DocumentRegionRenderer, NativePdfLayoutAnalyzer, VisualLayoutAnalyzer
from raggae.documents.shared.pdfium import PDFIUM
from raggae.documents.table_extractor import Img2TableExtractor
from raggae.documents.text_reader import OcrTextReader, PdfiumTextReader
from tests.documents.test_ocr_setting import WORDS, Detector
from tests.documents.test_scanned_tables import PAGE, Service, pdf

raw = pytest.importorskip("pypdfium2.raw")


class Free:
    """Wraps a stand-in service: the lock is not held while it works."""

    def __init__(self, service):
        self.service = service

    def __getattr__(self, name):
        method = getattr(self.service, name)

        def called(*arguments):
            assert PDFIUM._depth == 0
            return method(*arguments)

        return called


class FreeOcr(Free):
    def recognize(self, image):
        return self.__getattr__("recognize")(image)

    async def recognize_async(self, image):
        return self.recognize(image)


class FreeDetector(Free):
    def detect(self, image):
        return self.__getattr__("detect")(image)

    async def detect_async(self, image):
        return self.detect(image)


@pytest.fixture
def unlocked(monkeypatch):
    """The names of PDFium's functions called without the lock, and how many calls there were."""
    seen = SimpleNamespace(names=set(), calls=0)

    def watched(name, function):
        def call(*arguments):
            seen.calls += 1
            if PDFIUM._depth == 0:
                seen.names.add(name)
            return function(*arguments)

        return call

    for name in dir(raw):
        if name.startswith("FPDF") and callable(function := getattr(raw, name)) and hasattr(function, "argtypes"):
            monkeypatch.setattr(raw, name, watched(name, function))
    return seen


DATA = pdf(WORDS, PAGE)
SCANS = NativePdfLayoutAnalyzer(scanned_tables=True).analyze(DATA)


@pytest.mark.parametrize(
    "work",
    [
        lambda: PdfiumTextReader().read(DATA),
        lambda: PdfiumTextReader().read(b"%PDF-broken"),
        lambda: PdfiumImageExtractor().extract(DATA),
        lambda: PdfiumImageExtractor(mode="stored").extract(DATA),
        lambda: PdfiumImageExtractor().extract(DATA, layout=SCANS),
        lambda: OcrTextReader(service=FreeOcr(Service())).read(DATA),
        lambda: asyncio.run(OcrTextReader(service=FreeOcr(Service())).read_async(DATA)),
        lambda: Img2TableExtractor().extract(DATA),
        lambda: Img2TableExtractor(service=FreeOcr(Service())).extract(DATA, layout=SCANS),
        lambda: NativePdfLayoutAnalyzer(scanned_tables=True).analyze(DATA),
        lambda: VisualLayoutAnalyzer(service=FreeDetector(Detector(("text", 0, 1)))).analyze(DATA),
        lambda: asyncio.run(VisualLayoutAnalyzer(service=FreeDetector(Detector(("text", 0, 1)))).analyze_async(DATA)),
        lambda: DocumentRegionRenderer().render(DATA, SCANS),
    ],
)
def test_pdfium_is_only_called_with_the_lock(unlocked, work):
    work()
    assert unlocked.calls and not unlocked.names
    assert PDFIUM._depth == 0


def test_the_lock_is_free_again_after_an_error_and_can_be_taken_twice():
    with pytest.raises(ValueError):
        with PDFIUM, PDFIUM:
            raise ValueError
    taken = []

    def take():
        with PDFIUM:
            taken.append(True)

    thread = threading.Thread(target=take)
    thread.start()
    thread.join(5)
    assert taken


def test_doclings_own_lock_is_taken_too(monkeypatch):
    own = threading.Lock()
    monkeypatch.setitem(sys.modules, "docling.utils.locks", SimpleNamespace(pypdfium2_lock=own))
    with PDFIUM:
        with PDFIUM:
            assert own.locked()
        assert own.locked()
    assert not own.locked()


def test_several_pdfs_at_once(tmp_path):
    """In a process of its own, since what this looks for is a crash of Python."""
    path = tmp_path / "scan.pdf"
    path.write_bytes(pdf(WORDS, PAGE, WORDS, PAGE))
    code = """
import asyncio, sys
from raggae.documents.pipeline import DocumentPipeline

async def main():
    pipeline = DocumentPipeline()
    for _ in range(3):
        results = await asyncio.gather(*(pipeline.run_async(sys.argv[1]) for _ in range(6)))
        assert len({result.model_dump_json() for result in results}) == 1
        assert len(results[0].images.images) == 2

asyncio.run(main())
"""
    done = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
