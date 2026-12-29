"""Learned reading order through a service, without loading any model."""

from contextlib import nullcontext
import random
from types import SimpleNamespace
import subprocess
import sys

import pytest

from raggae.documents.layout_analysis import (
    DocumentLayoutAnalyzer, DocumentLayoutReport, DocxBodyLocation, DocxElementLocation,
    LayoutAnalysisResult, LayoutFinding, LayoutReaderService, LayoutRegion, LayoutSurface,
    LearnedReadingOrderPolicy, LearnedReadingOrderResolver, PdfPageLocation, ReadingOrderResolver,
    ReadingOrderResult, ReadingOrderService,
)
from raggae.documents.layout_analysis.map_analysis.reading_order.services import layoutreader


class Ranker:
    """Stand-in model: ranks boxes by a key over the scaled box, and records its calls."""

    def __init__(self, key=lambda box: (box[1], box[0])):
        self.key = key
        self.calls = []

    async def rank_async(self, boxes):
        return self.rank(boxes)

    def rank(self, boxes):
        self.calls.append(boxes)
        order = sorted(range(len(boxes)), key=lambda index: self.key(boxes[index]))
        ranks = [0] * len(boxes)
        for position, index in enumerate(order):
            ranks[index] = position
        return tuple(ranks)


def page(*boxes, findings=()):
    return LayoutAnalysisResult(
        outcome="partial" if findings else "success",
        surfaces=(LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=600, height=800),),
        regions=tuple(LayoutRegion(id=name, surface_id="page-1", kind="text", bbox=box) for name, box in boxes),
        findings=findings,
    )


def links(result):
    return [(edge.before_region_id, edge.after_region_id, edge.basis) for edge in result.edges]


def test_regions_follow_the_models_ranking():
    # The stand-in reads right to left: the region furthest right comes first.
    resolver = LearnedReadingOrderResolver(Ranker(key=lambda box: -box[0]))
    result = resolver.resolve_order(page(("a", (60, 80, 120, 100)), ("b", (300, 80, 360, 100)), ("c", (480, 80, 540, 100))))
    assert result.outcome == "success" and not result.unresolved_region_ids
    assert links(result) == [("c", "b", "model"), ("b", "a", "model")]


@pytest.mark.parametrize("direction,expected", [("ltr", (100, 100, 500, 500)), ("rtl", (500, 100, 900, 500))])
def test_boxes_are_scaled_to_1000_and_mirrored_for_right_to_left(direction, expected):
    ranker = Ranker()
    LearnedReadingOrderResolver(ranker, direction=direction).resolve_order(page(("a", (60, 80, 300, 400))))
    assert ranker.calls == [(expected,)]


def test_pages_link_last_to_first_and_blank_pages_are_skipped():
    surfaces = tuple(LayoutSurface(id_=f"p{n}", location=PdfPageLocation(page_number=n), width=600, height=800) for n in (1, 2, 3))
    regions = (
        LayoutRegion(id="first", surface_id="p1", kind="text", bbox=(10, 10, 100, 30)),
        LayoutRegion(id="last", surface_id="p1", kind="text", bbox=(10, 700, 100, 730)),
        LayoutRegion(id="next", surface_id="p3", kind="text", bbox=(10, 10, 100, 30)),
    )
    ranker = Ranker()
    result = LearnedReadingOrderResolver(ranker).resolve_order(LayoutAnalysisResult(outcome="success", surfaces=surfaces, regions=regions))
    assert links(result) == [("first", "last", "model"), ("last", "next", "page_order")]
    assert len(ranker.calls) == 2


def test_pages_over_the_region_limit_stay_unresolved_without_calling_the_model():
    ranker = Ranker()
    resolver = LearnedReadingOrderResolver(ranker, LearnedReadingOrderPolicy(max_regions_per_surface=2))
    result = resolver.resolve_order(page(("a", (10, 10, 50, 30)), ("b", (10, 50, 50, 70)), ("c", (10, 90, 50, 110))))
    assert result.outcome == "partial" and result.edges == () and not ranker.calls
    assert set(result.unresolved_region_ids) == {"a", "b", "c"}
    assert [(finding.code, finding.surface_id) for finding in result.findings] == [("layout.order.region_limit", "page-1")]


@pytest.mark.parametrize("ranks", [(0, 0), (0,), (1, 2), (0, 1, 2)])
def test_a_service_that_does_not_return_a_ranking_is_an_error(ranks):
    class Broken:
        async def rank_async(self, boxes):
            return self.rank(boxes)

        def rank(self, boxes):
            return ranks

    with pytest.raises(ValueError, match="permutation"):
        LearnedReadingOrderResolver(Broken()).resolve_order(page(("a", (10, 10, 50, 30)), ("b", (10, 50, 50, 70))))


def test_service_must_provide_rank():
    with pytest.raises(TypeError, match="rank"):
        LearnedReadingOrderResolver(object())


def test_regions_without_page_rectangles_stay_unordered():
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=(
            LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=600, height=800),
            LayoutSurface(id_="body", kind="flow", location=DocxBodyLocation(part="word/document.xml")),
        ),
        regions=(
            LayoutRegion(id="boxed", surface_id="page-1", kind="text", bbox=(10, 10, 100, 30)),
            LayoutRegion(id="flowing", surface_id="body", kind="text", location=DocxElementLocation(part="word/document.xml", child_indexes=(0,))),
        ),
    )
    result = LearnedReadingOrderResolver(Ranker()).resolve_order(layout)
    assert result.outcome == "partial" and result.unresolved_region_ids == ("flowing",)
    assert result.findings[-1].code == "layout.order.no_geometry"


def test_maps_without_page_geometry_are_not_applicable():
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=(LayoutSurface(id_="body", kind="flow", location=DocxBodyLocation(part="word/document.xml")),),
        regions=(LayoutRegion(id="a", surface_id="body", kind="text", location=DocxElementLocation(part="word/document.xml", child_indexes=(0,))),),
    )
    ranker = Ranker()
    result = LearnedReadingOrderResolver(ranker).resolve_order(layout)
    assert result.outcome == "not_applicable" and not ranker.calls


@pytest.mark.parametrize("outcome", ["failed", "not_applicable"])
def test_unusable_analysis_stays_unusable(outcome):
    finding = LayoutFinding(code="layout.pdf.unavailable", message="No map available.")
    result = LearnedReadingOrderResolver(Ranker()).resolve_order(LayoutAnalysisResult(outcome=outcome, findings=(finding,)))
    assert result.outcome == outcome and result.edges == ()


def test_protocol_name_and_serialization():
    resolver = LearnedReadingOrderResolver(Ranker())
    assert isinstance(resolver, ReadingOrderResolver)
    assert isinstance(Ranker(), ReadingOrderService)
    assert resolver.name == "layout_analysis_learned_reading_order"
    result = resolver.resolve_order(page(("a", (10, 10, 50, 30)), ("b", (10, 50, 50, 70))))
    assert ReadingOrderResult.model_validate_json(result.model_dump_json()) == result


def test_bad_inputs_are_caller_errors():
    with pytest.raises(TypeError, match="LayoutAnalysisResult"):
        LearnedReadingOrderResolver(Ranker()).resolve_order(object())
    with pytest.raises(ValueError, match="direction"):
        LearnedReadingOrderResolver(Ranker(), direction="up")


def test_coordinator_uses_the_model_resolver_when_asked(invoice_pdf):
    pytest.importorskip("pdfplumber")
    report = DocumentLayoutAnalyzer(reading_order_resolvers={"pdf": LearnedReadingOrderResolver(Ranker())}).analyze(
        invoice_pdf, source_format="pdf"
    )
    assert {edge.basis for edge in report.reading_order.edges} == {"model"}
    assert DocumentLayoutReport.model_validate_json(report.model_dump_json()) == report


# LayoutReader's scores to positions.

def test_each_box_takes_its_best_position():
    # Row 0 is the start token; rows 1-3 score boxes 0-2 at positions 0-2.
    scores = [[0, 0, 0], [0.1, 0.2, 0.9], [0.9, 0.1, 0.2], [0.2, 0.9, 0.1]]
    assert LayoutReaderService._positions(scores, 3) == (2, 0, 1)


def test_a_clash_goes_to_the_higher_score_and_the_other_box_moves_on():
    # Both boxes want position 0; box 1 scores it higher and keeps it.
    scores = [[0, 0], [0.6, 0.4], [0.9, 0.1]]
    assert LayoutReaderService._positions(scores, 2) == (1, 0)


def test_any_scores_give_each_box_its_own_position():
    generator = random.Random(7)
    for count in (1, 2, 5, 20, 60):
        for _ in range(20):
            scores = [[generator.random() for _ in range(count + 4)] for _ in range(count + 2)]
            assert sorted(LayoutReaderService._positions(scores, count)) == list(range(count))


# The LayoutReader service, with transformers and torch stood in.

def test_service_requires_an_existing_local_directory(tmp_path):
    with pytest.raises(FileNotFoundError):
        LayoutReaderService(model_path=tmp_path / "missing")
    file = tmp_path / "file"
    file.touch()
    with pytest.raises(ValueError, match="directory"):
        LayoutReaderService(model_path=file)


def test_service_names_its_extra_when_transformers_is_missing(monkeypatch, tmp_path):
    def missing(name):
        raise ImportError(name)

    monkeypatch.setattr(layoutreader, "import_module", missing)
    with pytest.raises(ImportError, match="layout-layoutreader"):
        LayoutReaderService(model_path=tmp_path)


def test_service_loads_locally_and_builds_layoutreader_inputs(monkeypatch, tmp_path):
    seen = {}

    class Model:
        def to(self, device):
            seen["moved_to"] = device
            return self

        def eval(self):
            return self

        def __call__(self, **inputs):
            seen["inputs"] = inputs
            scores = [[0, 0], [0.6, 0.4], [0.9, 0.1]]
            return SimpleNamespace(logits=[SimpleNamespace(tolist=lambda: scores)])

    def load(path, **kwargs):
        seen["loaded"] = (path, kwargs)
        return Model()

    torch = SimpleNamespace(
        long="long",
        tensor=lambda data, device: ("tensor", data, device),
        ones=lambda shape, dtype, device: ("ones", shape, dtype, device),
        inference_mode=nullcontext,
    )
    transformers = SimpleNamespace(LayoutLMv3ForTokenClassification=SimpleNamespace(from_pretrained=load))
    monkeypatch.setattr(layoutreader, "import_module", lambda name: transformers if name == "transformers" else torch)

    service = LayoutReaderService(model_path=tmp_path, device="mps")
    assert isinstance(service, ReadingOrderService)
    assert seen["loaded"] == (str(tmp_path.resolve()), {"local_files_only": True, "trust_remote_code": False})
    assert seen["moved_to"] == "mps"
    assert service.rank(((10, 20, 30, 40), (50, 60, 70, 80))) == (1, 0)
    assert seen["inputs"] == {
        "input_ids": ("tensor", [[0, 3, 3, 2]], "mps"),
        "bbox": ("tensor", [[[0, 0, 0, 0], [10, 20, 30, 40], [50, 60, 70, 80], [0, 0, 0, 0]]], "mps"),
        "attention_mask": ("ones", (1, 4), "long", "mps"),
    }
    assert service.rank(()) == ()
    with pytest.raises(ValueError, match="510"):
        service.rank(((0, 0, 1, 1),) * 511)


def test_package_import_does_not_load_torch_or_transformers():
    code = '''
import sys
from raggae.documents.layout_analysis import LayoutReaderService, LearnedReadingOrderResolver
assert not any(name in sys.modules for name in ('torch', 'transformers'))
'''
    subprocess.run([sys.executable, "-c", code], check=True)
