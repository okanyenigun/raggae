"""Select or accept a worker sequence and publish only the successful final copy."""

import asyncio
from collections.abc import Generator
from dataclasses import dataclass, field
import errno
import inspect
import os
from pathlib import Path
import re
from tempfile import mkdtemp
from typing import Any, BinaryIO, Self
from pydantic import BaseModel
from ..base import NormalizationWorker
from ..format_conversion import (
    DocumentToHtmlConverter,
    LibreOfficeToPdfConverter,
    PillowImageToPdfConverter,
)
from ..image_orientation import PillowImageOrientationNormalizer
from ..io import SharedInputOutputHandler
from ..models import (
    DocumentNormalizationReport,
    NormalizationResult,
    NormalizationSource,
    NormalizationStepReport,
    TextEncoding,
    check_encoding,
)
from ..pdf_access import PdfDecryptionNormalizer
from ..sanitization import (
    CsvFormulaSanitizer,
    HtmlActiveContentSanitizer,
    HtmlMetadataSanitizer,
    ImageMetadataSanitizer,
    OoxmlActiveContentSanitizer,
    OoxmlMetadataSanitizer,
    PdfActiveContentSanitizer,
    PdfMetadataSanitizer,
)
from ..text_encoding import StrictTextEncodingNormalizer
from ..utils import write_all_bytes
from ...shared.artifacts import require_path

# One worker call: the worker, the document (path or bytes), and the keywords it takes.
type _WorkerCall = tuple[NormalizationWorker, Path | bytes, dict[str, Any]]
# The worker chain: yields each worker call, is sent the worker's result, and returns the
# finished result, or the report and changed document still to be copied to output_path.
type _Chain = Generator[
    _WorkerCall,
    NormalizationResult,
    NormalizationResult[DocumentNormalizationReport]
    | tuple[DocumentNormalizationReport, Path | bytes],
]


@dataclass(frozen=True, slots=True)
class _Call:
    """The checked arguments of one ``DocumentNormalizer.normalize`` call."""

    document: Path | bytes = field(repr=False)
    output_path: Path | None
    source_format: str | None
    password: str | None = field(repr=False)
    declared_encoding: TextEncoding | None
    target_encoding: TextEncoding

    @classmethod
    def checked(
        cls,
        source: object,
        *,
        output_path: Path | str | None,
        source_format: object,
        password: object,
        declared_encoding: object,
        target_encoding: object,
    ) -> Self:
        """The arguments checked, before any file is opened; the format defaults to the path's extension."""
        document = SharedInputOutputHandler.source(source)
        if password is not None and not isinstance(password, str):
            raise TypeError("password must be a string or None")
        if source_format is None:
            suffix = document.suffix if isinstance(document, Path) else ""
            format_ = suffix.removeprefix(".").casefold() or None
        elif not isinstance(source_format, str):
            raise TypeError("source_format must be a string or None")
        else:
            format_ = source_format.strip().removeprefix(".").casefold()
            if not format_:
                raise ValueError("source_format cannot be blank")
        return cls(
            document=document,
            output_path=None if output_path is None else require_path(output_path),
            source_format=format_,
            password=password,
            declared_encoding=None
            if declared_encoding is None
            else check_encoding(declared_encoding, "declared_encoding"),
            target_encoding=check_encoding(target_encoding, "target_encoding"),
        )


class DocumentNormalizer:
    """Pass each worker's artifact to the next; stop on the first failed result."""

    def __init__(
        self,
        *,
        workers: tuple[NormalizationWorker, ...] | None = None,
        intermediate_dir: Path | str | None = None,
        step_output_paths: tuple[Path | str | None, ...]
        | list[Path | str | None]
        | None = None,
    ) -> None:
        self._workers = None if workers is None else tuple(workers)
        self._intermediate_dir = (
            None if intermediate_dir is None else require_path(intermediate_dir)
        )
        if step_output_paths is not None and not isinstance(
            step_output_paths, (tuple, list)
        ):
            raise TypeError("step_output_paths must be a tuple, list, or None")
        self._step_output_paths = (
            None
            if step_output_paths is None
            else tuple(
                None if path is None else require_path(path)
                for path in step_output_paths
            )
        )
        self._io_handler = SharedInputOutputHandler()

    def normalize(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
        source_format: str | None = None,
        password: str | None = None,
        declared_encoding: TextEncoding | None = None,
        target_encoding: TextEncoding = "utf-8",
    ) -> NormalizationResult[DocumentNormalizationReport]:
        """Normalize ``source``, a path or bytes, in memory or into ``output_path``.

        ``source_format`` chooses the default workers (``"pdf"``); without it the
        path's extension does, so bytes need it. ``password`` opens an encrypted
        PDF. ``declared_encoding`` is a text file's encoding, when it is known;
        text is written in ``target_encoding``.
        """
        call = _Call.checked(
            source,
            output_path=output_path,
            source_format=source_format,
            password=password,
            declared_encoding=declared_encoding,
            target_encoding=target_encoding,
        )
        steps = self._chain(call)
        try:
            worker, document, options = next(steps)
            while True:
                worker, document, options = steps.send(
                    worker.normalize(document, **options)
                )
        except StopIteration as done:
            chained = done.value
        finally:
            # A worker error leaves the chain paused: closing it still removes its run directory.
            steps.close()
        if isinstance(chained, NormalizationResult):
            return chained
        return self._publish(call, *chained)

    async def normalize_async(
        self,
        source: NormalizationSource,
        *,
        output_path: Path | str | None = None,
        source_format: str | None = None,
        password: str | None = None,
        declared_encoding: TextEncoding | None = None,
        target_encoding: TextEncoding = "utf-8",
    ) -> NormalizationResult[DocumentNormalizationReport]:
        """``normalize`` for async callers, awaiting each worker's ``normalize_async``; the final copy to ``output_path`` runs in a worker thread."""
        call = _Call.checked(
            source,
            output_path=output_path,
            source_format=source_format,
            password=password,
            declared_encoding=declared_encoding,
            target_encoding=target_encoding,
        )
        steps = self._chain(call)
        try:
            worker, document, options = next(steps)
            while True:
                worker, document, options = steps.send(
                    await worker.normalize_async(document, **options)
                )
        except StopIteration as done:
            chained = done.value
        finally:
            steps.close()
        if isinstance(chained, NormalizationResult):
            return chained
        return await asyncio.to_thread(self._publish, call, *chained)

    def _chain(self, call: _Call) -> _Chain:
        """The worker chain, written once for both methods: yields each worker call, is sent its result."""
        workers = (
            self._default_workers(call.source_format, call.target_encoding)
            if self._workers is None
            else self._workers
        )
        self._validate_step_paths(call, len(workers))
        original = call.document
        current = original
        changed = False
        steps: list[NormalizationStepReport] = []
        run_directory: Path | None = None
        source_format = call.source_format
        try:
            for index, worker in enumerate(workers, 1):
                automatic_path = False
                if self._step_output_paths is not None:
                    destination = self._step_output_paths[index - 1]
                elif self._intermediate_dir is not None:
                    if run_directory is None:
                        run_directory = Path(
                            mkdtemp(prefix="run-", dir=self._intermediate_dir)
                        )
                    # The report identifies the actual output format after the
                    # worker runs. Until then, use an extension-free filename.
                    destination = run_directory / self._automatic_stem(
                        index, worker.name
                    )
                    automatic_path = True
                else:
                    destination = None

                # The final destination remains private to the coordinator.
                # Workers receive only their own intermediate destination.
                result = yield (
                    worker,
                    current,
                    {"output_path": destination, **self._options(worker, call)},
                )
                if result.outcome != "failed":
                    current = (
                        result.path if result.path is not None else result.read_bytes()
                    )
                    source_format = self._output_format(
                        worker, result.report, source_format
                    )
                    if (
                        automatic_path
                        and result.outcome == "changed"
                        and current == destination
                    ):
                        assert destination is not None
                        named_path = destination.with_suffix("." + source_format)
                        # Complete bytes only, without overwriting a file even
                        # if another process creates the named destination.
                        os.link(destination, named_path)
                        destination.unlink()
                        current = named_path
                steps.append(
                    NormalizationStepReport(
                        worker=worker.name,
                        report=result.report,
                        output_path=current
                        if result.outcome == "changed" and isinstance(current, Path)
                        else None,
                    )
                )
                if result.outcome == "failed":
                    return NormalizationResult(
                        report=DocumentNormalizationReport(
                            outcome="failed", steps=tuple(steps)
                        ),
                    )
                changed = changed or result.outcome == "changed"

            report = DocumentNormalizationReport(
                outcome="changed" if changed else "no_change", steps=tuple(steps)
            )
            if not changed:
                return self._finished(report, original)
            if call.output_path is None:
                return self._finished(report, current)
            return report, current
        finally:
            if run_directory is not None:
                # Only remove an empty directory created by this call. Completed
                # step files survive both successful and failed chains.
                try:
                    run_directory.rmdir()
                except OSError as error:
                    if error.errno not in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOENT):
                        raise

    def _publish(
        self,
        call: _Call,
        report: DocumentNormalizationReport,
        current: Path | bytes,
    ) -> NormalizationResult[DocumentNormalizationReport]:
        """Copy the changed document to ``call.output_path``, complete or not at all."""
        assert call.output_path is not None

        def publish(source: BinaryIO, output: BinaryIO) -> DocumentNormalizationReport:
            while chunk := source.read(64 * 1024):
                write_all_bytes(output, chunk)
            return report

        return self._io_handler.execute(
            source=current, output_path=call.output_path, transform=publish
        )

    @staticmethod
    def _finished(
        report: DocumentNormalizationReport, document: Path | bytes
    ) -> NormalizationResult[DocumentNormalizationReport]:
        if isinstance(document, Path):
            return NormalizationResult(report=report, path=document)
        return NormalizationResult(report=report, data=document)

    @staticmethod
    def _options(worker: NormalizationWorker, call: _Call) -> dict[str, Any]:
        """The call's settings this worker takes: those its ``normalize`` names as parameters.

        The password goes to a worker with a ``password`` parameter (PDF decryption),
        the encodings to one with ``declared_encoding``/``target_encoding`` (text
        encoding); a worker that takes only ``**kwargs`` gets none of them.
        """
        settings = {
            "password": call.password,
            "declared_encoding": call.declared_encoding,
            "target_encoding": call.target_encoding,
        }
        try:
            parameters = inspect.signature(worker.normalize).parameters
        except (TypeError, ValueError):
            return {}
        named = {
            name
            for name, parameter in parameters.items()
            if parameter.kind
            in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }
        return {name: value for name, value in settings.items() if name in named}

    def _validate_step_paths(self, call: _Call, worker_count: int) -> None:
        if self._step_output_paths is None:
            return
        if len(self._step_output_paths) != worker_count:
            raise ValueError(
                "step_output_paths must have one entry for each selected worker"
            )
        forbidden = {
            path.resolve()
            for path in (call.document, call.output_path)
            if isinstance(path, Path)
        }
        seen: set[Path] = set()
        for path in self._step_output_paths:
            if path is None:
                continue
            canonical = path.resolve()
            if canonical in seen or canonical in forbidden:
                raise ValueError(
                    "step_output_paths must be distinct from each other, the source, and the final destination"
                )
            seen.add(canonical)
            if os.path.lexists(path):
                raise FileExistsError(f"destination already exists: {path}")
            if not path.parent.exists():
                raise FileNotFoundError(
                    f"destination parent does not exist: {path.parent}"
                )
            if not path.parent.is_dir():
                raise NotADirectoryError(
                    f"destination parent is not a directory: {path.parent}"
                )

    @staticmethod
    def _automatic_stem(index: int, worker_name: str) -> str:
        name = worker_name.removeprefix("normalization_")
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_-")[:80] or "worker"
        return f"{index:02d}-{name}"

    @staticmethod
    def _output_format(
        worker: NormalizationWorker, report: BaseModel, previous_format: str | None
    ) -> str:
        # Naming is coordination, not a new requirement on worker protocols.
        # Reported image/package formats take precedence over input extensions.
        if isinstance(
            worker,
            (
                PdfDecryptionNormalizer,
                PdfActiveContentSanitizer,
                PdfMetadataSanitizer,
                PillowImageToPdfConverter,
                LibreOfficeToPdfConverter,
            ),
        ):
            return "pdf"
        if isinstance(
            worker,
            (
                HtmlActiveContentSanitizer,
                HtmlMetadataSanitizer,
                DocumentToHtmlConverter,
            ),
        ):
            return "html"
        if isinstance(worker, CsvFormulaSanitizer):
            return "csv"
        if isinstance(
            worker, (PillowImageOrientationNormalizer, ImageMetadataSanitizer)
        ):
            value = getattr(report, "image_format", None)
        elif isinstance(worker, (OoxmlActiveContentSanitizer, OoxmlMetadataSanitizer)):
            value = getattr(report, "document_format", None)
        elif isinstance(worker, StrictTextEncodingNormalizer):
            value = previous_format
        else:
            return "bin"
        if not isinstance(value, str):
            return "bin"
        value = {"jpeg": "jpg", "tif": "tiff", "markdown": "md"}.get(
            value.casefold(), value.casefold()
        )
        return value if re.fullmatch(r"[a-z0-9]{1,16}", value) else "bin"

    @staticmethod
    def _default_workers(
        source_format: str | None, target_encoding: str
    ) -> tuple[NormalizationWorker, ...]:
        if not source_format:
            raise ValueError(
                "source_format is required for in-memory sources or paths without an extension"
            )
        if source_format in {"html", "csv"} and target_encoding != "utf-8":
            raise ValueError("automatic HTML/CSV flows require target_encoding='utf-8'")

        if source_format == "pdf":
            return (
                PdfDecryptionNormalizer(),
                PdfActiveContentSanitizer(),
                PdfMetadataSanitizer(),
            )
        if source_format in {"docx", "xlsx", "pptx"}:
            return (OoxmlActiveContentSanitizer(), OoxmlMetadataSanitizer())
        if source_format in {"jpg", "jpeg", "png", "tif", "tiff"}:
            return (PillowImageOrientationNormalizer(), ImageMetadataSanitizer())
        if source_format == "html":
            return (
                StrictTextEncodingNormalizer(),
                HtmlActiveContentSanitizer(),
                HtmlMetadataSanitizer(),
            )
        if source_format == "csv":
            return (StrictTextEncodingNormalizer(), CsvFormulaSanitizer())
        if source_format in {"txt", "md", "json", "jsonl"}:
            return (StrictTextEncodingNormalizer(),)
        raise ValueError(
            f"no default normalization flow for source_format: {source_format}"
        )
