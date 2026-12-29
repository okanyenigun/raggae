"""Without region IDs a text reader reads the text-like regions; tables and pictures are left to their extractors."""

import pytest

from raggae.documents.layout_analysis.models import (
    LayoutAnalysisResult, LayoutRegion, LayoutSurface, PdfPageLocation,
)
from raggae.documents.text_reader.utils.sources import TEXT_KINDS, select_text_regions

KINDS = ("text", "heading", "caption", "table", "image", "unknown")
LAYOUT = LayoutAnalysisResult(
    outcome="success",
    surfaces=(LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=300, height=400),),
    regions=tuple(
        LayoutRegion(id=kind, surface_id="page-1", kind=kind, bbox=(10, 10 + 40 * index, 200, 40 + 40 * index))
        for index, kind in enumerate(KINDS)
    ),
)


def test_without_ids_only_text_like_regions_are_selected():
    assert [region.id for region in select_text_regions(LAYOUT, None)] == ["text", "heading", "caption", "unknown"]
    assert TEXT_KINDS == {"text", "heading", "caption", "unknown"}


def test_explicit_ids_are_honoured_whatever_their_kind():
    assert [region.id for region in select_text_regions(LAYOUT, ["table", "image"])] == ["table", "image"]
    assert select_text_regions(LAYOUT, []) == ()


def test_without_a_layout_there_is_no_selection():
    assert select_text_regions(None, None) is None
    with pytest.raises(ValueError, match="require a layout"):
        select_text_regions(None, ["text"])
