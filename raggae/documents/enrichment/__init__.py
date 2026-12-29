"""Add metadata about each chunk (keywords, tags, summary, or your own fields) for search and filtering."""

from .base import Enricher
from .coordinators import DocumentEnricher, DocumentEnrichment
from .llm import LLMEnricher
from .models import (
    EnrichmentField,
    EnrichmentFinding,
    EnrichmentFindingCode,
    EnrichmentResult,
)

__all__ = [
    "DocumentEnricher",
    "DocumentEnrichment",
    "Enricher",
    "EnrichmentField",
    "EnrichmentFinding",
    "EnrichmentFindingCode",
    "EnrichmentResult",
    "LLMEnricher",
]
