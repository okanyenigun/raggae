"""A PowerPoint chart as a table: the numbers it is drawn from, which the file keeps with it.

Functions take a chart part's root element (``c:chartSpace``), whatever the chart's type.
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from ..models import TableCell
from ...shared.pptx_text import body_text
from ...shared.xlsx_text import value_text

C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


@dataclass(frozen=True, slots=True)
class _Series:
    """A line, a set of bars or of points: its values by the number of their point."""

    name: str
    unit: str  # The title of the axis that the values are on.
    label_name: str  # The title of the axis that the labels are on.
    labels: tuple[dict[int, str], ...]  # What each point is; outermost first.
    values: dict[int, str]
    sizes: dict[int, str]  # Of bubbles.


def chart_title(space: Any) -> str:
    """The title written on the chart, or an empty text."""
    chart = space.find(f"{C}chart")
    return "" if chart is None else _title(chart)


def chart_cells(space: Any) -> tuple[TableCell, ...]:
    """The chart's numbers as a table's cells; none when the file keeps no numbers.

    One row per category, or per x value, and one column per series, named by the
    series. The first column is named by its axis' title, when that has one. The
    title of a value axis, often a unit, is a header over its series. Categories in
    groups have a column per level, and the group's name in each row. Bubbles, and
    series that do not share their categories, are listed one below the other
    instead: series, x, y and size.

    Numbers are as stored, not as displayed: 0.42 where the chart shows 42%. Dates
    are ISO 8601.
    """
    series = _series(space)
    if not any(one.values for one in series):
        return ()
    first = next((one.labels for one in series if one.labels), ())
    shared = all(one.labels in ((), first) for one in series)
    if shared and not any(one.sizes for one in series):
        return _side_by_side(series, first)
    return _one_below_the_other(series)


def _side_by_side(
    series: list[_Series], labels: tuple[dict[int, str], ...]
) -> tuple[TableCell, ...]:
    label_name = next((one.label_name for one in series if one.label_name), "")
    points = set().union(*(one.values for one in series), *labels)
    rows = [
        [*label, *(one.values.get(point, "") for one in series)]
        for point, label in _labelled(points, labels)
    ]
    depth = max(1, len(labels))
    names = [label_name, *[""] * (depth - 1)]
    units = [one.unit for one in series]
    if not any(units):
        return _cells([[*names, *(one.name for one in series)]], rows)
    # Two header rows: each unit over its series, then the series' names.
    top = [
        TableCell(row=0, column=column, row_span=2, text=name, header=True)
        for column, name in enumerate(names)
    ]
    start = 0
    for end in range(1, len(units) + 1):
        if end == len(units) or units[end] != units[start]:
            top.append(
                TableCell(
                    row=0,
                    column=depth + start,
                    column_span=end - start,
                    text=units[start],
                    header=True,
                )
            )
            start = end
    below = [
        TableCell(row=1, column=depth + index, text=one.name, header=True)
        for index, one in enumerate(series)
    ]
    return (*top, *below, *_cells([], rows, first_row=2))


def _one_below_the_other(series: list[_Series]) -> tuple[TableCell, ...]:
    def named(names: Iterable[str], otherwise: str) -> str:
        return next(filter(None, names), otherwise)

    sizes = any(one.sizes for one in series)
    header = [
        "Series",
        named((one.label_name for one in series), "X"),
        named((one.unit for one in series), "Y"),
        *(["Size"] if sizes else []),
    ]
    rows = [
        [
            one.name,
            " / ".join(filter(None, label)),
            one.values[point],
            *([one.sizes.get(point, "")] if sizes else []),
        ]
        for one in series
        for point, label in _labelled(set(one.values).union(*one.labels), one.labels)
        if point in one.values
    ]
    return _cells([header], rows)


def _cells(
    headers: list[list[str]], rows: list[list[str]], first_row: int = 0
) -> tuple[TableCell, ...]:
    return tuple(
        TableCell(row=y, column=x, text=text, header=y < first_row + len(headers))
        for y, row in enumerate([*headers, *rows], first_row)
        for x, text in enumerate(row)
    )


def _labelled(
    points: set[int], labels: tuple[dict[int, str], ...]
) -> Iterable[tuple[int, list[str]]]:
    """Each point with its label per level; numbered from 1 when the chart has no labels."""
    current = [""] * len(labels)
    for point in sorted(points):
        for level, texts in enumerate(labels):
            # A group's name is stored once, at its first point, and holds until the next.
            if point in texts:
                current[level:] = [texts[point], *[""] * (len(labels) - level - 1)]
            elif level == len(labels) - 1:
                current[level] = ""
        yield point, list(current) if labels else [str(point + 1)]


def _series(space: Any) -> list[_Series]:
    area = space.find(f"{C}chart/{C}plotArea")
    if area is None:
        return []
    epoch = _epoch(space)
    axes = {
        name.get("val"): axis
        for axis in area
        if axis.tag in (f"{C}catAx", f"{C}dateAx", f"{C}valAx")
        and (name := axis.find(f"{C}axId")) is not None
    }
    found: list[_Series] = []
    for plot in area:
        own = [
            axes[name.get("val")]
            for name in plot.findall(f"{C}axId")
            if name.get("val") in axes
        ]
        # Points in a scatter chart are on two value axes, the x axis first.
        of_values = [axis for axis in own if axis.tag == f"{C}valAx"]
        of_labels = [axis for axis in own if axis.tag != f"{C}valAx"] or of_values[:-1]
        for one in sorted(plot.findall(f"{C}ser"), key=_place):
            labels = _child(one, "cat", "xVal")
            values = _child(one, "val", "yVal")
            sizes = _child(one, "bubbleSize")
            found.append(
                _Series(
                    name=_words(one.find(f"{C}tx")),
                    unit=next(map(_title, of_values[-1:]), ""),
                    label_name=next(map(_title, of_labels), ""),
                    labels=_levels(labels, epoch),
                    values=_points(values, epoch),
                    sizes=_points(sizes, epoch),
                )
            )
    return found


def _place(series: Any) -> int:
    order = series.find(f"{C}order")
    return _whole(None if order is None else order.get("val")) or 0


def _child(parent: Any, *names: str) -> Any:
    return next(
        (child for name in names if (child := parent.find(f"{C}{name}")) is not None),
        None,
    )


def _levels(source: Any, epoch: datetime) -> tuple[dict[int, str], ...]:
    """The labels by level, outermost first; the file lists the innermost first."""
    if source is None:
        return ()
    levels = [_points(level, epoch) for level in source.iter(f"{C}lvl")]
    return tuple(reversed(levels)) or tuple(filter(None, [_points(source, epoch)]))


def _points(source: Any, epoch: datetime) -> dict[int, str]:
    """The texts, dates or numbers saved in the chart, by the number of their point."""
    if source is None:
        return {}
    texts: dict[int, str] = {}
    for point in source.iter(f"{C}pt"):
        index = _whole(point.get("idx"))
        text = " ".join((point.findtext(f"{C}v") or "").split())
        saved = point.getparent()
        if saved.tag in (f"{C}numCache", f"{C}numLit"):
            shown_as = point.get("formatCode") or saved.findtext(f"{C}formatCode")
            text = _number(text, shown_as or "", epoch)
        if index is not None and text:
            texts[index] = text
    return texts


def _number(written: str, shown_as: str, epoch: datetime) -> str:
    """A stored number, or the date that it stands for; empty for an error such as #N/A."""
    from openpyxl.styles.numbers import is_date_format, is_timedelta_format
    from openpyxl.utils.datetime import from_excel

    try:
        number = float(written)
    except ValueError:
        return ""
    if not math.isfinite(number):
        return ""
    if is_date_format(shown_as):
        try:
            return value_text(
                from_excel(number, epoch, timedelta=is_timedelta_format(shown_as))
            )
        except (ValueError, OverflowError):
            pass  # Not a date after all.
    return value_text(number)


def _epoch(space: Any) -> datetime:
    """The day that dates are counted from: files made on an old Mac start in 1904."""
    from openpyxl.utils.datetime import MAC_EPOCH, WINDOWS_EPOCH

    setting = space.find(f"{C}date1904")
    old = setting is not None and setting.get("val", "1") in ("1", "true")
    return MAC_EPOCH if old else WINDOWS_EPOCH


def _whole(written: str | None) -> int | None:
    text = written or ""
    return int(text) if text.isdecimal() and len(text) < 10 else None


def _title(parent: Any) -> str:
    """The title of the chart or of an axis, or an empty text."""
    title = parent.find(f"{C}title")
    return "" if title is None else _words(title.find(f"{C}tx"))


def _words(text: Any) -> str:
    """A title or a series' name on one line, written in the chart or taken from a cell."""
    if text is None:
        return ""
    rich = text.find(f"{C}rich")
    if rich is not None:
        return " ".join((body_text(rich) or "").split())
    values = " ".join(value.text or "" for value in text.iter(f"{C}v"))
    return " ".join(values.split())
