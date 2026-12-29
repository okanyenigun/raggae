"""An extractor that cannot work by region uses the whole document when given a layout, and says so."""

import asyncio

import pytest

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer, LayoutAnalysisResult
from raggae.documents.table_extractor import (
    CsvTableExtractor, DocumentTableExtractor, DocumentTables,
)
from raggae.documents.table_extractor.coordinators import PassThroughDocumentTableExtractor
from tests.documents.table_extractor.conftest import RULED, make_pdf
from tests.documents.table_extractor.test_docling import extractor_with, prices

CASES = [
    (lambda folder: CsvTableExtractor(), b"part,count\ncable,1\n"),
    (lambda folder: extractor_with(prices(), folder), make_pdf(RULED)),
]


@pytest.fixture
def folder(tmp_path):
    """Where Docling would keep its models; the tests give it a stand-in converter instead."""
    (tmp_path / "models").mkdir()
    return tmp_path / "models"


@pytest.fixture(scope="module")
def layout():
    return DocumentLayoutAnalyzer().analyze(make_pdf(RULED), source_format="pdf").layout


@pytest.mark.parametrize("make,source", CASES, ids=["csv", "docling"])
def test_a_layout_is_not_used_and_the_result_says_so(make, source, folder, layout):
    extractor = make(folder)
    whole = extractor.extract(source)
    result = extractor.extract(source, layout=layout)
    assert whole.tables and (result.tables, result.outcome) == (whole.tables, whole.outcome)
    assert result.findings[:-1] == whole.findings and result.findings[-1].code == "layout_not_used"
    assert asyncio.run(extractor.extract_async(source, layout=layout)) == result
    empty = LayoutAnalysisResult(outcome="success", surfaces=layout.surfaces)
    assert extractor.extract(source, layout=empty).findings[-1].code == "layout_not_used"
    # Regions asked for by name are still refused: the caller must not get the rest.
    named = extractor.extract(source, layout=layout, region_ids=[layout.regions[0].id])
    assert named.outcome == "failed" and not named.tables
    assert [finding.code for finding in named.findings] == ["selection_unsupported"]


def test_a_failed_extraction_keeps_its_own_findings(tmp_path, layout):
    result = CsvTableExtractor().extract(tmp_path / "missing.csv", layout=layout)
    assert result.outcome == "failed" and [finding.code for finding in result.findings] == ["source_unreadable"]


def test_the_pass_through_opens_nothing_and_both_fit_the_protocol():
    skipped = PassThroughDocumentTableExtractor()
    result = skipped.extract("does-not-exist.pdf", source_format="pdf")
    assert result.outcome == "not_applicable" and [finding.code for finding in result.findings] == ["skipped"]
    assert asyncio.run(skipped.extract_async("does-not-exist.pdf")) == result
    assert isinstance(skipped, DocumentTables) and isinstance(DocumentTableExtractor(), DocumentTables)
