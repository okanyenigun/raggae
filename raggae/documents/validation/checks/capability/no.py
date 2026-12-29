from pathlib import Path
from typing import Any
from .policy import CapabilityPolicy
from ...schemas.result import CheckOutcome


class NoOpCapabilityProbe:
    """Disables capability inspection and advertises no format coverage.

    Configure it with a ``CapabilityPolicy``, or with the policy's fields as keywords
    (``NoOpCapabilityProbe(sampled_pages=5)``), not both.
    """

    def __init__(self, policy: CapabilityPolicy | None = None, **settings: Any) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a CapabilityPolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else CapabilityPolicy(**settings)

    async def check_async(
        self,
        path: Path,
        detected_format: str | None = None,
        password: str | None = None,
    ) -> CheckOutcome:
        """``check``, awaited directly: it touches no file, so it needs no worker thread."""
        return self.check(path, detected_format, password)

    def check(
        self,
        path: Path,
        detected_format: str | None = None,
        password: str | None = None,
    ) -> CheckOutcome:
        return CheckOutcome()

    @property
    def name(self) -> str:
        return "validation_capability_noop"

    @property
    def handles(self) -> frozenset[str]:
        return frozenset()

    @property
    def disabled(self) -> bool:
        return True
