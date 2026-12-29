"""Markdown as raggae reads it; shared by the Markdown layout analyzer, text readers
and extractors, so that they all see the same blocks, lines and pictures.

CommonMark plus tables and strikethrough. Links contribute their labels and
images their alt text; nothing is rendered, fetched, or executed. Inline text
holding raw HTML is not read at all.
"""

import re
from collections import Counter
from collections.abc import Iterator, Sequence
from io import StringIO
from typing import TYPE_CHECKING, Any
from ..layout_analysis.models import LayoutRegion, MarkdownLinesLocation

if TYPE_CHECKING:
    from markdown_it.token import Token

# Raw HTML that draws a table or a picture, inside Markdown.
HTML_TABLE = re.compile(r"<\s*table\b", re.IGNORECASE)
HTML_PICTURE = re.compile(r"<\s*(img|picture|svg)\b", re.IGNORECASE)

# Where something is: its first and last line, one-based, and for a picture its
# position among the pictures of those lines.
type Place = tuple[int, int, int | None]


def parser() -> Any:
    """The markdown-it parser the Markdown readers use. Raises ImportError
    without markdown-it-py."""
    from markdown_it import MarkdownIt

    return MarkdownIt("commonmark").enable(["table", "strikethrough"])


def picture_parser() -> Any:
    """``parser``, with every link and picture target kept exactly as written.

    markdown-it's link checks and percent-encoding protect rendered HTML;
    nothing is rendered or fetched here.
    """
    markdown = parser()
    markdown.validateLink = lambda url: True
    markdown.normalizeLink = lambda url: url
    return markdown


def inline_text(tokens: Sequence["Token"]) -> str | None:
    """Collect visible inline text; None reports unsupported raw HTML."""
    parts: list[str] = []
    for token in tokens:
        if token.type == "html_inline":
            return None
        if token.type in ("text", "code_inline"):
            parts.append(token.content)
        elif token.type in ("softbreak", "hardbreak"):
            parts.append("\n")
        elif token.children:
            child_text = inline_text(token.children)
            if child_text is None:
                return None
            parts.append(child_text)
    return "".join(parts)


def source_lines(text: str) -> list[str]:
    """The source's lines, endings kept, numbered as markdown-it numbers them."""
    return list(StringIO(text, newline=""))


def placed(tokens: Sequence["Token"]) -> Iterator[tuple["Token", Place]]:
    """Every token with content, inline children included, in document order, with its lines.

    A token inside a paragraph, heading or table row has that block's lines.
    """
    pending = [
        (token, (token.map[0] + 1, token.map[1], None))
        for token in reversed(tokens)
        if token.map
    ]
    while pending:
        token, place = pending.pop()
        yield token, place
        pending.extend((child, place) for child in reversed(token.children or []))


def pictures(tokens: Sequence["Token"]) -> list[tuple["Token", Place]]:
    """Every Markdown picture in document order, with its place."""
    found: list[tuple[Token, Place]] = []
    seen: Counter[tuple[int, int]] = Counter()
    for token, (first, last, _) in placed(tokens):
        if token.type == "image":
            found.append((token, (first, last, seen[first, last])))
            seen[first, last] += 1
    return found


def pictures_in_tables(tokens: Sequence["Token"]) -> dict[Place, tuple[int, int]]:
    """The pictures in table cells, by their place: the zero-based line of the row, and the column."""
    found: dict[Place, tuple[int, int]] = {}
    column = -1
    seen: Counter[tuple[int, int]] = Counter()
    for token in tokens:
        if token.type == "tr_open":
            column = -1
        elif token.type in ("th_open", "td_open"):
            column += 1
        elif token.type == "table_close":
            column = -1
        elif token.type == "inline" and column >= 0 and token.map:
            first, last = token.map[0] + 1, token.map[1]
            for _ in pictures([token]):
                found[first, last, seen[first, last]] = token.map[0], column
                seen[first, last] += 1
    return found


def locate(
    selected: Sequence[LayoutRegion], line_count: int, *, pictures: bool = False
) -> tuple[list[tuple[LayoutRegion, Place]], list[tuple[LayoutRegion, str, str]]]:
    """The selected regions with their places, and why each other one cannot be used.

    The second list holds the region, a finding code and a message; the codes
    are the same in the text, image and table results. ``pictures`` accepts
    regions that are one picture, and not whole lines.
    """
    usable: list[tuple[LayoutRegion, Place]] = []
    problems: list[tuple[LayoutRegion, str, str]] = []
    repeats = Counter(
        region.location
        for region in selected
        if isinstance(region.location, MarkdownLinesLocation)
    )
    for region in selected:
        location = region.location
        if not isinstance(location, MarkdownLinesLocation):
            message = "This region has no Markdown lines."
            problems.append((region, "selection_unsupported", message))
        elif location.image_index is not None and not pictures:
            message = (
                "This region is a picture inside its lines; the image extractor "
                "returns it."
            )
            problems.append((region, "selection_unsupported", message))
        elif location.last_line > line_count:
            message = "The region's lines were not found in this document."
            problems.append((region, "region_unresolved", message))
        elif repeats[location] > 1:
            message = "Another selected region has the same lines; neither was used."
            problems.append((region, "selection_overlap", message))
        else:
            place = (location.first_line, location.last_line, location.image_index)
            usable.append((region, place))
    return usable, problems


def inside(place: Place, region: Place) -> bool:
    """Whether ``place`` is in a region: the region itself, or lines that hold it."""
    return place == region or (
        region[2] is None and region[0] <= place[0] and place[1] <= region[1]
    )


def owned(regions: Sequence[Place], places: Sequence[Place]) -> list[list[int]]:
    """For each region, the positions of the places it owns, in document order.

    A place inside several regions belongs to the innermost: the region that is
    exactly that place, or else the one with the fewest lines.
    """
    exact = {region: number for number, region in enumerate(regions)}
    by_size = sorted(
        (number for number, region in enumerate(regions) if region[2] is None),
        key=lambda number: regions[number][1] - regions[number][0],
    )
    result: list[list[int]] = [[] for _ in regions]
    for position, place in enumerate(places):
        owner = exact.get(place)
        if owner is None:
            owner = next((n for n in by_size if inside(place, regions[n])), None)
        if owner is not None:
            result[owner].append(position)
    return result
