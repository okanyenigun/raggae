"""Show a Word layout as HTML: each region's content in a box colored by its kind."""

from html import escape
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any
from .flow_html import box, check_size, page, picture, text
from ...shared.artifacts import Artifact
from ...shared.docx_text import NOTES, Notes, own_text


if TYPE_CHECKING:
    from ..models import LayoutAnalysisResult


class DocxRegionRenderer:
    """Turn a Word layout into an HTML page, for a notebook or a browser.

    A Word region has no position on a page, so instead of boxes on a picture
    of the page, each region becomes a box holding its own content, in the
    layout's order: a paragraph's text, a table's cells, or a picture. The box
    is colored by the region's kind and labelled with its ID and kind, as
    ``DocumentRegionRenderer`` labels PDF regions. A picture or a text box inside
    a paragraph or a table, and a note it refers to, get boxes of their own after
    that block.

    The document's text is escaped, so nothing in it can act as HTML.
    Pictures are scaled down to ``max_picture_pixels`` on their longer side
    and embedded as PNG; a picture Pillow cannot open is shown as a note.
    Needs python-docx: ``pip install 'raggae[layout-docx]'``. In a notebook::

        from IPython.display import HTML
        HTML(DocxRegionRenderer().render("report.docx", layout))
    """

    def __init__(self, *, max_picture_pixels: int = 360) -> None:
        check_size(max_picture_pixels)
        self._max_picture_pixels = max_picture_pixels

    def render(
        self, source: Path | str | bytes | Artifact, layout: "LayoutAnalysisResult"
    ) -> str:
        """The HTML of ``layout``'s regions, read from ``source``, the document it describes."""
        from ..models import (
            DocxBodyLocation,
            DocxElementLocation,
            LayoutAnalysisResult,
        )

        if not isinstance(layout, LayoutAnalysisResult):
            raise TypeError("layout must be a LayoutAnalysisResult")
        surfaces = [
            surface
            for surface in layout.surfaces
            if isinstance(surface.location, DocxBodyLocation)
        ]
        if not surfaces or len(surfaces) != len(layout.surfaces):
            raise ValueError(
                "layout must be a Word layout, as DocxLayoutAnalyzer gives"
            )
        document = self._open(source)
        part = str(document.part.partname).lstrip("/")
        roots = Notes(document).roots | {part: document.element.body}
        boxes: list[str] = []
        for region in sorted(
            layout.regions, key=lambda region: region.native_order or 0
        ):
            location = region.location
            if (
                not isinstance(location, DocxElementLocation)
                or location.part not in roots
            ):
                raise ValueError("layout does not match the source document")
            boxes.append(
                box(
                    region.id,
                    region.kind,
                    self._content(
                        document, roots[location.part], location.child_indexes
                    ),
                )
            )
        return page(boxes)

    @staticmethod
    def _open(source: Path | str | bytes | Artifact) -> Any:
        try:
            from docx import Document
        except ImportError as error:
            raise ImportError(
                "Rendering a Word layout requires: pip install 'raggae[layout-docx]'"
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
        return Document(BytesIO(data))

    def _content(self, document: Any, root: Any, indexes: tuple[int, ...]) -> str:
        """The HTML of the element at ``indexes``: a paragraph, a table, a picture, or a note."""
        from docx.oxml.ns import qn
        from docx.table import Table

        node = root
        for index in indexes:
            children = list(node)
            if not 0 <= index < len(children):
                raise ValueError("layout does not match the source document")
            node = children[index]
        if node.tag in (qn("w:drawing"), qn("w:pict")):
            return self._picture(document, node)
        if node.tag == qn("w:tbl"):
            rows = []
            for row in Table(node, document).rows:
                cells, previous = [], None
                for cell in row.cells:
                    if cell._tc is not previous:
                        cells.append(
                            f'<td style="border:1px solid #ccc;padding:2px 6px">{text(cell.text)}</td>'
                        )
                    previous = cell._tc
                rows.append(f"<tr>{''.join(cells)}</tr>")
            return f'<table style="border-collapse:collapse">{"".join(rows)}</table>'
        if node.tag == qn("w:p"):
            return text(own_text(node))
        if node.tag in NOTES:
            paragraphs = node.iter(qn("w:p"))
            return text("\n".join(map(own_text, paragraphs)))
        return f"<em>(a {escape(node.tag.rsplit('}', 1)[-1])} element, not shown)</em>"

    def _picture(self, document: Any, node: Any) -> str:
        from docx.oxml.ns import qn

        blips = list(node.iter(qn("a:blip")))
        embedded = blips[0].get(qn("r:embed")) if blips else None
        relation = document.part.rels.get(embedded) if embedded else None
        if relation is None or relation.is_external:
            return "<em>(a drawing without an embedded picture)</em>"
        shown = picture(relation.target_part.blob, self._max_picture_pixels)
        if shown is None:
            return f"<em>(a {escape(relation.target_part.content_type)} picture that cannot be shown)</em>"
        return shown
