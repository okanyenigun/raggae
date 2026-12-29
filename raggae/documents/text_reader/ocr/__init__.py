"""OCR text reading with an injected recognition service."""

from .reader import OcrTextReader
from .services import (
    LLMOcrService,
    OcrService,
    OllamaOcrService,
    PaddleOcrService,
    TableOcrService,
    TesseractOcrService,
)

__all__ = [
    "LLMOcrService",
    "OcrService",
    "OcrTextReader",
    "OllamaOcrService",
    "PaddleOcrService",
    "TableOcrService",
    "TesseractOcrService",
]
