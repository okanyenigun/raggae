"""The table stage: the full extractor, and the one for a pipeline that skips table extraction."""

from .base import DocumentTables
from .extractor import DocumentTableExtractor
from .pass_through import PassThroughDocumentTableExtractor

__all__ = [
    "DocumentTableExtractor",
    "DocumentTables",
    "PassThroughDocumentTableExtractor",
]
