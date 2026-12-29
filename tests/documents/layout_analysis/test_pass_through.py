"""The layout stage of a pipeline that skips layout analysis: an empty report, nothing opened."""

import asyncio

import pytest

from raggae.documents.layout_analysis import DocumentLayout, DocumentLayoutAnalyzer
from raggae.documents.layout_analysis.coordinators import PassThroughDocumentLayoutAnalyzer


@pytest.mark.parametrize("source", ["does-not-exist.pdf", b"not a document"])
def test_the_report_says_layout_was_skipped(source):
    report = PassThroughDocumentLayoutAnalyzer().analyze(source, source_format="pdf")
    assert report.outcome == "not_applicable" and report.analyzer is None
    assert [finding.code for finding in report.findings] == ["layout.skipped"]
    assert report.layout.regions == () and report.reading_order is report.relationships is report.repeated_margins is None
    assert asyncio.run(PassThroughDocumentLayoutAnalyzer().analyze_async(source)) == report


def test_both_analyzers_fit_the_protocol():
    assert isinstance(DocumentLayoutAnalyzer(), DocumentLayout)
    assert isinstance(PassThroughDocumentLayoutAnalyzer(), DocumentLayout)
    assert not isinstance(object(), DocumentLayout)
