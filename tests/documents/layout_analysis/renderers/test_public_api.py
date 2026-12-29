"""The renderers live in layout_analysis.renderers and are exported from layout_analysis and raggae.documents."""

import subprocess
import sys

import pytest


@pytest.mark.parametrize(
    "first_import",
    [
        "raggae.documents",
        "raggae.documents.layout_analysis.renderers",
        "raggae.documents.layout_analysis",
        "raggae.documents.normalization",
        "raggae.documents.validation",
    ],
)
def test_document_export_supports_component_import_orders(first_import):
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
import importlib
import sys

importlib.import_module({first_import!r})
from raggae.documents import DocumentRegionRenderer
from raggae.documents.layout_analysis import DocumentRegionRenderer as layout_renderer

assert DocumentRegionRenderer is layout_renderer
assert not any(name in sys.modules for name in (
    'pypdfium2', 'IPython', 'paddleocr', 'paddle', 'torch', 'transformers',
))
""",
        ],
        check=True,
    )


@pytest.mark.parametrize("name", [
    "DocumentRegionRenderer", "DocumentReadingOrderRenderer", "DocxRegionRenderer", "HtmlRegionRenderer",
    "PptxRegionRenderer", "XlsxRegionRenderer",
])
def test_renderers_live_in_layout_analysis_and_are_exported_from_it(name):
    from raggae import documents
    from raggae.documents import layout_analysis
    from raggae.documents.layout_analysis import renderers

    renderer = getattr(renderers, name)
    assert renderer.__module__.startswith("raggae.documents.layout_analysis.renderers.")
    assert getattr(layout_analysis, name) is renderer and name in layout_analysis.__all__
    assert getattr(documents, name) is renderer and name in documents.__all__
