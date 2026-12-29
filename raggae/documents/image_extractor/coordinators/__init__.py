"""The image stage: the full extractor, and the one for a pipeline that skips image extraction."""

from .base import DocumentImages
from .extractor import DocumentImageExtractor
from .pass_through import PassThroughDocumentImageExtractor

__all__ = [
    "DocumentImageExtractor",
    "DocumentImages",
    "PassThroughDocumentImageExtractor",
]
