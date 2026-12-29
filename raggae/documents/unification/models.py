"""Unification's result: a document's contents in reading order, and where it fell back.

The content schema itself, shared with chunking, is in ``raggae.documents.shared.content``.
"""

from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Self
from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..shared.content import (
    Content,
    ContentKind,
    ContentOrigin,
    Identifier,
    ImageAsset,
    TableAsset,
    check_chunk_ids,
    check_order,
)


class UnificationFindingCode(StrEnum):
    """Where unification fell back or left an item out."""

    # The captioning service could not describe an image or table; a fallback text was used.
    DESCRIPTION_FAILED = "unification.description_failed"
    # No captioner was given, so the image or table was not described; a fallback text was used.
    NOT_DESCRIBED = "unification.not_described"
    # A text block was empty or only whitespace; it became no content.
    EMPTY_TEXT = "unification.empty_text"


class UnificationFinding(BaseModel):
    """A place where unification fell back or left an item out, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: UnificationFindingCode = Field(
        description="Stable machine-readable reason.",
        examples=["unification.description_failed", "unification.empty_text"],
    )
    message: str = Field(
        min_length=1,
        description="Short explanation.",
        examples=["The image could not be described; its alt text was used instead."],
    )
    page_index: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="The zero-based page of the item concerned.",
        examples=[0, 3],
    )
    region_id: Identifier | None = Field(
        default=None,
        description="The layout region of the item concerned, when it has one.",
        examples=["page-1-r6", None],
    )


class UnificationResult(BaseModel):
    """One document's contents, in reading order, and where unification fell back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unifier: str | None = Field(
        default=None,
        min_length=1,
        description="Name of the worker that made these contents; None when it did not name itself.",
        examples=["unification_content"],
    )
    contents: tuple[Content, ...] = Field(
        default=(),
        description="The document's contents in reading order: chunk_index 0, 1, 2, … with previous_id and next_id linking neighbours.",
    )
    findings: tuple[UnificationFinding, ...] = Field(
        default=(),
        description="Descriptions that fell back and items left out. The earlier stages' findings stay in their own results.",
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        check_order(self.contents)
        check_chunk_ids(self.contents)
        return self


@dataclass(frozen=True, slots=True)
class Draft:
    """One content before its identifiers and neighbours are known; not part of a result."""

    text: str  # A picture's or table's is the words to put in its tag.
    origins: tuple[ContentOrigin, ...]  # Its item's, then the caption's.
    kind: ContentKind
    asset: partial[ImageAsset] | partial[TableAsset] | None  # Lacks only its id_.
