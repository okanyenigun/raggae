from pathlib import Path
from typing import Any
from .policy import ContentTypePolicy
from ...schemas.result import CheckOutcome


class NoOpContentTypeDetector:
    """Disables content-type detection without reading the file.

    Configure it with a ``ContentTypePolicy``, or with the policy's fields as keywords
    (``NoOpContentTypeDetector(prefix_bytes=16)``), not both.
    """

    def __init__(
        self, policy: ContentTypePolicy | None = None, **settings: Any
    ) -> None:
        if policy is not None and settings:
            raise TypeError(
                "pass a ContentTypePolicy or its fields as keywords, not both"
            )
        self._policy = policy if policy is not None else ContentTypePolicy(**settings)

    async def check_async(
        self, path: Path, claimed_extension: str | None = None
    ) -> CheckOutcome:
        """``check``, awaited directly: it touches no file, so it needs no worker thread."""
        return self.check(path, claimed_extension)

    def check(self, path: Path, claimed_extension: str | None = None) -> CheckOutcome:
        return CheckOutcome()

    @property
    def name(self) -> str:
        return "validation_content_type_noop"

    @property
    def disabled(self) -> bool:
        return True
