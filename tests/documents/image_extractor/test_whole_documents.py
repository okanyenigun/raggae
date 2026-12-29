"""An extractor that cannot work by region uses the whole document when given a layout, and says so."""

import asyncio

import pytest

from raggae.documents.image_extractor import (
    DocumentImageExtractor, DocumentImages, PikepdfImageExtractor, PypdfImageExtractor,
)
from raggae.documents.image_extractor.coordinators import PassThroughDocumentImageExtractor
from raggae.documents.layout_analysis import DocumentLayoutAnalyzer, LayoutAnalysisResult


@pytest.mark.parametrize("extractor", [PikepdfImageExtractor(), PypdfImageExtractor()], ids=["pikepdf", "pypdf"])
def test_a_layout_is_not_used_and_the_result_says_so(jpeg_pdf, extractor):
    source = jpeg_pdf[0]
    layout = DocumentLayoutAnalyzer().analyze(source, source_format="pdf").layout
    whole = extractor.extract(source)
    result = extractor.extract(source, layout=layout)
    assert whole.images and (result.images, result.outcome) == (whole.images, whole.outcome)
    assert result.findings[:-1] == whole.findings and result.findings[-1].code == "layout_not_used"
    assert asyncio.run(extractor.extract_async(source, layout=layout)) == result
    empty = LayoutAnalysisResult(outcome="success", surfaces=layout.surfaces)
    assert extractor.extract(source, layout=empty).findings[-1].code == "layout_not_used"
    # Regions asked for by name are still refused: the caller must not get the rest.
    named = extractor.extract(source, layout=layout, region_ids=[layout.regions[0].id])
    assert named.outcome == "failed" and not named.images
    assert [finding.code for finding in named.findings] == ["selection_unsupported"]


def test_a_failed_extraction_keeps_its_own_findings(tmp_path, jpeg_pdf):
    layout = DocumentLayoutAnalyzer().analyze(jpeg_pdf[0], source_format="pdf").layout
    result = PypdfImageExtractor().extract(tmp_path / "missing.pdf", layout=layout)
    assert result.outcome == "failed" and [finding.code for finding in result.findings] == ["source_unreadable"]


def test_the_pass_through_opens_nothing_and_both_fit_the_protocol():
    skipped = PassThroughDocumentImageExtractor()
    result = skipped.extract("does-not-exist.pdf", source_format="pdf")
    assert result.outcome == "not_applicable" and [finding.code for finding in result.findings] == ["skipped"]
    assert asyncio.run(skipped.extract_async("does-not-exist.pdf")) == result
    assert isinstance(skipped, DocumentImages) and isinstance(DocumentImageExtractor(), DocumentImages)
