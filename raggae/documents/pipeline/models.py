"""What the pipeline returns: each stage's result for one document."""

from pydantic import BaseModel, ConfigDict, Field
from ..chunking import ChunkingResult
from ..enrichment import EnrichmentResult
from ..image_extractor import ImageExtractResult
from ..layout_analysis import DocumentLayoutReport
from ..normalization.models import DocumentNormalizationReport
from ..sequencing import ContentSequence
from ..shared.content import Content
from ..table_extractor import TableExtractResult
from ..text_reader import TextReadResult
from ..unification import UnificationResult
from ..validation import DocumentValidationReport


class PipelineResult(BaseModel):
    """The document's finished contents, and each stage's result in pipeline order; a stage that did not run is None.

    ``contents`` is what goes on to embedding and storage, whichever stages ran.
    Every other field holds one stage's own output.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    contents: tuple[Content, ...] = Field(
        default=(),
        description="The finished chunks, in reading order, with their enrichment when an enricher was given; empty when validation rejected the document or normalization failed.",
    )
    validation: DocumentValidationReport = Field(
        description="Validation's decision, findings, facts and the checks that ran.",
    )
    normalization: DocumentNormalizationReport | None = Field(
        default=None,
        description="Normalization's outcome and each worker's report; None when validation rejected the document.",
    )
    layout: DocumentLayoutReport | None = Field(
        default=None,
        description="The layout map of the normalized document and its analyses; None when normalization did not run or failed.",
    )
    text: TextReadResult | None = Field(
        default=None,
        description="The normalized document's text, by layout region when layout gave a usable map; None when normalization did not run or failed.",
    )
    images: ImageExtractResult | None = Field(
        default=None,
        description="The normalized document's pictures, by layout region when layout gave a usable map; None when normalization did not run or failed.",
    )
    tables: TableExtractResult | None = Field(
        default=None,
        description="The normalized document's tables, by layout region when layout gave a usable map; None when normalization did not run or failed.",
    )
    sequence: ContentSequence | None = Field(
        default=None,
        description="The text, pictures and tables in reading order, without repeated headers and footers, captions after their picture or table; None when normalization did not run or failed.",
    )
    unification: UnificationResult | None = Field(
        default=None,
        description="One content per sequence item, pictures and tables described by the captioner; None when normalization did not run or failed.",
    )
    chunking: ChunkingResult | None = Field(
        default=None,
        description="The unified contents reorganized into chunks; None when normalization did not run or failed.",
    )
    enrichment: EnrichmentResult | None = Field(
        default=None,
        description="The metadata the enricher extracted, by chunk ID, already added to contents; None when no enricher was given, or normalization did not run or failed.",
    )
