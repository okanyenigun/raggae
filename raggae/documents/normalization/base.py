"""The shared interface for independently usable normalization workers."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from .models import NormalizationResult, NormalizationSource


@runtime_checkable
class NormalizationWorker(Protocol):
    """Normalize one document, given as a path or bytes, in memory or into ``output_path``.

    A worker may take keywords of its own (a password, encodings). Concrete
    workers retain their precise report annotations. Successful calls return the
    changed or original document (``data`` or ``path``); failed calls return
    neither.
    """

    @property
    def name(self) -> str: ...

    async def normalize_async(
        self, source: NormalizationSource, *, output_path: Path | str | None = None
    ) -> NormalizationResult: ...

    def normalize(
        self, source: NormalizationSource, *, output_path: Path | str | None = None
    ) -> NormalizationResult: ...
