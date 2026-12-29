"""The small boundary between page/frame handling and a text recognizer."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable
from PIL import Image

# A table's cells in pixels, (left, top, right, bottom), row by row from the top left. A
# merged cell stands at each row and column it covers, with the same box.
type CellGrid = Sequence[Sequence[tuple[int, int, int, int]]]


@runtime_checkable
class OcrService(Protocol):
    async def recognize_async(self, image: Image.Image) -> str: ...

    def recognize(self, image: Image.Image) -> str:
        """Recognize the text in one RGB image; do not close or retain it.

        Return the recognized text, or an empty string when nothing was
        recognized. Never invent boxes or confidences. Failures must raise,
        never masquerade as an empty result.
        """
        ...


@runtime_checkable
class TableOcrService(OcrService, Protocol):
    """An OCR service that can also read a whole table at once, rather than cell by cell."""

    async def recognize_table_async(
        self, image: Image.Image, cells: CellGrid
    ) -> list[list[str | None]]: ...

    def recognize_table(
        self, image: Image.Image, cells: CellGrid
    ) -> list[list[str | None]]:
        """The text of each cell of the one table in an RGB image; do not close or retain it.

        Return the rows and columns as the service sees them: a table of another
        shape than ``cells`` is refused by the caller. The text of a merged cell stands
        at its first row and column. None says that a cell has writing that could
        not be read; an empty string, that it is empty. Failures must raise.
        """
        ...
