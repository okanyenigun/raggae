"""What the readers that use pdfminer.six share."""

from collections.abc import Iterator
from typing import Any


def page_characters(page: Any) -> Iterator[Any]:
    """A pdfminer page's characters (``LTChar``) in content order, those inside form XObjects too.

    They are not grouped, and their boxes and matrices are those of the page as displayed.
    """
    from pdfminer.converter import PDFPageAggregator
    from pdfminer.layout import LTChar
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager

    resources = PDFResourceManager()
    device = PDFPageAggregator(resources, laparams=None)
    PDFPageInterpreter(resources, device).process_page(page)
    pending = [iter(device.get_result())]
    while pending:
        item: Any = next(pending[-1], None)
        if item is None:
            pending.pop()
        elif isinstance(item, LTChar):
            yield item
        elif hasattr(item, "__iter__"):
            pending.append(iter(item))


def backend_errors() -> tuple[type[BaseException], ...]:
    """What pdfminer raises for a PDF it cannot read."""
    from pdfminer.pdftypes import PDFException
    from pdfminer.psparser import PSException

    return (
        PDFException,
        PSException,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        AssertionError,
        ZeroDivisionError,
        OverflowError,
        RecursionError,
        OSError,
    )
