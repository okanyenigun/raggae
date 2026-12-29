"""How the coordinators choose a worker by document format: names, aliases and the ``image`` key."""

from collections.abc import Mapping
from typing import Any
from .artifacts import Artifact

IMAGE_FORMATS = frozenset({"png", "jpeg", "tiff", "webp", "bmp", "gif"})
# The key that stands for every image format.
IMAGE = "image"
_ALIASES = {"jpg": "jpeg", "tif": "tiff"}


def canonical(format_: str) -> str:
    """The format's one name: ``" .JPG"`` is ``jpeg``."""
    name = format_.strip().removeprefix(".").casefold()
    return _ALIASES.get(name, name)


def document_format(source: Artifact, source_format: str | None) -> str:
    """The document's format: the one given, or its path's extension."""
    if source_format is not None and not isinstance(source_format, str):
        raise TypeError("source_format must be a string or None")
    format_ = source_format
    if format_ is None and source.path is not None:
        format_ = source.path.suffix
    if format_ is None or not format_.strip().removeprefix("."):
        raise ValueError(
            "source_format is required for bytes or a source without an extension"
        )
    return canonical(format_)


def workers_by_format[W](
    name: str, workers: Mapping[str, W] | None, protocol: Any
) -> dict[str, W]:
    """The workers given as the argument ``name``, checked, by canonical format."""
    if workers is not None and not isinstance(workers, Mapping):
        raise TypeError(f"{name} must map formats, such as 'pdf', to workers")
    chosen: dict[str, W] = {}
    for format_, worker in (workers or {}).items():
        if not isinstance(format_, str) or not format_.strip().removeprefix("."):
            raise ValueError(f"each {name} key must name a format, such as 'pdf'")
        if not isinstance(worker, protocol):
            raise TypeError(
                f"the {name} entry for {format_!r} must be a {protocol.__name__}"
            )
        key = canonical(format_)
        if key in chosen:
            raise ValueError(f"{name} names the format {key!r} twice")
        chosen[key] = worker
    return chosen


def worker_for[W](workers: Mapping[str, W], format_: str) -> W | None:
    """The worker given for this format, or for ``image`` when it is an image format."""
    worker = workers.get(format_)
    if worker is None and format_ in IMAGE_FORMATS:
        worker = workers.get(IMAGE)
    return worker
