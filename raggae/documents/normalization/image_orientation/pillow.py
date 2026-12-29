"""Apply EXIF orientation to pixels, retaining the detected image format."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from PIL import Image, ImageOps, PngImagePlugin, TiffImagePlugin
from typing import Any, BinaryIO, Literal, cast
from .models import (
    ImageOrientationFinding,
    ImageOrientationIssue,
    ImageOrientationOutcome,
    ImageOrientationReport,
    _OPERATIONS,
)
from ..io import SharedInputOutputHandler
from ..models import NormalizationResult, NormalizationSource
from ..utils import IMAGE_DECODE_ERRORS, image_pages, save_image_pages


# Pixel layout and encoded offsets must be regenerated after transforming pixels.
_TIFF_STRUCTURAL_TAGS = frozenset(
    {
        254,
        256,
        257,
        258,
        259,
        262,
        263,
        264,
        265,
        266,
        273,
        274,
        277,
        278,
        279,
        284,
        317,
        322,
        323,
        324,
        325,
        338,
        339,
        530,
        531,
        532,
    }
)


class PillowImageOrientationNormalizer:
    """Turn a JPEG, a PNG, or each page of a TIFF upright; delegate storage to the handler.

    An animated PNG is refused.
    """

    def __init__(self) -> None:
        self._io_handler = SharedInputOutputHandler()

    @property
    def name(self) -> str:
        return "normalization_pillow_image_orientation"

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[ImageOrientationReport]:
        """``normalize``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.normalize, source, output_path=output_path)

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[ImageOrientationReport]:
        """Normalize ``source`` (a path or bytes) in memory, or into ``output_path`` when given."""
        return self._io_handler.execute(
            source=source,
            output_path=output_path,
            transform=self._transform,
        )

    def _transform(self, source: BinaryIO, output: BinaryIO) -> ImageOrientationReport:
        try:
            image = Image.open(source)
        except IMAGE_DECODE_ERRORS:
            return self._failure(
                ImageOrientationFinding.DECODE_FAILED, "Image could not be decoded."
            )

        with image:
            try:
                if image.format not in {"JPEG", "PNG", "TIFF"}:
                    return self._failure(
                        ImageOrientationFinding.UNSUPPORTED_FORMAT,
                        "Only JPEG, PNG, and TIFF orientation is supported.",
                    )
                image_format = cast(Literal["JPEG", "PNG", "TIFF"], image.format)
                count = getattr(image, "n_frames", 1)
                if count != 1 and image_format != "TIFF":
                    return self._failure(
                        ImageOrientationFinding.MULTIPLE_FRAMES,
                        "Multi-frame images are not rewritten; no frames were discarded.",
                    )
                pages: list[tuple[int | None, tuple[int, int]]] = []
                for page in image_pages(image):
                    dimensions = page.size
                    if image_format == "TIFF":
                        # The decoder may expose the post-orientation size already.
                        tiff_source = cast(TiffImagePlugin.TiffImageFile, page)
                        dimensions = (tiff_source.tag_v2[256], tiff_source.tag_v2[257])
                    orientation = page.getexif().get(274)
                    if orientation is not None and (
                        not isinstance(orientation, int)
                        or isinstance(orientation, bool)
                        or orientation not in range(1, 9)
                    ):
                        return self._failure(
                            ImageOrientationFinding.INVALID_ORIENTATION,
                            "EXIF orientation must be an integer from 1 through 8.",
                        )
                    # Load even for no-change: malformed pixel data is not a success.
                    page.load()
                    pages.append((orientation, dimensions))
            except IMAGE_DECODE_ERRORS:
                return self._failure(
                    ImageOrientationFinding.DECODE_FAILED, "Image could not be decoded."
                )
            turned = [page for page in pages if page[0] not in (None, 1)]
            orientation, dimensions = (turned or pages)[0]
            if orientation in (None, 1):
                return ImageOrientationReport(
                    outcome=ImageOrientationOutcome.NO_CHANGE,
                    image_format=image_format,
                    source_orientation=orientation,
                    input_dimensions=dimensions,
                )

            try:
                save_image_pages(
                    output, self._upright(image, image_format), image_format, count
                )
            except (KeyError, TypeError, ValueError):
                return self._failure(
                    ImageOrientationFinding.ENCODE_FAILED,
                    "Normalized image could not be encoded.",
                )
            # Destination OSError propagates; the handler cleans incomplete output.
            width, height = dimensions
            return ImageOrientationReport(
                outcome=ImageOrientationOutcome.CHANGED,
                image_format=image_format,
                source_orientation=orientation,
                applied_operation=_OPERATIONS[orientation],
                input_dimensions=dimensions,
                output_dimensions=(height, width)
                if orientation >= 5
                else (width, height),
            )

    @staticmethod
    def _upright(
        image: Image.Image, image_format: str
    ) -> Iterator[tuple[Image.Image, dict[str, Any]]]:
        """Each page turned upright, with the options to save it."""
        for page in image_pages(image):
            page.load()
            # Pillow applies TIFF orientation during decoding: do not do it twice.
            normalized = (
                page.copy() if image_format == "TIFF" else ImageOps.exif_transpose(page)
            )
            normalized.format = image_format
            options = PillowImageOrientationNormalizer._save_options(
                normalized, page, image_format
            )
            yield normalized, options

    @staticmethod
    def _save_options(
        normalized: Image.Image, source: Image.Image, image_format: str
    ) -> dict[str, Any]:
        options: dict[str, Any] = {
            key: source.info[key]
            for key in ("icc_profile", "dpi")
            if key in source.info
        }
        if image_format in {"JPEG", "PNG"} and normalized.info.get("exif"):
            options["exif"] = normalized.info["exif"]
        if image_format == "JPEG":
            options.update(quality="keep", subsampling="keep", qtables="keep")
            if "comment" in source.info:
                options["comment"] = source.info["comment"]
        elif image_format == "PNG":
            text = getattr(source, "text", {})
            if text:
                metadata = PngImagePlugin.PngInfo()
                for key, value in text.items():
                    if isinstance(value, str):
                        metadata.add_text(key, value)
                options["pnginfo"] = metadata
            if "transparency" in source.info:
                options["transparency"] = source.info["transparency"]
        else:
            metadata = TiffImagePlugin.ImageFileDirectory_v2()
            for tag, value in cast(
                TiffImagePlugin.TiffImageFile, source
            ).tag_v2.items():
                if tag not in _TIFF_STRUCTURAL_TAGS:
                    metadata[tag] = value
            options["tiffinfo"] = metadata
            if "compression" in source.info:
                options["compression"] = source.info["compression"]
        return options

    @staticmethod
    def _failure(code: ImageOrientationFinding, message: str) -> ImageOrientationReport:
        return ImageOrientationReport(
            outcome=ImageOrientationOutcome.FAILED,
            issues=(ImageOrientationIssue(code=code, message=message),),
        )
