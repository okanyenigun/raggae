"""One class that runs the document ingestion stages in order and returns each stage's result."""

import asyncio
import hashlib
import inspect
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, cast
from uuid import NAMESPACE_URL, uuid5
from .models import PipelineResult
from ..chunking import Chunker, ChunkingResult, DocumentChunker, DocumentChunks
from ..chunking.coordinators import PassThroughDocumentChunker
from ..enrichment import (
    DocumentEnricher,
    DocumentEnrichment,
    Enricher,
    EnrichmentResult,
)
from ..image_extractor import (
    DocumentImageExtractor,
    DocumentImages,
    ImageExtractResult,
)
from ..image_extractor.coordinators import PassThroughDocumentImageExtractor
from ..layout_analysis import (
    DocumentLayout,
    DocumentLayoutAnalyzer,
    DocumentLayoutReport,
    LayoutAnalysisResult,
    NativePdfLayoutAnalyzer,
    PdfPageLocation,
)
from ..layout_analysis.coordinators import PassThroughDocumentLayoutAnalyzer
from ..normalization import (
    DocumentNormalizer,
    DocumentNormalizationReport,
    NormalizationResult,
    Normalizer,
)
from ..normalization.coordinators import PassThroughDocumentNormalizer
from ..sequencing import ContentSequencer, Sequencer
from ..shared.artifacts import Artifact
from ..shared.content import Content
from ..shared.scans import scanned_regions
from ..table_extractor import (
    DocumentTableExtractor,
    DocumentTables,
    TableExtractResult,
    TableFindingCode,
)
from ..table_extractor.coordinators import PassThroughDocumentTableExtractor
from ..text_reader import (
    DocumentText,
    DocumentTextReader,
    FindingCode,
    TextReader,
    TextReadResult,
)
from ..text_reader.coordinators import PassThroughDocumentTextReader
from ..unification import ContentUnifier, Unifier
from ..validation import DocumentInspector, DocumentValidationReport, Inspector
from ..validation.coordinators import PassThroughDocumentInspector


class DocumentPipeline:
    """Run the document ingestion stages in order, and return the finished contents and each stage's result.

    The result's ``contents`` are the chunks to embed and store, with their
    enrichment when an enricher is given.

    Each stage is done by the coordinator passed for it; leave one out for its
    default; ``DocumentPipeline()`` needs no model. ``run`` needs the captioner and
    the other model clients built for sync calls, ``run_async`` for async
    (``asynchronous=True``). A rejected document stops after validation, and a failed
    normalization after normalization: the stages after it are None in the
    result. A path with no file is not a document to reject: both raise
    ``FileNotFoundError``. The stages so far:

    - **Validation**, by ``inspector`` (default ``DocumentInspector()``): checks
      the file and decides whether it is accepted. ``inspector=False`` skips the
      checks: only the format the later stages need is found, and every document
      goes on, unchecked.
    - **Normalization**, by ``normalizer`` (default ``DocumentNormalizer()``):
      makes a cleaned copy of an accepted document, in memory, with the workers
      for the format validation detected (not the file's extension).
      ``normalizer=False`` skips the cleaning: the document goes on as it is,
      except that text files are still converted to plain UTF-8, which the later
      stages read.
    - **Layout analysis**, by ``layout_analyzer`` (default
      ``DocumentLayoutAnalyzer()``): maps the regions of the cleaned copy, with
      the analyzer for the detected format. Images need an analyzer with a
      model: ``DocumentLayoutAnalyzer(analyzers={"image": VisualLayoutAnalyzer(...)})``;
      formats without a layout (text, CSV, JSON) get a
      ``not_applicable`` report. ``layout_analyzer=False`` skips the stage: the
      later ones take the document as a whole, so repeated headers stay, captions
      are not moved, and a table's contents appear twice, as text and as a table.
      To only save work, turn off analyses in ``DocumentLayoutAnalyzer`` instead.
    - **Text reading**, by ``text_reader`` (default ``DocumentTextReader()``):
      reads the cleaned copy with the reader for the detected format, region by
      region when layout analysis gave a usable map (``success`` or ``partial``),
      and the whole document otherwise. Image files and the scanned pages of a PDF
      hold no text; to read them, give an OCR service:
      ``DocumentTextReader(ocr=OcrTextReader(...))``. A page or image that it finds
      text on is then not described as a picture too: its picture stays in the
      result's ``images`` but is no content.
      A CSV file is a table, not text; to read each row as a text, give
      ``DocumentTextReader(readers={"csv": CsvTextReader()})``.
      ``text_reader=False`` skips the stage, leaving the pictures and tables.
    - **Image extraction**, by ``image_extractor`` (default
      ``DocumentImageExtractor()``): extracts the cleaned copy's pictures with the
      extractor for the detected format, by region from the same usable map, or
      from the whole document. Formats without pictures (text, CSV, JSON) get a
      ``not_applicable`` result. ``image_extractor=False`` skips the stage: no
      picture is extracted or captioned.
    - **Table extraction**, by ``table_extractor`` (default
      ``DocumentTableExtractor()``): extracts the cleaned copy's tables the same
      way. Images need an extractor with an OCR service:
      ``DocumentTableExtractor(extractors={"image": Img2TableExtractor(...)})``;
      formats without tables (text, JSON) get a ``not_applicable`` result.
      A table on a scanned page of a PDF is read as lines of text; to get it as a
      table, give the extractor an OCR service too:
      ``DocumentTableExtractor(ocr=Img2TableExtractor(service=...))``. The default layout
      analyzer then looks for tables on those pages; an own one needs
      ``NativePdfLayoutAnalyzer(scanned_tables=True)`` for PDF. Only tables with closed
      cells are found, and one that cannot be read stays lines of text.
      In a workbook, each block of filled cells is a table, declared ("Format as
      Table") or not; other cells are read as text.
      ``table_extractor=False`` skips the stage: no table is extracted or
      captioned, so a workbook gives only the text around its tables, and a CSV
      file nothing unless its rows are read as texts.
    - **Sequencing**, by ``sequencer`` (default ``ContentSequencer()``): puts the
      text, pictures and tables in layout's reading order, leaves out repeated
      headers and footers, and moves each caption after its picture or table.
      Without a reading order (no usable map, or reading order turned off), the
      items follow page and input order, and the sequence says so.
    - **Unification**, by ``unifier`` (default ``ContentUnifier()``): makes one
      ``Content`` per sequence item, with IDs derived from the ``document_id``.
      A table is one content, however many rows it has; one longer than 10 rows is
      told by its columns, and one wider than 50 columns in parts. Pictures and
      tables are described only with a captioner,
      ``ContentUnifier(LLMCaptioner(...))``; without one, a picture is named by
      its alt text, a table by its caption and its columns' names, types and values.
    - **Chunking**, by ``chunker`` (default ``DocumentChunker()``, which cuts JSON
      along its structure with a ``JsonChunker``: 2000 characters, PowerPoint by
      slide with a ``PageChunker``, and every other format with a
      ``RecursiveCharacterChunker``: both 8000 characters, 800 overlapping):
      reorganizes the contents into chunks.
      ``DocumentChunker(SemanticChunker(...))`` chooses another chunker, for every
      format; a chunker given alone is wrapped in one. In a workbook, each table
      has a chunk of its own, and the rest of each sheet is chunked together.
      ``chunker=False`` skips the stage: each content is one chunk.
    - **Enrichment**, by ``enricher`` (optional, such as
      ``DocumentEnricher(LLMEnricher(...))``): extracts metadata about each chunk,
      with its LLM; an enricher given alone is wrapped in a
      ``DocumentEnricher``. Without one, the pipeline ends at chunking and
      ``enrichment`` is None.
    """

    # The findings that say a region gave no table.
    _NO_TABLE = frozenset(
        {
            TableFindingCode.EMPTY,
            TableFindingCode.EMPTY_TABLE,
            TableFindingCode.GRID_MISMATCH,
            TableFindingCode.PAGE_UNREADABLE,
        }
    )

    def __init__(
        self,
        *,
        inspector: Inspector | Literal[False] | None = None,
        normalizer: Normalizer | Literal[False] | None = None,
        layout_analyzer: DocumentLayout | Literal[False] | None = None,
        text_reader: DocumentText | Literal[False] | None = None,
        image_extractor: DocumentImages | Literal[False] | None = None,
        table_extractor: DocumentTables | Literal[False] | None = None,
        sequencer: Sequencer | None = None,
        unifier: Unifier | None = None,
        chunker: DocumentChunks | Chunker | Literal[False] | None = None,
        enricher: DocumentEnrichment | Enricher | None = None,
    ) -> None:
        if (
            inspector is not None
            and inspector is not False
            and not isinstance(inspector, Inspector)
        ):
            raise TypeError(
                "inspector must provide validate and validate_async, such as a DocumentInspector, or be False or None"
            )
        if (
            normalizer is not None
            and normalizer is not False
            and not isinstance(normalizer, Normalizer)
        ):
            raise TypeError(
                "normalizer must provide normalize and normalize_async, such as a DocumentNormalizer, or be False or None"
            )
        if (
            layout_analyzer is not None
            and layout_analyzer is not False
            and not self._is_stage(layout_analyzer, DocumentLayout, "analyze")
        ):
            raise TypeError(
                "layout_analyzer must be a DocumentLayoutAnalyzer, or provide its analyze and analyze_async, or be False or None; "
                "give a worker for one format as DocumentLayoutAnalyzer(analyzers={'pdf': worker})"
            )
        if (
            text_reader is not None
            and text_reader is not False
            and not self._is_stage(text_reader, DocumentText, "read")
        ):
            raise TypeError(
                "text_reader must be a DocumentTextReader, or provide its read and read_async, or be False or None; "
                "give a worker for one format as DocumentTextReader(readers={'pdf': worker})"
            )
        if (
            image_extractor is not None
            and image_extractor is not False
            and not self._is_stage(image_extractor, DocumentImages, "extract")
        ):
            raise TypeError(
                "image_extractor must be a DocumentImageExtractor, or provide its extract and extract_async, or be False or None; "
                "give a worker for one format as DocumentImageExtractor(extractors={'pdf': worker})"
            )
        if (
            table_extractor is not None
            and table_extractor is not False
            and not self._is_stage(table_extractor, DocumentTables, "extract")
        ):
            raise TypeError(
                "table_extractor must be a DocumentTableExtractor, or provide its extract and extract_async, or be False or None; "
                "give a worker for one format as DocumentTableExtractor(extractors={'pdf': worker})"
            )
        if sequencer is not None and not isinstance(sequencer, Sequencer):
            raise TypeError(
                "sequencer must provide sequence and sequence_async, such as a ContentSequencer"
            )
        if unifier is not None and not isinstance(unifier, Unifier):
            raise TypeError(
                "unifier must provide unify and unify_async, such as a ContentUnifier"
            )
        if chunker is not None and chunker is not False and not self._chunks(chunker):
            raise TypeError(
                "chunker must be a DocumentChunker, or provide its chunk and chunk_async, or be a chunker such as RecursiveCharacterChunker, or False or None"
            )
        if enricher is not None and not self._enriches(enricher):
            raise TypeError(
                "enricher must be a DocumentEnricher, an enricher such as LLMEnricher, or None"
            )
        self._inspector: Inspector
        if inspector is None:
            self._inspector = DocumentInspector()
        elif inspector is False:
            self._inspector = PassThroughDocumentInspector()
        else:
            self._inspector = inspector
        self._normalizer: Normalizer
        if normalizer is None:
            self._normalizer = DocumentNormalizer()
        elif normalizer is False:
            self._normalizer = PassThroughDocumentNormalizer()
        else:
            self._normalizer = normalizer
        self._layout_analyzer: DocumentLayout
        if layout_analyzer is None:
            # Tables on scanned pages are looked for when something can read them.
            scanned = self._reads_scanned_tables(table_extractor)
            self._layout_analyzer = DocumentLayoutAnalyzer(
                analyzers={"pdf": NativePdfLayoutAnalyzer(scanned_tables=True)}
                if scanned
                else None
            )
        elif layout_analyzer is False:
            self._layout_analyzer = PassThroughDocumentLayoutAnalyzer()
        else:
            self._layout_analyzer = layout_analyzer
        self._text_reader: DocumentText
        if text_reader is None:
            self._text_reader = DocumentTextReader()
        elif text_reader is False:
            self._text_reader = PassThroughDocumentTextReader()
        else:
            self._text_reader = text_reader
        self._image_extractor: DocumentImages
        if image_extractor is None:
            self._image_extractor = DocumentImageExtractor()
        elif image_extractor is False:
            self._image_extractor = PassThroughDocumentImageExtractor()
        else:
            self._image_extractor = image_extractor
        self._table_extractor: DocumentTables
        if table_extractor is None:
            self._table_extractor = DocumentTableExtractor()
        elif table_extractor is False:
            self._table_extractor = PassThroughDocumentTableExtractor()
        else:
            self._table_extractor = table_extractor
        self._sequencer = sequencer if sequencer is not None else ContentSequencer()
        self._unifier = unifier if unifier is not None else ContentUnifier()
        self._chunker: DocumentChunks
        if chunker is None:
            self._chunker = DocumentChunker()
        elif chunker is False:
            self._chunker = PassThroughDocumentChunker()
        elif self._takes_texts(chunker, "chunk"):
            # A worker that cuts plain texts: the coordinator gives its chunks their origins.
            self._chunker = DocumentChunker(cast(Chunker, chunker))
        else:
            self._chunker = cast(DocumentChunks, chunker)
        self._enricher: DocumentEnrichment | None
        if enricher is None:
            self._enricher = None
        elif self._takes_texts(enricher, "enrich"):
            # A worker that describes plain texts: the coordinator puts its answers into the chunks.
            self._enricher = DocumentEnricher(cast(Enricher, enricher))
        else:
            self._enricher = cast(DocumentEnrichment, enricher)

    def run(
        self,
        source: Path | str,
        *,
        submitted_filename: str | None = None,
        password: str | None = None,
        document_id: str | None = None,
        custom_metadata: Mapping[str, Any] | None = None,
    ) -> PipelineResult:
        """Run every stage on ``source``; raises ``FileNotFoundError`` when there is no file at that path.

        ``submitted_filename`` is the name the file was uploaded under, when it
        differs from the path's; ``password`` opens an encrypted PDF;
        ``document_id`` names the document on its contents and derives their IDs. By
        default it is a UUID made from the file's bytes: the same file always gets the
        same one, whatever its name, and an edited file a new one. Give your own, such
        as a path or a database ID, to keep it when the document changes.
        ``custom_metadata`` is your own key-value pairs about the document, with values
        of any type, such as ``{"project": "solar lamps", "teams": ["sales", "legal"]}``:
        every chunk in ``contents`` carries them in ``metadata.custom_metadata``, to
        filter searches by.
        """
        self._require_document_id(document_id)
        custom = self._custom_metadata(custom_metadata)
        self._require_file(source)
        validation = self._inspector.validate(
            source, submitted_filename=submitted_filename, password=password
        )
        if not validation.accepted:
            return PipelineResult(validation=validation)

        source_format = self._source_format(validation)
        normalized = self._normalizer.normalize(
            source, source_format=source_format, password=password
        )
        if normalized.outcome == "failed":
            # A failed normalization leaves no document to analyze.
            return PipelineResult(
                validation=validation, normalization=normalized.report
            )

        document = self._artifact(normalized, password)
        layout = self._layout_analyzer.analyze(document, source_format=source_format)
        text = self._text_reader.read(
            document,
            source_format=source_format,
            layout=self._usable(layout),
        )
        images = self._image_extractor.extract(
            document,
            source_format=source_format,
            layout=self._usable(layout),
        )
        tables = self._table_extractor.extract(
            document,
            source_format=source_format,
            layout=self._usable(layout),
            **self._margins(layout),
        )
        lines = self._unread_tables(tables, layout)
        if lines is not None:
            reader, regions = lines
            read = reader.read(document, layout=layout.layout, region_ids=regions)
            text = self._with_lines(text, read)
        pictures = self._unread(images, text, tables, layout)
        sequence = self._sequencer.sequence([text, pictures, tables], layout=layout)
        if document_id is None:
            document_id = self._document_id(source)
        unification = self._unifier.unify(sequence, document_id=document_id)
        chunking = self._chunker.chunk(unification, source_format=source_format)
        enrichment = None if self._enricher is None else self._enricher.enrich(chunking)
        return PipelineResult(
            contents=self._contents(chunking, enrichment, custom),
            validation=validation,
            normalization=normalized.report,
            layout=layout,
            text=text,
            images=images,
            tables=tables,
            sequence=sequence,
            unification=unification,
            chunking=chunking,
            enrichment=enrichment,
        )

    async def run_async(
        self,
        source: Path | str,
        *,
        submitted_filename: str | None = None,
        password: str | None = None,
        document_id: str | None = None,
        custom_metadata: Mapping[str, Any] | None = None,
    ) -> PipelineResult:
        """``run`` for async callers: the same stages and result, each stage awaited."""
        self._require_document_id(document_id)
        custom = self._custom_metadata(custom_metadata)
        await asyncio.to_thread(self._require_file, source)
        validation = await self._inspector.validate_async(
            source, submitted_filename=submitted_filename, password=password
        )
        if not validation.accepted:
            return PipelineResult(validation=validation)

        source_format = self._source_format(validation)
        normalized = await self._normalizer.normalize_async(
            source, source_format=source_format, password=password
        )
        if normalized.outcome == "failed":
            return PipelineResult(
                validation=validation, normalization=normalized.report
            )

        document = self._artifact(normalized, password)
        layout = await self._layout_analyzer.analyze_async(
            document, source_format=source_format
        )
        text = await self._text_reader.read_async(
            document,
            source_format=source_format,
            layout=self._usable(layout),
        )
        images = await self._image_extractor.extract_async(
            document,
            source_format=source_format,
            layout=self._usable(layout),
        )
        tables = await self._table_extractor.extract_async(
            document,
            source_format=source_format,
            layout=self._usable(layout),
            **self._margins(layout),
        )
        lines = self._unread_tables(tables, layout)
        if lines is not None:
            reader, regions = lines
            read = await reader.read_async(
                document, layout=layout.layout, region_ids=regions
            )
            text = self._with_lines(text, read)
        pictures = self._unread(images, text, tables, layout)
        sequence = await self._sequencer.sequence_async(
            [text, pictures, tables], layout=layout
        )
        if document_id is None:
            document_id = await asyncio.to_thread(self._document_id, source)
        unification = await self._unifier.unify_async(sequence, document_id=document_id)
        chunking = await self._chunker.chunk_async(
            unification, source_format=source_format
        )
        enrichment = (
            None
            if self._enricher is None
            else await self._enricher.enrich_async(chunking)
        )
        return PipelineResult(
            contents=self._contents(chunking, enrichment, custom),
            validation=validation,
            normalization=normalized.report,
            layout=layout,
            text=text,
            images=images,
            tables=tables,
            sequence=sequence,
            unification=unification,
            chunking=chunking,
            enrichment=enrichment,
        )

    @staticmethod
    def _contents(
        chunking: ChunkingResult,
        enrichment: EnrichmentResult | None,
        custom_metadata: dict[str, Any],
    ) -> tuple[Content, ...]:
        """The finished contents: the chunks, with their enrichment and the caller's custom metadata when given."""
        contents = chunking.contents
        if enrichment is not None:
            contents = enrichment.add_to(contents)
        if not custom_metadata:
            return contents
        return tuple(
            content.model_copy(
                update={
                    "metadata": content.metadata.model_copy(
                        update={"custom_metadata": dict(custom_metadata)}
                    )
                }
            )
            for content in contents
        )

    @staticmethod
    def _custom_metadata(custom_metadata: Mapping[str, Any] | None) -> dict[str, Any]:
        """The caller's pairs, checked before any stage runs: text keys, any values."""
        if custom_metadata is None:
            return {}
        if not isinstance(custom_metadata, Mapping) or not all(
            isinstance(key, str) for key in custom_metadata
        ):
            raise TypeError(
                "custom_metadata must be a dictionary with text keys, or None"
            )
        return dict(custom_metadata)

    @staticmethod
    def _is_stage(value: object, protocol: Any, method: str) -> bool:
        """Whether it handles any format; a worker for one format has the method too, without ``source_format``."""
        if not isinstance(value, protocol):
            return False
        parameters = inspect.signature(getattr(value, method)).parameters.values()
        return any(
            parameter.name == "source_format" or parameter.kind is parameter.VAR_KEYWORD
            for parameter in parameters
        )

    @classmethod
    def _chunks(cls, value: object) -> bool:
        """Whether it cuts contents into chunks: the chunking stage, or a chunker."""
        if isinstance(value, Chunker) and cls._takes_texts(value, "chunk"):
            return True
        return cls._is_stage(value, DocumentChunks, "chunk")

    @staticmethod
    def _enriches(value: object) -> bool:
        """Whether it adds metadata: the enrichment stage, or an enricher."""
        return isinstance(value, DocumentEnrichment) or isinstance(value, Enricher)

    @staticmethod
    def _takes_texts(value: object, method: str) -> bool:
        """Whether it is a worker on plain texts, not a stage, whose method takes the ``result`` before it."""
        return "result" not in inspect.signature(getattr(value, method)).parameters

    @staticmethod
    def _document_id(source: Path | str) -> str:
        """A UUID made from the file's bytes, for a document the caller did not name."""
        with Path(source).open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        return str(uuid5(uuid5(NAMESPACE_URL, "raggae.document"), digest))

    @staticmethod
    def _require_document_id(document_id: str | None) -> None:
        """Check document_id before any stage runs, as the unifier would only at the end."""
        if document_id is not None:
            if not isinstance(document_id, str):
                raise TypeError("document_id must be a string or None")
            if not document_id:
                raise ValueError("document_id must not be empty")

    @staticmethod
    def _require_file(source: Path | str) -> None:
        """Raise when nothing exists at ``source``: a wrong path is the caller's mistake, not a rejected document."""
        if not isinstance(source, (Path, str)):
            return  # Validation says which types it takes.
        try:
            os.lstat(source)
        except (FileNotFoundError, NotADirectoryError):
            # The full path shows which folder a relative one was looked up in.
            raise FileNotFoundError(
                f"no file exists at {os.path.abspath(source)}"
            ) from None
        except (OSError, ValueError):
            return  # Something is wrong with the path, and validation reports what.

    @staticmethod
    def _artifact(
        normalized: NormalizationResult[DocumentNormalizationReport],
        password: str | None,
    ) -> Artifact:
        """The normalized copy, for the stages after normalization, with the source's password."""
        if normalized.path is not None:
            return Artifact(path=normalized.path, password=password)
        return Artifact(data=normalized.read_bytes(), password=password)

    def _unread_tables(
        self, tables: TableExtractResult, layout: DocumentLayoutReport
    ) -> tuple[TextReader, list[str]] | None:
        """The text reader's ``ocr`` and the table regions on scanned pages that gave no table, to read as lines of text."""
        reader = self._text_reader
        usable = self._usable(layout)
        if (
            not isinstance(reader, DocumentTextReader)
            or reader.ocr is None
            or usable is None
        ):
            return None
        read = {table.region_id for table in tables.tables}
        without = self._without_table(tables)
        if not self._reads_scanned_tables(self._table_extractor):
            without |= self._table_regions(usable)
        # Any other region without a table is one whose table was joined to the page before.
        wanted = (self._table_regions(usable) & without) - read
        regions = [region.id for region in usable.regions if region.id in wanted]
        return (reader.ocr, regions) if regions else None

    @classmethod
    def _without_table(cls, tables: TableExtractResult) -> set[str | None]:
        """The regions that the table stage says gave no table."""
        return {f.region_id for f in tables.findings if f.code in cls._NO_TABLE}

    @staticmethod
    def _table_regions(layout: LayoutAnalysisResult) -> set[str | None]:
        """The table regions on scanned pages."""
        return {
            region.id for region in scanned_regions(layout) if region.kind == "table"
        }

    @staticmethod
    def _reads_scanned_tables(extractor: object) -> bool:
        return (
            isinstance(extractor, DocumentTableExtractor) and extractor.ocr is not None
        )

    @staticmethod
    def _with_lines(text: TextReadResult, lines: TextReadResult) -> TextReadResult:
        """The text with the lines of tables that could only be read as text."""
        outcomes = {text.outcome, lines.outcome}
        return text.model_copy(
            update={
                "outcome": text.outcome if len(outcomes) == 1 else "partial",
                "blocks": tuple(
                    sorted(text.blocks + lines.blocks, key=lambda b: b.page_index)
                ),
                "findings": text.findings + lines.findings,
            }
        )

    def _unread(
        self,
        images: ImageExtractResult,
        text: TextReadResult,
        tables: TableExtractResult,
        layout: DocumentLayoutReport,
    ) -> ImageExtractResult:
        """The pictures without those of a page or image that ``ocr`` read as a whole, or in parts without a failure."""
        reader = self._text_reader
        if not isinstance(reader, DocumentTextReader) or reader.ocr is None:
            return images
        # A page read as a whole has no region, or the region of the page's picture.
        whole = {None} | {
            region.id for region in layout.layout.regions if region.kind == "image"
        }
        read = {
            block.page_index
            for block in text.blocks
            if block.method == "ocr" and block.region_id in whole
        }
        # A scanned page read in parts, its tables and the text around them.
        by_ocr = {b.region_id for b in text.blocks if b.method == "ocr"}
        if self._reads_scanned_tables(self._table_extractor):
            by_ocr |= self._table_regions(layout.layout) - self._without_table(tables)
        failed = {
            finding.region_id
            for finding in text.findings
            if finding.code != FindingCode.EMPTY
        }
        pages = {
            surface.id_: surface.location.page_number - 1
            for surface in layout.layout.surfaces
            if isinstance(surface.location, PdfPageLocation)
        }
        parts: dict[int, set[str | None]] = {}
        for region in scanned_regions(layout.layout):
            if region.kind != "image" and region.surface_id in pages:
                parts.setdefault(pages[region.surface_id], set()).add(region.id)
        read |= {
            page for page, own in parts.items() if own & by_ocr and not own & failed
        }
        kept = tuple(image for image in images.images if image.page_index not in read)
        return images.model_copy(update={"images": kept})

    def _margins(self, layout: DocumentLayoutReport) -> dict[str, Any]:
        """The repeated headers and footers, for a table stage that joins tables over page breaks."""
        if isinstance(self._table_extractor, DocumentTableExtractor):
            return {"margins": layout.repeated_margins}
        return {}

    @staticmethod
    def _usable(layout: DocumentLayoutReport) -> LayoutAnalysisResult | None:
        """The layout map to read by region, or None to read the whole document when there is no usable map."""
        if layout.layout.outcome in ("success", "partial"):
            return layout.layout
        return None

    @staticmethod
    def _source_format(validation: DocumentValidationReport) -> str | None:
        """The format validation detected, which every later stage chooses its worker by."""
        detected = validation.facts.get("detected_format")
        return None if detected is None else str(detected)
