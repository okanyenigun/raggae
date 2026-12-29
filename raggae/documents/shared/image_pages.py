"""Moving an open image between its pages; shared by every stage that reads image files."""

from PIL import Image
from PIL.TiffImagePlugin import (
    ICCPROFILE,
    RESOLUTION_UNIT,
    X_RESOLUTION,
    Y_RESOLUTION,
    TiffImageFile,
)


def seek_page(image: Image.Image, index: int) -> None:
    """Move ``image`` to a page of a TIFF file, or to a frame of an animation.

    Pillow keeps the palette, colour profile and resolution of the TIFF pages it has
    been on, even only to count them, for a page that has none. Here a page has only its
    own: another page's palette would make it fail, and the others would be wrong.
    """
    image.seek(index)
    if not isinstance(image, TiffImageFile):
        return
    tags = image.tag_v2
    if image.mode not in {"P", "PA"}:
        image.palette = None
    if ICCPROFILE not in tags:
        image.info.pop("icc_profile", None)
    # A resolution without a unit of length (1) is not in dots per inch.
    if not (X_RESOLUTION in tags and Y_RESOLUTION in tags) or (
        tags.get(RESOLUTION_UNIT) == 1
    ):
        image.info.pop("dpi", None)
