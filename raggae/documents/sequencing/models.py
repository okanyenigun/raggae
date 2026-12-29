"""One document's text blocks, images and tables in reading order."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated, Literal, Self
from pydantic import BaseModel, ConfigDict, Field, model_validator
from ..image_extractor.models import ExtractedImage
from ..table_extractor.models import ExtractedTable
from ..text_reader.models import TextBlock

type SequenceItemKind = Literal["text", "image", "table"]


class SequenceFindingCode(StrEnum):
    """Where the sequencer had to guess, or left items out."""

    # The reading order left this region unordered; it was placed by page and input order.
    ORDER_GUESSED = "sequence.order_guessed"
    # The item has no region_id; it was placed after its page's other items.
    NO_REGION = "sequence.no_region"
    # The reading order failed or did not apply; everything follows page and input order.
    NO_READING_ORDER = "sequence.no_reading_order"
    # A header or footer repeated across pages was left out of the sequence.
    MARGIN_DROPPED = "sequence.margin_dropped"


class SequenceItem(BaseModel):
    """One text block, image or table, unchanged, at its place in the sequence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: SequenceItemKind = Field(
        description="What the content is: a text block, an image, or a table.",
        examples=["text", "image", "table"],
    )
    content: TextBlock | ExtractedImage | ExtractedTable = Field(
        description="The reader's or extractor's output, exactly as it returned it.",
    )
    source: str = Field(
        min_length=1,
        description="Name of the reader or extractor that produced the content.",
        examples=["text_reader_pdfplumber", "table_extractor_pdfplumber"],
    )

    caption: "SequenceItem | None" = Field(
        default=None,
        description="An image's or table's caption: the text item that layout linked to it, which is then not an item of the sequence itself. None when there is none, and for text.",
    )

    @model_validator(mode="after")
    def _caption_is_text_of_an_asset(self) -> Self:
        if self.caption is not None and (
            self.kind == "text" or self.caption.kind != "text"
        ):
            raise ValueError("a caption must be a text item, on an image or a table")
        return self

    @model_validator(mode="after")
    def _kind_matches_content(self) -> Self:
        expected = {TextBlock: "text", ExtractedImage: "image", ExtractedTable: "table"}
        if expected[type(self.content)] != self.kind:
            raise ValueError("kind must match the content's type")
        return self


class SequenceFinding(BaseModel):
    """A place where the sequencer had to guess, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: SequenceFindingCode = Field(
        description="Stable machine-readable reason.",
        examples=["sequence.order_guessed", "sequence.no_region"],
    )
    message: str = Field(
        min_length=1,
        description="Short explanation.",
        examples=[
            "The reading order left this region unordered; it was placed by page and input order."
        ],
    )
    region_id: Annotated[str, Field(min_length=1)] | None = Field(
        default=None,
        description="The region concerned, when the finding is about one region.",
        examples=[None, "page-2-r3"],
    )
    page_index: int | None = Field(
        default=None,
        ge=0,
        strict=True,
        description="The zero-based page concerned, or None when the finding covers the whole document.",
        examples=[None, 0, 1],
    )


class ContentSequence(BaseModel):
    """Every text block, image and table of a document, in reading order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequencer: str | None = Field(
        default=None,
        min_length=1,
        description="Name of the worker that put the items in order; None when it did not name itself.",
        examples=["sequencing_content"],
    )
    items: tuple[SequenceItem, ...] = Field(
        default=(),
        description="The items in reading order: the first is read first. Neighbours are the items before and after.",
    )
    findings: tuple[SequenceFinding, ...] = Field(
        default=(),
        description="Where the order was guessed rather than taken from the reading order. The readers' and extractors' own findings stay in their results.",
    )


@dataclass(frozen=True, slots=True)
class Entry:
    """One item while the sequencer orders it, and where it came from in the input; not part of a result."""

    result: int
    position: int
    item: SequenceItem

    @property
    def page(self) -> int:
        return self.item.content.page_index
