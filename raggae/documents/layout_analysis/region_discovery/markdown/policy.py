"""Markdown layout limits."""

from pydantic import BaseModel, ConfigDict, Field


class MarkdownLayoutPolicy(BaseModel):
    """Markdown layout limits."""

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )

    max_source_bytes: int = Field(
        default=50 * 1024 * 1024,
        gt=0,
        description="Largest source file or in-memory input, in bytes.",
    )

    max_regions: int = Field(
        default=10000,
        gt=0,
        description="Maximum regions returned for the document.",
    )
