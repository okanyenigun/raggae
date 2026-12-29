"""Draw a PowerPoint layout: each slide as an image, its regions' contents in place and boxed."""

from collections.abc import Iterable
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError
from .flow_html import LAYOUT_COLORS
from .region_renderer import DocumentRegionRenderer
from ...shared.artifacts import Artifact


if TYPE_CHECKING:
    from ..models import LayoutAnalysisResult


class PptxRegionRenderer:
    """Turn a PowerPoint layout into one image per slide.

    Each slide is drawn at its own size, ``dpi`` dots per inch, on white. Every
    region with a position is filled with its own content where it sits: a
    text shape's text, a table's cells, or its picture. It is then boxed and
    labelled by kind, as ``DocumentRegionRenderer`` draws PDF regions. This is
    a sketch of the layout, not a faithful slide: fonts, colors, themes and
    the master's decorations are not drawn. A region without a position is
    left out.

    Returns ``dict[int, Image.Image]`` keyed by one-based slide number, for
    every slide, or only those in ``slides``. Needs python-pptx:
    ``pip install 'raggae[layout-pptx]'``.
    """

    _INK = "#1F2937"  # text
    _GRID = "#9CA3AF"  # table cell borders

    def __init__(
        self,
        *,
        dpi: int = 96,
        show_labels: bool = True,
        max_pixels_per_slide: int = 20_000_000,
    ) -> None:
        for name, value in (
            ("dpi", dpi),
            ("max_pixels_per_slide", max_pixels_per_slide),
        ):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")
            if value <= 0:
                raise ValueError(f"{name} must be greater than zero")
        self._scale = dpi / 72
        self._max_pixels = max_pixels_per_slide
        self._boxes = DocumentRegionRenderer(
            show_labels=show_labels, max_pixels_per_page=max_pixels_per_slide
        )

    def render(
        self,
        source: Path | str | bytes | Artifact,
        layout: "LayoutAnalysisResult",
        *,
        slides: Iterable[int] | None = None,
    ) -> dict[int, Image.Image]:
        """The images of ``layout``'s slides, read from ``source``, the deck it describes."""
        from ..models import LayoutAnalysisResult, PptxShapeLocation, PptxSlideLocation

        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        if not layout.surfaces or not all(
            isinstance(surface.location, PptxSlideLocation)
            for surface in layout.surfaces
        ):
            raise ValueError(
                "layout must be a PowerPoint layout, as PptxLayoutAnalyzer gives"
            )
        wanted = None if slides is None else set(slides)
        presentation = self._open(source)
        slide_ids = presentation.element.sldIdLst
        parts = {
            str(slide.part.partname).lstrip("/"): slide
            for slide in (
                presentation.part.related_slide(slide_id.rId)
                for slide_id in (slide_ids if slide_ids is not None else ())
            )
        }
        images: dict[int, Image.Image] = {}
        try:
            for surface in layout.surfaces:
                location = surface.location
                assert isinstance(location, PptxSlideLocation)
                assert surface.width is not None and surface.height is not None
                if wanted is not None and location.slide_number not in wanted:
                    continue
                slide = parts.get(location.part)
                if slide is None:
                    raise ValueError("layout does not match the source deck")
                regions = [
                    region
                    for region in layout.regions
                    if region.surface_id == surface.id_ and region.bbox
                ]
                size = (
                    round(surface.width * self._scale),
                    round(surface.height * self._scale),
                )
                if size[0] * size[1] > self._max_pixels:
                    raise ValueError("slide exceeds max_pixels_per_slide")
                with Image.new("RGB", size, "white") as canvas:
                    draw = ImageDraw.Draw(canvas)
                    for region in regions:
                        shape_location = region.location
                        if not isinstance(shape_location, PptxShapeLocation):
                            raise ValueError("layout does not match the source deck")
                        shape = self._shape(
                            slide, shape_location.shape_path, shape_location.shape_id
                        )
                        assert region.bbox is not None
                        self._content(
                            canvas, draw, shape, region.kind, self._pixels(region.bbox)
                        )
                    picture = BytesIO()
                    canvas.save(picture, format="PNG")
                drawn = self._boxes.render(
                    picture.getvalue(),
                    boxes={
                        1: [
                            self._pixels(region.bbox)
                            for region in regions
                            if region.bbox
                        ]
                    },
                    labels={1: [f"{region.id} {region.kind}" for region in regions]},
                    colors={
                        1: [
                            LAYOUT_COLORS.get(region.kind, LAYOUT_COLORS["unknown"])
                            for region in regions
                        ]
                    },
                )
                images[location.slide_number] = drawn[1]
        except BaseException:
            for image in images.values():
                image.close()
            raise
        return images

    @staticmethod
    def _open(source: Path | str | bytes | Artifact) -> Any:
        try:
            from pptx import Presentation
        except ImportError as error:
            raise ImportError(
                "Rendering a PowerPoint layout requires: pip install 'raggae[layout-pptx]'"
            ) from error
        if isinstance(source, bytes):
            data = source
        elif isinstance(source, Path | str):
            path = Path(source)
            if not S_ISREG(path.stat().st_mode):
                raise ValueError("source must be a regular file")
            data = path.read_bytes()
        elif isinstance(source, Artifact):
            data = source.read_bytes()
        else:
            raise TypeError("source must be a path, bytes, or Artifact")
        return Presentation(BytesIO(data))

    @staticmethod
    def _shape(slide: Any, path: tuple[int, ...], shape_id: int) -> Any:
        """The shape at ``path`` through the slide's shapes and nested groups, checked by its ID."""
        shapes = slide.shapes
        shape = None
        for index in path:
            if not 0 <= index < len(shapes):
                raise ValueError("layout does not match the source deck")
            shape = shapes[index]
            shapes = getattr(shape, "shapes", ())
        if shape is None or shape.shape_id != shape_id:
            raise ValueError("layout does not match the source deck")
        return shape

    def _pixels(
        self, box: tuple[float, float, float, float]
    ) -> tuple[float, float, float, float]:
        left, top, right, bottom = box
        return (
            left * self._scale,
            top * self._scale,
            right * self._scale,
            bottom * self._scale,
        )

    def _content(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        shape: Any,
        kind: str,
        box: tuple[float, float, float, float],
    ) -> None:
        """Draw one shape's content inside ``box``: a table, a picture, or text."""
        if kind == "table" and getattr(shape, "has_table", False):
            self._table(draw, shape.table, box)
        elif getattr(shape, "has_chart", False):
            self._text(draw, "(a chart, not shown)", box, 12)
        elif kind == "image" and hasattr(shape, "image"):
            self._picture(canvas, draw, shape, box)
        elif getattr(shape, "has_text_frame", False):
            size = 18 if kind == "heading" else 12
            self._text(draw, shape.text_frame.text, box, size)

    def _text(
        self,
        draw: ImageDraw.ImageDraw,
        value: str,
        box: tuple[float, float, float, float],
        points: int,
    ) -> None:
        """``value`` wrapped to the box's width, as many lines as fit its height."""
        pixels = max(6, round(points * self._scale))
        font = ImageFont.load_default(size=pixels)
        left, top, right, bottom = box
        pad = 3 * self._scale
        line_height = pixels * 1.25
        y = top + pad
        for paragraph in value.split("\n"):
            line = ""
            for word in paragraph.split():
                trial = f"{line} {word}".strip()
                if line and draw.textlength(trial, font=font) > right - left - 2 * pad:
                    if y + line_height > bottom:
                        return
                    draw.text((left + pad, y), line, fill=self._INK, font=font)
                    y += line_height
                    line = word
                else:
                    line = trial
            if y + line_height > bottom:
                return
            draw.text((left + pad, y), line, fill=self._INK, font=font)
            y += line_height

    def _table(
        self,
        draw: ImageDraw.ImageDraw,
        table: Any,
        box: tuple[float, float, float, float],
    ) -> None:
        """The grid, with column widths and row heights in their stored proportions, and each cell's text."""
        left, top, right, bottom = box
        widths = [max(1, column.width or 0) for column in table.columns]
        heights = [max(1, row.height or 0) for row in table.rows]
        xs = [
            left + (right - left) * sum(widths[:index]) / sum(widths)
            for index in range(len(widths) + 1)
        ]
        ys = [
            top + (bottom - top) * sum(heights[:index]) / sum(heights)
            for index in range(len(heights) + 1)
        ]
        for row in range(len(heights)):
            for column in range(len(widths)):
                cell = table.cell(row, column)
                if cell.is_spanned:
                    continue
                right_edge = xs[min(len(widths), column + cell.span_width)]
                bottom_edge = ys[min(len(heights), row + cell.span_height)]
                cell_box = (xs[column], ys[row], right_edge, bottom_edge)
                draw.rectangle(cell_box, outline=self._GRID, width=1)
                self._text(draw, cell.text, cell_box, 10)

    def _picture(
        self,
        canvas: Image.Image,
        draw: ImageDraw.ImageDraw,
        shape: Any,
        box: tuple[float, float, float, float],
    ) -> None:
        left, top, right, bottom = (round(value) for value in box)
        try:
            with Image.open(BytesIO(shape.image.blob)) as picture:
                fitted = picture.convert("RGB").resize(
                    (max(1, right - left), max(1, bottom - top))
                )
        except (UnidentifiedImageError, OSError, ValueError, AttributeError):
            self._text(draw, "(picture that cannot be shown)", box, 10)
            return
        with fitted:
            canvas.paste(fitted, (left, top))
