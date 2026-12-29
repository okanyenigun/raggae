"""One contract for the layout stage of a pipeline."""

from pathlib import Path
from typing import Protocol, runtime_checkable
from ..report import DocumentLayoutReport
from ...shared.artifacts import Artifact


@runtime_checkable
class DocumentLayout(Protocol):
    """Map a document of any format, and study the map for the later stages.

    The later stages read the report's ``layout`` (the regions to read and
    extract by), ``reading_order``, ``relationships`` and ``repeated_margins``;
    any of the last three may be None. A report whose layout is
    ``not_applicable`` or ``failed`` makes them take the document as a whole.
    A worker for one format is a ``RegionAnalyzer`` instead. ``analyze_async``
    gives ``analyze``'s report for async callers.
    """

    def analyze(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
    ) -> DocumentLayoutReport: ...

    async def analyze_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        source_format: str | None = None,
    ) -> DocumentLayoutReport: ...
