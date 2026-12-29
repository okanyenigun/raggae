"""Show a layout analysis result: region boxes on pages and slides, reading order, or Word, HTML and Excel regions as HTML."""

from .docx_renderer import DocxRegionRenderer
from .html_renderer import HtmlRegionRenderer
from .pptx_renderer import PptxRegionRenderer
from .reading_order_renderer import DocumentReadingOrderRenderer
from .region_renderer import DocumentRegionRenderer
from .xlsx_renderer import XlsxRegionRenderer

__all__ = [
    "DocumentReadingOrderRenderer",
    "DocumentRegionRenderer",
    "DocxRegionRenderer",
    "HtmlRegionRenderer",
    "PptxRegionRenderer",
    "XlsxRegionRenderer",
]
