"""What enrichment asks for (the caller's own fields) and returns: each chunk's extracted metadata, and where it fell back."""

from collections.abc import Sequence
from enum import StrEnum
from typing import Any, Literal
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PydanticUndefinedAnnotation,
    PydanticUserError,
    TypeAdapter,
    field_validator,
)

from ..shared.content import Content, Identifier


class Entity(BaseModel):
    """One entity, as the model answers it for the ``entities`` preset."""

    text: str = Field(description="The name as written in the chunk.")
    kind: Literal["person", "organization", "place", "product", "date", "other"] = (
        Field(description="What the name refers to.")
    )


class EnrichmentField(BaseModel):
    """One piece of metadata to extract about each chunk, defined by the caller.

    ``name`` is the key its value is stored under in ``metadata.enrichment``;
    ``prompt`` tells the model what to extract; ``type_`` is the value's type,
    anything Pydantic validates (``str``, ``list[str]``, ``Literal["low", "high"]``,
    ``bool``, ``int``, a model, …). ``LLMEnricher`` refuses free-form types (``dict``,
    ``Any``): use a model with named fields. The value is stored as JSON.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(
        pattern=r"^[A-Za-z][A-Za-z0-9_]*$",
        description="The key the value is stored under in metadata.enrichment: letters, digits and underscores, starting with a letter.",
        examples=["risk", "part_names"],
    )
    prompt: str = Field(
        description="What to extract, as the model reads it; sent as the field's description in the answer's JSON schema.",
        examples=["How risky is the work this chunk describes?"],
    )
    type_: Any = Field(
        description="The value's type: anything Pydantic validates and can describe in a JSON schema.",
    )

    @field_validator("prompt")
    @classmethod
    def _prompt_not_blank(cls, prompt: str) -> str:
        if not prompt.strip():
            raise ValueError("prompt must not be blank")
        return prompt

    @field_validator("type_")
    @classmethod
    def _type_usable(cls, type_: Any) -> Any:
        try:
            TypeAdapter(type_).json_schema()
        except (PydanticUserError, PydanticUndefinedAnnotation, TypeError) as error:
            raise ValueError(
                f"type_ must be a type Pydantic validates and describes in a JSON schema: {error}"
            ) from error
        return type_


class EnrichmentFindingCode(StrEnum):
    """Where enrichment fell back."""

    # The enricher got no readable answer for a chunk (a refusal, cut off, a field
    # missing or of the wrong kind); that chunk's fields were left unset.
    FAILED = "enrichment.failed"


class EnrichmentFinding(BaseModel):
    """A place where enrichment fell back, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: EnrichmentFindingCode = Field(
        description="Stable machine-readable reason.",
        examples=["enrichment.failed"],
    )
    message: str = Field(min_length=1, description="Short explanation.")
    content_id: Identifier = Field(
        description="The chunk concerned (its metadata.id_).",
        examples=["3f2a9c1e-…"],
    )


class EnrichmentResult(BaseModel):
    """The metadata one enricher extracted about a document's chunks, by chunk, and where it fell back.

    It holds only what enrichment adds; ``add_to`` puts it into the chunks.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enricher: str | None = Field(
        default=None,
        min_length=1,
        description="Name of the worker that extracted these fields; None when it did not name itself.",
        examples=["enrichment_llm"],
    )
    fields: dict[Identifier, dict[str, JsonValue]] = Field(
        default_factory=dict,
        description="Each chunk's extracted fields, by the chunk's ID (its metadata.id_), in chunk order; a chunk without a readable answer is not in it.",
        examples=[{"3f2a9c1e-…": {"keywords": ["solar lamp"], "language": "en"}}],
    )
    findings: tuple[EnrichmentFinding, ...] = Field(
        default=(),
        description="Where enrichment fell back.",
    )

    def add_to(self, contents: Sequence[Content]) -> tuple[Content, ...]:
        """The chunks with their fields in ``metadata.enrichment``, in the same order; nothing else changes.

        Fields a chunk already has stay, unless this result sets them again, so
        several results can be added one after another. Raise ``ValueError`` when
        the result names a chunk that is not among ``contents``.
        """
        identifiers = {content.metadata.id_ for content in contents}
        unknown = self.fields.keys() - identifiers
        if unknown:
            raise ValueError(
                f"the enrichment is about chunks that were not given: {', '.join(sorted(unknown))}"
            )
        return tuple(
            self._enriched(content, self.fields[content.metadata.id_])
            if content.metadata.id_ in self.fields
            else content
            for content in contents
        )

    @staticmethod
    def _enriched(content: Content, values: dict[str, JsonValue]) -> Content:
        enrichment = {**content.metadata.enrichment, **values}
        metadata = content.metadata.model_copy(update={"enrichment": enrichment})
        return content.model_copy(update={"metadata": metadata})
