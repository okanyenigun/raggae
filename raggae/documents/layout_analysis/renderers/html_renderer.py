"""Show an HTML layout as HTML: each region's content in a box colored by its kind."""

import re
from base64 import b64decode
from binascii import Error as Base64Error
from html import escape
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_to_bytes
from .flow_html import box, check_size, page, picture, text
from ...shared.artifacts import Artifact


if TYPE_CHECKING:
    from ..models import LayoutAnalysisResult


class HtmlRegionRenderer:
    """Turn an HTML layout into a clean HTML page, for a notebook or a browser.

    An HTML region has no position on a page, so, as for Word, each region
    becomes a box holding its own content, in the layout's order: an element's
    text, a table's cells, or a picture. The box is colored by the region's
    kind and labelled with its ID and kind. The page is rebuilt from text: the
    source's markup, styles and scripts never reach the output, and its text is
    escaped.

    A picture written into the page (a ``data:`` URI) is scaled down to
    ``max_picture_pixels`` and embedded as PNG. A picture behind a URL is
    never downloaded: it is shown as a note with its address and alt text.
    Needs Beautiful Soup: ``pip install 'raggae[layout-html]'``. In a notebook::

        from IPython.display import HTML
        HTML(HtmlRegionRenderer().render("page.html", layout))
    """

    # An image written into the page itself: data:<type>[;base64],<data>.
    _DATA_URI = re.compile(
        r"data:(?P<type>[^;,]*)(?P<base64>;base64)?,(?P<data>.*)", re.DOTALL
    )

    def __init__(self, *, max_picture_pixels: int = 360) -> None:
        check_size(max_picture_pixels)
        self._max_picture_pixels = max_picture_pixels

    def render(
        self, source: Path | str | bytes | Artifact, layout: "LayoutAnalysisResult"
    ) -> str:
        """The HTML of ``layout``'s regions, read from ``source``, the page it describes."""
        from ..models import (
            HtmlDocumentLocation,
            HtmlElementLocation,
            LayoutAnalysisResult,
        )

        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        surfaces = [
            surface
            for surface in layout.surfaces
            if isinstance(surface.location, HtmlDocumentLocation)
        ]
        if not surfaces or len(surfaces) != len(layout.surfaces):
            raise ValueError(
                "layout must be an HTML layout, as HtmlLayoutAnalyzer gives"
            )
        document = self._open(source)
        boxes: list[str] = []
        for region in sorted(
            layout.regions, key=lambda region: region.native_order or 0
        ):
            location = region.location
            if not isinstance(location, HtmlElementLocation):
                raise ValueError("layout does not match the source page")
            node = self._element(document, location.child_indexes, location.tag)
            boxes.append(box(region.id, region.kind, self._content(node)))
        return page(boxes)

    @staticmethod
    def _open(source: Path | str | bytes | Artifact) -> Any:
        try:
            from bs4 import BeautifulSoup
        except ImportError as error:
            raise ImportError(
                "Rendering an HTML layout requires: pip install 'raggae[layout-html]'"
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
        # The same decoding and parser as HtmlLayoutAnalyzer, so its locations match.
        return BeautifulSoup(data.decode("utf-8-sig"), "html.parser")

    @staticmethod
    def _element(document: Any, indexes: tuple[int, ...], tag: str) -> Any:
        """The element at the element-only child ``indexes``, checked against its ``tag``."""
        from bs4.element import Tag

        node = document
        for index in indexes:
            children = [child for child in node.children if isinstance(child, Tag)]
            if not 0 <= index < len(children):
                raise ValueError("layout does not match the source page")
            node = children[index]
        if node.name != tag:
            raise ValueError("layout does not match the source page")
        return node

    def _content(self, node: Any) -> str:
        """The HTML of one element: its text, its table's cells, or its picture."""
        if node.name == "img":
            return self._picture(node)
        if node.name == "table":
            rows = []
            for row in node.find_all("tr"):
                if row.find_parent("table") is not node:
                    continue
                cells = "".join(
                    f'<td style="border:1px solid #ccc;padding:2px 6px">{text(self._flat(cell))}</td>'
                    for cell in row.find_all(["td", "th"], recursive=False)
                )
                rows.append(f"<tr>{cells}</tr>")
            caption = node.find("caption")
            title = (
                f"<div><em>{text(self._flat(caption))}</em></div>"
                if caption is not None
                else ""
            )
            return f'{title}<table style="border-collapse:collapse">{"".join(rows)}</table>'
        return text(self._flat(node))

    def _picture(self, node: Any) -> str:
        source = str(node.get("src") or "")
        alt = str(node.get("alt") or "").strip()
        note = f"<div><em>alt: {text(alt)}</em></div>" if alt else ""
        match = self._DATA_URI.fullmatch(source.strip())
        if match is None:
            where = f"at {text(source)}" if source else "without a source"
            return f"<em>(a picture {where}, not downloaded)</em>{note}"
        try:
            data = (
                b64decode(match["data"], validate=False)
                if match["base64"]
                else unquote_to_bytes(match["data"])
            )
        except (Base64Error, ValueError):
            data = b""
        shown = picture(data, self._max_picture_pixels)
        if shown is None:
            return f"<em>(a {escape(match['type'] or 'data')} picture that cannot be shown)</em>{note}"
        return shown + note

    @staticmethod
    def _flat(node: Any) -> str:
        """An element's text as written, with runs of whitespace collapsed: inline markup adds no spaces."""
        return " ".join(node.get_text().split())
