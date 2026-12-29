"""Shared helpers for the normalization tests."""

from pathlib import Path


def source_bytes(source: Path | str | bytes) -> bytes:
    """A worker source's bytes: as given, or read from its file."""
    return source if isinstance(source, bytes) else Path(source).read_bytes()
