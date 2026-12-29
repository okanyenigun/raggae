"""Shared helpers for normalization inputs and outputs."""

import posixpath
import struct
from collections.abc import Iterable, Iterator
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import unquote, urlsplit
from PIL import Image, TiffImagePlugin
from ..shared.image_pages import seek_page


# What Pillow raises for a damaged image: a TIFF page cut off in its tags gives any of these.
IMAGE_DECODE_ERRORS = (
    Image.DecompressionBombError,
    EOFError,
    KeyError,
    OSError,
    struct.error,
    SyntaxError,
    TypeError,
    ValueError,
)


def write_all_bytes(
    output: BinaryIO,
    data: bytes,
    *,
    error_message: str = "output did not accept a valid number of bytes",
) -> None:
    """Finish partial writes, rejecting invalid byte counts without hiding errors."""
    offset = 0
    while offset < len(data):
        written = output.write(data[offset:])
        if (
            not isinstance(written, int)
            or isinstance(written, bool)
            or not 0 < written <= len(data) - offset
        ):
            raise OSError(error_message)
        offset += written


def image_pages(image: Image.Image) -> Iterator[Image.Image]:
    """``image`` itself, moved to each page of a TIFF file in turn; any other image is one page."""
    for index in range(getattr(image, "n_frames", 1)):
        seek_page(image, index)
        yield image


def save_image_pages(
    output: BinaryIO,
    pages: Iterable[tuple[Image.Image, dict[str, Any]]],
    image_format: str,
    count: int,
) -> None:
    """Write images with their save options, one at a time: one image, or a TIFF file of ``count`` pages."""
    if count == 1:
        for page, options in pages:
            with page:
                page.save(output, format=image_format, **options)
        return
    with TiffImagePlugin.AppendingTiffWriter(output) as writer:
        for page, options in pages:
            # Encoded apart, so that a page that fails leaves no half page to the writer.
            with page, BytesIO() as encoded:
                page.save(encoded, format=image_format, **options)
                writer.write(encoded.getvalue())
            writer.newFrame()


def resolve_ooxml_target(relationship_part: str, target: str) -> str:
    """Resolve an internal relationship target to its ZIP-package part name."""
    path = unquote(urlsplit(target.replace("\\", "/")).path)
    if path.startswith("/"):
        return posixpath.normpath(path.lstrip("/"))
    # word/_rels/document.xml.rels resolves from word/document.xml's directory.
    parent = posixpath.dirname(posixpath.dirname(relationship_part))
    return posixpath.normpath(posixpath.join(parent, path))


def ooxml_relationship_part(part: str) -> str:
    """Return the name of the relationship file belonging to a package part."""
    parent, filename = posixpath.split(part)
    return posixpath.join(parent, "_rels", filename + ".rels")


def require_executable(value: object) -> str | None:
    """Validate an optional converter executable without locating or running it."""
    if value is None:
        return None
    if not isinstance(value, (str, Path)):
        raise TypeError("executable must be a string, Path, or None")
    if not str(value).strip():
        raise ValueError("executable cannot be blank")
    return str(value)


def require_timeout_seconds(value: object) -> int:
    """Require the positive integer timeout shared by the native converters."""
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError("timeout_seconds must be an integer")
    if value <= 0:
        raise ValueError("timeout_seconds must be greater than zero")
    return value
