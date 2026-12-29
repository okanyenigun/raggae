"""A document's path or bytes, plus optional access information: the input every stage reads."""

from dataclasses import dataclass, field
from pathlib import Path


def require_path(value: object) -> Path:
    if not isinstance(value, (str, Path)):
        raise TypeError("path must be a Path or str")
    if isinstance(value, str) and not value.strip():
        raise ValueError("path cannot be blank")
    return Path(value).absolute()


def password_message(password: str | None) -> str:
    """Why an encrypted PDF did not open: no password was given, or a wrong one."""
    if password:
        return "PDF could not be opened with the supplied password."
    return "PDF is encrypted; a password is required."


@dataclass(frozen=True, slots=True, init=False)
class Artifact:
    """A document copy and its optional password; no ownership/lifetime system."""

    path: Path | None
    data: bytes | None = field(repr=False)
    password: str | None = field(default=None, repr=False)

    def __init__(
        self,
        *,
        path: Path | str | None = None,
        data: bytes | None = None,
        password: str | None = None,
    ) -> None:
        if (path is None) == (data is None):
            raise ValueError("artifact requires exactly one of path or data")

        if data is not None and not isinstance(data, bytes):
            raise TypeError("artifact data must be bytes")
        if password is not None and not isinstance(password, str):
            raise TypeError("password must be str or None")

        object.__setattr__(self, "path", None if path is None else require_path(path))
        object.__setattr__(self, "data", data)
        object.__setattr__(self, "password", password)

    def read_bytes(self) -> bytes:
        if self.path is not None:
            return self.path.read_bytes()
        assert self.data is not None
        return self.data
