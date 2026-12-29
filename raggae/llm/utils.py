"""Helpers shared by raggae's model adapters (tokenizers, embedders)."""

from importlib import import_module
from types import ModuleType


def require_library(name: str, extra: str, what: str) -> ModuleType:
    """Import an optional library, naming the extra that installs it when it is missing."""
    try:
        return import_module(name)
    except ImportError as error:
        raise ImportError(f"{what} requires: pip install 'raggae[{extra}]'") from error
