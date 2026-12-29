"""One contract for the inspectors a pipeline can validate documents with."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..schemas.report import DocumentValidationReport


@runtime_checkable
class Inspector(Protocol):
    """Decide whether a document is accepted, and find the facts the later stages need.

    The later stages read one fact from the report, ``detected_format``.
    ``validate_async`` gives ``validate``'s report for async callers.
    """

    def validate(
        self,
        path: Path | str,
        submitted_filename: str | None = None,
        password: str | None = None,
    ) -> DocumentValidationReport: ...

    async def validate_async(
        self,
        path: Path | str,
        submitted_filename: str | None = None,
        password: str | None = None,
    ) -> DocumentValidationReport: ...
