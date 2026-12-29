"""The password reaches only the workers that take one, never the documents they return."""

from io import BytesIO
from typing import Literal

import pikepdf
import pytest
from pydantic import BaseModel

from raggae.documents.normalization import (
    DocumentNormalizer, NormalizationResult, PdfDecryptionNormalizer,
)
from .helpers import source_bytes
from .test_pdf_access import encoded_pdf


class Report(BaseModel):
    outcome: Literal["changed", "no_change"]


@pytest.mark.parametrize("disk", [False, True])
@pytest.mark.parametrize("intermediate", [False, True])
def test_decryption_chain_does_not_forward_original_password(disk, intermediate, tmp_path):
    seen = []

    class Observer:
        name = "observer"

        async def normalize_async(self, source, *, output_path=None):
            return self.normalize(source, output_path=output_path)

        def normalize(self, source, *, output_path=None):
            seen.append(source)
            if isinstance(source, bytes):
                return NormalizationResult(report=Report(outcome="no_change"), data=source)
            return NormalizationResult(report=Report(outcome="no_change"), path=source)

    result = DocumentNormalizer(
        workers=(PdfDecryptionNormalizer(), Observer()),
        intermediate_dir=tmp_path if intermediate else None,
    ).normalize(
        encoded_pdf(user="original-secret"), source_format="pdf", password="original-secret",  # ggignore: synthetic fixture password.
        output_path=tmp_path / "final.pdf" if disk else None,
    )
    assert result.outcome == "changed"
    # The next worker gets the decrypted copy, which opens without a password.
    with pikepdf.Pdf.open(BytesIO(source_bytes(seen[0]))) as decrypted:
        assert not decrypted.is_encrypted
    assert "original-secret" not in repr(result)


def test_only_a_worker_naming_a_password_parameter_gets_it():
    calls = []

    class Keyed:
        name = "keyed"

        async def normalize_async(self, source, *, output_path=None, password=None):
            return self.normalize(source, output_path=output_path, password=password)

        def normalize(self, source, *, output_path=None, password=None):
            calls.append(password)
            return NormalizationResult(report=Report(outcome="no_change"), data=source)

    class Plain(Keyed):
        name = "plain"

        def normalize(self, source, *, output_path=None, **options):
            calls.append(options)
            return NormalizationResult(report=Report(outcome="no_change"), data=source)

    DocumentNormalizer(workers=(Keyed(), Plain())).normalize(
        b"data", password="secret",  # ggignore: synthetic fixture password.
    )
    assert calls == ["secret", {}]


@pytest.mark.parametrize("password", [123, True, b"secret"])
def test_a_password_that_is_not_a_string_is_rejected(password):
    with pytest.raises(TypeError, match="password"):
        DocumentNormalizer(workers=()).normalize(b"data", password=password)
