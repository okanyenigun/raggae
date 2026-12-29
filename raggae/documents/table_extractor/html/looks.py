"""Which cells of an HTML table are bold or coloured, from their own markup; style sheets are not applied."""

import re
from typing import Any
from ...shared.header_rows import FilledCell
from ...shared.html_text import SKIPPED, is_text

_BOLD_TAGS = frozenset({"b", "strong", "th"})
_WEIGHT = re.compile(r"(?:^|;)\s*font-weight\s*:\s*([\w-]+)", re.IGNORECASE)
_BACKGROUND = re.compile(
    r"(?:^|;)\s*background(?:-color)?\s*:\s*([^;!]+)", re.IGNORECASE
)
# Backgrounds that show no colour of their own.
_PLAIN = frozenset(
    {"", "none", "transparent", "inherit", "initial", "white", "#fff", "#ffffff"}
)


def filled(cell: Any, column: int, width: int, height: int) -> FilledCell | None:
    """The cell as the header rule takes it; None without text."""
    bold = [
        _is_bold(text, cell)
        for text in cell.find_all(string=True)
        if is_text(text) and text.strip() and text.parent.name not in SKIPPED
    ]
    if not bold:
        return None
    return FilledCell(
        column=column,
        width=width,
        height=height,
        merged=width > 1 or height > 1,
        bold=all(bold),
        colours=frozenset({_colour(cell) or _colour(cell.parent)}),
    )


def _is_bold(text: Any, cell: Any) -> bool:
    """What the nearest element around the text says, up to the cell's row."""
    node = text.parent
    while node is not None:
        weight = _WEIGHT.search(node.get("style") or "")
        if weight is not None:
            value = weight.group(1).lower()
            return int(value) >= 600 if value.isdigit() else value.startswith("bold")
        if node.name in _BOLD_TAGS:
            return True
        if node is cell.parent:
            return False
        node = node.parent
    return False


def _colour(element: Any) -> str | None:
    """The background colour an element gives itself."""
    background = _BACKGROUND.search(element.get("style") or "")
    colour = element.get("bgcolor") if background is None else background.group(1)
    colour = " ".join((colour or "").lower().split())
    return None if colour in _PLAIN else colour
