"""The text stage: the full reader, and the one for a pipeline that skips text reading."""

from .base import DocumentText
from .pass_through import PassThroughDocumentTextReader
from .reader import DocumentTextReader

__all__ = ["DocumentText", "DocumentTextReader", "PassThroughDocumentTextReader"]
