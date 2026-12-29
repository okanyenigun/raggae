"""The boundary between learned reading order and the model that ranks the boxes."""

from typing import Protocol, runtime_checkable

type ScaledBox = tuple[int, int, int, int]


@runtime_checkable
class ReadingOrderService(Protocol):
    """A model that orders one page's boxes.

    Boxes are (left, top, right, bottom), scaled to 0-1000 and read left to
    right. The result gives each box's reading position: a permutation of
    0..len(boxes)-1, so position 0 is read first.
    """

    async def rank_async(self, boxes: tuple[ScaledBox, ...]) -> tuple[int, ...]: ...

    def rank(self, boxes: tuple[ScaledBox, ...]) -> tuple[int, ...]: ...
