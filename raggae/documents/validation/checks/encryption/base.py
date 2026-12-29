from typing import Protocol, runtime_checkable
from pathlib import Path
from ...schemas.result import CheckOutcome


@runtime_checkable
class EncryptionValidator(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def handles(self) -> frozenset[str]: ...

    async def check_async(
        self,
        path: Path,
        detected_format: str | None = None,
        password: str | None = None,
    ) -> CheckOutcome: ...

    def check(
        self,
        path: Path,
        detected_format: str | None = None,
        password: str | None = None,
    ) -> CheckOutcome: ...
