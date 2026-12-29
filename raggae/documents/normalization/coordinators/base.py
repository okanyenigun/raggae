"""One contract for the normalizers a pipeline can prepare documents with."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..models import (
    DocumentNormalizationReport,
    NormalizationResult,
    NormalizationSource,
    TextEncoding,
)


@runtime_checkable
class Normalizer(Protocol):
    """Prepare a document for the later stages, which read the copy it returns.

    The result holds the document, ``data`` or ``path``, unless the outcome is
    ``failed``. The later stages read text files as plain UTF-8.
    ``normalize_async`` gives ``normalize``'s result for async callers.
    """

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
        source_format: str | None = None,
        password: str | None = None,
        declared_encoding: TextEncoding | None = None,
        target_encoding: TextEncoding = "utf-8",
    ) -> NormalizationResult[DocumentNormalizationReport]: ...

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
        source_format: str | None = None,
        password: str | None = None,
        declared_encoding: TextEncoding | None = None,
        target_encoding: TextEncoding = "utf-8",
    ) -> NormalizationResult[DocumentNormalizationReport]: ...
