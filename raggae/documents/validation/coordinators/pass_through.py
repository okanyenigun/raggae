"""The inspector of a pipeline that skips validation: it only finds the document's format."""

from pathlib import Path
from ..checks.content_type.signature import SignatureContentTypeDetector
from ..checks.utils import normalize_extension
from ..schemas.decision import Decision
from ..schemas.report import DocumentValidationReport
from ..schemas.result import CheckOutcome
from ..shared import SUPPORTED_FORMATS


class PassThroughDocumentInspector:
    """Find the format the later stages need, without checking or rejecting the document.

    ``DocumentPipeline(inspector=False)`` uses it. The report has the one fact the
    later stages read, ``detected_format``, and no findings or checks; its
    decision is always ``accept``, which here means "not checked". The format
    comes from the file's first bytes, or from its extension when the bytes do
    not show a supported one. When neither does, the fact is left out.
    """

    def __init__(self) -> None:
        self._detector = SignatureContentTypeDetector()

    def validate(
        self,
        path: Path | str,
        submitted_filename: str | None = None,
        password: str | None = None,
    ) -> DocumentValidationReport:
        """The report with the format; ``password`` is accepted as by ``DocumentInspector``, and not used."""
        target, claimed = self._target(path, submitted_filename)
        return self._report(self._detector.check(target, claimed), claimed)

    async def validate_async(
        self,
        path: Path | str,
        submitted_filename: str | None = None,
        password: str | None = None,
    ) -> DocumentValidationReport:
        """``validate`` for async callers, awaiting the detector's ``check_async``."""
        target, claimed = self._target(path, submitted_filename)
        return self._report(await self._detector.check_async(target, claimed), claimed)

    @staticmethod
    def _target(
        path: Path | str, submitted_filename: str | None
    ) -> tuple[Path, str | None]:
        """The file, and the extension of the name it was submitted under, or of its own."""
        if not isinstance(path, (Path, str)):
            raise TypeError("path must be a Path or str")
        target = Path(path)
        name = target.name if submitted_filename is None else submitted_filename
        suffix = Path(name).suffix
        return target, normalize_extension(suffix) if suffix else None

    @staticmethod
    def _report(outcome: CheckOutcome, claimed: str | None) -> DocumentValidationReport:
        detected = outcome.facts.get("detected_format")
        # An Office file whose parts are not named in its first bytes is detected as a plain zip.
        found = next(
            (
                format_
                for format_ in (detected, claimed)
                if format_ in SUPPORTED_FORMATS
            ),
            None,
        )
        return DocumentValidationReport(
            decision=Decision.ACCEPT,
            facts={} if found is None else {"detected_format": found},
        )
