from typing import Any
from .policy import FilenamePolicy
from ...schemas.result import CheckOutcome


class NoOpFilenameValidator:
    """Disables filename validation without inspecting the input.

    Configure it with a ``FilenamePolicy``, or with the policy's fields as keywords
    (``NoOpFilenameValidator(require_extension=False)``), not both.
    """

    def __init__(self, policy: FilenamePolicy | None = None, **settings: Any) -> None:
        if policy is not None and settings:
            raise TypeError("pass a FilenamePolicy or its fields as keywords, not both")
        self._policy = policy if policy is not None else FilenamePolicy(**settings)

    async def check_async(self, filename: str) -> CheckOutcome:
        """``check``, awaited directly: it touches no file, so it needs no worker thread."""
        return self.check(filename)

    def check(self, filename: str) -> CheckOutcome:
        return CheckOutcome()

    @property
    def name(self) -> str:
        return "validation_filename_noop"

    @property
    def disabled(self) -> bool:
        return True
