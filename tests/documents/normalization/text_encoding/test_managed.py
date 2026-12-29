"""The minimal public request, artifact, and shared-handler API."""

import codecs
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from io import BytesIO
from pathlib import Path

import pytest

from raggae.documents.normalization import (
    DocumentNormalizer,
    SharedInputOutputHandler,
    StrictTextEncodingNormalizer,
    TextEncodingFinding,
    TextEncodingOutcome,
    TextEncodingReport,
    NormalizationResult,
)


@pytest.mark.parametrize("source_kind", ["file", "bytes"])
@pytest.mark.parametrize("disk", [False, True])
def test_public_worker_returns_content_without_caller_streams(source_kind, disk, tmp_path):
    text = "name,city\r\nJosé,İstanbul\r\n"
    original = codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    path = tmp_path / "original.csv"
    if source_kind == "file":
        path.write_bytes(original)
        source = str(path)
    else:
        source = original
    destination = tmp_path / "normalized.csv" if disk else None
    result = StrictTextEncodingNormalizer(chunk_size=1).normalize(source=source, output_path=destination
    )
    assert result.outcome is TextEncodingOutcome.CHANGED
    assert result.report.bom_removed
    assert result.report.source_encoding == "utf-16-le"
    assert result.read_bytes() == text.encode("utf-8")
    assert result.path == destination
    assert result.data == (None if disk else text.encode("utf-8"))
    assert result.report.issues == ()
    if source_kind == "file":
        assert path.read_bytes() == original
    assert not list(tmp_path.glob(".raggae-*.part"))


@pytest.mark.parametrize("source_kind", ["file", "bytes"])
@pytest.mark.parametrize("disk", [False, True])
def test_no_change_returns_original_without_creating_an_output_copy(source_kind, disk, tmp_path):
    original = "already UTF-8: café\r\n".encode("utf-8")
    path = tmp_path / "original.csv"
    if source_kind == "file":
        path.write_bytes(original)
        source = path
    else:
        source = original
    result = StrictTextEncodingNormalizer().normalize(source=source, output_path=tmp_path / "normalized.csv" if disk else None)
    assert result.outcome is TextEncodingOutcome.NO_CHANGE
    assert result.read_bytes() == original
    assert result.path == (path if source_kind == "file" else None)
    assert sorted(tmp_path.iterdir()) == ([path] if source_kind == "file" else [])


@pytest.mark.parametrize("disk", [False, True])
def test_failure_discards_partial_output_and_returns_no_artifact(disk, tmp_path):
    secret = "PRIVATE CONTENT"
    result = StrictTextEncodingNormalizer(chunk_size=1).normalize(source=codecs.BOM_UTF16_LE + secret.encode("utf-16-le") + b"x", output_path=tmp_path / "normalized.csv" if disk else None)
    assert result.outcome is TextEncodingOutcome.FAILED
    assert result.data is result.path is None
    assert result.report.issues[0].code is TextEncodingFinding.DECODE_FAILED
    assert secret not in result.report.model_dump_json()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("disk", [False, True])
def test_changed_empty_text_is_still_a_valid_document(disk, tmp_path):
    result = StrictTextEncodingNormalizer().normalize(source=codecs.BOM_UTF8, output_path=tmp_path / "empty.txt" if disk else None)
    assert result.outcome is TextEncodingOutcome.CHANGED
    assert result.read_bytes() == b""


def test_legacy_encoding_is_a_worker_parameter():
    result = StrictTextEncodingNormalizer().normalize(b"caf\xe9", declared_encoding=" cp1252 ")  # type: ignore[arg-type]
    assert result.outcome is TextEncodingOutcome.CHANGED
    assert result.data == "café".encode("utf-8")


@pytest.mark.parametrize("disk", [False, True])
def test_returned_artifact_can_directly_feed_another_call(disk, tmp_path):
    worker = StrictTextEncodingNormalizer()
    first = worker.normalize(source=codecs.BOM_UTF8 + b"text", output_path=tmp_path / "first.txt" if disk else None)
    source = first.path if disk else first.data
    second = worker.normalize(source=source, output_path=tmp_path / "unnecessary.txt")
    assert second.outcome is TextEncodingOutcome.NO_CHANGE
    assert (second.data, second.path) == (first.data, first.path)
    assert second.read_bytes() == b"text"
    assert not (tmp_path / "unnecessary.txt").exists()
    if disk:
        assert first.path.exists()


def test_original_path_cannot_be_used_as_destination(tmp_path):
    path = tmp_path / "original.txt"
    original = codecs.BOM_UTF8 + b"text"
    path.write_bytes(original)
    with pytest.raises(FileExistsError):
        StrictTextEncodingNormalizer().normalize(source=path, output_path=path
        )
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_worker_delegates_resource_handling_to_the_shared_handler(monkeypatch):
    calls = []
    execute = SharedInputOutputHandler.execute

    def record_call(self, **kwargs):
        calls.append((kwargs["source"], kwargs["output_path"]))
        return execute(self, **kwargs)

    monkeypatch.setattr(SharedInputOutputHandler, "execute", record_call)
    request = dict(source=codecs.BOM_UTF8 + b"text", output_path=None)
    result = StrictTextEncodingNormalizer().normalize(**request)
    assert calls == [(request["source"], None)]
    assert result.read_bytes() == b"text"


def test_shared_worker_is_safe_to_use_for_independent_concurrent_calls():
    worker = StrictTextEncodingNormalizer(chunk_size=1)

    def run(index):
        text = f"document {index}: café"
        result = worker.normalize(source=codecs.BOM_UTF16_LE + text.encode("utf-16-le"), output_path=None)
        return result.read_bytes()

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(run, range(12)))
    assert results == [f"document {index}: café".encode("utf-8") for index in range(12)]


@pytest.mark.parametrize("declaration,error", [
    ("", ValueError), (" \t", ValueError), (1, TypeError), (b"utf-8", TypeError),
])
def test_invalid_encoding_parameters_are_rejected_before_io(declaration, error):
    with pytest.raises(error):
        DocumentNormalizer(workers=()).normalize(source=b"text", output_path=None, declared_encoding=declaration)


@pytest.mark.parametrize("invalid_request", [{}, BytesIO(b"text"), None])
def test_public_worker_requires_a_path_or_bytes(invalid_request):
    with pytest.raises(TypeError, match="source must be a path"):
        StrictTextEncodingNormalizer().normalize(invalid_request)


@pytest.mark.parametrize("source,output_path,error", [
    (object(), None, TypeError),
    (bytearray(b"text"), None, TypeError),
    (b"text", object(), TypeError),
    ("", None, ValueError),
    (b"text", "", ValueError),
])
def test_invalid_source_or_destination_is_rejected(source, output_path, error):
    with pytest.raises(error):
        DocumentNormalizer(workers=()).normalize(source=source, output_path=output_path)


def test_the_result_stays_in_memory_by_default():
    result = DocumentNormalizer(workers=()).normalize(b"text")
    assert result.data == b"text" and result.path is None


def test_request_and_result_are_read_only_and_report_contains_no_document_bytes():
    result = StrictTextEncodingNormalizer().normalize(codecs.BOM_UTF8 + b"secret text")
    assert result.outcome is result.report.outcome
    assert "secret text" not in result.report.model_dump_json()
    assert "secret text" not in repr(result)
    with pytest.raises(FrozenInstanceError):
        result.data = None  # type: ignore[misc]


@pytest.mark.parametrize("kwargs,error", [
    ({"report": "report"}, TypeError),
    ({"report": TextEncodingReport(outcome="changed", source_encoding="utf-8"), "data": object()}, TypeError),
    ({"report": TextEncodingReport(outcome="changed", source_encoding="utf-8"), "path": "out.txt"}, TypeError),
    ({"report": TextEncodingReport(outcome="changed", source_encoding="utf-8")}, ValueError),
    ({"report": TextEncodingReport(outcome="changed", source_encoding="utf-8"), "data": b"x", "path": Path("x")}, ValueError),
])
def test_result_rejects_invalid_or_missing_successful_artifacts(kwargs, error):
    with pytest.raises(error):
        NormalizationResult(**kwargs)


def test_failed_result_cannot_claim_a_usable_document():
    failed = StrictTextEncodingNormalizer().normalize(source=b"\xff", output_path=None
    )
    with pytest.raises(ValueError, match="failed result"):
        NormalizationResult(report=failed.report, data=b"bad")
