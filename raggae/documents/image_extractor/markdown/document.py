"""Pictures written inside a Markdown document, with markdown-it-py."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any, get_args
from ..models import (
    ExtractedImage,
    ImageExtractFinding,
    ImageExtractResult,
    ImageFindingCode,
)
from ..utils import (
    empty_region,
    failure,
    finding,
    finish,
    nothing_selected,
    picture_at,
    read_source,
    select_image_regions,
    unresolved,
)
from ...layout_analysis.models import LayoutAnalysisResult, LayoutRegion
from ...shared.artifacts import Artifact
from ...shared.markdown_text import (
    HTML_PICTURE,
    Place,
    inside,
    locate,
    owned,
    picture_parser,
    pictures,
    placed,
    source_lines,
)
from ...shared.sources import as_artifact
from ...normalization.models import TextEncoding


class MarkdownImageExtractor:
    """Return the pictures written inside a Markdown document, with markdown-it-py.

    Every Markdown image (``![alt](target)``, reference-style images included,
    in tables and links too) is found in document order; image syntax inside
    code is not an image. A picture written inside the file as a data URL
    (``data:image/png;base64,...``) comes back as its file: PNG, JPEG, TIFF,
    GIF, and WebP byte for byte (``original``), other raster formats as new
    files (``reencoded``), SVG as ``unsupported_image_type``. ``alt_text`` is
    the image's alt text, and ``page_index`` is always 0.

    A picture in another file (``photos/pump.png``, ``https://...``) is never
    opened or fetched: an informational ``reference_unresolved`` names it,
    without user names, passwords, queries, or fragments. Targets are kept
    exactly as written; markdown-it's link checks and percent-encoding, meant
    for rendered HTML, are turned off. Pictures written as raw HTML inside the
    Markdown are not read (``unsupported_content``).

    The source is decoded with ``encoding`` (UTF-8 by default), never guessed.

    With a layout: the pictures in each requested region, located as
    ``MarkdownLayoutAnalyzer`` locates them, by source lines and position within
    them. Without ``region_ids`` only image regions are used; explicit
    ``region_ids`` of any kind give the pictures inside them. The innermost
    selected region owns a picture; regions with the same location are both
    refused (``selection_overlap``); a picture region that is not in this
    document gets ``region_unresolved``, and lines without a picture ``empty``.
    """

    _INFORMATIONAL = frozenset(
        {
            ImageFindingCode.EMPTY,
            ImageFindingCode.REFERENCE_UNRESOLVED,
            ImageFindingCode.UNSUPPORTED_CONTENT,
        }
    )

    def __init__(self, *, encoding: TextEncoding = "utf-8") -> None:
        if not isinstance(encoding, str):
            raise TypeError("encoding must be a string")
        if encoding not in get_args(TextEncoding):
            raise ValueError(
                "encoding must be one of: " + ", ".join(get_args(TextEncoding))
            )
        self._encoding = encoding

    @property
    def name(self) -> str:
        return "image_extractor_markdown"

    async def extract_async(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> ImageExtractResult:
        """``extract``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(
            self.extract, source, layout=layout, region_ids=region_ids
        )

    def extract(
        self,
        source: Path | str | bytes | Artifact,
        *,
        layout: LayoutAnalysisResult | None = None,
        region_ids: Sequence[str] | None = None,
    ) -> ImageExtractResult:
        artifact = as_artifact(source)
        selected = select_image_regions(layout, region_ids)
        if selected == ():
            return nothing_selected(self.name, explicit=region_ids is not None)
        data = read_source(artifact, self.name, allow_empty=True)
        if isinstance(data, ImageExtractResult):
            return data
        try:
            text = data.decode(self._encoding, errors="strict")
        except UnicodeDecodeError:
            return failure(
                self.name,
                ImageFindingCode.DECODE_FAILED,
                "Source could not be decoded using the configured encoding.",
            )
        try:
            tokens = picture_parser().parse(text)
        except ImportError as error:
            raise ImportError(
                "Markdown image extraction requires: pip install 'raggae[text-markdown]'"
            ) from error
        written = pictures(tokens)
        html = [
            place
            for token, place in placed(tokens)
            if token.type in ("html_block", "html_inline")
            and HTML_PICTURE.search(token.content)
        ]
        if selected is not None:
            return self._regions(written, html, len(source_lines(text)), selected)

        images: list[ExtractedImage] = []
        findings: list[ImageExtractFinding] = []
        for token, _ in written:
            self._read(token, None, images, findings)
        if html:
            findings.append(self._html_pictures())
        if not written:
            findings.append(
                ImageExtractFinding(
                    code=ImageFindingCode.EMPTY, message="No pictures in the document."
                )
            )
        return finish(self.name, images, findings, 1, self._INFORMATIONAL)

    def _regions(
        self,
        written: list[tuple[Any, Place]],
        html: list[Place],
        line_count: int,
        selected: tuple[LayoutRegion, ...],
    ) -> ImageExtractResult:
        usable, problems = locate(selected, line_count, pictures=True)
        places = [place for _, place in usable]
        images: list[ExtractedImage] = []
        findings = [
            finding(ImageFindingCode(code), message, 0, region.id)
            for region, code, message in problems
        ]
        parts = owned(places, [place for _, place in written])
        completed = 0
        for (region, place), positions in zip(usable, parts, strict=True):
            if place[2] is not None and not positions:
                # The region is one picture, and these lines hold no such picture.
                findings.append(unresolved(region.id, 0))
                continue
            completed += 1
            for position in positions:
                self._read(written[position][0], region.id, images, findings)
            if not any(inside(at, place) for _, at in written):
                findings.append(empty_region(region.id, 0))
        if any(owned(places, html)):
            findings.append(self._html_pictures())
        return finish(self.name, images, findings, completed, self._INFORMATIONAL)

    @staticmethod
    def _read(
        token: Any,
        region_id: str | None,
        images: list[ExtractedImage],
        findings: list[ImageExtractFinding],
    ) -> None:
        """Add one picture to ``images``, or a finding saying why it has no file."""
        extracted = picture_at(
            str(token.attrs.get("src", "")), alt_text=token.content
        ).model_copy(update={"region_id": region_id})
        if isinstance(extracted, ExtractedImage):
            images.append(extracted)
        else:
            findings.append(extracted)

    @staticmethod
    def _html_pictures() -> ImageExtractFinding:
        return ImageExtractFinding(
            code=ImageFindingCode.UNSUPPORTED_CONTENT,
            message="Pictures written as HTML inside the Markdown were not read.",
        )
