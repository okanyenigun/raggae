from pathlib import Path
from typing import Any
from .policy import IdentityPolicy
from ...schemas.result import CheckOutcome


class NoOpIdentityProbe:
    """Disables file-identity inspection without filesystem access.

    Configure it with an ``IdentityPolicy``, or with the policy's fields as keywords
    (``NoOpIdentityProbe(max_bytes=50_000_000)``), not both.
    """

    def __init__(self, policy: IdentityPolicy | None = None, **settings: Any) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass an IdentityPolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else IdentityPolicy(**settings)

    async def check_async(self, path: Path) -> CheckOutcome:
        """``check``, awaited directly: it touches no file, so it needs no worker thread."""
        return self.check(path)

    def check(self, path: Path) -> CheckOutcome:
        return CheckOutcome()

    @property
    def name(self) -> str:
        return "validation_identity_noop"

    @property
    def disabled(self) -> bool:
        return True
