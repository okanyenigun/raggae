"""Locate native Word body structure without rendering pages or extracting text."""

import asyncio
from pathlib import Path
from io import BytesIO
from stat import S_ISREG
from typing import Any
from zipfile import BadZipFile, ZipFile
from .policy import DocxLayoutPolicy
from ...models import (
    DocxBodyLocation,
    DocxElementLocation,
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutRegion,
    LayoutSurface,
    RegionKind,
)
from ...utils import resolve_source
from ....shared.artifacts import Artifact
from ....shared.captions import is_caption
from ....shared.docx_text import (
    DRAWINGS,
    M,
    TEXT_BOX,
    V,
    Notes,
    own_text,
    walk,
)


class _RegionLimit(Exception):
    """The policy allows no more regions."""


class DocxLayoutAnalyzer:
    """Map body paragraphs, styled headings, tables, embedded images, text boxes and notes.

    Tables are atomic blocks. Image locators can point inside a table or paragraph;
    native_order is traversal sequence, not rendered or semantic reading order.
    A text box's paragraphs, tables and pictures are regions of their own, after the
    paragraph or table it is drawn in. So is each footnote and endnote, after the
    paragraph or table that refers to it, located in its own part. Headers, footers
    and comments are not mapped: they are not part of the text.
    A paragraph in Word's Caption style, or one that starts like a caption
    ("Table 1: Staff"), is a ``caption`` region.

    Configure it with a ``DocxLayoutPolicy``, or with the policy's fields as keywords
    (``DocxLayoutAnalyzer(max_regions=2_000)``), not both.
    """

    def __init__(self, policy: DocxLayoutPolicy | None = None, **settings: Any) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a DocxLayoutPolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else DocxLayoutPolicy(**settings)

    @property
    def policy(self) -> DocxLayoutPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_docx"

    async def analyze_async(
        self, source: Path | str | bytes | Artifact
    ) -> LayoutAnalysisResult:
        """``analyze``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.analyze, source)

    def analyze(self, source: Path | str | bytes | Artifact) -> LayoutAnalysisResult:
        source = resolve_source(source)
        try:
            if source.path is not None:
                path = source.path
                info = path.stat()
                if not S_ISREG(info.st_mode):
                    return self._failure(
                        "source_unreadable", "Source must be a regular file."
                    )
                if info.st_size > self._policy.max_source_bytes:
                    return self._failure(
                        "source_too_large", "Source exceeds the configured byte limit."
                    )
                with path.open("rb") as stream:
                    data = stream.read(self._policy.max_source_bytes + 1)
            else:
                assert source.data is not None
                data = source.data
        except OSError:
            return self._failure("source_unreadable", "Source could not be read.")
        if len(data) > self._policy.max_source_bytes:
            return self._failure(
                "source_too_large", "Source exceeds the configured byte limit."
            )
        try:
            with ZipFile(BytesIO(data)) as archive:
                entries = archive.infolist()
                if (
                    len(entries) > self._policy.max_archive_entries
                    or sum(entry.file_size for entry in entries)
                    > self._policy.max_expanded_bytes
                ):
                    return self._failure(
                        "archive_limit",
                        "ZIP entry count or declared expanded size exceeds the limit.",
                    )
                if len({entry.filename for entry in entries}) != len(entries):
                    return self._failure(
                        "decode_failed", "ZIP package contains duplicate part names."
                    )
                if "[Content_Types].xml" not in archive.namelist():
                    return self._failure(
                        "decode_failed", "Source is not an Office document package."
                    )
        except BadZipFile:
            return self._failure(
                "decode_failed", "Source is not a readable DOCX package."
            )
        try:
            from docx import Document
            from docx.opc.exceptions import PackageNotFoundError
            from lxml.etree import LxmlError
        except ImportError as error:
            raise ImportError(
                "Word layout requires: pip install 'raggae[layout-docx]'"
            ) from error
        try:
            document = Document(BytesIO(data))
        except (BadZipFile, PackageNotFoundError, LxmlError, ValueError, KeyError):
            return self._failure(
                "decode_failed", "Source could not be opened as a Word document."
            )
        return self._locate(document)

    def _locate(self, document: Any) -> LayoutAnalysisResult:
        from docx.oxml.ns import qn
        from docx.text.paragraph import Paragraph

        part = str(document.part.partname).lstrip("/")
        surface = LayoutSurface(
            id_="body", kind="flow", location=DocxBodyLocation(part=part)
        )
        regions: list[LayoutRegion] = []
        findings: list[LayoutFinding] = []
        notes = Notes(document)

        def add(kind: RegionKind, indexes: tuple[int, ...], where: str = part) -> None:
            if len(regions) >= self._policy.max_regions:
                raise _RegionLimit
            regions.append(
                LayoutRegion(
                    id=f"body-r{len(regions) + 1}",
                    surface_id=surface.id_,
                    kind=kind,
                    location=DocxElementLocation(part=where, child_indexes=indexes),
                    native_order=len(regions),
                )
            )

        def finding(code: str, message: str, region: bool = False) -> None:
            findings.append(
                LayoutFinding(
                    code=f"layout.docx.{code}",
                    surface_id="body",
                    region_id=regions[-1].id if region else None,
                    message=message,
                )
            )

        def map_block(
            block: Any, indexes: tuple[int, ...], pictures: bool = True
        ) -> RegionKind | None:
            """Add the block's region, then those of what is drawn in it."""
            kind: RegionKind | None = None
            if block.tag == qn("w:tbl"):
                kind = "table"
            elif block.tag == qn("w:p"):
                if text := own_text(block).strip():
                    kind = self._paragraph_kind(Paragraph(block, document), text)
            elif len(block) == 0 and block.tag != qn("w:altChunk"):
                return None  # A bookmark's end, or another mark between blocks.
            else:
                add("unknown", indexes)
                finding(
                    "unsupported_block",
                    "A body container was located but its contents were not interpreted.",
                )
                return "unknown"
            if kind is not None:
                add(kind, indexes)
            # Exact child-index locators, including pictures inside tables,
            # without duplicating cell text.
            for node, path in walk(block, DRAWINGS):
                if node.tag in DRAWINGS:
                    map_drawing(node, indexes + path, pictures)
            return kind

        def map_drawing(node: Any, indexes: tuple[int, ...], pictures: bool) -> None:
            """Add the region of a picture, and those of a text box's paragraphs and tables."""
            boxes = [
                (box, path) for box, path in walk(node, TEXT_BOX) if box.tag in TEXT_BOX
            ]
            blips = [
                blip
                for blip, _ in walk(node, TEXT_BOX)
                if blip.tag in (qn("a:blip"), f"{V}imagedata")
            ]
            if pictures and (blips or not boxes):
                embedded = blips[0].get(qn("r:embed")) if len(blips) == 1 else None
                relation = document.part.rels.get(embedded) if embedded else None
                image = (
                    relation is not None
                    and not relation.is_external
                    and relation.target_part.content_type.startswith("image/")
                )
                add("image" if image else "unknown", indexes)
                if not image or any(True for _ in node.iter(qn("wp:anchor"))):
                    finding(
                        "drawing_partial",
                        "Drawing placement or contents require rendering or additional interpretation.",
                        region=True,
                    )
            for box, path in boxes:
                for index, block in enumerate(box):
                    # A picture beside the text box brings those inside it along.
                    map_block(block, (*indexes, *path, index), pictures and not blips)

        waiting: list[tuple[str, int]] = []  # Notes, by their part and place there.
        placed: set[tuple[str, int]] = set()

        def map_notes() -> None:
            for where, index in waiting:
                add("text", (index,), where)
            waiting.clear()

        previous: RegionKind | None = None
        try:
            for index, block in enumerate(document.element.body):
                if block.tag == qn("w:sectPr"):
                    continue
                # A caption's notes come after its table or picture, not in between.
                if previous != "caption" or (
                    block.tag == qn("w:p") and own_text(block).strip()
                ):
                    map_notes()
                kind = map_block(block, (index,))
                previous = kind or previous
                if kind == "unknown":
                    continue  # The notes are read with the container.
                for where, place, _ in notes.of(block)[0]:
                    if (where, place) not in placed:
                        placed.add((where, place))
                        waiting.append((where, place))
            map_notes()
        except _RegionLimit:
            finding(
                "region_limit",
                "Remaining body content was not analyzed: region limit reached.",
            )
        unread = {qn("w:altChunk"), qn("w:object"), f"{M}oMath"}
        if any(node.tag in unread for node in document.element.body.iter()):
            finding(
                "additional_content",
                "Equations, embedded objects or imported documents need additional readers.",
            )
        return LayoutAnalysisResult(
            outcome="partial" if findings else "success",
            surfaces=(surface,),
            regions=tuple(regions),
            findings=tuple(findings),
        )

    @staticmethod
    def _paragraph_kind(paragraph: Any, text: str) -> RegionKind:
        from docx.oxml.ns import qn

        direct = paragraph._p.find("./" + qn("w:pPr") + "/" + qn("w:outlineLvl"))
        if direct is not None and direct.get(qn("w:val")) in tuple(
            str(level) for level in range(9)
        ):
            return "heading"
        style, visited = paragraph.style, set()
        while style is not None and style.style_id not in visited:
            visited.add(style.style_id)
            if style.style_id == "Title" or style.style_id in {
                f"Heading{level}" for level in range(1, 10)
            }:
                return "heading"
            # The name is English in every language version of Word; the ID is not.
            if (style.name or "").lower() == "caption":
                return "caption"
            style = style.base_style
        return "caption" if is_caption(text) else "text"

    @staticmethod
    def _failure(code: str, message: str) -> LayoutAnalysisResult:
        return LayoutAnalysisResult(
            outcome="failed",
            findings=(LayoutFinding(code=f"layout.docx.{code}", message=message),),
        )
