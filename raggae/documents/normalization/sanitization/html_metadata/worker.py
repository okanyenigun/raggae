"""Remove selected HTML meta tags without rewriting the rest of the document."""

import asyncio
from pathlib import Path
from typing import BinaryIO
from .parser import MetadataParser
from .models import (
    HtmlMetadataFinding,
    HtmlMetadataIssue,
    HtmlMetadataOutcome,
    HtmlMetadataReport,
)
from ...io import SharedInputOutputHandler
from ...utils import write_all_bytes
from ...models import NormalizationResult, NormalizationSource


class HtmlMetadataSanitizer:
    """Opt-in authoring/description meta-tag removal, not active-content cleanup."""

    def __init__(self) -> None:
        self._io_handler = SharedInputOutputHandler()

    @property
    def name(self) -> str:
        return "normalization_html_metadata"

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[HtmlMetadataReport]:
        """``normalize``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.normalize, source, output_path=output_path)

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[HtmlMetadataReport]:
        """Normalize ``source`` (a path or bytes) in memory, or into ``output_path`` when given."""
        return self._io_handler.execute(
            source=source,
            output_path=output_path,
            transform=self._transform,
        )

    def _transform(self, source: BinaryIO, output: BinaryIO) -> HtmlMetadataReport:
        try:
            text = source.read().decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return self._failure(
                HtmlMetadataFinding.DECODE_FAILED, "HTML source must be valid UTF-8."
            )
        parser = MetadataParser(text)
        try:
            parser.feed(text)
            parser.close()
        except (ValueError, AssertionError):
            return self._failure(
                HtmlMetadataFinding.SANITIZATION_FAILED,
                "HTML metadata could not be removed.",
            )
        if not parser.removals:
            return HtmlMetadataReport(outcome=HtmlMetadataOutcome.NO_CHANGE)
        # Remove only the recognized start-tag spans. Rebuilding HTML would
        # unnecessarily change unrelated attributes, entities, and formatting.
        pieces = []
        offset = 0
        for start, end in parser.removals:
            pieces.append(text[offset:start])
            offset = end
        pieces.append(text[offset:])
        try:
            data = "".join(pieces).encode("utf-8", errors="strict")
        except UnicodeEncodeError:
            return self._failure(
                HtmlMetadataFinding.ENCODE_FAILED,
                "Sanitized HTML could not be encoded.",
            )
        write_all_bytes(output, data)
        return HtmlMetadataReport(
            outcome=HtmlMetadataOutcome.CHANGED,
            removed_tags=len(parser.removals),
        )

    @staticmethod
    def _failure(code: HtmlMetadataFinding, message: str) -> HtmlMetadataReport:
        return HtmlMetadataReport(
            outcome=HtmlMetadataOutcome.FAILED,
            issues=(HtmlMetadataIssue(code=code, message=message),),
        )
