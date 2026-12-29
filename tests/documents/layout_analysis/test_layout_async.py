"""Every layout worker's async method gives the sync result; service-backed ones await their service."""

import asyncio
import threading
from io import BytesIO

import docx
import pytest

from raggae.documents.layout_analysis import (
    DocumentLayoutAnalyzer, DocxLayoutAnalyzer, GeometricReadingOrderResolver, HtmlLayoutAnalyzer,
    LayoutDetection, LearnedReadingOrderResolver, MarkdownLayoutAnalyzer, NativePdfLayoutAnalyzer, NativeReadingOrderResolver,
    PairwiseReadingOrderResolver, PdfRepeatedMarginDetector, PlainReadingOrderResolver,
    RuleBasedRegionRelationshipDetector, VisualLayoutAnalyzer,
)
from tests.documents.layout_analysis.test_repeated_margin import contents
from tests.documents.layout_analysis.test_visual import Detector, raster

TWO_BOXES = (LayoutDetection(kind="text", bbox=(0, 0, 80, 20)), LayoutDetection(kind="text", bbox=(0, 30, 80, 60)))


def word():
    document = docx.Document()
    document.add_heading("Report", level=1)
    document.add_paragraph("The lamp was installed in March.")
    with BytesIO() as output:
        document.save(output)
        return output.getvalue()


@pytest.fixture
def documents(make_pdf):
    """A two-page PDF with a repeated header, and its map."""
    pdf = make_pdf((contents(1), contents(2)))
    return pdf, NativePdfLayoutAnalyzer().analyze(pdf)


def off_thread(instance, method, *args):
    """Run instance.<method>_async; return its result, and whether instance.<method> ran off the loop thread."""
    threads = []
    original = getattr(instance, method)
    setattr(instance, method, lambda *a, **k: threads.append(threading.get_ident()) or original(*a, **k))

    async def main():
        return await getattr(instance, method + "_async")(*args), threading.get_ident()

    result, loop_thread = asyncio.run(main())
    return result, len(threads) == 1 and threads[0] != loop_thread


@pytest.mark.parametrize("analyzer,sample", [
    (NativePdfLayoutAnalyzer, "pdf"), (DocxLayoutAnalyzer, "docx"), (HtmlLayoutAnalyzer, "html"),
    (MarkdownLayoutAnalyzer, "md"),
])
def test_file_analyzers_analyze_off_the_event_loop_thread(documents, analyzer, sample):
    source = {"pdf": documents[0], "docx": word(), "html": b"<html><body><p>The lamp.</p></body></html>", "md": b"The lamp.\n"}[sample]
    result, threaded = off_thread(analyzer(), "analyze", source)
    assert threaded and result == analyzer().analyze(source) and result.regions


@pytest.mark.parametrize("worker,method", [
    (GeometricReadingOrderResolver, "resolve_order"), (PairwiseReadingOrderResolver, "resolve_order"),
    (PlainReadingOrderResolver, "resolve_order"), (NativeReadingOrderResolver, "resolve_order"),
    (RuleBasedRegionRelationshipDetector, "detect"),
])
def test_map_workers_run_off_the_event_loop_thread(documents, worker, method):
    _, layout = documents
    result, threaded = off_thread(worker(), method, layout)
    assert threaded and result == getattr(worker(), method)(layout)


def test_the_repeated_margin_detector_runs_off_the_event_loop_thread(documents):
    source, layout = documents
    result, threaded = off_thread(PdfRepeatedMarginDetector(), "detect", layout, source)
    assert threaded and result == PdfRepeatedMarginDetector().detect(layout, source) and result.groups


class RemoteDetector(Detector):
    """Detections through detect_async only, as a model behind a network call."""

    def __init__(self, detections=None):
        super().__init__(detections)
        self.awaited = 0

    def detect(self, image):
        raise AssertionError("detect called during analyze_async")

    async def detect_async(self, image):
        self.awaited += 1
        await asyncio.sleep(0)
        return Detector.detect(self, image)


def test_the_visual_analyzer_awaits_its_service_and_a_failure_is_a_page_finding(make_pdf):
    source = make_pdf((b"", b""))
    expected = VisualLayoutAnalyzer(service=Detector()).analyze(source)
    service = RemoteDetector()
    result = asyncio.run(VisualLayoutAnalyzer(service=service).analyze_async(source))
    assert result == expected and service.awaited == 2

    class Failing(RemoteDetector):
        async def detect_async(self, image):
            raise RuntimeError("model crashed")

    failed = asyncio.run(VisualLayoutAnalyzer(service=Failing()).analyze_async(raster()))
    assert [finding.code for finding in failed.findings] == ["layout.visual.inference_failed"]


class Reverser:
    def rank(self, boxes):
        return tuple(reversed(range(len(boxes))))

    async def rank_async(self, boxes):
        return self.rank(boxes)


class RemoteReverser(Reverser):
    def __init__(self):
        self.awaited = []

    def rank(self, boxes):
        raise AssertionError("rank called during resolve_order_async")

    async def rank_async(self, boxes):
        self.awaited.append(len(boxes))
        await asyncio.sleep(0)
        return tuple(reversed(range(len(boxes))))


def test_the_learned_resolver_awaits_its_service(documents):
    _, layout = documents
    expected = LearnedReadingOrderResolver(Reverser()).resolve_order(layout)
    service = RemoteReverser()
    result = asyncio.run(LearnedReadingOrderResolver(service).resolve_order_async(layout))
    assert result == expected and result.edges and len(service.awaited) == 2


@pytest.mark.parametrize("case", ["pdf", "docx", "image", "unsupported"])
def test_analyze_async_gives_the_same_report_as_analyze(documents, case):
    if case == "image":
        coordinator = DocumentLayoutAnalyzer(
            analyzers={"image": VisualLayoutAnalyzer(service=Detector(TWO_BOXES))},
            reading_order_resolvers={"image": LearnedReadingOrderResolver(Reverser())},
        )
        source, source_format = raster(frames=2, format="TIFF"), "tiff"
    else:
        coordinator = DocumentLayoutAnalyzer()
        source, source_format = {"pdf": (documents[0], "pdf"), "docx": (word(), "docx"), "unsupported": (b"x", "txt")}[case]
    expected = coordinator.analyze(source, source_format=source_format)
    assert asyncio.run(coordinator.analyze_async(source, source_format=source_format)) == expected


def test_analyze_async_awaits_its_workers_async_methods(documents):
    source, _ = documents
    calls = []

    def async_only(worker, method):
        """Record each call to the worker's async method (the built-ins run the sync one in a thread)."""
        original = getattr(type(worker), method + "_async")

        async def call(*args):
            calls.append(method)
            return await original(worker, *args)

        setattr(worker, method + "_async", call)
        return worker

    class Analyzer(NativePdfLayoutAnalyzer):
        pass

    coordinator = DocumentLayoutAnalyzer(
        analyzers={"pdf": async_only(Analyzer(), "analyze")},
        reading_order_resolvers={"pdf": async_only(GeometricReadingOrderResolver(), "resolve_order")},
        relationship_detector=async_only(RuleBasedRegionRelationshipDetector(), "detect"),
        repeated_margin_detector=async_only(PdfRepeatedMarginDetector(), "detect"),
    )
    report = asyncio.run(coordinator.analyze_async(source, source_format="pdf"))
    assert calls == ["analyze", "resolve_order", "detect", "detect"]
    assert report.reading_order and report.relationships and report.repeated_margins
