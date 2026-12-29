"""Shared by the layout renderers: the region kinds' colors, and the HTML pieces of the Word and HTML renderers."""

from base64 import b64encode
from html import escape
from io import BytesIO
from PIL import Image, UnidentifiedImageError

# One color per region kind, used by every layout renderer.
LAYOUT_COLORS = {
    "text": "#2563EB",
    "heading": "#BE185D",
    "caption": "#0F766E",
    "table": "#15803D",
    "image": "#C2410C",
    "unknown": "#7C3AED",
}


def page(boxes: list[str]) -> str:
    """The boxes in one block, under a legend of the region kinds' colors."""
    legend = "".join(
        f'<span style="color:{color};margin-right:12px">&#9632; {kind}</span>'
        for kind, color in LAYOUT_COLORS.items()
    )
    return (
        '<div style="font-family:system-ui,sans-serif;font-size:14px;max-width:760px">'
        f'<div style="margin-bottom:8px;font-size:12px">{legend}</div>'
        f"{''.join(boxes)}</div>"
    )


def box(region_id: str, kind: str, content: str) -> str:
    """One region: its content in a box colored by its kind, labelled with its ID and kind."""
    color = LAYOUT_COLORS.get(kind, LAYOUT_COLORS["unknown"])
    weight = "font-weight:600;font-size:16px" if kind == "heading" else ""
    return (
        f'<div style="border-left:4px solid {color};background:{color}14;margin:6px 0;padding:4px 8px">'
        f'<div style="color:{color};font-size:11px;font-weight:600">{escape(region_id)} {escape(kind)}</div>'
        f'<div style="{weight}">{content}</div></div>'
    )


def text(value: str) -> str:
    """Escaped text, with its line breaks kept: nothing in a document can act as HTML."""
    return escape(value).replace("\n", "<br>")


def picture(data: bytes, max_pixels: int) -> str | None:
    """An ``<img>`` of the picture, scaled down and embedded as PNG; None when Pillow cannot open it."""
    try:
        with Image.open(BytesIO(data)) as shown:
            shown.thumbnail((max_pixels, max_pixels))
            output = BytesIO()
            shown.convert("RGBA" if "A" in shown.getbands() else "RGB").save(
                output, format="PNG"
            )
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    return f'<img src="data:image/png;base64,{b64encode(output.getvalue()).decode()}">'


def check_size(max_picture_pixels: int) -> None:
    if not isinstance(max_picture_pixels, int) or isinstance(max_picture_pixels, bool):
        raise TypeError("max_picture_pixels must be an integer")
    if max_picture_pixels < 1:
        raise ValueError("max_picture_pixels must be at least 1")
