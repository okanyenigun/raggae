"""Native PDF layout limits."""

from pydantic import BaseModel, ConfigDict, Field


class PdfLayoutPolicy(BaseModel):
    """Native PDF layout limits, and whether to look for tables on scanned pages."""

    model_config = ConfigDict(
        frozen=True, strict=True, extra="forbid", allow_inf_nan=False
    )

    max_source_bytes: int = Field(
        default=50 * 1024 * 1024,
        gt=0,
        description="Largest source file or in-memory input, in bytes.",
    )

    max_pages: int = Field(
        default=100,
        gt=0,
        description="Maximum PDF pages or image frames to analyze.",
    )

    max_objects_per_page: int = Field(
        default=100_000,
        gt=0,
        description="Maximum parsed objects on one PDF page. Above it, tables and drawn figures are not looked for; with more characters and stored pictures than this, the page has no regions.",
    )

    scanned_tables: bool = Field(
        default=False,
        description="Look for tables drawn with lines on scanned pages, in the picture of the page. Needs raggae[table-ocr].",
    )
