"""Independent layout workers and their shared document-map schema."""

from .region_discovery.base import RegionAnalyzer
from .models import (
    BoundingBox,
    DocxBodyLocation,
    DocxElementLocation,
    LayoutAnalysisResult,
    LayoutFinding,
    LayoutOutcome,
    LayoutRegion,
    LayoutSurface,
    PdfPageLocation,
    PptxSlideLocation,
    PptxShapeLocation,
    RegionKind,
    XlsxSheetLocation,
    XlsxRangeLocation,
    XlsxDrawingLocation,
    HtmlDocumentLocation,
    HtmlElementLocation,
    MarkdownDocumentLocation,
    MarkdownLinesLocation,
    ImageFrameLocation,
)
from .region_discovery.pdf import NativePdfLayoutAnalyzer
from .region_discovery.docx import DocxLayoutAnalyzer
from .region_discovery.pptx import PptxLayoutAnalyzer
from .region_discovery.xlsx import XlsxLayoutAnalyzer
from .region_discovery.html import HtmlLayoutAnalyzer
from .region_discovery.markdown import MarkdownLayoutAnalyzer
from .map_analysis.reading_order import (
    GeometricReadingOrderResolver,
    NativeReadingOrderResolver,
    PairwiseReadingOrderResolver,
    PlainReadingOrderResolver,
    LearnedReadingOrderResolver,
    ReadingOrderService,
    LayoutReaderService,
    ReadingOrderEdge,
    ReadingOrderResolver,
    ReadingOrderResult,
)
from .map_analysis.repeated_margin import (
    PdfRepeatedMarginDetector,
    RepeatedMarginDetector,
    RepeatedMarginGroup,
    RepeatedMarginResult,
)
from .map_analysis.relationships import (
    RegionRelationshipDetector,
    RegionRelationship,
    RegionRelationshipResult,
    RuleBasedRegionRelationshipDetector,
)
from .region_discovery.visual import (
    VisualLayoutAnalyzer,
    LayoutDetection,
    LayoutDetectionService,
    PaddleLayoutService,
    DoclingLayoutService,
)

from .region_discovery.pdf.policy import PdfLayoutPolicy
from .region_discovery.docx.policy import DocxLayoutPolicy
from .region_discovery.pptx.policy import PptxLayoutPolicy
from .region_discovery.xlsx.policy import XlsxLayoutPolicy
from .region_discovery.html.policy import HtmlLayoutPolicy
from .region_discovery.markdown.policy import MarkdownLayoutPolicy
from .region_discovery.visual.policy import VisualLayoutPolicy
from .map_analysis.reading_order.policy import (
    LearnedReadingOrderPolicy,
    PairwiseReadingOrderPolicy,
    ReadingOrderPolicy,
)
from .map_analysis.repeated_margin.policy import RepeatedMarginPolicy
from .map_analysis.relationships.policy import RegionRelationshipPolicy
from .coordinators import DocumentLayout, DocumentLayoutAnalyzer
from .report import DocumentLayoutReport
from .renderers import (
    DocumentReadingOrderRenderer,
    DocumentRegionRenderer,
    DocxRegionRenderer,
    HtmlRegionRenderer,
    PptxRegionRenderer,
    XlsxRegionRenderer,
)

__all__ = [
    "DocumentLayout",
    "DocumentLayoutAnalyzer",
    "DocumentLayoutReport",
    "BoundingBox",
    "LayoutAnalysisResult",
    "RegionAnalyzer",
    "LayoutFinding",
    "LayoutOutcome",
    "LayoutRegion",
    "LayoutSurface",
    "PdfPageLocation",
    "NativePdfLayoutAnalyzer",
    "RegionKind",
    "GeometricReadingOrderResolver",
    "NativeReadingOrderResolver",
    "PairwiseReadingOrderResolver",
    "PlainReadingOrderResolver",
    "LearnedReadingOrderResolver",
    "ReadingOrderService",
    "LayoutReaderService",
    "ReadingOrderEdge",
    "ReadingOrderResolver",
    "ReadingOrderResult",
    "DocxLayoutAnalyzer",
    "DocxBodyLocation",
    "DocxElementLocation",
    "PptxLayoutAnalyzer",
    "PptxSlideLocation",
    "PptxShapeLocation",
    "XlsxLayoutAnalyzer",
    "XlsxSheetLocation",
    "XlsxRangeLocation",
    "XlsxDrawingLocation",
    "HtmlLayoutAnalyzer",
    "HtmlDocumentLocation",
    "HtmlElementLocation",
    "MarkdownLayoutAnalyzer",
    "MarkdownDocumentLocation",
    "MarkdownLinesLocation",
    "PdfRepeatedMarginDetector",
    "RepeatedMarginDetector",
    "RepeatedMarginGroup",
    "RepeatedMarginResult",
    "RegionRelationshipDetector",
    "RegionRelationship",
    "RegionRelationshipResult",
    "RuleBasedRegionRelationshipDetector",
    "VisualLayoutAnalyzer",
    "LayoutDetection",
    "LayoutDetectionService",
    "PaddleLayoutService",
    "DoclingLayoutService",
    "ImageFrameLocation",
    "PdfLayoutPolicy",
    "DocxLayoutPolicy",
    "PptxLayoutPolicy",
    "XlsxLayoutPolicy",
    "HtmlLayoutPolicy",
    "MarkdownLayoutPolicy",
    "VisualLayoutPolicy",
    "ReadingOrderPolicy",
    "PairwiseReadingOrderPolicy",
    "LearnedReadingOrderPolicy",
    "RepeatedMarginPolicy",
    "RegionRelationshipPolicy",
    "DocumentRegionRenderer",
    "DocumentReadingOrderRenderer",
    "DocxRegionRenderer",
    "HtmlRegionRenderer",
    "PptxRegionRenderer",
    "XlsxRegionRenderer",
]
