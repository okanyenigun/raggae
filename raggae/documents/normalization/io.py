"""Opening, closing, and successful-output handling for one worker call."""

import os
from collections.abc import Callable
from io import BytesIO
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from typing import BinaryIO, cast
from pydantic import BaseModel
from .models import NormalizationResult, NormalizationSource
from ..shared.artifacts import require_path


class SharedInputOutputHandler:
    """Handle resources; the supplied transformation handles document content."""

    def execute[ReportT: BaseModel](
        self,
        *,
        source: NormalizationSource,
        output_path: Path | str | None,
        transform: Callable[[BinaryIO, BinaryIO], ReportT],
    ) -> NormalizationResult[ReportT]:
        """Run ``transform`` from the source to memory, or to ``output_path`` complete or not at all."""
        original = self.source(source)
        destination = None if output_path is None else require_path(output_path)
        if not callable(transform):
            raise TypeError("transform must be callable")

        with self._open_source(original) as reader:
            if destination is None:
                with BytesIO() as output:
                    report = transform(reader, output)
                    data = output.getvalue()
                return self._result(report, original, data=data)

            if os.path.lexists(destination):
                raise FileExistsError(f"destination already exists: {destination}")
            staging = None
            try:
                # Private scratch output is only for this call, not a returned
                # temporary-storage mode. Close it before publishing the file.
                with NamedTemporaryFile(
                    mode="w+b",
                    prefix=".raggae-",
                    suffix=".part",
                    dir=destination.parent,
                    delete=False,
                ) as temporary_output:
                    staging = Path(temporary_output.name)
                    # The wrapper delegates binary I/O to its underlying file,
                    # but typeshed does not declare it as a BinaryIO subclass.
                    report = transform(reader, cast(BinaryIO, temporary_output))
                result = self._result(report, original, path=destination)
                if result.outcome == "changed":
                    # A hard link publishes complete bytes without replacing a
                    # destination created by somebody else during the call.
                    os.link(staging, destination)
                return result
            finally:
                if staging is not None:
                    staging.unlink(missing_ok=True)

    @staticmethod
    def source(value: object) -> Path | bytes:
        """A worker's source: its bytes as given, or its path made absolute."""
        if isinstance(value, bytes):
            return value
        if isinstance(value, (str, Path)):
            return require_path(value)
        raise TypeError("source must be a path (Path or str) or bytes")

    @staticmethod
    def _result[ReportT: BaseModel](
        report: ReportT,
        original: Path | bytes,
        *,
        data: bytes | None = None,
        path: Path | None = None,
    ) -> NormalizationResult[ReportT]:
        outcome = getattr(report, "outcome", None)
        if outcome == "changed":
            return NormalizationResult(report=report, data=data, path=path)
        if outcome == "no_change":
            if isinstance(original, bytes):
                return NormalizationResult(report=report, data=original)
            return NormalizationResult(report=report, path=original)
        if outcome == "failed":
            return NormalizationResult(report=report)
        raise ValueError("transformation returned an unknown outcome")

    @staticmethod
    def _open_source(source: Path | bytes) -> BinaryIO:
        if isinstance(source, bytes):
            return BytesIO(source)
        # A seekable on-disk document must be a regular file. Non-blocking open
        # prevents a mistaken FIFO path from hanging before that check.
        descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        try:
            if not S_ISREG(os.fstat(descriptor).st_mode):
                raise ValueError("source path must identify a regular file")
            return os.fdopen(descriptor, "rb")
        except BaseException:
            os.close(descriptor)
            raise
