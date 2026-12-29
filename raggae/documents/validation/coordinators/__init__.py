"""The inspectors: the full one, and the one for a pipeline that skips validation."""

from .base import Inspector
from .inspector import DocumentInspector
from .pass_through import PassThroughDocumentInspector

__all__ = ["DocumentInspector", "Inspector", "PassThroughDocumentInspector"]
