"""OCR services for OcrTextReader."""

from .base import CellGrid, OcrService, TableOcrService
from .llm import LLMOcrService
from .ollama import OllamaOcrService
from .paddle import PaddleOcrService
from .tesseract import TesseractOcrService

__all__ = [
    "CellGrid",
    "LLMOcrService",
    "OcrService",
    "OllamaOcrService",
    "PaddleOcrService",
    "TableOcrService",
    "TesseractOcrService",
]
