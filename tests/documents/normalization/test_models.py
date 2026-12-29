"""Shared models stay independent of any one worker's report schema."""

from dataclasses import FrozenInstanceError, fields
from pathlib import Path

import pytest
from pydantic import BaseModel, ConfigDict

from raggae.documents.normalization import (
    NormalizationResult,
    StrictTextEncodingNormalizer,
    TextEncodingReport,
)


class AlternativeReport(BaseModel):
    """Test-only stand-in for another worker; not a production abstraction."""

    model_config = ConfigDict(frozen=True)
    outcome: str
    operation: str | None = None


@pytest.mark.parametrize("report", [
    TextEncodingReport(outcome="changed", source_encoding="utf-16-le"),
    AlternativeReport(outcome="changed", operation="rotate"),
])
def test_one_result_accepts_different_worker_reports(report):
    data = b"document"
    result = NormalizationResult(report=report, data=data)
    assert result.data is data and result.path is None
    assert result.report is report
    assert result.outcome == "changed"
    assert [field.name for field in fields(result)] == ["report", "data", "path"]
    assert not hasattr(result, "source_encoding")


@pytest.mark.parametrize("outcome", ["changed", "no_change"])
def test_success_requires_document_regardless_of_report_type(outcome):
    with pytest.raises(ValueError, match="successful result"):
        NormalizationResult(report=AlternativeReport(outcome=outcome))
    with pytest.raises(ValueError, match="exactly one"):
        NormalizationResult(report=AlternativeReport(outcome=outcome), data=b"x", path=Path("x"))


def test_failure_requires_no_document_regardless_of_report_type():
    report = AlternativeReport(outcome="failed")
    result = NormalizationResult(report=report)
    assert result.data is result.path is None
    with pytest.raises(ValueError, match="failed result"):
        NormalizationResult(report=report, data=b"partial")
    with pytest.raises(ValueError, match="no document"):
        result.read_bytes()


@pytest.mark.parametrize("outcome", ["deferred", "unknown", ""])
def test_unknown_outcomes_rejected(outcome):
    with pytest.raises(ValueError, match="supported normalization outcome"):
        NormalizationResult(report=AlternativeReport(outcome=outcome))


def test_report_without_outcome_rejected():
    class ReportWithoutOutcome(BaseModel):
        pass

    with pytest.raises(ValueError, match="supported normalization outcome"):
        NormalizationResult(report=ReportWithoutOutcome())


def test_models_are_frozen_and_worker_returns_shared_container():
    result = StrictTextEncodingNormalizer().normalize(b"hello")
    assert type(result) is NormalizationResult
    assert isinstance(result.report, TextEncodingReport)
    assert result.data == b"hello"
    assert result.outcome == "no_change"
    with pytest.raises(FrozenInstanceError):
        result.report = AlternativeReport(outcome="failed")

