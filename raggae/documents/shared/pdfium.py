"""One lock for every use of PDFium, which crashes when two threads use it at once, even on two files."""

import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any


class _PdfiumLock:
    """Hold it while calling PDFium: opening, reading, drawing and closing. Never hold it over a ``yield``.

    The same thread may take it again. Docling uses PDFium too, with a lock of its own,
    which is taken as well once Docling is loaded.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._doclings: Any = None

    def __enter__(self) -> None:
        self._lock.acquire()
        self._depth += 1
        if self._depth == 1:
            locks = sys.modules.get("docling.utils.locks")
            self._doclings = getattr(locks, "pypdfium2_lock", None)
            if self._doclings is not None:
                self._doclings.acquire()

    def __exit__(self, *_: object) -> None:
        self._depth -= 1
        if self._depth == 0 and self._doclings is not None:
            self._doclings.release()
            self._doclings = None
        self._lock.release()


PDFIUM = _PdfiumLock()


@contextmanager
def opened_pdf(data: bytes, password: str | None) -> Generator[Any]:
    """The PDFium document, closed at the end; the lock is held only to open and to close it."""
    import pypdfium2 as pdfium

    with PDFIUM:
        document = pdfium.PdfDocument(data, password=password)
    try:
        yield document
    finally:
        with PDFIUM:
            document.close()
