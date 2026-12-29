"""The text worker's plain call: a path or bytes, its own encodings, and nothing else."""

import codecs
from concurrent.futures import ThreadPoolExecutor

import pytest

from raggae.documents.normalization import (
    DocumentNormalizer,
    NormalizationWorker,
    SharedInputOutputHandler,
    StrictTextEncodingNormalizer,
    TextEncodingReport,
)
from raggae.documents.shared.artifacts import Artifact


@pytest.mark.parametrize("disk", [False, True])
def test_a_path_a_str_and_bytes_give_identical_content_and_reports(disk, tmp_path):
    original = "item,price\r\nCafé,€12\r\n".encode("cp1252")
    source_path = tmp_path / "original.csv"
    source_path.write_bytes(original)
    worker = StrictTextEncodingNormalizer(chunk_size=1)
    results = [
        worker.normalize(
            source, declared_encoding="cp1252",
            output_path=tmp_path / f"out-{index}.csv" if disk else None,
        )
        for index, source in enumerate((source_path, str(source_path), original))
    ]
    assert {result.outcome for result in results} == {"changed"}
    assert results[0].report == results[1].report == results[2].report
    assert {result.read_bytes() for result in results} == {original.decode("cp1252").encode("utf-8")}
    assert source_path.read_bytes() == original
    assert not list(tmp_path.glob(".raggae-*.part"))


@pytest.mark.parametrize("target_encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-32", "cp1252", "iso-8859-1", "ascii"])
def test_every_existing_target(target_encoding):
    result = StrictTextEncodingNormalizer().normalize(
        codecs.BOM_UTF16_LE + "plain text".encode("utf-16-le"), target_encoding=target_encoding,
    )
    assert result.read_bytes() == "plain text".encode(target_encoding)
    assert isinstance(result.report, TextEncodingReport)


def test_no_change_gives_back_the_source_as_given(tmp_path):
    source = b"already UTF-8"
    destination = tmp_path / "unused.txt"
    result = StrictTextEncodingNormalizer().normalize(source, output_path=destination)
    assert result.outcome == "no_change"
    assert result.data is source
    assert not destination.exists()


def test_document_failure_still_returns_no_document_or_partial_file(tmp_path):
    destination = tmp_path / "failed.txt"
    result = StrictTextEncodingNormalizer(chunk_size=1).normalize(
        codecs.BOM_UTF16_LE + "private text".encode("utf-16-le") + b"x", output_path=destination,
    )
    assert result.outcome == "failed"
    assert result.data is result.path is None
    assert result.report.issues
    assert "private text" not in result.report.model_dump_json()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("source", [DocumentNormalizer(workers=()).normalize(source=b"text", output_path=None), Artifact(data=b"text"), bytearray(b"text"), object()])
def test_a_request_an_artifact_or_another_type_is_rejected_before_io(source, monkeypatch):
    def unexpected_io(*args, **kwargs):
        pytest.fail("a wrong source must be rejected before opening files")

    monkeypatch.setattr(SharedInputOutputHandler, "_open_source", unexpected_io)
    with pytest.raises(TypeError, match="source must be a path"):
        StrictTextEncodingNormalizer().normalize(source)  # type: ignore[arg-type]


@pytest.mark.parametrize("field,value", [
    ("declared_encoding", "UTF8"), ("declared_encoding", ""), ("declared_encoding", 123),
    ("target_encoding", "latin-1"), ("target_encoding", None),
])
def test_invalid_encodings_are_rejected_before_io(field, value, monkeypatch):
    def unexpected_io(*args, **kwargs):
        pytest.fail("invalid configuration must be rejected before opening files")

    monkeypatch.setattr(SharedInputOutputHandler, "execute", unexpected_io)
    with pytest.raises((TypeError, ValueError), match=field):
        StrictTextEncodingNormalizer().normalize(b"text", **{field: value})  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["declared_encodng", "password", "source_format", "chunk_size"])
def test_unknown_keywords_are_rejected(field):
    with pytest.raises(TypeError, match=field):
        StrictTextEncodingNormalizer().normalize(b"text", **{field: 1})  # type: ignore[arg-type]


def test_source_overwrite_protection(tmp_path):
    source = tmp_path / "original.txt"
    original = codecs.BOM_UTF8 + b"text"
    source.write_bytes(original)
    with pytest.raises(FileExistsError):
        StrictTextEncodingNormalizer().normalize(source, output_path=source)
    assert source.read_bytes() == original
    assert not list(tmp_path.glob(".raggae-*.part"))


def test_file_errors_are_not_hidden(tmp_path):
    with pytest.raises(FileNotFoundError):
        StrictTextEncodingNormalizer().normalize(tmp_path / "absent.txt")


def test_the_worker_fits_the_protocol_and_the_coordinator_passes_it_the_encodings():
    worker: NormalizationWorker = StrictTextEncodingNormalizer()
    assert isinstance(worker, NormalizationWorker)
    request = dict(source="café".encode("cp1252"), output_path=None, declared_encoding="cp1252")
    result = DocumentNormalizer(workers=(worker,)).normalize(**request)
    assert result.outcome == "changed"
    assert result.read_bytes() == "café".encode("utf-8")


def test_one_worker_serves_concurrent_calls():
    worker = StrictTextEncodingNormalizer(chunk_size=1)

    def run(index):
        return worker.normalize(f"document {index}: café".encode("cp1252"), declared_encoding="cp1252").read_bytes()

    with ThreadPoolExecutor(max_workers=4) as executor:
        actual = list(executor.map(run, range(12)))
    assert actual == [f"document {index}: café".encode("utf-8") for index in range(12)]
