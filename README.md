<p align="center">
  <img src="https://raw.githubusercontent.com/okanyenigun/raggae/master/docs/assets/logo.png" alt="raggae logo" width="240">
</p>

# raggae

A modular Python SDK for building retrieval-augmented generation (RAG) pipelines.
Today it covers document ingestion: it turns files into clean, ordered chunks that are
ready to embed. Storage and retrieval come next.

It reads PDF, Word, PowerPoint, Excel, CSV, HTML, Markdown, JSON, plain text and images.

## Install

Python 3.13 or newer. Add the extras for the formats you use:

```bash
pip install "raggae[text-pdf,text-office,text-html,text-markdown]"
```

## Quick start

```python
from raggae.documents import DocumentPipeline

result = DocumentPipeline().run("report.pdf")
for chunk in result.contents:
    print(chunk.text)      # what you embed
    print(chunk.metadata)  # pages, sources, pictures and tables
```

This calls no model. To have an LLM describe pictures and tables, and add search
metadata, install `raggae[llm-hiyal]` and set your provider's API key:

```python
from raggae.documents import ContentUnifier, DocumentPipeline, LLMCaptioner, LLMEnricher

model = {"provider": "openai", "model": "gpt-5-mini"}
pipeline = DocumentPipeline(
    unifier=ContentUnifier(LLMCaptioner(**model)),
    enricher=LLMEnricher(fields=("keywords", "summary"), **model),
)
result = pipeline.run("report.pdf")
```

## Stages

| Stage | What it does | Class |
|---|---|---|
| Validation | Checks that a file is safe and readable | `DocumentInspector` |
| Normalization | Makes a clean copy; the original is never changed | `DocumentNormalizer` |
| Layout analysis | Finds text, tables and pictures, and their reading order | `DocumentLayoutAnalyzer` |
| Text reading | Reads the text, with OCR if you add it | `DocumentTextReader` |
| Image extraction | Extracts pictures and drawn charts | `DocumentImageExtractor` |
| Table extraction | Extracts tables as grids of cells | `DocumentTableExtractor` |
| Sequencing | Puts everything back in reading order | `ContentSequencer` |
| Unification | Gives text, pictures and tables one schema | `ContentUnifier` |
| Chunking | Cuts the document into chunks | `DocumentChunker` |
| Enrichment | Adds metadata for search, by an LLM | `DocumentEnricher` |

Each stage also works on its own, can be replaced in the pipeline, and reports what it
did (`result.validation`, `result.layout`, …). Every class has an async version of its
methods, such as `run_async`.

## Optional extras

- **Formats:** `text-pdf`, `text-office`, `text-html`, `text-markdown`, `text-pandas`
- **LLM features:** `llm-hiyal`
- **OCR and scans:** `text-tesseract`, `text-paddle`, `table-ocr`, `layout-paddle`, `layout-docling`
- **Other readers:** `text-docling`, `text-markitdown`, `text-unstructured`, `text-pymupdf`, `text-pymupdf4llm`
- **Chunking:** `chunk-tiktoken`, `chunk-huggingface`, `embed-openai`, `embed-sentence-transformers`

The two PyMuPDF extras are licensed under AGPL-3.0 or a commercial Artifex licence. The
full list is in [pyproject.toml](https://github.com/okanyenigun/raggae/blob/master/pyproject.toml).
