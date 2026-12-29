"""Read Markdown prose and code, without rendering HTML or following links."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from ..models import FindingCode, TextBlock, TextReadFinding, TextReadResult
from ..utils.sources import (
    as_artifact,
    failure,
    nothing_selected,
    read_source_text,
    require_encoding,
    select_text_regions,
)
from ...layout_analysis.models import LayoutAnalysisResult, LayoutRegion
from ...shared.markdown_text import (
    Place,
    inline_text,
    locate,
    owned,
    parser,
    placed,
    source_lines,
)
from ...shared.artifacts import Artifact
from ...normalization.models import TextEncoding


class MarkdownTextReader:
    """Extract plain text from CommonMark plus tables and strikethrough.

    Paragraphs, headings, list paragraphs, code blocks, and table cells become
    separate blocks. Links contribute labels; images contribute alt text only.
    Raw HTML blocks and paragraphs containing inline HTML are explicitly omitted.
    No HTML rendering, code execution, network access, OCR, or resource policy is
    introduced.

    With a layout from ``MarkdownLayoutAnalyzer``, the selected regions give the
    same blocks, each naming its region: a list region gives one block per item
    paragraph. A region that is a picture inside its lines is refused, as the
    image extractor returns it with its alt text.
    """

    def __init__(self, *, encoding: TextEncoding = "utf-8") -> None:
        self._encoding: TextEncoding = require_encoding(encoding)

    @property
    def name(self) -> str:
        return "text_reader_markdown"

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

        try:
            markdown = parser()
        except ImportError as error:
            raise ImportError(
                "Markdown text reading requires: pip install 'raggae[text-markdown]'"
            ) from error

        try:
            contents = self._contents(markdown.parse(text))
        except (ValueError, RecursionError):
            return failure(
                self.name, FindingCode.PARSE_FAILED, "Markdown could not be parsed."
            )
        if selected is not None:
            return self._read_regions(contents, selected, len(source_lines(text)))

        blocks = tuple(
            TextBlock(text=content, page_index=0) for content, _ in contents if content
        )
        html_omitted = any(content is None for content, _ in contents)
        findings: tuple[TextReadFinding, ...] = ()
        if html_omitted:
            findings = (self._note(FindingCode.HTML_OMITTED),)
        elif not blocks:
            findings = (self._note(FindingCode.EMPTY),)
        return TextReadResult(
            reader=self.name,
            outcome=("partial" if blocks else "failed") if html_omitted else "success",
            blocks=blocks,
            findings=findings,
        )

    def _read_regions(
        self,
        contents: list[tuple[str | None, Place]],
        selected: tuple[LayoutRegion, ...],
        line_count: int,
    ) -> TextReadResult:
        usable, problems = locate(selected, line_count)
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
        incomplete = bool(problems)
        parts = owned([place for _, place in usable], [place for _, place in contents])
        for (region, _), positions in zip(usable, parts, strict=True):
            texts = [contents[position][0] for position in positions]
            blocks.extend(
                TextBlock(text=content, page_index=0, region_id=region.id)
                for content in texts
                if content
            )
            if None in texts:
                incomplete = True
                findings.append(self._note(FindingCode.HTML_OMITTED, region.id))
            elif not any(texts):
                findings.append(self._note(FindingCode.EMPTY, region.id))
        return TextReadResult(
            reader=self.name,
            outcome=("partial" if incomplete else "success") if usable else "failed",
            blocks=tuple(blocks),
            findings=tuple(findings),
        )

    @staticmethod
    def _contents(tokens: Sequence[Any]) -> list[tuple[str | None, Place]]:
        """Each paragraph, heading, code block and table cell with its lines; None for raw HTML."""
        contents: list[tuple[str | None, Place]] = []
        for token, place in placed(tokens):
            if token.type == "inline":
                contents.append((inline_text(token.children or []), place))
            elif token.type in ("fence", "code_block"):
                contents.append((token.content, place))
            elif token.type == "html_block":
                contents.append((None, place))
        return contents

    @staticmethod
    def _note(code: FindingCode, region_id: str | None = None) -> TextReadFinding:
        messages = {
            FindingCode.HTML_OMITTED: (
                "Raw HTML blocks and paragraphs containing inline HTML were not read."
            ),
            FindingCode.EMPTY: (
                "Source contains no extractable Markdown text."
                if region_id is None
                else "Region contains no extractable Markdown text."
            ),
        }
        return TextReadFinding(
            code=code, message=messages[code], page_index=0, region_id=region_id
        )
