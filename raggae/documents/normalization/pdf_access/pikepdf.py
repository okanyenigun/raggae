"""Create an unencrypted working copy only when a PDF needs a password."""

import asyncio
from pathlib import Path
import pikepdf
from functools import partial
from typing import BinaryIO
from .models import PdfAccessFinding, PdfAccessIssue, PdfAccessOutcome, PdfAccessReport
from ..io import SharedInputOutputHandler
from ..models import NormalizationResult, NormalizationSource


class PdfDecryptionNormalizer:
    """Open strictly, without repairing, sanitizing, or modifying the original."""

    def __init__(self) -> None:
        self._io_handler = SharedInputOutputHandler()

    @property
    def name(self) -> str:
        return "normalization_pdf_decryption"

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
        password: str | None = None,
    ) -> NormalizationResult[PdfAccessReport]:
        """``normalize``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(
            self.normalize, source, output_path=output_path, password=password
        )

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
        password: str | None = None,
    ) -> NormalizationResult[PdfAccessReport]:
        """Normalize ``source`` (a path or bytes) in memory, or into ``output_path`` when given.

        ``password`` opens an encrypted PDF; an unencrypted one is returned unchanged.
        """
        if password is not None and not isinstance(password, str):
            raise TypeError("password must be a string or None")
        return self._io_handler.execute(
            source=source,
            output_path=output_path,
            transform=partial(self._transform, password=password),
        )

    def _transform(
        self, source: BinaryIO, output: BinaryIO, *, password: str | None
    ) -> PdfAccessReport:
        try:
            document = self._open(source, password="")
        except pikepdf.PasswordError:
            return self._unlock(source, output, password)
        except (pikepdf.PdfError, ValueError):
            return self._failure(
                PdfAccessFinding.DECODE_FAILED, "PDF could not be opened strictly."
            )
        with document:
            try:
                return PdfAccessReport(
                    outcome=PdfAccessOutcome.NO_CHANGE,
                    source_encrypted=bool(document.is_encrypted),
                    password_required=False,
                    page_count=len(document.pages),
                )
            except (pikepdf.PdfError, ValueError):
                return self._failure(
                    PdfAccessFinding.DECODE_FAILED, "PDF could not be read strictly."
                )

    def _unlock(
        self, source: BinaryIO, output: BinaryIO, password: str | None
    ) -> PdfAccessReport:
        if password is None or password == "":
            return self._failure(
                PdfAccessFinding.PASSWORD_REQUIRED,
                "PDF requires a non-empty password.",
                source_encrypted=True,
                password_required=True,
            )
        source.seek(0)
        try:
            document = self._open(source, password=password)
        except pikepdf.PasswordError:
            return self._failure(
                PdfAccessFinding.DECRYPT_FAILED,
                "PDF could not be opened with the supplied password.",
                source_encrypted=True,
                password_required=True,
            )
        except (pikepdf.PdfError, ValueError):
            return self._failure(
                PdfAccessFinding.DECODE_FAILED,
                "PDF could not be opened strictly.",
                source_encrypted=True,
                password_required=True,
            )
        with document:
            try:
                page_count = len(document.pages)
            except (pikepdf.PdfError, ValueError):
                return self._failure(
                    PdfAccessFinding.DECODE_FAILED,
                    "PDF could not be read strictly.",
                    source_encrypted=True,
                    password_required=True,
                )
            try:
                document.save(output, encryption=False)
            except (pikepdf.PdfError, TypeError, ValueError):
                return self._failure(
                    PdfAccessFinding.ENCODE_FAILED,
                    "Unlocked PDF could not be encoded.",
                    source_encrypted=True,
                    password_required=True,
                    page_count=page_count,
                )
        return PdfAccessReport(
            outcome=PdfAccessOutcome.CHANGED,
            source_encrypted=True,
            password_required=True,
            page_count=page_count,
        )

    @staticmethod
    def _open(source: BinaryIO, *, password: str) -> pikepdf.Pdf:
        return pikepdf.Pdf.open(
            source,
            password=password,
            attempt_recovery=False,
            allow_overwriting_input=False,
        )

    @staticmethod
    def _failure(
        code: PdfAccessFinding,
        message: str,
        *,
        source_encrypted: bool | None = None,
        password_required: bool | None = None,
        page_count: int | None = None,
    ) -> PdfAccessReport:
        return PdfAccessReport(
            outcome=PdfAccessOutcome.FAILED,
            source_encrypted=source_encrypted,
            password_required=password_required,
            page_count=page_count,
            issues=(PdfAccessIssue(code=code, message=message),),
        )
