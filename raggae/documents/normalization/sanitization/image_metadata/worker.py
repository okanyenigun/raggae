"""Strip selected image metadata, retaining ICC colour profiles and pixel mode."""

import asyncio
from collections.abc import Iterator
from pathlib import Path
from PIL import Image, JpegImagePlugin
from typing import Any, BinaryIO, Literal, cast
from .models import (
    ImageMetadataFinding,
    ImageMetadataIssue,
    ImageMetadataOutcome,
    ImageMetadataReport,
)
from ...io import SharedInputOutputHandler
from ...models import NormalizationResult, NormalizationSource
from ...utils import IMAGE_DECODE_ERRORS, image_pages, save_image_pages


# TIFF structural tags describe encoded pixels, unlike authoring/EXIF metadata.
# Resolution and ICC tags are kept for interpretation, not treated as private EXIF.
_TIFF_INTERPRETATION_TAGS = frozenset(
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
        277,
        278,
        279,
        282,
        283,
        284,
        296,
        317,
        320,
        322,
        323,
        324,
        325,
        338,
        339,
        530,
        531,
        532,
        34675,
    }
)
_PNG_XMP_KEY = "XML:com.adobe.xmp"
type _Category = Literal["exif", "xmp", "comment", "png_text"]
_CATEGORIES: tuple[_Category, ...] = ("exif", "xmp", "comment", "png_text")


class ImageMetadataSanitizer:
    """Opt-in JPEG/PNG/TIFF metadata removal, on each page of a TIFF; not anonymity.

    An animated PNG is refused.
    """

    def __init__(self) -> None:
        self._io_handler = SharedInputOutputHandler()

    @property
    def name(self) -> str:
        return "normalization_image_metadata"

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[ImageMetadataReport]:
        """``normalize``, run in a worker thread so the event loop keeps running."""
        return await asyncio.to_thread(self.normalize, source, output_path=output_path)

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
    ) -> NormalizationResult[ImageMetadataReport]:
        """Normalize ``source`` (a path or bytes) in memory, or into ``output_path`` when given."""
        return self._io_handler.execute(
            source=source,
            output_path=output_path,
            transform=self._transform,
        )

    def _transform(self, source: BinaryIO, output: BinaryIO) -> ImageMetadataReport:
        try:
            image = Image.open(source)
        except IMAGE_DECODE_ERRORS:
            return self._failure(
                ImageMetadataFinding.DECODE_FAILED, "Image could not be decoded."
            )
        with image:
            try:
                if image.format not in {"JPEG", "PNG", "TIFF"}:
                    return self._failure(
                        ImageMetadataFinding.UNSUPPORTED_FORMAT,
                        "Only JPEG, PNG, and TIFF metadata sanitization is supported.",
                    )
                image_format = cast(Literal["JPEG", "PNG", "TIFF"], image.format)
                count = getattr(image, "n_frames", 1)
                if count != 1 and image_format != "TIFF":
                    return self._failure(
                        ImageMetadataFinding.MULTIPLE_FRAMES,
                        "Multi-frame images are not rewritten; no frames were discarded.",
                    )
                found: set[_Category] = set()
                sizes = []
                for page in image_pages(image):
                    # TIFF load can consume orientation; inspect those tags beforehand.
                    exif_tags = set(page.getexif())
                    page.load()  # Decode strictly even when no metadata is present.
                    found |= self._metadata(page, image_format, exif_tags)
                    sizes.append(page.size)
            except IMAGE_DECODE_ERRORS:
                return self._failure(
                    ImageMetadataFinding.DECODE_FAILED, "Image could not be decoded."
                )
            if not found:
                return ImageMetadataReport(
                    outcome=ImageMetadataOutcome.NO_CHANGE,
                    image_format=image_format,
                    dimensions=sizes[0],
                )
            try:
                save_image_pages(
                    output, self._clean(image, image_format), image_format, count
                )
            except (KeyError, TypeError, ValueError):
                return self._failure(
                    ImageMetadataFinding.ENCODE_FAILED,
                    "Sanitized image could not be encoded.",
                )
            # Output OSError propagates; the handler discards incomplete bytes.
            return ImageMetadataReport(
                outcome=ImageMetadataOutcome.CHANGED,
                image_format=image_format,
                dimensions=sizes[0],
                removed_categories=tuple(kind for kind in _CATEGORIES if kind in found),
            )

    @staticmethod
    def _metadata(
        page: Image.Image, image_format: str, exif_tags: set[int]
    ) -> set[_Category]:
        """The kinds of metadata one page holds."""
        text = getattr(page, "text", {})
        found: set[_Category] = set()
        if image_format == "TIFF":
            if exif_tags - _TIFF_INTERPRETATION_TAGS - {700}:
                found.add("exif")
        elif "exif" in page.info or exif_tags:
            found.add("exif")
        if (
            "xmp" in page.info
            or _PNG_XMP_KEY in text
            or (image_format == "TIFF" and 700 in exif_tags)
        ):
            found.add("xmp")
        if "comment" in page.info:
            found.add("comment")
        if image_format == "PNG" and any(key != _PNG_XMP_KEY for key in text):
            found.add("png_text")
        return found

    @staticmethod
    def _clean(
        image: Image.Image, image_format: str
    ) -> Iterator[tuple[Image.Image, dict[str, Any]]]:
        """Each page without its metadata, with the options to save it."""
        for page in image_pages(image):
            page.load()
            clean = page.copy()
            clean.info.clear()
            clean.getexif().clear()
            clean.format = image_format
            options: dict[str, Any] = {}
            for key in ("icc_profile", "dpi"):
                if key in page.info:
                    options[key] = page.info[key]
            if image_format == "PNG" and "transparency" in page.info:
                options["transparency"] = page.info["transparency"]
            if image_format == "TIFF" and "compression" in page.info:
                options["compression"] = page.info["compression"]
            if image_format == "JPEG":
                jpeg_source = cast(JpegImagePlugin.JpegImageFile, page)
                options["qtables"] = jpeg_source.quantization
                options["subsampling"] = JpegImagePlugin.get_sampling(jpeg_source)
            yield clean, options

    @staticmethod
    def _failure(code: ImageMetadataFinding, message: str) -> ImageMetadataReport:
        return ImageMetadataReport(
            outcome=ImageMetadataOutcome.FAILED,
            issues=(ImageMetadataIssue(code=code, message=message),),
        )
