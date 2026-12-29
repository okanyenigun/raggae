"""Extract metadata about a document's chunks with any enricher, by chunk ID."""

from typing import Any
from pydantic import JsonValue, TypeAdapter, ValidationError
from ..base import Enricher
from ..models import EnrichmentFinding, EnrichmentFindingCode, EnrichmentResult
from ...chunking.models import ChunkingResult
from ...shared.content import Content


class DocumentEnricher:
    """Extract ``enricher``'s fields about each chunk of a ``ChunkingResult``.

    The enricher works on plain texts: it is given the chunks' texts, in order,
    and returns one dictionary per text. The coordinator gives each dictionary
    its chunk's ID. The result holds only those fields; its ``add_to`` puts them
    into the chunks' ``metadata.enrichment``. A chunk the enricher returned None
    for has no fields, but a finding.

    ``enrich_async`` gives the same result for async callers, awaiting the
    enricher's ``enrich_async``.
    """

    _ANSWERS: TypeAdapter[list[dict[str, JsonValue] | None]] = TypeAdapter(
        list[dict[str, JsonValue] | None]
    )

    def __init__(self, enricher: Enricher) -> None:
        if not isinstance(enricher, Enricher):
            raise TypeError(
                "enricher must provide name, enrich(texts) and enrich_async(texts), such as an LLMEnricher"
            )
        self._enricher = enricher

    @property
    def name(self) -> str:
        return "enrichment_document"

    def enrich(self, result: ChunkingResult) -> EnrichmentResult:
        chunks = self._chunks(result)
        return self._result(
            chunks, self._enricher.enrich([chunk.text for chunk in chunks])
        )

    async def enrich_async(self, result: ChunkingResult) -> EnrichmentResult:
        """``enrich`` for async callers, awaiting the enricher's ``enrich_async``."""
        chunks = self._chunks(result)
        answers = await self._enricher.enrich_async([chunk.text for chunk in chunks])
        return self._result(chunks, answers)

    @staticmethod
    def _chunks(result: object) -> tuple[Content, ...]:
        if not isinstance(result, ChunkingResult):
            raise TypeError("result must be a ChunkingResult")
        return result.contents

    def _result(self, chunks: tuple[Content, ...], answers: object) -> EnrichmentResult:
        """Each chunk's dictionary by its ID, and a finding for each chunk without one."""
        fields: dict[str, dict[str, JsonValue]] = {}
        findings: list[EnrichmentFinding] = []
        for chunk, values in zip(chunks, self._checked(answers, len(chunks))):
            identifier = chunk.metadata.id_
            if values is not None:
                fields[identifier] = values
            # A blank chunk has nothing to describe: that is no failure.
            elif chunk.text.strip():
                findings.append(
                    EnrichmentFinding(
                        code=EnrichmentFindingCode.FAILED,
                        message=f"{self._enricher.name} got no readable answer for this chunk; its fields were left unset.",
                        content_id=identifier,
                    )
                )
        return EnrichmentResult(
            enricher=self._enricher.name, fields=fields, findings=tuple(findings)
        )

    def _checked(
        self, answers: Any, expected: int
    ) -> list[dict[str, JsonValue] | None]:
        """The enricher's answers, one per chunk; an error names an enricher that breaks its contract."""
        try:
            checked = self._ANSWERS.validate_python(answers)
        except ValidationError as error:
            raise TypeError(
                f"{self._enricher.name} must return a list with a dictionary of JSON values, or None, per text: {error}"
            ) from error
        if len(checked) != expected:
            raise ValueError(
                f"{self._enricher.name} returned {len(checked)} answers for {expected} texts"
            )
        return checked
