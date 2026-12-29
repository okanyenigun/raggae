"""What chunking returns: new contents, with the same schema as unification's."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Self
from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..shared.content import Content, check_chunk_ids, check_order


class ChunkingFindingCode(StrEnum):
    """Where a chunker fell back. Codes are added with the workers that report them."""

    # The LLM could not say where the topic changes in a window of sentences (a refusal,
    # an incomplete or unreadable answer); that window was not cut.
    BOUNDARIES_FAILED = "chunking.boundaries_failed"
    # The JSON chunker got a text that is not JSON, or is nested too deeply; it was cut as plain text.
    NOT_JSON = "chunking.not_json"
    # The caller turned chunking off: each content is one chunk.
    SKIPPED = "chunking.skipped"


class ChunkingFinding(BaseModel):
    """A place where a chunker fell back, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: ChunkingFindingCode = Field(
        description="Stable machine-readable reason.",
        examples=["chunking.boundaries_failed"],
    )
    message: str = Field(min_length=1, description="Short explanation.")
    page_index: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="The zero-based page concerned, when there is one.",
        examples=[0, 3],
    )
    region_id: Annotated[str, Field(min_length=1)] | None = Field(
        default=None,
        description="The layout region concerned, when there is one.",
        examples=["page-1-r6", None],
    )


class ChunkingResult(BaseModel):
    """One document's chunks, in reading order, and where the chunker fell back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chunker: str | None = Field(
        default=None,
        min_length=1,
        description="Name of the worker that cut these chunks; None when it did not name itself.",
        examples=["chunking_recursive_character"],
    )
    contents: tuple[Content, ...] = Field(
        default=(),
        description="The chunks in reading order: chunk_index 0, 1, 2, … with previous_id and next_id linking neighbours.",
    )
    findings: tuple[ChunkingFinding, ...] = Field(
        default=(),
        description="Where the chunker fell back. Unification's findings stay in its own result.",
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        check_order(self.contents)
        check_chunk_ids(self.contents)
        return self


@dataclass(frozen=True, slots=True)
class Stream:
    """The contents' texts joined in reading order, and where each one sits."""

    text: str
    contents: tuple[Content, ...]
    starts: tuple[int, ...]
    ends: tuple[int, ...]
    # Where the asset tags that must stay whole sit: none when they may be cut.
    tags: tuple[tuple[int, int], ...] = ()
