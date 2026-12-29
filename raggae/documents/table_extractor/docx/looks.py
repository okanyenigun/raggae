"""Which cells of a Word table are bold or coloured, from their own formatting and their styles."""

from functools import cache
from typing import Any
from ...shared.docx_text import W, children
from ...shared.header_rows import FilledCell

_FALSE = frozenset({"0", "false", "off"})
# Shading that shows no colour of its own.
_PLAIN = frozenset({"", "AUTO", "FFFFFF"})


class CellLooks:
    """The looks of the cells in one Word document's tables."""

    def __init__(self, document: Any) -> None:
        self._styles: dict[str, Any] = {
            style.get(f"{W}styleId"): style
            for style in document.styles.element.findall(f"{W}style")
        }
        self._style_is_bold = cache(self._bold_by_style)

    def filled(
        self, cell: Any, column: int, width: int, height: int
    ) -> FilledCell | None:
        """The cell as the header rule takes it; None without text."""
        bold = [
            self._is_bold(run, paragraph)
            for paragraph in children(cell, f"{W}p")
            for run in paragraph.iter(f"{W}r")
            if any((text.text or "").strip() for text in run.findall(f"{W}t"))
        ]
        if not bold:
            return None
        return FilledCell(
            column=column,
            width=width,
            height=height,
            merged=width > 1 or height > 1,
            bold=all(bold),
            colours=frozenset({_colour(cell.find(f"{W}tcPr"))}),
        )

    def styled_first_row(self, table: Any) -> bool:
        """Whether the table's style makes its first row bold or coloured.

        Word's "Header Row" option is on for a plain grid too, so it says nothing
        unless the style then shows the row as one.
        """
        properties = table.find(f"{W}tblPr")
        if properties is None or not self._first_row_on(properties):
            return False
        for style in self._chain(_value(properties, "tblStyle")):
            for part in style.findall(f"{W}tblStylePr"):
                if part.get(f"{W}type") == "firstRow" and (
                    _switch(part.find(f"{W}rPr"))
                    or _colour(part.find(f"{W}tcPr")) is not None
                ):
                    return True
        return False

    @staticmethod
    def _first_row_on(properties: Any) -> bool:
        look = properties.find(f"{W}tblLook")
        if look is None:
            return False
        named = look.get(f"{W}firstRow")
        if named is not None:
            return named not in _FALSE
        try:
            # Older files hold the options as one hexadecimal number.
            return bool(int(look.get(f"{W}val") or "0", 16) & 0x20)
        except ValueError:
            return False

    def _is_bold(self, run: Any, paragraph: Any) -> bool:
        """The run's own setting, else that of its style, else that of the paragraph's."""
        properties = run.find(f"{W}rPr")
        own = _switch(properties)
        if own is None:
            own = self._style_is_bold(_value(properties, "rStyle"))
        if own is None:
            own = self._style_is_bold(_value(paragraph.find(f"{W}pPr"), "pStyle"))
        return bool(own)

    def _bold_by_style(self, name: str | None) -> bool | None:
        for style in self._chain(name):
            if (bold := _switch(style.find(f"{W}rPr"))) is not None:
                return bold
        return None

    def _chain(self, name: str | None) -> list[Any]:
        """The style and those it is based on, nearest first."""
        found: list[Any] = []
        seen: set[str] = set()
        while name is not None and name in self._styles and name not in seen:
            seen.add(name)
            found.append(self._styles[name])
            name = _value(self._styles[name], "basedOn")
        return found


def _value(properties: Any, name: str) -> str | None:
    element = None if properties is None else properties.find(f"{W}{name}")
    return None if element is None else element.get(f"{W}val")


def _switch(properties: Any) -> bool | None:
    """Whether these run properties turn bold on or off; None when they leave it."""
    bold = None if properties is None else properties.find(f"{W}b")
    return None if bold is None else bold.get(f"{W}val", "true") not in _FALSE


def _colour(properties: Any) -> str | None:
    """The background colour in these cell properties."""
    shading = None if properties is None else properties.find(f"{W}shd")
    if shading is None:
        return None
    solid = shading.get(f"{W}val") == "solid"
    colour = (shading.get(f"{W}{'color' if solid else 'fill'}") or "").upper()
    return None if colour in _PLAIN else colour
