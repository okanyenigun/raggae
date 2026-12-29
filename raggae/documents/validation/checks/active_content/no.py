from pathlib import Path
from typing import Any
from .policy import ActiveContentPolicy
from ...schemas.result import CheckOutcome


class NoOpActiveContentProbe:
    """Disables active-content inspection and advertises no format coverage.

    Configure it with an ``ActiveContentPolicy``, or with the policy's fields as keywords
    (``NoOpActiveContentProbe(allowed_reference_hosts={"example.com"})``), not both.
    """

    def __init__(
        self, policy: ActiveContentPolicy | None = None, **settings: Any
    ) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass an ActiveContentPolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else ActiveContentPolicy(**settings)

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
        return "validation_active_content_noop"

    @property
    def handles(self) -> frozenset[str]:
        return frozenset()

    @property
    def disabled(self) -> bool:
        return True
