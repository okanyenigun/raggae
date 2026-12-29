"""validate_async runs the same checks, in the same order, as validate, awaiting each worker's check_async."""

import asyncio

import pikepdf
import pytest

from raggae.documents.shared.artifacts import Artifact
from raggae.documents.validation import DocumentInspector, StrictFilenameValidator
from raggae.documents.validation.schemas.result import CheckOutcome


class AsyncOnly:
    """A real worker whose check must not be called; check_async records the call and delegates."""

    def __init__(self, worker, calls):
        self._worker, self._calls = worker, calls

    def __getattr__(self, name):
        return getattr(self._worker, name)

    def check(self, *args, **kwargs):
        raise AssertionError(f"{self._worker.name}: check called during validate_async")

    async def check_async(self, *args, **kwargs):
        self._calls.append(self._worker.name)
        return await self._worker.check_async(*args, **kwargs)


def inspector(calls, **options):
    defaults = DocumentInspector(**options)
    workers = {
        "filename_validator": AsyncOnly(defaults._filename_validator, calls),
        "identity_probe": AsyncOnly(defaults._identity_probe, calls),
        "content_type_detector": AsyncOnly(defaults._content_type_detector, calls),
        "encryption_probe": AsyncOnly(defaults._encryption_probe, calls),
        "resource_probes": tuple(AsyncOnly(worker, calls) for worker in defaults._resource_probes),
        "active_content_probes": tuple(AsyncOnly(worker, calls) for worker in defaults._active_content_probes),
        "capability_probes": AsyncOnly(defaults._capability_probes, calls),
    }
    return DocumentInspector(**workers, **options)


@pytest.fixture
def pdf(tmp_path):
    def make(name="report.pdf", password=None):
        path = tmp_path / name
        with pikepdf.Pdf.new() as document:
            document.add_blank_page()
            document.save(path, encryption=pikepdf.Encryption(owner="o", user=password) if password else False)
        return path

    return make


@pytest.mark.parametrize("case", ["text", "pdf", "rejected", "locked"])
def test_validate_async_gives_the_same_report_and_order_as_validate(tmp_path, pdf, case):
    password = None
    if case == "text":
        source = tmp_path / "note.txt"
        source.write_text("Hello\n")
    elif case == "rejected":
        source = tmp_path / "note.exe"
        source.write_text("Hello\n")
    elif case == "locked":
        source, password = pdf(password="secret"), "secret"
    else:
        source = pdf()
    async_calls = []
    expected = DocumentInspector().validate(source, password=password)
    result = asyncio.run(inspector(async_calls).validate_async(source, password=password))
    # The digest fact makes the reports comparable: same file, same checks.
    assert result == expected
    # Each check that ran went through its worker's check_async, in report order.
    assert async_calls and async_calls == [check.check for check in result.checks if check.ran]


def test_a_custom_natively_async_worker_is_awaited(tmp_path):
    source = tmp_path / "note.txt"
    source.write_text("Hello\n")

    class Remote(StrictFilenameValidator):
        def check(self, filename):
            raise AssertionError("check called")

        async def check_async(self, filename):
            await asyncio.sleep(0)
            return CheckOutcome()

    report = asyncio.run(DocumentInspector(filename_validator=Remote()).validate_async(source))
    assert report.accepted


def test_caller_errors_are_the_same(tmp_path):
    with pytest.raises(TypeError, match="path must be a Path or str"):
        asyncio.run(DocumentInspector().validate_async(Artifact(path=tmp_path / "a.txt")))  # type: ignore[arg-type]
