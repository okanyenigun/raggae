"""The enrichment stage: any enricher, on a document's chunks."""

from .base import DocumentEnrichment
from .enricher import DocumentEnricher

__all__ = ["DocumentEnricher", "DocumentEnrichment"]
