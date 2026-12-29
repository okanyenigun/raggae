"""Plain-text descriptions of images and tables, written by an LLM."""

from .base import CaptioningService
from .llm import LLMCaptioner

__all__ = ["CaptioningService", "LLMCaptioner"]
