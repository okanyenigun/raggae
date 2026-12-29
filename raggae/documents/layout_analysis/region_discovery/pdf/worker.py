"""Locate native PDF content without rewriting the source or running OCR."""

import asyncio
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from pathlib import Path
from io import BytesIO
from math import inf
from stat import S_ISREG
from typing import TYPE_CHECKING, Any
from .drawings import TextPiece, drawn_figures
from .policy import PdfLayoutPolicy
from .scanned import DPI, scanned_parts
from ....shared.pdfium import PDFIUM
from ....shared.pdf_geometry import contains_center, displayed_crop, local_box
from ....shared.pdf_open_tables import open_tables
from ...models import (
    BoundingBox,
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutRegion,
    LayoutSurface,
    PdfPageLocation,
    RegionKind,
)
from ...utils import resolve_source
from ....shared.artifacts import Artifact, password_message
from ....shared.captions import is_caption
from ....shared.pages import PdfPages
from ....shared.scans import page_picture

if TYPE_CHECKING:
    from pdfplumber.page import Page


class NativePdfLayoutAnalyzer:
    """Find candidate text blocks, raster image placements, drawn figures, and tables with drawn lines.

    A table has closed cells, or horizontal lines only: one above and one below its
    header and at least one more, over rows of short texts in columns.

    A chart or diagram drawn with lines, bars or curves is an ``image`` region, with the
    texts around it that belong to it, such as the numbers of an axis. Its words are one
    ``text`` region inside it.

    A text block that starts like a caption ("Table 1: Staff") is a ``caption`` region.
    A block ends where it would cover the text beside it, such as another column, and
    blocks that still share a character, such as a paragraph and its footnote mark, are
    one region: a text reader gives no text for regions that share characters.

    In a tagged PDF, each region's native_order is its position in the tag
    structure: the earliest tagged content inside it, in depth-first tree
    order, then its first character's place in the content stream. Regions
    holding no tagged content (untagged text, artifacts such as running
    headers) keep native_order=None.

    In an untagged PDF, native_order is the drawing order: the place of the
    region's first character in the content stream. Images have no stream
    position and keep native_order=None. Drawing order follows the producer,
    not the author: reliable from typesetting tools, close to arbitrary from
    layout software.

    On a page with more objects than ``max_objects_per_page``, only text and raster images
    are found; one with more characters and raster images than that has no regions.

    With ``scanned_tables=True``, tables with closed cells are looked for on scanned pages
    too: a page without stored text that one picture covers to at least 80%. The page is
    drawn and searched on your machine (``pip install 'raggae[table-ocr]'``), also when it
    is up to 10 degrees crooked. Beside the page's ``image`` region, each table is a
    ``table`` region, and each part of the page above, between and below them is
    ``unknown``: it holds text that only OCR can read. ``native_order`` is their order from
    top to bottom. A table with other writing at its height is not found, and is
    part of the ``unknown`` region around it. A page without tables keeps only its picture.

    Limits bound source size, page processing and post-parse grouping work.
    They do not impose a hard memory/time limit on pdfminer parsing itself;
    hostile PDFs require application-level process isolation.

    Configure it with a ``PdfLayoutPolicy``, or with the policy's fields as keywords
    (``NativePdfLayoutAnalyzer(max_pages=20)``), not both.
    """

    def __init__(self, policy: PdfLayoutPolicy | None = None, **settings: Any) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a PdfLayoutPolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else PdfLayoutPolicy(**settings)

    @property
    def policy(self) -> PdfLayoutPolicy:
        return self._policy

    @property
    def name(self) -> str:
        return "layout_analysis_native_pdf"

    async def analyze_async(
        self,
        source: Path | str | bytes | Artifact,
    ) -> LayoutAnalysisResult:
        """``analyze``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.analyze, source)

    def analyze(
        self,
        source: Path | str | bytes | Artifact,
    ) -> LayoutAnalysisResult:
        source = resolve_source(source)
        try:
            if source.path is not None:
                info = source.path.stat()
                if not S_ISREG(info.st_mode):
                    return self._failure(
                        "source_unreadable", "Source must be a regular file."
                    )
                if info.st_size > self._policy.max_source_bytes:
                    return self._failure(
                        "source_too_large", "Source exceeds the configured byte limit."
                    )
                with source.path.open("rb") as stream:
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
        if not data:
            return self._failure("decode_failed", "Source is empty.")
        if b"%PDF-" not in data[:1024]:
            return LayoutAnalysisResult(
                outcome="not_applicable",
                findings=(
                    LayoutFinding(
                        code="layout.pdf.not_applicable",
                        message="Source has no PDF header.",
                    ),
                ),
            )
        return self._analyze_pdf(data, source.password)

    def _analyze_pdf(self, data: bytes, password: str | None) -> LayoutAnalysisResult:
        try:
            import pdfplumber
            from pdfminer.pdfdocument import PDFPasswordIncorrect
            from pdfminer.pdfpage import PDFPage
            from pdfminer.pdftypes import PDFException
            from pdfminer.psparser import PSException
            from pdfplumber.page import Page
            from pdfplumber.utils.exceptions import (
                MalformedPDFException,
                PdfminerException,
            )
        except ImportError as error:
            raise ImportError(
                "PDF layout requires: pip install 'raggae[layout-pdf]'"
            ) from error

        parse_errors = (
            PdfminerException,
            MalformedPDFException,
            PDFException,
            PSException,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            OverflowError,
            RecursionError,
        )
        surfaces: list[LayoutSurface] = []
        regions: list[LayoutRegion] = []
        findings: list[LayoutFinding] = []
        with BytesIO(data) as stream:
            try:
                document = pdfplumber.open(
                    stream, password=password, strict_metadata=True
                )
            except parse_errors as error:
                cause = (
                    error.args[0]
                    if isinstance(error, PdfminerException) and error.args
                    else error
                )
                if isinstance(cause, PDFPasswordIncorrect):
                    code = "password_required" if not password else "invalid_password"
                    return self._failure(code, password_message(password))
                return self._failure("decode_failed", "PDF could not be opened.")
            tagged = "StructTreeRoot" in document.doc.catalog
            next_order = 0
            try:
                # PDF.pages materializes the entire page tree. Iterate the backend's
                # pages instead, stopping after at most one look-ahead page.
                for number, raw_page in enumerate(
                    PDFPage.create_pages(document.doc), 1
                ):
                    if number > self._policy.max_pages:
                        findings.append(
                            LayoutFinding(
                                code="layout.pdf.page_limit",
                                message="Remaining pages were not analyzed: page limit reached.",
                            )
                        )
                        break
                    page = None
                    try:
                        page = Page(document, raw_page, page_number=number)
                        # None: untagged, so regions follow drawing order.
                        tree: dict[int, int] | None = None
                        if tagged:
                            tree = {}
                            try:
                                tree = self._tree_positions(page)
                            # pdfplumber's structure parser asserts and iterates
                            # over malformed trees; the page itself stays usable.
                            except (*parse_errors, AssertionError, StopIteration):
                                findings.append(
                                    LayoutFinding(
                                        code="layout.pdf.structure_unreadable",
                                        surface_id=f"page-{number}",
                                        message="The page's tag structure could not be read; its regions have no native order.",
                                    )
                                )
                        surface, page_regions, page_findings = self._analyze_page(
                            page, tree, next_order
                        )
                        if self._policy.scanned_tables:
                            page_regions = self._scanned(
                                data,
                                password,
                                number,
                                surface,
                                page_regions,
                                next_order,
                            )
                    except parse_errors:
                        findings.append(
                            LayoutFinding(
                                code="layout.pdf.page_unreadable",
                                message=f"PDF page {number} could not be analyzed.",
                            )
                        )
                    else:
                        surfaces.append(surface)
                        regions.extend(page_regions)
                        findings.extend(page_findings)
                        next_order = 1 + max(
                            (
                                region.native_order
                                for region in page_regions
                                if region.native_order is not None
                            ),
                            default=next_order - 1,
                        )
                    finally:
                        if page is not None:
                            page.close()
            except parse_errors:
                findings.append(
                    LayoutFinding(
                        code="layout.pdf.decode_failed",
                        message="PDF page traversal could not finish.",
                    )
                )
            finally:
                # PDF.close() also visits PDF.pages. We own/close the external
                # stream above and close each constructed page, without that traversal.
                document.flush_cache()
        if not surfaces:
            return LayoutAnalysisResult(
                outcome="failed",
                findings=tuple(findings)
                or (
                    LayoutFinding(
                        code="layout.pdf.no_pages",
                        message="PDF contains no usable pages.",
                    ),
                ),
            )
        return LayoutAnalysisResult(
            outcome="partial" if findings else "success",
            surfaces=tuple(surfaces),
            regions=tuple(regions),
            findings=tuple(findings),
        )

    def _analyze_page(
        self,
        page: "Page",
        tree: dict[int, int] | None,
        first_order: int,
    ) -> tuple[LayoutSurface, list[LayoutRegion], list[LayoutFinding]]:
        crop, unit = displayed_crop(page)
        width, height = (crop[2] - crop[0]) * unit, (crop[3] - crop[1]) * unit
        surface = LayoutSurface(
            id_=f"page-{page.page_number}",
            location=PdfPageLocation(page_number=page.page_number),
            width=width,
            height=height,
        )
        limit = self._policy.max_objects_per_page
        if len(page.chars) + len(page.images) > limit:
            return (
                surface,
                [],
                [
                    LayoutFinding(
                        code="layout.pdf.object_limit",
                        surface_id=surface.id_,
                        message="Page regions were not analyzed: object limit exceeded.",
                    )
                ],
            )
        findings: list[LayoutFinding] = []
        if sum(len(objects) for objects in page.objects.values()) > limit:
            page = page.filter(lambda obj: obj["object_type"] in ("char", "image"))
            findings.append(
                LayoutFinding(
                    code="layout.pdf.object_limit",
                    surface_id=surface.id_,
                    message="Tables and drawn figures were not looked for, only text and stored pictures: object limit exceeded.",
                )
            )
        view = page.crop(crop)
        closed = view.find_tables()
        page_words = view.extract_words()
        tables = [table.bbox for table in open_tables(view.edges, page_words, closed)]
        tables += [
            table.bbox
            for table in closed
            if not any(contains_center(box, table.bbox) for box in tables)
        ]
        placements = view.images
        chars = [self._box(char) for char in view.chars]
        blocks = self._blocks(page_words, chars, tables)
        figures: list[BoundingBox] = []
        if view.lines or view.rects or view.curves:
            figures = drawn_figures(
                crop,
                (*view.lines, *view.rects, *view.curves),
                [self._box(word) for word in page_words],
                [
                    (box, len(held))
                    for box, held in self._text_lines(
                        sorted(
                            (self._box(w) for w in page_words if w["upright"]),
                            key=lambda box: (box[1], box[0]),
                        ),
                        0.7,
                    )
                ],
                blocks,
                tables,
                [self._box(image) for image in placements],
            )
        if figures:
            # A chart's grid can look like a table, and a diagram can have pictures in it.
            tables = [box for box in tables if not self._within(box, figures)]
            placements = [
                image
                for image in placements
                if not self._within(self._box(image), figures)
            ]
            blocks = self._blocks(page_words, chars, [*tables, *figures])
        candidates: list[tuple[RegionKind, BoundingBox]] = [
            ("table", box) for box in tables
        ]
        candidates.extend(("image", self._box(image)) for image in placements)
        candidates.extend(
            ("caption" if block.caption else "text", block.box) for block in blocks
        )
        for figure in figures:
            candidates.append(("image", figure))
            inside = [
                box
                for word in page_words
                if contains_center(figure, box := self._box(word))
            ]
            if inside:
                candidates.append(("text", self._around(inside)))
        positions = self._native_positions(candidates, placements, view.chars, tree)
        located: list[tuple[RegionKind, BoundingBox, tuple[int, int] | None]] = [
            (kind, local, position)
            for (kind, box), position in zip(candidates, positions)
            if (local := local_box(box, crop, unit)) is not None
        ]
        ranks = {
            position: first_order + rank
            for rank, position in enumerate(
                sorted({position for _, _, position in located if position is not None})
            )
        }
        regions = [
            LayoutRegion(
                id=f"{surface.id_}-r{index}",
                surface_id=surface.id_,
                kind=kind,
                bbox=box,
                native_order=None if position is None else ranks[position],
            )
            for index, (kind, box, position) in enumerate(
                sorted(located, key=lambda item: (item[1][1], item[1][0], item[0])), 1
            )
        ]
        images = [region for region in regions if region.kind == "image"]
        if images and (
            not view.chars
            or any(
                image.bbox is not None
                and (image.bbox[2] - image.bbox[0]) * (image.bbox[3] - image.bbox[1])
                >= width * height * 0.8
                for image in images
            )
        ):
            findings.append(
                LayoutFinding(
                    code="layout.pdf.image_content_unanalyzed",
                    surface_id=surface.id_,
                    message="Image-dominated content may contain text or tables; its internal layout was not analyzed.",
                )
            )
        if any(
            not self._within(self._box(shape), [*tables, *figures])
            for shape in (*view.lines, *view.rects, *view.curves)
        ):
            findings.append(
                LayoutFinding(
                    code="layout.pdf.vector_content_unclassified",
                    surface_id=surface.id_,
                    message="Drawing objects outside detected tables and figures were not classified as regions.",
                )
            )
        if page.page_obj.attrs.get("Annots"):
            findings.append(
                LayoutFinding(
                    code="layout.pdf.annotations_unanalyzed",
                    surface_id=surface.id_,
                    message="Annotation and form appearances were not analyzed.",
                )
            )
        view.close()
        return surface, regions, findings

    @staticmethod
    def _scanned(
        data: bytes,
        password: str | None,
        number: int,
        surface: LayoutSurface,
        regions: list[LayoutRegion],
        first_order: int,
    ) -> list[LayoutRegion]:
        """The regions of a scanned page with its tables and the parts around them; any other page's as they are."""
        picture = page_picture(surface, regions)
        if picture is None or any(region.kind != "image" for region in regions):
            return regions
        import pypdfium2 as pdfium

        assert surface.width is not None and surface.height is not None
        with PDFIUM:
            try:
                document = pdfium.PdfDocument(data, password=password)
            except pdfium.PdfiumError:
                return regions
            try:
                page = document[number - 1]
                unit = surface.width / page.get_width()
                page.close()
                image, _ = PdfPages(document, [unit] * len(document), DPI).render(
                    number - 1
                )
            except (pdfium.PdfiumError, RuntimeError, IndexError):
                return regions
            finally:
                document.close()
        with image:
            parts = scanned_parts(image)
            across, down = surface.width / image.width, surface.height / image.height
        if not parts:
            return regions
        found = [
            region.model_copy(update={"native_order": first_order})
            if region is picture
            else region
            for region in regions
        ]
        for index, (is_table, (left, top, right, bottom)) in enumerate(parts, 1):
            found.append(
                LayoutRegion(
                    id=f"{surface.id_}-r{len(regions) + index}",
                    surface_id=surface.id_,
                    kind="table" if is_table else "unknown",
                    bbox=(left * across, top * down, right * across, bottom * down),
                    native_order=first_order + index,
                )
            )
        return found

    @classmethod
    def _blocks(
        cls,
        words: list[dict[str, Any]],
        chars: list[BoundingBox],
        areas: list[BoundingBox],
    ) -> list[TextPiece]:
        """The text blocks of the words outside ``areas``."""
        horizontal: list[BoundingBox] = []
        vertical: list[BoundingBox] = []
        starts: list[tuple[float, float, str]] = []
        for word in words:
            box = cls._box(word)
            if cls._within(box, areas):
                continue
            if word["upright"]:
                horizontal.append(box)
                starts.append((box[1], box[0], word["text"]))
            else:
                vertical.append((box[1], box[0], box[3], box[2]))
        starts.sort()
        blocks = cls._text_blocks(horizontal)
        blocks.extend(
            (box[1], box[0], box[3], box[2]) for box in cls._text_blocks(vertical)
        )
        pieces = []
        for box in cls._joined(blocks, chars):
            inside = [
                word
                for word in (*horizontal, *((b[1], b[0], b[3], b[2]) for b in vertical))
                if contains_center(box, word)
            ]
            pieces.append(
                TextPiece(
                    box=box,
                    words=len(inside),
                    lines=len({round(word[1] / 3) for word in inside}),
                    caption=is_caption(cls._first_line(box, starts)),
                )
            )
        return pieces

    @staticmethod
    def _tree_positions(page: "Page") -> dict[int, int]:
        """Number the page's marked-content IDs in depth-first tag order.

        pdfplumber lists an element's own content IDs apart from its child
        elements, so an element's own content is taken before its children.
        """
        positions: dict[int, int] = {}
        pending = list(reversed(page.structure_tree))
        while pending:
            element = pending.pop()
            for mcid in element.get("mcids") or ():
                positions.setdefault(mcid, len(positions))
            pending.extend(reversed(element.get("children") or ()))
        return positions

    def _native_positions(
        self,
        candidates: list[tuple[RegionKind, BoundingBox]],
        images: list[dict[str, Any]],
        chars: list[dict[str, Any]],
        tree: dict[int, int] | None,
    ) -> list[tuple[int, int] | None]:
        """Return each candidate's (tag position, stream position), or None.

        With a tree (a tagged PDF), text and tables use the tagged characters
        inside them, and the stream position orders regions sharing one tagged
        element; an image uses its own content ID and comes before text in the
        same marked content, and a drawn figure has none. Without one (an untagged PDF), text and tables use
        the stream position of their first character alone; images have no
        stream position and get None.
        """
        if tree is not None and not tree:
            return [None] * len(candidates)
        # Character centres sorted by height, so each candidate scans only its
        # own band (inclusive bounds, as in contains_center).
        marks = sorted(
            (
                (float(char["top"]) + float(char["bottom"])) / 2,
                (float(char["x0"]) + float(char["x1"])) / 2,
                0 if tree is None else tree[char["mcid"]],
                index,
            )
            for index, char in enumerate(chars)
            if tree is None or char.get("mcid") in tree
        )
        heights = [centre_y for centre_y, *_ in marks]
        image_ids = iter(images)
        positions: list[tuple[int, int] | None] = []
        for kind, (left, top, right, bottom) in candidates:
            if kind == "image":
                # The drawn figures come after the images.
                mcid = next(image_ids, {}).get("mcid")
                if tree is not None and mcid in tree:
                    positions.append((tree[mcid], -1))
                else:
                    positions.append(None)
                continue
            band = marks[bisect_left(heights, top) : bisect_right(heights, bottom)]
            positions.append(
                min(
                    (
                        (position, index)
                        for _, centre_x, position, index in band
                        if left <= centre_x <= right
                    ),
                    default=None,
                )
            )
        return positions

    @staticmethod
    def _first_line(block: BoundingBox, words: list[tuple[float, float, str]]) -> str:
        """The first line of a text block, from the page's words as (top, left, text), sorted."""
        band = words[
            bisect_left(words, (block[1],)) : bisect_right(words, (block[1] + 3, inf))
        ]
        line = sorted((left, text) for _, left, text in band if block[0] <= left)
        return " ".join(text for left, text in line if left < block[2])

    @classmethod
    def _text_lines(
        cls, words: list[BoundingBox], gap: float, smallest: float = 0
    ) -> list[tuple[BoundingBox, list[int]]]:
        """Sorted words as lines, cut at gaps wider than ``gap`` times their height."""
        rows: list[list[int]] = []
        for index, word in enumerate(words):
            if rows and abs(word[1] - words[rows[-1][0]][1]) <= 3:
                rows[-1].append(index)
            else:
                rows.append([index])

        # Each line with the indexes of its words.
        lines: list[tuple[BoundingBox, list[int]]] = []
        for row in rows:
            current: BoundingBox | None = None
            held: list[int] = []
            for index in sorted(row, key=lambda index: words[index][0]):
                word = words[index]
                if current is not None:
                    height = min(current[3] - current[1], word[3] - word[1])
                    if word[0] - current[2] <= max(smallest, height * gap):
                        current = cls._union(current, word)
                        held.append(index)
                        continue
                    lines.append((current, held))
                current, held = word, [index]
            if current is not None:
                lines.append((current, held))
        return lines

    @classmethod
    def _text_blocks(cls, words: list[BoundingBox]) -> list[BoundingBox]:
        """Join words into lines, then nearby left-aligned lines into blocks.

        A wide horizontal gap splits columns. Different indentations may stay as
        separate blocks; this is preferable to joining unrelated neighbouring text.
        For the same reason, a line that would make a block cover another word starts
        a new block, unless the word is as narrow as a footnote mark or an index.
        Input is in unscaled PDF units and is horizontal (swap axes for vertical text).
        """
        words = sorted(words, key=lambda box: (box[1], box[0]))
        lines = cls._text_lines(words, 1.5, 6)
        tops = [word[1] for word in words]
        tallest = max((word[3] - word[1] for word in words), default=0)

        def covers_others(box: BoundingBox, top: float, held: set[int]) -> bool:
            """Whether ``box``, from ``top`` down, holds a word that is not in ``held``."""
            return any(
                index not in held
                and words[index][2] - words[index][0]
                > 2 * (words[index][3] - words[index][1])
                and contains_center(box, words[index])
                for index in range(
                    bisect_left(tops, top - tallest), bisect_right(tops, box[3])
                )
            )

        blocks: list[BoundingBox] = []
        last_lines: list[BoundingBox] = []
        members: list[set[int]] = []
        for line, held in sorted(lines, key=lambda item: (item[0][1], item[0][0])):
            match = None
            for index in range(len(last_lines) - 1, -1, -1):
                previous = last_lines[index]
                height = min(previous[3] - previous[1], line[3] - line[1])
                gap = line[1] - previous[3]
                if abs(line[0] - previous[0]) <= 3 and -1 <= gap <= height * 0.8:
                    block = blocks[index]
                    grown = cls._union(block, line)
                    # Only a wider block can newly cover words beside its earlier lines.
                    wider = grown[0] < block[0] or grown[2] > block[2]
                    if not covers_others(
                        grown,
                        grown[1] if wider else previous[1],
                        members[index].union(held),
                    ):
                        match = index
                    break
            if match is None:
                blocks.append(line)
                last_lines.append(line)
                members.append(set(held))
            else:
                blocks[match] = cls._union(blocks[match], line)
                last_lines[match] = line
                members[match].update(held)
        return blocks

    @classmethod
    def _joined(
        cls, blocks: list[BoundingBox], chars: list[BoundingBox]
    ) -> list[BoundingBox]:
        """Join the blocks that share a character, by its centre, until none do."""
        centres = sorted(
            ((top + bottom) / 2, (left + right) / 2)
            for left, top, right, bottom in chars
        )

        def share(first: BoundingBox, second: BoundingBox) -> bool:
            left, right = max(first[0], second[0]), min(first[2], second[2])
            top, bottom = max(first[1], second[1]), min(first[3], second[3])
            if right < left or bottom < top:
                return False
            band = centres[
                bisect_left(centres, (top,)) : bisect_right(centres, (bottom, inf))
            ]
            return any(left <= centre_x <= right for _, centre_x in band)

        apart: list[BoundingBox] = []
        waiting = blocks[::-1]
        while waiting:
            block = waiting.pop()
            for index, other in enumerate(apart):
                if share(block, other):
                    # The joined block may reach others, so it is checked again.
                    waiting.append(cls._union(block, apart.pop(index)))
                    break
            else:
                apart.append(block)
        return apart

    @staticmethod
    def _within(box: BoundingBox, areas: Iterable[BoundingBox]) -> bool:
        """Whether the centre of ``box`` is in one of the areas."""
        return any(contains_center(area, box) for area in areas)

    @staticmethod
    def _around(boxes: list[BoundingBox]) -> BoundingBox:
        lefts, tops, rights, bottoms = zip(*boxes)
        return min(lefts), min(tops), max(rights), max(bottoms)

    @staticmethod
    def _union(first: BoundingBox, second: BoundingBox) -> BoundingBox:
        return (
            min(first[0], second[0]),
            min(first[1], second[1]),
            max(first[2], second[2]),
            max(first[3], second[3]),
        )

    @staticmethod
    def _box(obj: dict[str, Any]) -> BoundingBox:
        return (
            float(obj["x0"]),
            float(obj["top"]),
            float(obj["x1"]),
            float(obj["bottom"]),
        )

    @staticmethod
    def _failure(code: str, message: str) -> LayoutAnalysisResult:
        return LayoutAnalysisResult(
            outcome="failed",
            findings=(LayoutFinding(code=f"layout.pdf.{code}", message=message),),
        )
