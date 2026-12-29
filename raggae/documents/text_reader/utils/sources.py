"""Format-neutral source handling shared by whole-source text readers."""

from collections.abc import Callable, Sequence
from functools import wraps
from pathlib import Path
from stat import S_ISREG
from typing import Any, get_args
from ..models import FindingCode, TextReadFinding, TextReadResult
from ...layout_analysis.models import LayoutAnalysisResult, LayoutRegion
from ...shared.artifacts import Artifact
from ...normalization.models import TextEncoding
from ...shared.sources import as_artifact, select_regions

# The region kinds that hold running text: what a text reader reads when given no region IDs.
TEXT_KINDS = frozenset({"text", "heading", "caption", "unknown"})


def select_text_regions(
    layout: LayoutAnalysisResult | None, region_ids: Sequence[str] | None
) -> tuple[LayoutRegion, ...] | None:
    """None without a layout; the text, heading, caption and unknown regions when no IDs are given; else exactly the IDs.

    Table and image regions are left to the table and image extractors, so a
    table is not read twice. Explicit IDs are honoured whatever their kind, so
    a caller can still read the text of a table or, with OCR, of a picture.
    """
    selected = select_regions(layout, region_ids)
    if selected is not None and region_ids is None:
        selected = tuple(region for region in selected if region.kind in TEXT_KINDS)
    return selected


def require_encoding(encoding: TextEncoding) -> TextEncoding:
    if not isinstance(encoding, str):
        raise TypeError("encoding must be a string")
    if encoding not in get_args(TextEncoding):
        raise ValueError(
            "encoding must be one of: " + ", ".join(get_args(TextEncoding))
        )
    return encoding


def failure(
    reader: str, code: FindingCode, message: str, *, page_index: int | None = None
) -> TextReadResult:
    return TextReadResult(
        reader=reader,
        outcome="failed",
        findings=(
            TextReadFinding(
                code=code,
                message=message,
                page_index=page_index,
            ),
        ),
    )


def nothing_selected(reader: str) -> TextReadResult:
    """A valid request for zero regions: success, with a finding saying nothing was read."""
    return TextReadResult(
        reader=reader,
        outcome="success",
        findings=(
            TextReadFinding(
                code=FindingCode.NOTHING_SELECTED,
                message="No regions were selected, so nothing was read.",
            ),
        ),
    )


def reads_whole_documents[**P](
    read: Callable[P, TextReadResult],
) -> Callable[P, TextReadResult]:
    """Decorate the ``read`` of a reader that cannot read by region.

    Given a layout and no ``region_ids``, it reads the whole document, and a
    ``layout_not_used`` finding says so. Named regions are still refused: a
    caller who asked for some regions must not get the rest.
    """

    @wraps(read)
    def whole(*args: P.args, **kwargs: P.kwargs) -> TextReadResult:
        layout: Any = kwargs.get("layout")
        if layout is None or kwargs.get("region_ids") is not None:
            return read(*args, **kwargs)
        select_text_regions(layout, None)  # Only to check it.
        kwargs["layout"] = None
        result = read(*args, **kwargs)
        if result.outcome not in ("success", "partial"):
            return result
        note = TextReadFinding(
            code=FindingCode.LAYOUT_NOT_USED,
            message="This reader reads whole documents, so the layout was not used.",
        )
        return result.model_copy(update={"findings": (*result.findings, note)})

    return whole


def prepare_source(
    source: Path | str | bytes | Artifact,
    *,
    reader: str,
    layout: LayoutAnalysisResult | None,
    region_ids: Sequence[str] | None,
    unsupported_message: str,
) -> Artifact | TextReadResult:
    """Resolve input and reject unsupported layout selection before source IO."""
    source = as_artifact(source)
    selected = select_text_regions(layout, region_ids)
    if selected is None:
        return source
    # A whole-document reader has no regions: named ones are refused, even when
    # none is named (then one finding without a region).
    return TextReadResult(
        reader=reader,
        outcome="failed",
        findings=tuple(
            TextReadFinding(
                code=FindingCode.SELECTION_UNSUPPORTED,
                message=unsupported_message,
                region_id=region.id,
            )
            for region in selected
        )
        or (
            TextReadFinding(
                code=FindingCode.SELECTION_UNSUPPORTED,
                message=unsupported_message,
            ),
        ),
    )


def read_source_text(
    source: Artifact, *, encoding: TextEncoding, reader: str
) -> str | TextReadResult:
    """Read and strictly decode a regular file or in-memory source."""
    try:
        if source.path is not None and not S_ISREG(source.path.stat().st_mode):
            return failure(
                reader, FindingCode.SOURCE_UNREADABLE, "Source must be a regular file."
            )
        data = source.read_bytes()
    except OSError:
        return failure(
            reader, FindingCode.SOURCE_UNREADABLE, "Source could not be read."
        )
    try:
        return data.decode(encoding, errors="strict")
    except UnicodeDecodeError:
        return failure(
            reader,
            FindingCode.DECODE_FAILED,
            "Source could not be decoded using the configured encoding.",
        )
