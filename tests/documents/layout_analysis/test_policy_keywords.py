"""Every layout worker with a policy takes the policy or the policy's fields as keywords, not both."""

import pytest
from pydantic import ValidationError

from raggae.documents.layout_analysis import (
    DocxLayoutAnalyzer, DocxLayoutPolicy, GeometricReadingOrderResolver, HtmlLayoutAnalyzer, HtmlLayoutPolicy,
    MarkdownLayoutAnalyzer, MarkdownLayoutPolicy,
    LearnedReadingOrderPolicy, LearnedReadingOrderResolver, NativePdfLayoutAnalyzer, PairwiseReadingOrderPolicy,
    PairwiseReadingOrderResolver, PdfLayoutPolicy, PdfRepeatedMarginDetector, PptxLayoutAnalyzer, PptxLayoutPolicy,
    ReadingOrderPolicy, RegionRelationshipPolicy, RepeatedMarginPolicy, RuleBasedRegionRelationshipDetector,
    VisualLayoutAnalyzer, VisualLayoutPolicy, XlsxLayoutAnalyzer, XlsxLayoutPolicy,
)


class Ranker:
    async def rank_async(self, boxes):
        return self.rank(boxes)

    def rank(self, boxes):
        return list(range(len(boxes)))


class Detector:
    async def detect_async(self, image):
        return self.detect(image)

    def detect(self, image):
        return ()


CONFIGURABLE = [
    (GeometricReadingOrderResolver, ReadingOrderPolicy, {"minimum_gap_ratio": 0.01}),
    (PairwiseReadingOrderResolver, PairwiseReadingOrderPolicy, {"max_regions_per_surface": 200}),
    (lambda **kw: LearnedReadingOrderResolver(Ranker(), **kw), LearnedReadingOrderPolicy, {"max_regions_per_surface": 200}),
    (RuleBasedRegionRelationshipDetector, RegionRelationshipPolicy, {"maximum_caption_gap_ratio": 0.06}),
    (PdfRepeatedMarginDetector, RepeatedMarginPolicy, {"margin_ratio": 0.1}),
    (NativePdfLayoutAnalyzer, PdfLayoutPolicy, {"max_pages": 20}),
    (DocxLayoutAnalyzer, DocxLayoutPolicy, {"max_regions": 2_000}),
    (PptxLayoutAnalyzer, PptxLayoutPolicy, {"max_slides": 20}),
    (XlsxLayoutAnalyzer, XlsxLayoutPolicy, {"max_sheets": 20}),
    (HtmlLayoutAnalyzer, HtmlLayoutPolicy, {"max_elements": 10_000}),
    (MarkdownLayoutAnalyzer, MarkdownLayoutPolicy, {"max_regions": 2_000}),
    (lambda **kw: VisualLayoutAnalyzer(service=Detector(), **kw), VisualLayoutPolicy, {"dpi": 200}),
]
IDS = [policy.__name__ for _, policy, _ in CONFIGURABLE]


@pytest.mark.parametrize("worker,policy,settings", CONFIGURABLE, ids=IDS)
def test_the_policys_fields_can_be_given_as_keywords(worker, policy, settings):
    assert worker(**settings).policy == policy(**settings)
    assert worker().policy == policy()


@pytest.mark.parametrize("worker,policy,settings", CONFIGURABLE, ids=IDS)
def test_a_policy_and_keywords_together_are_a_caller_error(worker, policy, settings):
    with pytest.raises(TypeError, match="not both"):
        worker(policy=policy(), **settings)


@pytest.mark.parametrize("worker,policy,settings", CONFIGURABLE, ids=IDS)
def test_unknown_or_badly_typed_keywords_are_rejected(worker, policy, settings):
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        worker(not_a_field=1)
    field = next(iter(settings))
    with pytest.raises(ValidationError):
        worker(**{field: "not a number"})
