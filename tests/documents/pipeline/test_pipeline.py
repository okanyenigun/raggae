"""The pipeline, rebuilt stage by stage: so far, validation, normalization, layout analysis, text reading, image extraction, table extraction, sequencing, unification, chunking and enrichment."""

import asyncio
import json
import os
import re
import threading
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import openpyxl
import pikepdf
import pytest
from pydantic import ValidationError

from PIL import Image
from pptx import Presentation
from pptx.util import Inches

from raggae.documents.chunking import CharacterChunker, DocumentChunker, JsonChunker, LLMChunker, RecursiveCharacterChunker
from raggae.documents.enrichment import DocumentEnricher, LLMEnricher
from raggae.documents.image_extractor import DocumentImageExtractor, PikepdfImageExtractor, PypdfImageExtractor
from raggae.documents.layout_analysis import (
    DocumentLayoutAnalyzer, LayoutDetection, NativePdfLayoutAnalyzer, PairwiseReadingOrderResolver, VisualLayoutAnalyzer,
)
from raggae.documents.normalization import CsvFormulaSanitizer, DocumentNormalizer, PdfDecryptionNormalizer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.sequencing import ContentSequencer, SequenceFindingCode
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.table_extractor import DocumentTableExtractor, PdfplumberTableExtractor
from raggae.documents.text_reader import CsvTextReader, DocumentTextReader, OcrTextReader, PdfiumTextReader, PypdfTextReader
from raggae.documents.unification import ContentUnifier
from raggae.documents.validation import Decision, DecisionPolicy, DocumentInspector
from raggae.documents.validation.checks.filename.no import NoOpFilenameValidator
from raggae.documents.validation.schemas.result import Severity
from tests.documents.enrichment.test_llm_enricher import Model, answers, hiyal  # noqa: F401
from tests.documents.enrichment.test_llm_enricher_async import AsyncModel
from tests.documents.table_extractor.conftest import RULED, make_pdf
from tests.documents.unification.test_unifier import tag


class Captioner:
    """Stand-in captioning service: fixed descriptions, sync and async."""

    def describe_image(self, image, *, caption=None):
        return "A red square."

    def describe_table(self, table):
        return "A parts table."

    async def describe_image_async(self, image, *, caption=None):
        return self.describe_image(image)

    async def describe_table_async(self, table):
        return self.describe_table(table)

    def describe_columns(self, summary):
        return "A parts table.", {}

    async def describe_columns_async(self, summary):
        return self.describe_columns(summary)


def make_pipeline(**stages):
    """The pipeline with a stand-in captioner, unless the test gives its own unifier."""
    stages.setdefault("unifier", ContentUnifier(Captioner()))
    return DocumentPipeline(**stages)


@pytest.fixture
def note(tmp_path):
    path = tmp_path / "note.txt"
    path.write_text("Hello, document!\n")
    return path


@pytest.fixture
def locked_pdf(tmp_path):
    path = tmp_path / "locked.pdf"
    with pikepdf.Pdf.new() as document:
        document.add_blank_page(page_size=(72, 72))
        document.save(path, encryption=pikepdf.Encryption(owner="owner", user="secret"))
    return path


def test_validation_runs_with_the_default_inspector(note):
    result = make_pipeline().run(note)
    assert result.validation == DocumentInspector().validate(note)
    assert result.validation.decision == Decision.ACCEPT
    assert result.validation.facts["detected_format"] == "txt"


def test_a_rejected_document_is_reported_not_raised(tmp_path):
    path = tmp_path / "note.exe"
    path.write_text("Hello, document!\n")
    result = make_pipeline().run(path)
    assert result.validation.decision == Decision.REJECT and not result.validation.accepted


def test_the_submitted_filename_and_the_password_reach_validation(note, locked_pdf):
    renamed = make_pipeline().run(note, submitted_filename="../note.txt")
    assert [weighted.finding.code for weighted in renamed.validation.findings] == ["filename.path_components"]
    assert not make_pipeline().run(locked_pdf).validation.accepted
    assert make_pipeline().run(locked_pdf, password="secret").validation.accepted
    with pytest.raises(TypeError, match="path must be a Path or str"):
        make_pipeline().run(Artifact(path=note))  # type: ignore[arg-type]


def test_a_configured_inspector_is_used(tmp_path):
    path = tmp_path / "note.exe"
    path.write_text("Hello, document!\n")
    assert make_pipeline(inspector=DocumentInspector(filename_validator=NoOpFilenameValidator())).run(path).validation.accepted
    strict = DocumentInspector(policy=DecisionPolicy(severity_by_code={"filename.path_components": Severity.REJECT}))
    note = tmp_path / "note.txt"
    note.write_text("Hello, document!\n")
    assert not make_pipeline(inspector=strict).run(note, submitted_filename="../note.txt").validation.accepted
    with pytest.raises(TypeError, match="DocumentInspector"):
        make_pipeline(inspector=object())  # type: ignore[arg-type]


def test_a_reader_of_whole_pages_still_gives_its_text(picture_pdf):
    # Layout is passed to it, and it cannot read by region: whole pages, and a finding saying so.
    result = make_pipeline(text_reader=DocumentTextReader(readers={"pdf": PypdfTextReader()})).run(picture_pdf)
    assert result.layout.layout.regions and result.text.outcome == "success"
    assert [finding.code for finding in result.text.findings] == ["layout_not_used"]
    # The page's text has no region, so it goes after the page's picture, which has one.
    assert [item.kind for item in result.sequence.items] == ["image", "text"]
    assert "Product sheet" in result.chunking.contents[0].text


def test_text_reader_false_leaves_the_pictures_and_tables(picture_pdf):
    pipeline = make_pipeline(text_reader=False)
    result = pipeline.run(picture_pdf, document_id="doc")
    assert result.text.outcome == "not_applicable" and [f.code for f in result.text.findings] == ["skipped"]
    assert [item.kind for item in result.sequence.items] == ["image"]
    assert [chunk.text for chunk in result.chunking.contents] == [tag(result.chunking.contents[0], "A red square.")]
    assert asyncio.run(pipeline.run_async(picture_pdf, document_id="doc")) == result
    with pytest.raises(TypeError, match="readers="):
        make_pipeline(text_reader=PdfiumTextReader())  # type: ignore[arg-type]


def test_an_image_extractor_of_whole_pages_still_gives_its_pictures(picture_pdf):
    result = make_pipeline(image_extractor=DocumentImageExtractor(extractors={"pdf": PypdfImageExtractor()})).run(picture_pdf)
    assert result.images.outcome == "success" and len(result.images.images) == 1
    assert [finding.code for finding in result.images.findings] == ["layout_not_used"]
    assert tag(result.chunking.contents[0], "A red square.") in result.chunking.contents[0].text


def test_image_extractor_false_leaves_the_text_and_tables(picture_pdf):
    pipeline = make_pipeline(image_extractor=False)
    result = pipeline.run(picture_pdf, document_id="doc")
    assert result.images.outcome == "not_applicable" and [f.code for f in result.images.findings] == ["skipped"]
    assert [item.kind for item in result.sequence.items] == ["text"]
    assert [chunk.text for chunk in result.chunking.contents] == ["Product sheet"]
    assert asyncio.run(pipeline.run_async(picture_pdf, document_id="doc")) == result
    with pytest.raises(TypeError, match="extractors="):
        make_pipeline(image_extractor=PikepdfImageExtractor())  # type: ignore[arg-type]


def test_table_extractor_false_leaves_the_text_and_pictures(tmp_path):
    path = tmp_path / "parts.pdf"
    path.write_bytes(make_pdf(RULED))
    pipeline = make_pipeline(table_extractor=False)
    result = pipeline.run(path, document_id="doc")
    assert result.tables.outcome == "not_applicable" and [f.code for f in result.tables.findings] == ["skipped"]
    assert {item.kind for item in result.sequence.items} == {"text"}
    assert "<asset" not in result.chunking.contents[0].text
    assert asyncio.run(pipeline.run_async(path, document_id="doc")) == result
    with pytest.raises(TypeError, match="extractors="):
        make_pipeline(table_extractor=PdfplumberTableExtractor())  # type: ignore[arg-type]


def test_a_chunker_given_alone_is_wrapped_in_a_document_chunker(note):
    wrapped = make_pipeline(chunker=CharacterChunker(5, 0)).run(note, document_id="n")
    assert wrapped == make_pipeline(chunker=DocumentChunker(CharacterChunker(5, 0))).run(note, document_id="n")
    assert all(content.metadata.document_id == "n" for content in wrapped.chunking.contents)


def test_chunker_false_keeps_each_content_as_one_chunk(picture_pdf):
    pipeline = make_pipeline(chunker=False)
    result = pipeline.run(picture_pdf, document_id="doc")
    assert result.chunking.contents == result.unification.contents
    assert [chunk.text for chunk in result.chunking.contents] == ["Product sheet", tag(result.chunking.contents[1], "A red square.")]
    assert [finding.code for finding in result.chunking.findings] == ["chunking.skipped"]
    assert asyncio.run(pipeline.run_async(picture_pdf, document_id="doc")) == result


def test_layout_analyzer_false_takes_the_document_as_a_whole(picture_pdf):
    pipeline = make_pipeline(layout_analyzer=False)
    result = pipeline.run(picture_pdf, document_id="doc")
    assert [finding.code for finding in result.layout.findings] == ["layout.skipped"]
    assert [item.kind for item in result.sequence.items] == ["text", "image"]
    assert {item.content.region_id for item in result.sequence.items} == {None}
    assert asyncio.run(pipeline.run_async(picture_pdf, document_id="doc")) == result


def test_normalizer_false_skips_the_cleaning_but_the_table_is_still_read(tmp_path):
    path = tmp_path / "parts.csv"
    path.write_bytes("part,formula\nCafé,=1+1\n".encode("utf-16"))
    pipeline = make_pipeline(normalizer=False)
    result = pipeline.run(path, document_id="doc")
    assert [step.worker for step in result.normalization.steps] == ["normalization_strict_text_encoding"]
    # Read, and not cleaned: the formula is not escaped.
    assert [cell.text for cell in result.tables.tables[0].cells] == ["part", "formula", "Café", "=1+1"]
    assert asyncio.run(pipeline.run_async(path, document_id="doc")) == result


def test_normalizer_false_hands_on_the_original_pdf_with_its_password(locked_pdf):
    result = make_pipeline(normalizer=False).run(locked_pdf, password="secret")
    assert result.normalization.outcome == "no_change" and result.normalization.steps == ()
    assert result.layout.layout.outcome == "success"


def test_inspector_false_skips_the_checks_and_keeps_the_format(text_pdf, tmp_path):
    bare = tmp_path / "upload-81f3"  # No extension: the format comes from the bytes.
    bare.write_bytes(text_pdf.read_bytes())
    pipeline = make_pipeline(inspector=False)
    result = pipeline.run(bare, submitted_filename="../report.pdf.exe", document_id="doc")
    assert result.validation.accepted and dict(result.validation.facts) == {"detected_format": "pdf"}
    assert result.validation.findings == result.validation.checks == ()
    assert [item.content.text for item in result.sequence.items] == ["Service notes"]
    assert asyncio.run(pipeline.run_async(bare, document_id="doc")) == pipeline.run(bare, document_id="doc")


def test_without_checks_a_file_of_unknown_format_fails_clearly(tmp_path):
    path = tmp_path / "upload"
    path.write_bytes(b"\x00\x01\x02")
    with pytest.raises(ValueError, match="source_format is required"):
        make_pipeline(inspector=False).run(path)


def test_the_result_is_frozen_and_serializes_to_json(note):
    result = make_pipeline().run(note)
    data = json.loads(result.model_dump_json())
    assert data["validation"]["decision"] == "accept" and data["normalization"]["outcome"] == "no_change"
    assert data["layout"]["layout"]["outcome"] == "not_applicable"
    assert data["text"]["reader"] == "text_reader_plain" and data["text"]["blocks"][0]["text"] == "Hello, document!\n"
    assert data["images"]["outcome"] == "not_applicable" and data["tables"]["outcome"] == "not_applicable"
    assert [item["kind"] for item in data["sequence"]["items"]] == ["text"]
    assert [content["text"] for content in data["unification"]["contents"]] == ["Hello, document!\n"]
    assert [chunk["text"] for chunk in data["chunking"]["contents"]] == ["Hello, document!"]
    # Normalization's step reports are typed per worker, so the JSON is for reading, not for loading back.
    with pytest.raises(ValidationError):
        result.validation = None  # type: ignore[assignment]


@pytest.mark.parametrize("case", ["accepted", "rejected", "locked"])
def test_run_async_gives_the_same_result_and_awaits_validate_async(note, locked_pdf, tmp_path, case):
    source, password = {"accepted": (note, None), "locked": (locked_pdf, "secret")}.get(case, (None, None))
    if case == "rejected":
        source = tmp_path / "note.exe"
        source.write_text("Hello, document!\n")
    calls = []

    class RecordingInspector(DocumentInspector):
        async def validate_async(self, *args, **kwargs):
            calls.append("validate_async")
            return await super().validate_async(*args, **kwargs)

    class RecordingNormalizer(DocumentNormalizer):
        async def normalize_async(self, *args, **kwargs):
            calls.append("normalize_async")
            return await super().normalize_async(*args, **kwargs)

    class RecordingLayoutAnalyzer(DocumentLayoutAnalyzer):
        async def analyze_async(self, *args, **kwargs):
            calls.append("analyze_async")
            return await super().analyze_async(*args, **kwargs)

    class RecordingTextReader(DocumentTextReader):
        async def read_async(self, *args, **kwargs):
            calls.append("read_async")
            return await super().read_async(*args, **kwargs)

    class RecordingImageExtractor(DocumentImageExtractor):
        async def extract_async(self, *args, **kwargs):
            calls.append("extract_async (images)")
            return await super().extract_async(*args, **kwargs)

    class RecordingTableExtractor(DocumentTableExtractor):
        async def extract_async(self, *args, **kwargs):
            calls.append("extract_async (tables)")
            return await super().extract_async(*args, **kwargs)

    class RecordingSequencer(ContentSequencer):
        async def sequence_async(self, *args, **kwargs):
            calls.append("sequence_async")
            return await super().sequence_async(*args, **kwargs)

    class RecordingUnifier(ContentUnifier):
        async def unify_async(self, *args, **kwargs):
            calls.append("unify_async")
            return await super().unify_async(*args, **kwargs)

    class RecordingChunker(DocumentChunker):
        async def chunk_async(self, *args, **kwargs):
            calls.append("chunk_async")
            return await super().chunk_async(*args, **kwargs)

    pipeline = make_pipeline(
        inspector=RecordingInspector(),
        normalizer=RecordingNormalizer(),
        layout_analyzer=RecordingLayoutAnalyzer(),
        text_reader=RecordingTextReader(),
        image_extractor=RecordingImageExtractor(),
        table_extractor=RecordingTableExtractor(),
        sequencer=RecordingSequencer(),
        unifier=RecordingUnifier(Captioner()),
        chunker=RecordingChunker(),
    )
    # A document_id, so the content IDs are the same on both runs.
    options = {"password": password, "document_id": "doc"}
    assert asyncio.run(pipeline.run_async(source, **options)) == make_pipeline().run(source, **options)
    expected = (
        ["validate_async"] if case == "rejected" else [
            "validate_async", "normalize_async", "analyze_async", "read_async",
            "extract_async (images)", "extract_async (tables)", "sequence_async", "unify_async",
            "chunk_async",
        ]
    )
    assert calls == expected


@pytest.fixture
def pdf(tmp_path):
    """A one-page PDF with a title in its document info, which normalization removes."""
    path = tmp_path / "report.pdf"
    with pikepdf.Pdf.new() as document:
        document.add_blank_page(page_size=(72, 72))
        document.docinfo["/Title"] = "Report"
        document.save(path)
    return path


def test_an_accepted_document_is_normalized_with_the_flow_for_its_format(note, pdf):
    text = make_pipeline().run(note).normalization
    assert text.outcome == "no_change"
    assert [step.worker for step in text.steps] == ["normalization_strict_text_encoding"]
    document = make_pipeline().run(pdf).normalization
    assert document.outcome == "changed"
    assert [step.worker for step in document.steps] == [
        "normalization_pdf_decryption", "normalization_pdf_active_content", "normalization_pdf_metadata",
    ]


def test_the_flow_follows_the_detected_format_not_the_extension(pdf, tmp_path):
    disguised = tmp_path / "report.txt"
    disguised.write_bytes(pdf.read_bytes())
    result = make_pipeline().run(disguised)
    assert result.validation.facts["detected_format"] == "pdf"
    assert result.normalization.steps[0].worker == "normalization_pdf_decryption"


def test_a_rejected_document_is_not_normalized(tmp_path):
    path = tmp_path / "note.exe"
    path.write_text("Hello, document!\n")
    assert make_pipeline().run(path).normalization is None


def test_the_password_opens_an_encrypted_pdf_for_normalization(locked_pdf):
    result = make_pipeline().run(locked_pdf, password="secret")
    assert result.normalization.outcome == "changed"
    assert result.normalization.steps[0].report.outcome == "changed"  # decrypted


def test_a_configured_normalizer_is_used(note):
    result = make_pipeline(normalizer=DocumentNormalizer(workers=(CsvFormulaSanitizer(),))).run(note)
    assert [step.worker for step in result.normalization.steps] == ["normalization_csv_formula"]
    failing = make_pipeline(normalizer=DocumentNormalizer(workers=(PdfDecryptionNormalizer(),))).run(note)
    assert failing.normalization.outcome == "failed"
    with pytest.raises(TypeError, match="DocumentNormalizer"):
        make_pipeline(normalizer=object())  # type: ignore[arg-type]


@pytest.fixture
def text_pdf(tmp_path):
    """A one-page PDF with a line of text, so layout analysis has a region to find."""
    path = tmp_path / "notes.pdf"
    with pikepdf.Pdf.new() as document:
        page = document.add_blank_page(page_size=(200, 200))
        font = document.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
        ))
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
        page.Contents = document.make_stream(b"BT /F1 12 Tf 20 150 Td (Service notes) Tj ET")
        document.docinfo["/Title"] = "Notes"
        document.save(path)
    return path


class RecordingLayoutAnalyzer(DocumentLayoutAnalyzer):
    """The default layout analyzer, recording what it was given."""

    def __init__(self, **options):
        super().__init__(**options)
        self.calls = []

    def analyze(self, source, **options):
        self.calls.append((source, options))
        return super().analyze(source, **options)


def test_layout_maps_the_normalized_copy_with_the_detected_format(text_pdf):
    analyzer = RecordingLayoutAnalyzer()
    result = make_pipeline(layout_analyzer=analyzer).run(text_pdf)
    [(source, options)] = analyzer.calls
    assert result.normalization.outcome == "changed"
    assert source.path is None and source.data.startswith(b"%PDF-")  # the cleaned copy, in memory
    assert options == {"source_format": "pdf"}
    assert result.layout.analyzer == "layout_analysis_native_pdf" and result.layout.layout.regions


def test_the_layout_follows_the_detected_format_not_the_extension(text_pdf, tmp_path):
    disguised = tmp_path / "notes.txt"
    disguised.write_bytes(text_pdf.read_bytes())
    assert make_pipeline().run(disguised).layout.analyzer == "layout_analysis_native_pdf"


def test_a_text_document_has_no_layout_to_map(note):
    layout = make_pipeline().run(note).layout
    assert layout.outcome == "not_applicable"
    assert [finding.code for finding in layout.findings] == ["layout.coordinator.unsupported_format"]


def test_a_rejected_document_or_a_failed_normalization_stops_before_layout(note, tmp_path):
    path = tmp_path / "note.exe"
    path.write_text("Hello, document!\n")
    assert make_pipeline().run(path).layout is None
    analyzer = RecordingLayoutAnalyzer()
    failing = DocumentNormalizer(workers=(PdfDecryptionNormalizer(),))
    result = make_pipeline(normalizer=failing, layout_analyzer=analyzer).run(note)
    assert result.normalization.outcome == "failed" and result.layout is None and not analyzer.calls
    assert result.text is result.images is result.tables is result.sequence is result.unification is result.chunking is result.enrichment is None
    assert result.contents == ()


class PageDetector:
    """Stand-in layout model: the whole image is one text region."""

    def detect(self, image):
        return (LayoutDetection(kind="text", bbox=(0, 0, image.width, image.height)),)

    async def detect_async(self, image):
        return self.detect(image)


def test_an_image_needs_a_configured_layout_analyzer(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("RGB", (80, 60), "white").save(path)
    default = make_pipeline().run(path).layout
    assert default.outcome == "failed"
    assert [finding.code for finding in default.findings] == ["layout.coordinator.image_analyzer_required"]
    configured = make_pipeline(layout_analyzer=DocumentLayoutAnalyzer(analyzers={"image": VisualLayoutAnalyzer(service=PageDetector())})).run(path)
    assert configured.layout.analyzer == "layout_analysis_visual" and configured.layout.outcome == "success"


def test_a_configured_layout_analyzer_is_used(text_pdf):
    analyzer = DocumentLayoutAnalyzer(
        reading_order_resolvers={"pdf": PairwiseReadingOrderResolver()}, repeated_margin_detector=False,
    )
    result = make_pipeline(layout_analyzer=analyzer).run(text_pdf)
    assert result.layout.repeated_margins is None and result.layout.reading_order is not None
    with pytest.raises(TypeError, match="DocumentLayoutAnalyzer"):
        make_pipeline(layout_analyzer=object())  # type: ignore[arg-type]
    # A worker for one format is not the stage: the message says how to give it.
    with pytest.raises(TypeError, match="analyzers="):
        make_pipeline(layout_analyzer=NativePdfLayoutAnalyzer())  # type: ignore[arg-type]


class RecordingTextReader(DocumentTextReader):
    """The default text reader, recording what it was given."""

    def __init__(self, **options):
        super().__init__(**options)
        self.calls = []

    def read(self, source, **options):
        self.calls.append((source, options))
        return super().read(source, **options)


def test_a_pdf_is_read_region_by_region_from_its_normalized_copy(text_pdf):
    reader = RecordingTextReader()
    result = make_pipeline(text_reader=reader).run(text_pdf)
    [(source, options)] = reader.calls
    assert source.path is None and source.data.startswith(b"%PDF-")  # the cleaned copy, in memory
    assert options == {"source_format": "pdf", "layout": result.layout.layout}
    assert result.text.reader == "text_reader_pdfplumber"
    assert [block.text for block in result.text.blocks] == ["Service notes"]
    assert {block.region_id for block in result.text.blocks} <= {region.id for region in result.layout.layout.regions}


def test_a_document_without_a_usable_layout_is_read_whole(note):
    reader = RecordingTextReader()
    result = make_pipeline(text_reader=reader).run(note)
    assert result.layout.outcome == "not_applicable"
    assert reader.calls[0][1] == {"source_format": "txt", "layout": None}
    assert [(block.text, block.region_id) for block in result.text.blocks] == [("Hello, document!\n", None)]


class Recognizer:
    """Stand-in OCR service: the same words on every image."""

    def recognize(self, image):
        return "Hello image"

    async def recognize_async(self, image):
        return self.recognize(image)


def test_an_image_is_read_whole_by_ocr_when_configured(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("RGB", (80, 60), "white").save(path)
    assert make_pipeline().run(path).text.outcome == "not_applicable"
    result = make_pipeline(text_reader=DocumentTextReader(readers={"image": OcrTextReader(service=Recognizer())})).run(path)
    assert result.layout.outcome == "failed"  # no visual service: no map to read by
    assert result.text.reader == "text_reader_ocr" and [block.text for block in result.text.blocks] == ["Hello image"]


def test_a_configured_text_reader_is_used(text_pdf):
    reader = DocumentTextReader(readers={"pdf": PdfiumTextReader()})
    assert make_pipeline(text_reader=reader).run(text_pdf).text.reader == "text_reader_pdfium"
    with pytest.raises(TypeError, match="DocumentTextReader"):
        make_pipeline(text_reader=object())  # type: ignore[arg-type]


@pytest.fixture
def picture_pdf(tmp_path):
    """A one-page PDF with a line of text and a picture drawn below it."""
    path = tmp_path / "sheet.pdf"
    with pikepdf.Pdf.new() as document:
        page = document.add_blank_page(page_size=(200, 200))
        font = document.make_indirect(pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica,
        ))
        image = document.make_stream(bytes([200, 50, 20]) * 4)
        image.Type, image.Subtype = pikepdf.Name.XObject, pikepdf.Name.Image
        image.Width = image.Height = 2
        image.BitsPerComponent, image.ColorSpace = 8, pikepdf.Name.DeviceRGB
        page.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font), XObject=pikepdf.Dictionary(Im1=image))
        page.Contents = document.make_stream(b"BT /F1 12 Tf 20 170 Td (Product sheet) Tj ET\nq 80 0 0 60 20 40 cm /Im1 Do Q")
        document.docinfo["/Title"] = "Sheet"
        document.save(path)
    return path


class RecordingImageExtractor(DocumentImageExtractor):
    """The default image extractor, recording what it was given."""

    def __init__(self, **options):
        super().__init__(**options)
        self.calls = []

    def extract(self, source, **options):
        self.calls.append((source, options))
        return super().extract(source, **options)


def test_a_pdfs_pictures_are_extracted_region_by_region_from_its_normalized_copy(picture_pdf):
    extractor = RecordingImageExtractor()
    result = make_pipeline(image_extractor=extractor).run(picture_pdf)
    [(source, options)] = extractor.calls
    assert source.path is None and source.data.startswith(b"%PDF-")  # the cleaned copy, in memory
    assert options == {"source_format": "pdf", "layout": result.layout.layout}
    pictures = {region.id for region in result.layout.layout.regions if region.kind == "image"}
    assert result.images.extractor == "image_extractor_pdfium" and result.images.outcome == "success"
    assert pictures and {image.region_id for image in result.images.images} == pictures


def test_a_document_without_pictures_gets_a_not_applicable_result(note):
    images = make_pipeline().run(note).images
    assert images.extractor == "image_extractor_document" and images.outcome == "not_applicable"


def test_an_image_without_a_usable_layout_is_extracted_whole(tmp_path):
    path = tmp_path / "photo.png"
    Image.new("RGB", (80, 60), "white").save(path)
    result = make_pipeline().run(path)
    assert result.layout.outcome == "failed"
    assert result.images.extractor == "image_extractor_pillow"
    assert [(image.width, image.height, image.region_id) for image in result.images.images] == [(80, 60, None)]


def test_a_configured_image_extractor_is_used(picture_pdf):
    # pikepdf cannot extract by region, so with a layout map it uses the whole document.
    configured = DocumentImageExtractor(extractors={"pdf": PikepdfImageExtractor()})
    result = make_pipeline(image_extractor=configured).run(picture_pdf)
    assert result.images.extractor == "image_extractor_pikepdf" and result.images.outcome == "success"
    with pytest.raises(TypeError, match="DocumentImageExtractor"):
        make_pipeline(image_extractor=object())  # type: ignore[arg-type]


class RecordingTableExtractor(DocumentTableExtractor):
    """The default table extractor, recording what it was given."""

    def __init__(self, **options):
        super().__init__(**options)
        self.calls = []

    def extract(self, source, **options):
        self.calls.append((source, options))
        return super().extract(source, **options)


def test_a_pdfs_tables_are_extracted_region_by_region(tmp_path):
    path = tmp_path / "parts.pdf"
    path.write_bytes(make_pdf(RULED))
    extractor = RecordingTableExtractor()
    result = make_pipeline(table_extractor=extractor).run(path)
    [(source, options)] = extractor.calls
    # Nothing to clean in this PDF: normalization hands on the original document.
    assert result.normalization.outcome == "no_change" and source.path == path
    # The repeated headers and footers tell which tables continue on the next page.
    assert options == {
        "source_format": "pdf",
        "layout": result.layout.layout,
        "margins": result.layout.repeated_margins,
    }
    tables = {region.id for region in result.layout.layout.regions if region.kind == "table"}
    assert result.tables.extractor == "table_extractor_pdfplumber" and result.tables.outcome == "success"
    assert tables and {table.region_id for table in result.tables.tables} == tables


def test_a_csv_is_one_table_read_whole(tmp_path):
    path = tmp_path / "parts.csv"
    path.write_text("part,replaced\ncable,1\n")
    extractor = RecordingTableExtractor()
    result = make_pipeline(table_extractor=extractor).run(path)
    assert result.layout.outcome == "not_applicable" and extractor.calls[0][1]["layout"] is None
    assert result.tables.extractor == "table_extractor_csv" and len(result.tables.tables) == 1
    # Its rows are not read as text too.
    assert result.text.outcome == "not_applicable" and "CsvTextReader" in result.text.findings[0].message


def test_a_long_csv_is_one_chunk_with_a_line_per_column(tmp_path):
    path = tmp_path / "parts.csv"
    path.write_text("part,replaced\n" + "".join(f"part {row},{row}\n" for row in range(1, 2001)))
    result = make_pipeline().run(path, document_id="parts")
    (chunk,) = result.contents
    assert chunk.text == tag(chunk, "\nA parts table.\n\n2000 rows, 2 columns:\n- part: text, more than 1,000 different values\n- replaced: number, 1 to 2000, average 1000\n")
    # The rows stay in the table stage's result: the chunk has only the table's size and columns.
    (asset,) = chunk.metadata.assets
    assert asset.table is None and result.tables.tables[0].row_count == 2001
    assert asset.row_count == 2000 and [column.name for column in asset.columns] == ["part", "replaced"]
    assert len(chunk.model_dump_json()) < 2000
    assert asyncio.run(make_pipeline().run_async(path, document_id="parts")) == result


@pytest.fixture
def workbook(tmp_path):
    """Three plain sheets of 30 rows with the same columns, and a sheet of notes."""
    book = openpyxl.Workbook()
    book.remove(book.active)
    for number in (1, 2, 3):
        sheet = book.create_sheet(f"Shop {number}")
        sheet.append(["part", "sold"])
        for row in range(1, 31):
            sheet.append([f"part {row}", row * number])
    book.create_sheet("Notes").append(["Counted in March."])
    path = tmp_path / "shops.xlsx"
    book.save(path)
    return path


def test_each_sheet_that_is_one_table_is_one_chunk_like_a_csv(workbook, tmp_path):
    result = make_pipeline().run(workbook, document_id="shops")
    assert [chunk.metadata.origins[0].sheet_name for chunk in result.contents] == ["Shop 1", "Shop 2", "Shop 3", "Notes"]
    assert [chunk.metadata.origins[0].kind for chunk in result.contents] == ["table", "table", "table", "text"]
    second = result.contents[1]
    assert second.text == tag(second, "\nSheet: Shop 2\n\nA parts table.\n\n30 rows, 2 columns:\n- part: text, 30 different values\n- sold: number, 2 to 60, average 31\n")
    (asset,) = second.metadata.assets
    assert asset.table is None and asset.row_count == 30 and [column.name for column in asset.columns] == ["part", "sold"]
    assert result.contents[3].text == "Counted in March."
    assert asyncio.run(make_pipeline().run_async(workbook, document_id="shops")) == result
    # The same rows in a CSV file give the same text and the same asset, but for the id and the sheet.
    path = tmp_path / "shop.csv"
    path.write_text("part,sold\n" + "".join(f"part {row},{row * 2}\n" for row in range(1, 31)))
    (csv,) = make_pipeline().run(path, document_id="shop").contents
    (from_csv,) = csv.metadata.assets
    assert csv.text.replace(from_csv.id_, asset.id_) == second.text.replace("Sheet: Shop 2\n\n", "")
    assert from_csv.model_copy(update={"id_": asset.id_}) == asset and csv.metadata.origins[0].sheet_name is None


def test_each_table_on_a_sheet_is_one_chunk_and_its_text_is_another(tmp_path):
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "March"
    sheet["A1"], sheet["A4"], sheet["F4"], sheet["A20"] = "All amounts are in euros.", "Sales", "Staff", "Counted by hand."
    for row in range(5, 18):
        for column, value in enumerate(("part", "sold") if row == 5 else (f"part {row}", row), 1):
            sheet.cell(row, column, value)
    for row, values in enumerate((("name", "hours"), ("Moss", 12), ("Fern", 8)), 5):
        for column, value in enumerate(values, 6):
            sheet.cell(row, column, value)
    path = tmp_path / "shop.xlsx"
    book.save(path)
    for stages in ({}, {"chunker": CharacterChunker(size=5000, overlap=100)}):
        result = make_pipeline(**stages).run(path, document_id="shop")
        text, sales, staff = result.contents
        assert text.text == "All amounts are in euros.\n\nCounted by hand." and not text.metadata.assets
        assert "\nSheet: March\nTable: Sales\n\nA parts table.\n\n12 rows, 2 columns:\n- part: text, 12 different values\n" in sales.text
        assert staff.text == tag(staff, "\nSheet: March\nTable: Staff\n\nA parts table.\n")
        assert staff.metadata.assets[0].table.caption == "Staff"
        assert asyncio.run(make_pipeline(**stages).run_async(path, document_id="shop")) == result


def test_sheets_are_not_mixed_without_a_captioner_or_with_another_chunker(workbook):
    for stages in ({"unifier": ContentUnifier()}, {"chunker": CharacterChunker(size=5000, overlap=100)}):
        contents = make_pipeline(**stages).run(workbook).contents
        assert [{origin.sheet_name for origin in chunk.metadata.origins} for chunk in contents] == [
            {"Shop 1"}, {"Shop 2"}, {"Shop 3"}, {"Notes"},
        ]


def test_the_rows_of_a_csv_can_be_read_as_texts_instead(tmp_path):
    path = tmp_path / "answers.csv"
    path.write_text("question,answer\nHow long is the cable?,Two metres.\nIs it waterproof?,Yes.\n")
    reader = DocumentTextReader(readers={"csv": CsvTextReader()})
    contents = make_pipeline(text_reader=reader, table_extractor=False, chunker=False).run(path).contents
    assert [content.text for content in contents] == [
        "question: How long is the cable?\nanswer: Two metres.", "question: Is it waterproof?\nanswer: Yes.",
    ]


def test_a_document_without_tables_gets_a_not_applicable_result(note):
    tables = make_pipeline().run(note).tables
    assert tables.extractor == "table_extractor_document" and tables.outcome == "not_applicable"


def test_a_configured_table_extractor_is_used(tmp_path):
    path = tmp_path / "parts.pdf"
    path.write_bytes(make_pdf(RULED))
    configured = DocumentTableExtractor(extractors={"pdf": PdfplumberTableExtractor(strategy="lines")})
    assert make_pipeline(table_extractor=configured).run(path).tables.tables
    with pytest.raises(TypeError, match="DocumentTableExtractor"):
        make_pipeline(table_extractor=object())  # type: ignore[arg-type]


class RecordingSequencer(ContentSequencer):
    """The default sequencer, recording what it was given."""

    def __init__(self):
        self.calls = []

    def sequence(self, results, **options):
        self.calls.append((results, options))
        return super().sequence(results, **options)


def test_the_stages_results_are_sequenced_in_layouts_reading_order(picture_pdf):
    sequencer = RecordingSequencer()
    result = make_pipeline(sequencer=sequencer).run(picture_pdf)
    [(results, options)] = sequencer.calls
    assert results == [result.text, result.images, result.tables]
    assert options == {"layout": result.layout}
    assert result.sequence == ContentSequencer().sequence(results, layout=result.layout)
    assert [item.kind for item in result.sequence.items] == ["text", "image"]


def test_a_markdown_table_stays_where_it_is_written(tmp_path):
    path = tmp_path / "changelog.md"
    path.write_text("# Lamps\n\nBefore the table.\n\n| Part | Count |\n|---|---|\n| Cable | 1 |\n\nAfter the table.\n")
    result = make_pipeline(chunker=False).run(path)
    assert [item.kind for item in result.sequence.items] == ["text", "text", "table", "text"]
    assert [content.text for content in result.contents] == ["# Lamps", "Before the table.", tag(result.contents[2], "A parts table."), "After the table."]
    assert [len(content.metadata.assets) for content in result.contents] == [0, 0, 1, 0]
    assert not result.sequence.findings


def test_without_a_reading_order_the_items_follow_page_and_input_order(tmp_path):
    path = tmp_path / "parts.csv"
    path.write_text("part,replaced\ncable,1\n")
    sequencer = RecordingSequencer()
    result = make_pipeline(sequencer=sequencer).run(path)
    # Layout did not apply, so there is no reading order.
    assert result.layout.outcome == "not_applicable" and result.layout.reading_order is None
    assert [item.kind for item in result.sequence.items] == ["table"]
    assert SequenceFindingCode.NO_READING_ORDER in {finding.code for finding in result.sequence.findings}


def test_a_reading_order_turned_off_is_sequenced_like_no_order(text_pdf):
    sequencer = RecordingSequencer()
    result = make_pipeline(layout_analyzer=DocumentLayoutAnalyzer(reading_order_resolvers=False), sequencer=sequencer).run(text_pdf)
    assert result.layout.reading_order is None and sequencer.calls[0][1] == {"layout": result.layout}
    assert [finding.code for finding in result.sequence.findings] == [SequenceFindingCode.NO_READING_ORDER]
    assert [item.content.text for item in result.sequence.items] == ["Service notes"]


def test_a_configured_sequencer_is_used_and_must_be_a_content_sequencer(note):
    sequencer = RecordingSequencer()
    make_pipeline(sequencer=sequencer).run(note)
    assert len(sequencer.calls) == 1
    with pytest.raises(TypeError, match="sequence_async"):
        make_pipeline(sequencer=object())  # type: ignore[arg-type]


def test_the_sequence_is_unified_into_contents(picture_pdf):
    result = make_pipeline().run(picture_pdf, document_id="sheet.pdf")
    assert result.unification == ContentUnifier(Captioner()).unify(result.sequence, document_id="sheet.pdf")
    contents = result.unification.contents
    assert [content.text for content in contents] == ["Product sheet", tag(contents[1], "A red square.")]
    assert {content.metadata.document_id for content in contents} == {"sheet.pdf"}
    assert contents[1].metadata.assets[0].description == "A red square."


def test_a_document_id_gives_the_same_content_ids_on_a_re_run(note):
    pipeline = make_pipeline()
    ids = lambda **options: [c.metadata.id_ for c in pipeline.run(note, **options).unification.contents]  # noqa: E731
    assert ids(document_id="note") == ids(document_id="note")
    assert ids() == ids() != ids(document_id="note")


def test_a_document_without_an_id_gets_one_from_its_bytes(tmp_path):
    def run(name, text, **options):
        path = tmp_path / name
        path.write_text(text)
        return make_pipeline(chunker=CharacterChunker(20, 0), **options).run(path)

    def names(result):
        (name,) = {chunk.metadata.document_id for chunk in result.contents}
        return name

    first = run("a.txt", "All rights reserved.")
    assert str(UUID(names(first))) == names(first)
    # The same bytes: the same document and chunk IDs, whatever the file's name, checked by the inspector or not.
    assert run("b.txt", "All rights reserved.").contents == first.contents
    assert run("b.txt", "All rights reserved.", inspector=False).contents == first.contents
    assert asyncio.run(make_pipeline(chunker=CharacterChunker(20, 0)).run_async(tmp_path / "a.txt")).contents == first.contents
    # Another document that starts with the same chunk: other IDs, so one never overwrites the other.
    other = run("c.txt", "All rights reserved.\n\nMore.")
    assert other.contents[0].text == first.contents[0].text
    assert names(other) != names(first) and other.contents[0].metadata.id_ != first.contents[0].metadata.id_


def test_custom_metadata_goes_to_every_finished_chunk_only(note):
    custom = {"project": "solar lamps", "teams": ["sales", "legal"], "confidential": True, "owner": None, "due": date(2026, 12, 31), "any": object()}
    pipeline = make_pipeline(chunker=CharacterChunker(5, 0))
    result = pipeline.run(note, custom_metadata=custom)
    assert len(result.contents) > 1
    assert all(chunk.metadata.custom_metadata == custom for chunk in result.contents)
    # Nothing else changes, and each stage's own result does not have it.
    plain = pipeline.run(note)
    assert result.chunking == plain.chunking and [c.metadata.id_ for c in result.contents] == [c.metadata.id_ for c in plain.contents]
    assert all(chunk.metadata.custom_metadata == {} for chunk in plain.contents)
    assert asyncio.run(pipeline.run_async(note, custom_metadata=custom)).contents == result.contents


@pytest.mark.parametrize("custom", ["project", [("project", "lamps")], {7: "x"}])
def test_bad_custom_metadata_fails_before_any_stage_runs(tmp_path, custom):
    missing = tmp_path / "missing.txt"  # checked first, before the path is looked at
    with pytest.raises(TypeError, match="a dictionary with text keys"):
        make_pipeline().run(missing, custom_metadata=custom)
    with pytest.raises(TypeError, match="a dictionary with text keys"):
        asyncio.run(make_pipeline().run_async(missing, custom_metadata=custom))


@pytest.mark.parametrize("inspector", [None, False])
@pytest.mark.parametrize("name", ["missing.docx", "missing folder/a.docx", "note.txt/a.docx"])
def test_a_path_with_no_file_raises_with_its_full_path(tmp_path, monkeypatch, inspector, name):
    (tmp_path / "note.txt").write_text("a file, not a folder", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    pipeline = DocumentPipeline(inspector=inspector)
    full = re.escape(os.path.abspath(name))
    for source in (name, Path(name), tmp_path / name):
        with pytest.raises(FileNotFoundError, match=full):
            pipeline.run(source)
        with pytest.raises(FileNotFoundError, match=full):
            asyncio.run(pipeline.run_async(source))


def test_what_exists_but_is_not_a_readable_file_is_still_rejected(tmp_path):
    folder = tmp_path / "folder.docx"
    folder.mkdir()
    broken = tmp_path / "broken.docx"
    broken.symlink_to(tmp_path / "gone.docx")
    for source in (folder, broken, "bad\0name.docx"):
        for result in (DocumentPipeline().run(source), asyncio.run(DocumentPipeline().run_async(source))):
            assert not result.validation.accepted and result.normalization is None and not result.contents


@pytest.mark.parametrize("document_id,error", [("", ValueError), (7, TypeError)])
def test_a_bad_document_id_fails_before_any_stage_runs(note, document_id, error):
    calls = []

    class RecordingInspector(DocumentInspector):
        def validate(self, *args, **kwargs):
            calls.append("validate")
            return super().validate(*args, **kwargs)

        async def validate_async(self, *args, **kwargs):
            calls.append("validate_async")
            return await super().validate_async(*args, **kwargs)

    pipeline = make_pipeline(inspector=RecordingInspector())
    with pytest.raises(error, match="document_id"):
        pipeline.run(note, document_id=document_id)
    with pytest.raises(error, match="document_id"):
        asyncio.run(pipeline.run_async(note, document_id=document_id))
    assert not calls


class AsyncOnlyCaptioner(Captioner):
    """Describes only through the _async methods, as a captioner built for async does."""

    def describe_image(self, image, *, caption=None):
        raise AssertionError("describe_image called: run_async must await describe_image_async")

    def describe_table(self, table):
        raise AssertionError("describe_table called: run_async must await describe_table_async")

    async def describe_image_async(self, image, *, caption=None):
        return "A red square."

    async def describe_table_async(self, table):
        return "A parts table."

    def describe_columns(self, summary):
        raise AssertionError("describe_columns called: run_async must await describe_columns_async")

    async def describe_columns_async(self, summary):
        return "A parts table.", {}


def test_run_async_awaits_the_captioner_and_run_calls_it(picture_pdf):
    pipeline = make_pipeline(unifier=ContentUnifier(AsyncOnlyCaptioner()))
    result = asyncio.run(pipeline.run_async(picture_pdf))
    assert [content.text for content in result.unification.contents] == ["Product sheet", tag(result.unification.contents[1], "A red square.")]
    with pytest.raises(AssertionError, match="describe_image called"):
        pipeline.run(picture_pdf)


def test_without_a_unifier_the_pipeline_needs_no_model(picture_pdf):
    result = DocumentPipeline().run(picture_pdf)
    assert [content.text for content in result.unification.contents] == [
        "Product sheet", tag(result.unification.contents[1], "There was an image here. Its content is not included in this text."),
    ]
    assert [finding.code for finding in result.unification.findings] == ["unification.not_described"]
    with pytest.raises(TypeError, match="unify_async"):
        DocumentPipeline(unifier=object())  # type: ignore[arg-type]


def test_the_contents_are_chunked_by_a_recursive_character_chunker_by_default(picture_pdf):
    result = make_pipeline().run(picture_pdf, document_id="sheet.pdf")
    assert result.chunking == DocumentChunker().chunk(result.unification)
    assert [chunk.text for chunk in result.chunking.contents] == ["Product sheet\n\n" + tag(result.chunking.contents[0], "A red square.")]


def test_json_is_chunked_along_its_structure_by_default(tmp_path):
    path = tmp_path / "lamps.json"
    path.write_text(json.dumps({"lamps": [{"id": index, "note": "It works. " * 20} for index in range(30)]}, indent=2))
    result = make_pipeline().run(path, document_id="lamps")
    assert result.chunking == DocumentChunker(JsonChunker()).chunk(result.unification)
    # Every chunk is JSON on its own, and no lamp is cut in two.
    lamps = [lamp for chunk in result.contents for lamp in json.loads(chunk.text)["lamps"]]
    assert [lamp["id"] for lamp in lamps] == list(range(30)) and all(set(lamp) == {"id", "note"} for lamp in lamps)
    assert asyncio.run(make_pipeline().run_async(path, document_id="lamps")) == result
    # A chunker you give is used for JSON too.
    given = make_pipeline(chunker=RecursiveCharacterChunker()).run(path, document_id="lamps")
    assert given.chunking == DocumentChunker(RecursiveCharacterChunker()).chunk(result.unification)


def test_each_slide_is_a_chunk_by_default(tmp_path):
    presentation = Presentation()
    for number, words in ((1, 3), (2, 1500), (3, 0), (4, 2000)):  # 1500 words are 7,500 characters.
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        if words:
            box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
            box.text_frame.text = " ".join([f"No {number}"] + ["lamp"] * words)
            slide.notes_slide.notes_text_frame.text = f"Say {number}"
    path = tmp_path / "lamps.pptx"
    presentation.save(path)
    result = make_pipeline().run(path, document_id="lamps")
    pages = [{origin.page_index for origin in chunk.metadata.origins} for chunk in result.contents]
    # A blank slide has no chunk, and only a slide over 8,000 characters is cut, within itself.
    assert pages[:2] == [{0}, {1}] and len(pages) > 3 and all(page == {3} for page in pages[2:])
    assert result.contents[0].text == "No 1 lamp lamp lamp\n\nSay 1"
    assert result.contents[1].text.endswith("lamp\n\nSay 2")
    assert all(len(chunk.text) <= 8000 for chunk in result.contents)
    assert result.chunking.chunker == "chunking_page"
    assert asyncio.run(make_pipeline().run_async(path, document_id="lamps")) == result
    # A chunker you give is used for slides too.
    given = make_pipeline(chunker=RecursiveCharacterChunker()).run(path, document_id="lamps")
    assert {origin.page_index for origin in given.contents[0].metadata.origins} == {0, 1}


class Tagger:
    """A stand-in enricher: the same field for every text."""

    name = "enrichment_tagger"

    def enrich(self, texts):
        return [{"tag": "lamp"} for _ in texts]

    async def enrich_async(self, texts):
        return self.enrich(texts)


@pytest.mark.parametrize("name,content,options,chunker", [
    ("a.txt", "The lamp works.", {}, "chunking_recursive_character"),
    ("a.json", '{"lamp": "works"}', {}, "chunking_json"),
    ("a.json", '{"lamp": "works"}', {"chunker": CharacterChunker()}, "chunking_character"),
    ("a.json", '{"lamp": "works"}', {"chunker": False}, "chunking_pass_through"),
])
def test_each_result_after_reading_names_the_worker_that_made_it(tmp_path, name, content, options, chunker):
    path = tmp_path / name
    path.write_text(content)
    result = make_pipeline(enricher=Tagger(), **options).run(path)
    assert (result.sequence.sequencer, result.unification.unifier) == ("sequencing_content", "unification_content")
    assert (result.chunking.chunker, result.enrichment.enricher) == (chunker, "enrichment_tagger")
    assert asyncio.run(make_pipeline(enricher=Tagger(), **options).run_async(path)) == result


def test_a_chunking_stage_must_take_the_format(note):
    class Stage:
        def chunk(self, result, *, source_format=None):
            formats.append(source_format)
            return DocumentChunker().chunk(result)

        async def chunk_async(self, result, *, source_format=None):
            return self.chunk(result, source_format=source_format)

    class WithoutFormat:
        def chunk(self, result):
            return DocumentChunker().chunk(result)

        async def chunk_async(self, result):
            return self.chunk(result)

    formats = []
    make_pipeline(chunker=Stage()).run(note)
    asyncio.run(make_pipeline(chunker=Stage()).run_async(note))
    assert formats == ["txt", "txt"]
    with pytest.raises(TypeError, match="chunker must be"):
        make_pipeline(chunker=WithoutFormat())  # type: ignore[arg-type]


def test_a_configured_chunker_is_used_and_must_be_a_chunker(note):
    result = make_pipeline(chunker=DocumentChunker(CharacterChunker(5, 0))).run(note)
    assert result.chunking == DocumentChunker(CharacterChunker(5, 0)).chunk(result.unification)
    assert len(result.chunking.contents) > 1
    with pytest.raises(TypeError, match="DocumentChunker"):
        make_pipeline(chunker=object())  # type: ignore[arg-type]


class Reader:
    """Stand-in hiyal client for LLMChunker: no topic changes; records how it was called."""

    def __init__(self):
        self.calls = []

    def query(self, user_prompt):
        self.calls.append("query")
        return SimpleNamespace(text="[]", status="completed", messages=[])

    async def query_async(self, user_prompt):
        self.calls.append("query_async")
        return SimpleNamespace(text="[]", status="completed", messages=[])


def test_run_async_awaits_a_chunker_that_awaits_a_model_and_threads_the_others(note):
    reader = Reader()
    llm = make_pipeline(chunker=DocumentChunker(LLMChunker(llm=reader)))
    assert asyncio.run(llm.run_async(note, document_id="n")) == llm.run(note, document_id="n")
    assert reader.calls == ["query_async", "query"]

    threads = []

    class ThreadRecordingChunker(RecursiveCharacterChunker):
        def chunk(self, result):
            threads.append(threading.get_ident())
            return super().chunk(result)

    async def main():
        await make_pipeline(chunker=DocumentChunker(ThreadRecordingChunker())).run_async(note)
        return threading.get_ident()

    loop_thread = asyncio.run(main())
    assert len(threads) == 1 and threads[0] != loop_thread


@pytest.mark.usefixtures("hiyal")
def test_the_chunks_are_enriched_when_an_enricher_is_given(note):
    enricher = DocumentEnricher(LLMEnricher(fields=("keywords",), llm=Model(answers(keywords=["hello"]))))
    result = make_pipeline(enricher=enricher).run(note, document_id="note")
    assert result.enrichment == enricher.enrich(result.chunking)
    assert [chunk.metadata.enrichment for chunk in result.contents] == [{"keywords": ["hello"]}]
    assert result.contents == result.enrichment.add_to(result.chunking.contents)
    # The chunking result stays chunking's own: without the enrichment.
    assert all(chunk.metadata.enrichment == {} for chunk in result.chunking.contents)


def test_without_an_enricher_the_contents_are_the_chunks(note):
    result = make_pipeline().run(note, document_id="note")
    assert result.enrichment is None and result.contents == result.chunking.contents != ()
    assert asyncio.run(make_pipeline().run_async(note, document_id="note")).contents == result.contents


@pytest.mark.usefixtures("hiyal")
def test_run_async_awaits_the_enricher(note):
    model = AsyncModel(answers(keywords=["hello"]))
    pipeline = make_pipeline(enricher=DocumentEnricher(LLMEnricher(fields=("keywords",), llm=model)))
    result = asyncio.run(pipeline.run_async(note))
    assert [chunk.metadata.enrichment for chunk in result.contents] == [{"keywords": ["hello"]}]
    assert len(model.requests) == 1  # through query_async: query raises


@pytest.mark.usefixtures("hiyal")
def test_an_enricher_given_alone_is_wrapped(note):
    worker = LLMEnricher(fields=("keywords",), llm=Model(answers(keywords=["hello"])))
    alone = make_pipeline(enricher=worker).run(note, document_id="note")
    assert alone.enrichment == make_pipeline(enricher=DocumentEnricher(worker)).run(note, document_id="note").enrichment
    with pytest.raises(TypeError, match="DocumentEnricher"):
        make_pipeline(enricher=object())  # type: ignore[arg-type]
