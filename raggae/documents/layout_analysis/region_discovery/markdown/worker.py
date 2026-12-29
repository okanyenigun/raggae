"""Locate a Markdown document's blocks by their source lines, with markdown-it-py."""

import asyncio
from collections import defaultdict
from itertools import groupby
from pathlib import Path
from stat import S_ISREG
from typing import Any
from .policy import MarkdownLayoutPolicy
from ...models import (
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutRegion,
    LayoutSurface,
    MarkdownDocumentLocation,
    MarkdownLinesLocation,
    RegionKind,
)
from ...utils import resolve_source
from ....shared.artifacts import Artifact
from ....shared.captions import is_caption
from ....shared.markdown_text import (
    HTML_PICTURE,
    HTML_TABLE,
    Place,
    picture_parser,
    pictures,
    placed,
    source_lines,
)


class MarkdownLayoutAnalyzer:
    """Map a UTF-8 Markdown document's blocks in source order, never their final text.

    Each top-level heading, paragraph, list, quote, code block and table is one
    region, located by its source lines. A table inside a list or quote is a
    region of its own, and the list or quote continues in another region after
    it, so no line is in two of these regions. Blocks of raw HTML are
    ``unknown`` regions, and link definitions are ``text``. Separator lines
    (``---``) are not mapped.

    Each picture is an ``image`` region, right after the region whose lines
    hold it. A paragraph with nothing but pictures written inside the file
    (``![alt](data:image/png;base64,...)``) is mapped as its pictures only;
    one that names another file (``![alt](photos/lamp.png)``) is also a text
    region, because its line is all the document holds of that picture.

    A paragraph that starts like a caption ("Table 1: Staff") is a ``caption``
    region. Tables and pictures written as HTML are not mapped, with a finding.

    Configure it with a ``MarkdownLayoutPolicy``, or with the policy's fields as
    keywords (``MarkdownLayoutAnalyzer(max_regions=1_000)``), not both.
    """

    _KINDS: dict[str, RegionKind] = {
        "heading_open": "heading",
        "paragraph_open": "text",
        "bullet_list_open": "text",
        "ordered_list_open": "text",
        "blockquote_open": "text",
        "fence": "text",
        "code_block": "text",
        "html_block": "unknown",
    }
    # What a paragraph may hold around its pictures and still be only pictures.
    _AROUND_PICTURES = frozenset({"softbreak", "hardbreak", "link_open", "link_close"})

    def __init__(
        self, policy: MarkdownLayoutPolicy | None = None, **settings: Any
    ) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a MarkdownLayoutPolicy or its fields as keywords, not both"
            )
        self._policy = (
            policy if policy is not None else MarkdownLayoutPolicy(**settings)
        )

    @property
    def policy(self) -> MarkdownLayoutPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_markdown"

    async def analyze_async(
        self, source: Path | str | bytes | Artifact
    ) -> LayoutAnalysisResult:
        """``analyze``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.analyze, source)

    def analyze(self, source: Path | str | bytes | Artifact) -> LayoutAnalysisResult:
        source = resolve_source(source)
        limit = self._policy.max_source_bytes
        try:
            if source.path is not None:
                info = source.path.stat()
                if not S_ISREG(info.st_mode):
                    return self._failure(
                        "source_unreadable", "Source must be a regular file."
                    )
                if info.st_size > limit:
                    return self._failure(
                        "source_too_large", "Source exceeds the byte limit."
                    )
                with source.path.open("rb") as stream:
                    data = stream.read(limit + 1)
            else:
                assert source.data is not None
                data = source.data
        except OSError:
            return self._failure("source_unreadable", "Source could not be read.")
        if len(data) > limit:
            return self._failure("source_too_large", "Source exceeds the byte limit.")
        try:
            text = data.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError:
            return self._failure(
                "encoding_unsupported",
                "Source must be UTF-8; convert other encodings explicitly before analysis.",
            )
        try:
            markdown = picture_parser()
        except ImportError as error:
            raise ImportError(
                "Markdown layout requires: pip install 'raggae[layout-markdown]'"
            ) from error
        definitions: dict[str, Any] = {}
        try:
            tokens = markdown.parse(text, definitions)
        except (ValueError, RecursionError):
            return self._failure("parse_failed", "Markdown could not be parsed.")
        return self._locate(
            source_lines(text), tokens, definitions.get("references", {}).values()
        )

    def _locate(
        self, lines: list[str], tokens: list[Any], definitions: Any
    ) -> LayoutAnalysisResult:
        surface = LayoutSurface(
            id_="markdown", kind="flow", location=MarkdownDocumentLocation()
        )
        # Each line's block. A later claim takes lines from an earlier one, so a
        # table inside a list takes its own lines out of the list.
        block_of = [-1] * len(lines)
        kinds: list[RegionKind | None] = []

        def claim(span: list[int], kind: RegionKind | None) -> None:
            for line in range(span[0], min(span[1], len(lines))):
                block_of[line] = len(kinds)
            kinds.append(kind)

        previous = ""
        for token in tokens:
            if token.map:
                if token.type == "table_open":
                    claim(token.map, "table")
                elif token.level == 0 and token.type == "hr":
                    claim(token.map, None)
                elif token.level == 0 and token.type in self._KINDS:
                    claim(token.map, self._KINDS[token.type])
                elif previous == "paragraph_open" and self._only_pictures(token):
                    claim(token.map, "image")
                elif (
                    previous == "paragraph_open"
                    and token.level == 1
                    and not any(child.type == "image" for child in token.children)
                    and is_caption(self._words(token))
                ):
                    claim(token.map, "caption")
            previous = token.type
        for definition in definitions:
            # ![alt][name] points here: the picture's bytes, not text.
            if self._embedded(definition["href"]):
                claim(definition["map"], None)

        pictures_at: dict[int, list[Place]] = defaultdict(list)
        for _, place in pictures(tokens):
            pictures_at[place[0]].append(place)
        found: list[tuple[RegionKind, Place]] = []
        for block, numbers in groupby(range(len(lines)), key=block_of.__getitem__):
            run = list(numbers)
            written = [n for n in run if lines[n].replace(">", "").strip()]
            # Lines in no block are link definitions, or blank.
            kind = "text" if block == -1 else kinds[block]
            if written and kind is not None and kind != "image":
                found.append((kind, (written[0] + 1, written[-1] + 1, None)))
            for line in run:
                found.extend(("image", place) for place in pictures_at[line + 1])

        findings: list[LayoutFinding] = []
        if any(
            token.type in ("html_block", "html_inline")
            and (HTML_TABLE.search(token.content) or HTML_PICTURE.search(token.content))
            for token, _ in placed(tokens)
        ):
            findings.append(
                self._finding(
                    "raw_html",
                    "Tables and pictures written as HTML inside the Markdown were not mapped.",
                    surface.id_,
                )
            )
        if len(found) > self._policy.max_regions:
            findings.append(
                self._finding(
                    "region_limit",
                    "Remaining blocks were not mapped: region limit reached.",
                    surface.id_,
                )
            )
        return LayoutAnalysisResult(
            outcome="partial" if findings else "success",
            surfaces=(surface,),
            regions=tuple(
                LayoutRegion(
                    id=f"markdown-r{order + 1}",
                    surface_id=surface.id_,
                    kind=kind,
                    location=MarkdownLinesLocation(
                        first_line=first, last_line=last, image_index=index
                    ),
                    native_order=order,
                )
                for order, (kind, (first, last, index)) in enumerate(
                    found[: self._policy.max_regions]
                )
            ),
            findings=tuple(findings),
        )

    @staticmethod
    def _words(inline: Any) -> str:
        """A paragraph's text without its marks."""
        return "".join(
            {"softbreak": " ", "hardbreak": "\n"}.get(token.type, token.content)
            for token in inline.children
        )

    @classmethod
    def _only_pictures(cls, inline: Any) -> bool:
        """Whether a paragraph's text is nothing but pictures written inside the file."""
        images = [token for token in inline.children or [] if token.type == "image"]
        return bool(images) and all(
            cls._embedded(token.attrs.get("src", ""))
            if token.type == "image"
            else token.type in cls._AROUND_PICTURES
            or (token.type == "text" and not token.content.strip())
            for token in inline.children
        )

    @staticmethod
    def _embedded(target: Any) -> bool:
        return str(target).lower().startswith("data:")

    @staticmethod
    def _finding(
        code: str, message: str, surface_id: str | None = None
    ) -> LayoutFinding:
        return LayoutFinding(
            code=f"layout.markdown.{code}", message=message, surface_id=surface_id
        )

    @classmethod
    def _failure(cls, code: str, message: str) -> LayoutAnalysisResult:
        return LayoutAnalysisResult(
            outcome="failed", findings=(cls._finding(code, message),)
        )
