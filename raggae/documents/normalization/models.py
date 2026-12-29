"""What normalization takes, the result every worker and the coordinator return, and the coordinator's report."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast, get_args
from pydantic import BaseModel, ConfigDict, SerializeAsAny


TextEncoding = Literal[
    "utf-8",
    "utf-8-sig",
    "utf-16",
    "utf-32",
    "cp1252",
    "iso-8859-1",
    "ascii",
]

# What a worker normalizes: a file's path, or its bytes.
type NormalizationSource = Path | str | bytes


def check_encoding(value: object, name: str) -> TextEncoding:
    """A supported text encoding, stripped; raises for anything else."""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} cannot be blank")
    encoding = value.strip()
    if encoding not in get_args(TextEncoding):
        raise ValueError(f"{name} must be one of: " + ", ".join(get_args(TextEncoding)))
    return cast(TextEncoding, encoding)


@dataclass(frozen=True, slots=True)
class NormalizationResult[ReportT: BaseModel]:
    """The normalized document and the report of what was done.

    The document is ``data`` when it is kept in memory and ``path`` when it is a
    file: exactly one of them on success (``changed`` or ``no_change``), neither
    when the outcome is ``failed``. ``no_change`` gives back the source as it was
    given, bytes or path.
    """

    report: ReportT
    data: bytes | None = field(default=None, repr=False)
    path: Path | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.report, BaseModel):
            raise TypeError("report must be a worker report model")
        if self.data is not None and not isinstance(self.data, bytes):
            raise TypeError("data must be bytes or None")
        if self.path is not None and not isinstance(self.path, Path):
            raise TypeError("path must be a Path or None")
        if self.outcome not in ("changed", "no_change", "failed"):
            raise ValueError("report must provide a supported normalization outcome")
        if self.outcome == "failed":
            if self.data is not None or self.path is not None:
                raise ValueError("a failed result cannot contain a document")
        elif (self.data is None) == (self.path is None):
            raise ValueError("a successful result requires exactly one of data or path")

    @property
    def outcome(self) -> str:
        """Common outcome; all other facts stay on the worker's report."""
        return cast(str, getattr(self.report, "outcome", None))

    def read_bytes(self) -> bytes:
        """The document's bytes, from memory or from its file."""
        if self.path is not None:
            return self.path.read_bytes()
        if self.data is None:
            raise ValueError("a failed result has no document")
        return self.data


class NormalizationStepReport(BaseModel):
    """Keep a worker's name and its own report, without document bytes."""

    model_config = ConfigDict(frozen=True)

    worker: str
    report: SerializeAsAny[BaseModel]
    output_path: Path | None = None


class DocumentNormalizationReport(BaseModel):
    """Overall outcome and reports for executed workers, in execution order."""

    model_config = ConfigDict(frozen=True)

    outcome: Literal["changed", "no_change", "failed"]
    steps: tuple[NormalizationStepReport, ...] = ()
