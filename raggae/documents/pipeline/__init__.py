"""Run the whole document ingestion pipeline with one class."""

from .models import PipelineResult
from .pipeline import DocumentPipeline

__all__ = ["DocumentPipeline", "PipelineResult"]
