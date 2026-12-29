"""The detection boundary, and local adapters with lazy optional dependency loading."""

from .base import LayoutDetection, LayoutDetectionService
from .docling import DoclingLayoutService
from .paddle import PaddleLayoutService

__all__ = [
    "DoclingLayoutService",
    "LayoutDetection",
    "LayoutDetectionService",
    "PaddleLayoutService",
]
