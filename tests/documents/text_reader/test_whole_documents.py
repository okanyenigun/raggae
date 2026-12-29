"""A reader that cannot read by region reads the whole document when given a layout, and says so."""

import asyncio

import pytest

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer, HtmlLayoutAnalyzer, LayoutAnalysisResult
from raggae.documents.text_reader import (
    ArticleHtmlTextReader, CsvJsonTextReader, CsvTextReader, CsvXmlTextReader, DocumentText, DocumentTextReader,
    JsonLinesTextReader, JsonTextReader, PandasCsvTextReader, PlainTextReader, PypdfTextReader,
    RecordJsonTextReader, SubtreeJsonTextReader, WholeJsonTextReader,
)
from raggae.documents.text_reader.coordinators import PassThroughDocumentTextReader

HTML = b"<html><body><article><h1>Lamp</h1><p>It was installed in March by the field team, and works.</p></article></body></html>"
CASES = [
    (PlainTextReader(), b"The lamp."),
    (CsvTextReader(), b"part,count\ncable,1\n"), (CsvJsonTextReader(), b"part,count\ncable,1\n"),
    (CsvXmlTextReader(), b"part,count\ncable,1\n"), (PandasCsvTextReader(), b"part,count\ncable,1\n"),
    (WholeJsonTextReader(), b'{"part": "cable"}'), (JsonTextReader(), b'{"part": "cable"}'),
    (RecordJsonTextReader(), b'[{"part": "cable"}]'), (SubtreeJsonTextReader(pointers=["/part"]), b'{"part": "cable"}'),
    (JsonLinesTextReader(), b'{"part": "cable"}\n'), (ArticleHtmlTextReader(), HTML),
]


@pytest.fixture
def layout():
    return HtmlLayoutAnalyzer().analyze(HTML)


@pytest.mark.parametrize("reader,source", CASES, ids=[type(reader).__name__ for reader, _ in CASES])
def test_a_layout_is_not_used_and_the_result_says_so(reader, source, layout):
    whole = reader.read(source)
    result = reader.read(source, layout=layout)
    assert whole.blocks and (result.blocks, result.outcome) == (whole.blocks, whole.outcome)
    assert result.findings[:-1] == whole.findings and result.findings[-1].code == "layout_not_used"
    assert asyncio.run(reader.read_async(source, layout=layout)) == result
    # Regions asked for by name are still refused: the caller must not get the rest.
    named = reader.read(source, layout=layout, region_ids=[layout.regions[0].id])
    assert named.outcome == "failed" and not named.blocks
    assert [finding.code for finding in named.findings] == ["selection_unsupported"]


def test_a_pdf_and_a_layout_without_regions(make_reader_pdf, layout):
    source = make_reader_pdf()
    mapped = DocumentLayoutAnalyzer().analyze(source, source_format="pdf").layout
    for given in (mapped, LayoutAnalysisResult(outcome="success", surfaces=layout.surfaces)):
        result = PypdfTextReader().read(source, layout=given)
        assert [block.text for block in result.blocks] == ["Hello reader"]
        assert [finding.code for finding in result.findings] == ["layout_not_used"]


def test_a_failed_read_keeps_its_own_findings_and_a_bad_layout_is_a_caller_error(tmp_path, layout):
    result = PlainTextReader().read(tmp_path / "missing.txt", layout=layout)
    assert result.outcome == "failed" and [finding.code for finding in result.findings] == ["source_unreadable"]
    with pytest.raises(TypeError, match="layout"):
        PlainTextReader().read(b"text", layout=object())  # type: ignore[arg-type]


def test_the_pass_through_opens_nothing_and_both_fit_the_protocol():
    skipped = PassThroughDocumentTextReader()
    result = skipped.read("does-not-exist.pdf", source_format="pdf")
    assert result.outcome == "not_applicable" and [finding.code for finding in result.findings] == ["skipped"]
    assert asyncio.run(skipped.read_async("does-not-exist.pdf")) == result
    assert isinstance(skipped, DocumentText) and isinstance(DocumentTextReader(), DocumentText)
