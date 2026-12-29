"""Word text as ``DocxTextReader`` reads it; shared by the Word layout analyzer, text
reader and table extractor, so that they all see the same content.

Text is read as if tracked changes were accepted: insertions kept, deletions
left out. Alternate content is read from its ``mc:Choice``. Image alt text is
read; equations, embedded objects, and imported content are not, and ``notes``
collects the text-reader finding codes that say so. A text box and a note stand
apart from the paragraph they belong to: ``text_boxes`` and ``Notes`` find them.

Functions take python-docx's lxml elements. ``excluded`` holds the ``id()`` of
elements whose content belongs to another selected region.
"""

from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..text_reader.models import FindingCode

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
V = "{urn:schemas-microsoft-com:vml}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

DRAWINGS = frozenset({f"{W}drawing", f"{W}pict"})
# Containers whose children are ordinary content in the accepted view.
TRANSPARENT = frozenset(
    {
        f"{W}hyperlink",
        f"{W}smartTag",
        f"{W}customXml",
        f"{W}fldSimple",
        f"{W}ins",
        f"{W}moveTo",
        f"{W}dir",
        f"{W}bdo",
        f"{W}sdtContent",
        f"{W}sdt",
    }
)
DELETED = frozenset({f"{W}del", f"{W}moveFrom"})
REVISIONS = DELETED | {f"{W}ins", f"{W}moveTo"}
UNSUPPORTED = frozenset({f"{W}object", f"{W}altChunk", f"{M}oMath", f"{M}oMathPara"})
RUN_TEXT = {
    f"{W}t": None,
    f"{W}tab": "\t",
    f"{W}ptab": "\t",
    f"{W}br": "\n",
    f"{W}cr": "\n",
    f"{W}noBreakHyphen": "-",
}
TEXT_BOX = frozenset({f"{W}txbxContent"})
NOTES = frozenset({f"{W}footnote", f"{W}endnote"})
_REFERENCES = {
    f"{W}footnoteReference": f"{W}footnote",
    f"{W}endnoteReference": f"{W}endnote",
}
# Content controls and custom XML: their children are body-level content.
WRAPPERS = frozenset({f"{W}sdt", f"{W}sdtContent", f"{W}customXml"})


def paragraph_text(
    paragraph: Any, excluded: frozenset[int], notes: "set[FindingCode]"
) -> str:
    from ..text_reader.models import FindingCode

    pieces: list[str] = []

    def visit(node: Any) -> None:
        for child in node:
            tag = child.tag
            if id(child) in excluded or not isinstance(tag, str):
                continue
            if tag in REVISIONS:
                notes.add(FindingCode.REVISIONS_PRESENT)
            if tag in DELETED:
                continue
            if tag == f"{W}r":
                visit_run(child)
            elif tag in TRANSPARENT:
                visit(child)
            elif tag == f"{MC}AlternateContent":
                choice = child.find(f"{MC}Choice")
                if choice is not None:
                    visit(choice)
            elif tag in UNSUPPORTED:
                notes.add(FindingCode.UNSUPPORTED_CONTENT)

    def visit_run(run: Any) -> None:
        for child in run:
            tag = child.tag
            if id(child) in excluded or not isinstance(tag, str):
                continue
            if tag == f"{W}t":
                pieces.append(child.text or "")
            elif tag in RUN_TEXT:
                pieces.append(RUN_TEXT[tag] or "")
            elif tag in DRAWINGS:
                if is_text_box(child):
                    if _left_out(child, excluded):
                        notes.add(FindingCode.TEXT_BOXES_UNREAD)
                elif text := alt_text(child):
                    pieces.append(text)
            elif tag == f"{MC}AlternateContent":
                choice = child.find(f"{MC}Choice")
                if choice is not None:
                    visit_run(choice)
            elif tag in UNSUPPORTED:
                notes.add(FindingCode.UNSUPPORTED_CONTENT)

    visit(paragraph)
    return "".join(pieces)


def own_text(paragraph: Any) -> str:
    """The paragraph's text without the alt text of its pictures."""
    pictures = list(paragraph.iter(*DRAWINGS))  # Kept, so that their ids hold.
    return paragraph_text(paragraph, frozenset(map(id, pictures)), set())


def table_text(
    table: Any, excluded: frozenset[int], notes: "set[FindingCode]"
) -> str | None:
    """One row per line, cells joined by `` | ``; deleted rows left out."""
    from ..text_reader.models import FindingCode

    lines: list[str] = []
    for row in children(table, f"{W}tr"):
        properties = row.find(f"{W}trPr")
        if properties is not None and properties.find(f"{W}del") is not None:
            notes.add(FindingCode.REVISIONS_PRESENT)
            continue
        cells = [cell_text(cell, excluded, notes) for cell in children(row, f"{W}tc")]
        if any(cell.strip() for cell in cells):
            lines.append(" | ".join(cells))
    return "\n".join(lines) if lines else None


def cell_text(cell: Any, excluded: frozenset[int], notes: "set[FindingCode]") -> str:
    """One line per cell, so each table row stays on one line."""
    parts: list[str] = []
    for child in children(cell, f"{W}p", f"{W}tbl"):
        text = (
            paragraph_text(child, excluded, notes)
            if child.tag == f"{W}p"
            else table_text(child, excluded, notes)
        )
        if text is not None and text.strip():
            parts.append(" ".join(text.split()))
    return " ".join(parts)


def children(node: Any, *tags: str) -> list[Any]:
    """Direct children with these tags, looking through content-control wrappers."""
    found: list[Any] = []
    for child in node:
        if child.tag in tags:
            found.append(child)
        elif child.tag in WRAPPERS:
            found.extend(children(child, *tags))
    return found


def walk(
    node: Any, stop: frozenset[str] = frozenset()
) -> Iterator[tuple[Any, tuple[int, ...]]]:
    """The elements inside ``node`` in document order, each with its child indexes from there.

    Deleted content is left out, and so is alternate content but its first choice.
    Elements whose tag is in ``stop`` come without what is inside them.
    """
    pending: list[tuple[Any, tuple[int, ...]]] = [(node, ())]
    while pending:
        element, path = pending.pop()
        if path:
            tag = element.tag
            if tag in DELETED or tag == f"{MC}Fallback" or not isinstance(tag, str):
                continue
            if tag == f"{MC}Choice" and element.getprevious() is not None:
                continue
            yield element, path
            if tag in stop:
                continue
        pending += [
            (child, (*path, index))
            for index, child in reversed(list(enumerate(element)))
        ]


def text_boxes(block: Any) -> list[Any]:
    """The contents of the text boxes drawn in a paragraph or table, in order."""
    return [element for element, _ in walk(block, TEXT_BOX) if element.tag in TEXT_BOX]


def _left_out(drawing: Any, excluded: frozenset[int]) -> bool:
    """Whether a text box in the drawing holds text that nothing else reads."""

    def unread(container: Any) -> bool:
        return id(container) not in excluded and any(
            unread(block)
            if block.tag in WRAPPERS
            else id(block) not in excluded and has_text(block)
            for block in container
        )

    return any(unread(box) for box in text_boxes(drawing))


def has_text(element: Any) -> bool:
    return any((text.text or "").strip() for text in element.iter(f"{W}t"))


class Notes:
    """A Word document's footnotes and endnotes, found from the text that refers to them."""

    def __init__(self, document: Any) -> None:
        from docx.oxml import parse_xml
        from lxml.etree import LxmlError

        # Each part's root, by the part's name; a note is one of its children.
        self.roots: dict[str, Any] = {}
        self._notes: dict[tuple[str, str | None], tuple[str, int, Any]] = {}
        for relation in document.part.rels.values():
            kind = relation.reltype.rsplit("/", 1)[-1]
            if relation.is_external or kind not in ("footnotes", "endnotes"):
                continue
            name = str(relation.target_part.partname).lstrip("/")
            try:
                root = self.roots[name] = parse_xml(relation.target_part.blob)
            except LxmlError:
                continue  # Its notes are missing.
            for index, note in enumerate(root):
                if note.tag in NOTES:
                    key = note.tag, note.get(f"{W}id")
                    self._notes.setdefault(key, (name, index, note))

    def of(self, block: Any) -> tuple[list[tuple[str, int, Any]], bool]:
        """The notes a block refers to, each as its part, place there and element, and whether one is missing."""
        found: list[tuple[str, int, Any]] = []
        missing = False
        for element, _ in walk(block):
            if element.tag in _REFERENCES:
                key = _REFERENCES[element.tag], element.get(f"{W}id")
                note = self._notes.get(key)
                if note is None:
                    missing = True
                elif has_text(note[2]) and note not in found:
                    found.append(note)
        return found, missing


def alt_text(drawing: Any) -> str | None:
    if is_text_box(drawing):
        return None
    for properties in drawing.iter(f"{WP}docPr"):
        if description := properties.get("descr"):
            return " ".join(description.split()) or None
    for shape in drawing.iter(f"{V}shape", f"{V}rect"):
        if description := shape.get("alt"):
            return " ".join(description.split()) or None
    return None


def is_text_box(drawing: Any) -> bool:
    return next(drawing.iter(f"{W}txbxContent"), None) is not None


def unreadable(element: Any) -> str | None:
    """Why the text reader cannot read this element as a region, or None."""
    tag = element.tag
    if any(ancestor.tag == f"{MC}Fallback" for ancestor in element.iterancestors()):
        return "This element is an alternate representation of content read elsewhere."
    if tag in DRAWINGS and is_text_box(element):
        return "A text box is read by the paragraphs and tables inside it."
    if tag in (f"{W}p", f"{W}tbl", f"{W}sdt", f"{W}customXml") or tag in (
        DRAWINGS | NOTES
    ):
        return None
    return "This element's content is outside what DocxTextReader reads."


def resolve(body: Any, indexes: Sequence[int]) -> Any:
    """The element at zero-based child ``indexes`` from ``w:body`` or a notes part's root, or None."""
    node = body
    for index in indexes:
        elements = list(node)
        if index >= len(elements):
            return None
        node = elements[index]
    return node
