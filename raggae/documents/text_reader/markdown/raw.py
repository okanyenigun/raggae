"""Read literal Markdown source without parsing, rendering, or rewriting it."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from ..utils.sources import (
    as_artifact,
    nothing_selected,
    read_source_text,
    require_encoding,
    select_text_regions,
)
from ..models import (
    FindingCode,
    TextBlock,
    TextContentFormat,
    TextReadFinding,
    TextReadResult,
)
from ...layout_analysis.models import LayoutAnalysisResult, LayoutRegion
from ...shared.artifacts import Artifact
from ...shared.markdown_text import locate, source_lines
from ...normalization.models import TextEncoding


class RawMarkdownTextReader:
    """Return the decoded Markdown source as it is written.

    Without a layout, the complete source is one block. With a layout from
    ``MarkdownLayoutAnalyzer``, each selected region's lines are one block,
    without the line ending after the last of them; a region that is a picture
    inside its lines is refused, as the image extractor returns it.

    Preserve markup, whitespace, line endings, raw HTML, and link destinations.
    Nothing is parsed, rendered, fetched, executed, or sanitized, and this
    worker requires no optional parser.
    """

    def __init__(self, *, encoding: TextEncoding = "utf-8") -> None:
        self._encoding: TextEncoding = require_encoding(encoding)

    @property
    def name(self) -> str:
        return "text_reader_raw_markdown"

    async def read_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TextReadResult:
        """``read``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(
            self.read, source, layout=layout, region_ids=region_ids
        )

    def read(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> TextReadResult:
        artifact = as_artifact(source)
        selected = select_text_regions(layout, region_ids)
        if selected == ():
            return nothing_selected(self.name)
        text = read_source_text(artifact, encoding=self._encoding, reader=self.name)
        if isinstance(text, TextReadResult):
            return text
        if selected is not None:
            return self._read_regions(text, selected)

        if not text:
            return TextReadResult(
                reader=self.name,
                outcome="success",
                findings=(
                    TextReadFinding(
                        code=FindingCode.EMPTY,
                        message="Source contains no decoded characters.",
                        page_index=0,
                    ),
                ),
            )
        return TextReadResult(
            reader=self.name,
            outcome="success",
            blocks=(
                TextBlock(
                    text=text, page_index=0, content_format=TextContentFormat.MARKDOWN
                ),
            ),
        )

    def _read_regions(
        self, text: str, selected: tuple[LayoutRegion, ...]
    ) -> TextReadResult:
        lines = source_lines(text)
        usable, problems = locate(selected, len(lines))
        blocks: list[TextBlock] = []
        findings = [
            TextReadFinding(
                code=FindingCode(code),
                message=message,
                region_id=region.id,
                page_index=0,
            )
            for region, code, message in problems
        ]
        for region, (first, last, _) in usable:
            content = "".join(lines[first - 1 : last]).rstrip("\r\n")
            if content.strip():
                blocks.append(
                    TextBlock(
                        text=content,
                        page_index=0,
                        region_id=region.id,
                        content_format=TextContentFormat.MARKDOWN,
                    )
                )
            else:
                findings.append(
                    TextReadFinding(
                        code=FindingCode.EMPTY,
                        message="Region contains only blank lines.",
                        region_id=region.id,
                        page_index=0,
                    )
                )
        return TextReadResult(
            reader=self.name,
            outcome=("partial" if problems else "success") if usable else "failed",
            blocks=tuple(blocks),
            findings=tuple(findings),
        )
