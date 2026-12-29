"""The pipeline's unified output: one schema for text, images and tables.

Unification turns each sequence item into a ``Content``; chunking later merges and
splits contents into new ones with the same schema. A content has two parts:
``text``, the only thing that goes to the vector database, and ``metadata``,
everything else, for metadata storage. Images and tables travel in the metadata
as assets, each with an LLM description that also appears in ``text``.
"""

import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal, Self
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from ..image_extractor.models import ExtractedImage
from ..table_extractor.models import ExtractedTable

# A picture or table in a content's text, as ``asset_tag`` writes it: its kind, its
# asset's id_ and the words that stand for it.
ASSET_TAG = re.compile(
    r'<asset kind="(image|table)" id="([^"]+)">((?:(?!<asset ).)*?)</asset>', re.DOTALL
)

type ContentKind = Literal["text", "image", "table"]
type Identifier = Annotated[str, Field(min_length=1)]


class ImageAsset(BaseModel):
    """A picture carried by a content, for an image store later."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["image"] = "image"
    id_: Identifier = Field(
        description="The asset's own identifier, unique across the pipeline's output; stores link the picture back to its content through it.",
        examples=["img-3f2a9c"],
    )
    image: ExtractedImage = Field(
        description="The extractor's picture, unchanged: bytes, media type, size, page and region.",
    )
    description: str | None = Field(
        default=None,
        description="LLM description of the picture, as it also appears in the content's text; None when none was produced.",
        examples=["A sun lamp standing on a lawn.", None],
    )


class TableColumn(BaseModel):
    """What a table's column holds; its values themselves stay in the table."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(
        description="The column's name from the table's header, or its position when the table declares none.",
        examples=["Revenue", "Column 3"],
    )
    type_: Literal["number", "date", "text"] | None = Field(
        default=None,
        description="What every value of the column is; None when the column has no values.",
        examples=["number", None],
    )
    values: str = Field(
        min_length=1,
        description="What the values are, computed from every row: the range and average of numbers, the range of dates, how many different texts, and how many are missing.",
        examples=["55144 to 498297, average 282611", "30 different values, 2 missing"],
    )
    description: str | None = Field(
        default=None,
        description="LLM description of the column; None when none was produced, as for a short table, which is described as a whole.",
        examples=["Total income of the month, before any costs.", None],
    )

    def __str__(self) -> str:
        """The column's line in a content's text."""
        facts = f"{self.type_}, {self.values}" if self.type_ else self.values
        if self.description:
            return f"{self.name}: {self.description} ({facts})"
        return f"{self.name}: {facts}"


class TableAsset(BaseModel):
    """A table named by a content: its size and columns, and its cells only when it is short.

    A long table's cells are not copied into every content about it. They are in
    the table extractor's result, and in the source document.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["table"] = "table"
    id_: Identifier = Field(
        description="The asset's own identifier, unique across the pipeline's output; stores link the table back to its content through it.",
        examples=["tbl-81d07e"],
    )
    description: str | None = Field(
        default=None,
        description="LLM description of the table, as it also appears in the content's text; for a wide table, of all its parts. None when none was produced.",
        examples=["Parts of the lamp and how often each was replaced.", None],
    )
    row_count: int = Field(
        ge=0,
        strict=True,
        description="Rows below the header.",
        examples=[40, 1000000],
    )
    columns: tuple[TableColumn, ...] = Field(
        description="Every column of the table, in order, also when the content's text tells only some of them.",
    )
    table: ExtractedTable | None = Field(
        default=None,
        description="The extractor's table when it is short, with the caption that layout linked to it; None for a long one.",
    )


type Asset = Annotated[ImageAsset | TableAsset, Field(discriminator="kind")]


def asset_tag(kind: Literal["image", "table"], id_: str, words: str) -> str:
    """The tag that stands for a picture or table in a content's text.

    ``id_`` is the asset's own, as in ``metadata.assets``, so whoever reads the
    text can fetch the picture or table itself from its store.
    """
    return f'<asset kind="{kind}" id="{id_}">{words}</asset>'


class ContentOrigin(BaseModel):
    """One sequence item that went into a content: where it came from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ContentKind = Field(
        description="What the item was: a text block, an image, or a table.",
        examples=["text", "image", "table"],
    )
    page_index: int = Field(
        ge=0,
        strict=True,
        description="Zero-based source page of the item.",
        examples=[0, 3],
    )
    region_id: Identifier | None = Field(
        default=None,
        description="Layout region of the item, or None when it was read without one.",
        examples=["page-1-r4", None],
    )
    sheet_name: Identifier | None = Field(
        default=None,
        description="Name of the worksheet the item is on; None for a document that is not a workbook.",
        examples=["Sales 2026", None],
    )
    source: Identifier = Field(
        description="Name of the reader or extractor that produced the item.",
        examples=["text_reader_pdfplumber", "image_extractor_pdfium"],
    )


class ContentMetadata(BaseModel):
    """Everything about a content except its text: stored, not embedded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id_: Identifier = Field(
        description="The content's own identifier, unique across the pipeline's output.",
        examples=["cnt-5b19e2"],
    )
    chunk_index: int = Field(
        ge=0,
        strict=True,
        description="Zero-based position of this content in its document, in reading order: 0 is read first. Chunking renumbers when it merges or splits contents.",
        examples=[0, 12],
    )
    previous_id: Identifier | None = Field(
        default=None,
        description="The content before this one in document order, or None for the first.",
        examples=["cnt-0a77c4", None],
    )
    next_id: Identifier | None = Field(
        default=None,
        description="The content after this one in document order, or None for the last.",
        examples=["cnt-9e31d0", None],
    )
    document_id: Identifier | None = Field(
        default=None,
        description="The source document, as the caller identifies it; None when not given.",
        examples=["reports/2026/field-report.pdf", None],
    )
    origins: tuple[ContentOrigin, ...] = Field(
        min_length=1,
        description="The sequence items this content was made from, in reading order: one after unification, or two for an image or table with a caption, whose origin is the second; more after chunking merges contents.",
    )
    assets: tuple[Asset, ...] = Field(
        default=(),
        description="The images and tables this content contains, in reading order: a picture whole, a table by its columns, with its cells when it is short.",
    )
    enrichment: dict[str, JsonValue] = Field(
        default_factory=dict,
        description="Metadata extracted by the enrichment stage, by field name; a field is absent until it is extracted, and empty when nothing was found.",
        examples=[
            {},
            {
                "keywords": ["solar lamp", "battery"],
                "summary": "The lamp was installed in March.",
            },
        ],
    )
    custom_metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="The caller's own key-value pairs about the document, as given to DocumentPipeline.run, with values of any type; empty by default.",
        examples=[{}, {"project": "solar lamps", "teams": ["sales", "legal"]}],
    )

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.id_ in (self.previous_id, self.next_id):
            raise ValueError("a content cannot be its own neighbour")
        if self.previous_id is not None and self.previous_id == self.next_id:
            raise ValueError("previous_id and next_id must differ")
        if (self.chunk_index == 0) != (self.previous_id is None):
            raise ValueError(
                "only the first content (chunk_index 0) has no previous_id"
            )
        identifiers = [asset.id_ for asset in self.assets]
        if len(set(identifiers)) != len(identifiers) or self.id_ in identifiers:
            raise ValueError("asset IDs must be unique and differ from the content ID")
        return self


class Content(BaseModel):
    """One unit of the pipeline's output: the text to embed, and its metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text: str = Field(
        min_length=1,
        description="The only part that is embedded and goes to the vector database. Images and tables contribute their descriptions, each inside an <asset> tag with its kind and its asset's id_.",
        examples=["Left column, paragraph one. The lamp was installed in March."],
    )
    metadata: ContentMetadata = Field(
        description="Everything else, for metadata storage: identifiers, neighbours, document, origins, assets, enrichment and the caller's custom metadata.",
    )


def check_order(contents: tuple[Content, ...]) -> None:
    """Raise ``ValueError`` unless the contents are one document's, in order, linked.

    Shared by the stages that output contents: every content has the same
    ``document_id``, ``chunk_index`` runs 0, 1, 2, … and ``previous_id`` and
    ``next_id`` point to the neighbours.
    """
    if len({content.metadata.document_id for content in contents}) > 1:
        raise ValueError("all contents must belong to the same document")
    for index, content in enumerate(contents):
        metadata = content.metadata
        if metadata.chunk_index != index:
            raise ValueError("chunk_index must run 0, 1, 2, … in order")
        previous = contents[index - 1].metadata.id_ if index else None
        following = (
            contents[index + 1].metadata.id_ if index + 1 < len(contents) else None
        )
        if metadata.previous_id != previous or metadata.next_id != following:
            raise ValueError("previous_id and next_id must point to the neighbours")


def check_chunk_ids(contents: tuple[Content, ...]) -> None:
    """Raise ``ValueError`` unless the contents' IDs agree.

    Content IDs are unique. A picture or table cut across chunks, or a wide table
    described in parts, goes with each of them under its own ID, so an asset ID may repeat, but it must always
    carry the same asset, and no asset ID is also a content ID.
    """
    identifiers = [content.metadata.id_ for content in contents]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("content IDs must be unique")
    assets: dict[str, Asset] = {}
    for content in contents:
        for asset in content.metadata.assets:
            if assets.setdefault(asset.id_, asset) != asset:
                raise ValueError("an asset ID must always carry the same asset")
    if not assets.keys().isdisjoint(identifiers):
        raise ValueError("asset IDs must differ from content IDs")


# A plain text's origin names it as region "text-<index>", its place among the texts.
TEXT_PREFIX = "text-"


def plain_contents(texts: Sequence[str] | str) -> tuple[Content, ...]:
    """Plain texts as contents, for callers outside the pipeline: one per text, in order; a string is one text.

    A form feed (``\\f``) in a text starts a new page; pages count from 0 across
    the texts. Blank texts (and blank pages) give no content but keep their place. Each content's origin names its text, ``region_id="text-<index>"``,
    so a chunk's origins tell which of the texts it took text from.
    """
    if isinstance(texts, str):
        texts = [texts]
    elif not isinstance(texts, Sequence):
        raise TypeError("texts must be a string or a sequence of strings")
    pieces: list[tuple[str, int, int]] = []
    page = 0
    for index, text in enumerate(texts):
        if not isinstance(text, str):
            raise TypeError("texts must be a string or a sequence of strings")
        for number, piece in enumerate(text.split("\f")):
            page += 1 if number else 0
            if piece.strip():
                pieces.append((piece, page, index))
    identifiers = [str(uuid4()) for _ in pieces]
    return tuple(
        Content(
            text=piece,
            metadata=ContentMetadata(
                id_=identifiers[position],
                chunk_index=position,
                previous_id=identifiers[position - 1] if position else None,
                next_id=identifiers[position + 1]
                if position + 1 < len(pieces)
                else None,
                origins=(
                    ContentOrigin(
                        kind="text",
                        page_index=page,
                        source="plain_text",
                        region_id=f"{TEXT_PREFIX}{index}",
                    ),
                ),
            ),
        )
        for position, (piece, page, index) in enumerate(pieces)
    )


def text_index(region_id: str | None) -> int | None:
    """Which input text a region ID names (``"text-<index>"``), or None."""
    region = region_id or ""
    number = region.removeprefix(TEXT_PREFIX)
    return int(number) if region.startswith(TEXT_PREFIX) and number.isdigit() else None
