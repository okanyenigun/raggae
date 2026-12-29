from typing import Protocol, runtime_checkable
from ...schemas.result import CheckOutcome


@runtime_checkable
class FilenameValidator(Protocol):
    """Checks a submitted filename. Pure string work — no filesystem access."""

    @property
    def name(self) -> str: ...

    async def check_async(self, filename: str) -> CheckOutcome: ...

    def check(self, filename: str) -> CheckOutcome: ...
