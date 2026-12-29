"""Plain positional order: top to bottom, then left to right, nothing else."""

from itertools import permutations

import pytest

from raggae.documents.layout_analysis import (
    DocxBodyLocation, DocxElementLocation, LayoutAnalysisResult, LayoutFinding, LayoutRegion,
    LayoutSurface, PdfPageLocation, PlainReadingOrderResolver, ReadingOrderResolver, ReadingOrderResult,
)


def page(*boxes, findings=()):
    return LayoutAnalysisResult(
        outcome="partial" if findings else "success",
        surfaces=(LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=600, height=800),),
        regions=tuple(LayoutRegion(id=name, surface_id="page-1", kind="text", bbox=box) for name, box in boxes),
        findings=findings,
    )


def pairs(result):
    return [(edge.before_region_id, edge.after_region_id) for edge in result.edges]


TITLE, FOOTER = ("title", (20, 10, 580, 30)), ("footer", (20, 730, 580, 750))
COLUMNS = (("a", (40, 60, 260, 100)), ("b", (40, 250, 260, 290)), ("c", (330, 60, 550, 100)), ("d", (330, 250, 550, 290)))


@pytest.mark.parametrize("direction,expected", [
    ("ltr", [("title", "a"), ("a", "c"), ("c", "b"), ("b", "d"), ("d", "footer")]),
    ("rtl", [("title", "c"), ("c", "a"), ("a", "d"), ("d", "b"), ("b", "footer")]),
])
def test_reads_line_by_line_across_columns(direction, expected):
    for order in permutations((TITLE, *COLUMNS, FOOTER)):
        resolver = PlainReadingOrderResolver(direction=direction)
        assert resolver.direction == direction
        result = resolver.resolve_order(page(*order))
        assert result.outcome == "success" and not result.unresolved_region_ids
        assert pairs(result) == expected
        assert {edge.basis for edge in result.edges} == {"position"}


def test_regions_sharing_a_top_left_corner_stay_unresolved():
    result = PlainReadingOrderResolver().resolve_order(page(
        TITLE, ("image", (40, 100, 400, 300)), ("overlay", (40, 100, 280, 180)), FOOTER,
    ))
    assert result.outcome == "partial"
    assert set(result.unresolved_region_ids) == {"image", "overlay"}
    assert set(pairs(result)) == {("title", "image"), ("title", "overlay"), ("image", "footer"), ("overlay", "footer")}
    assert result.findings[0].code == "layout.order.unresolved"


def test_pages_follow_map_order_and_blank_pages_are_skipped():
    surfaces = tuple(LayoutSurface(id_=f"p{n}", location=PdfPageLocation(page_number=n), width=600, height=800) for n in (1, 2, 3))
    regions = (
        LayoutRegion(id="z", surface_id="p1", kind="text", bbox=(10, 10, 100, 30)),
        LayoutRegion(id="a", surface_id="p3", kind="text", bbox=(10, 10, 100, 30)),
    )
    result = PlainReadingOrderResolver().resolve_order(LayoutAnalysisResult(outcome="success", surfaces=surfaces, regions=regions))
    assert [(edge.before_region_id, edge.after_region_id, edge.basis) for edge in result.edges] == [("z", "a", "page_order")]


def test_regions_without_page_rectangles_stay_unordered():
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=(
            LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=600, height=800),
            LayoutSurface(id_="body", kind="flow", location=DocxBodyLocation(part="word/document.xml")),
        ),
        regions=(
            LayoutRegion(id="boxed", surface_id="page-1", kind="text", bbox=(10, 10, 100, 30)),
            LayoutRegion(id="flowing", surface_id="body", kind="text", location=DocxElementLocation(part="word/document.xml", child_indexes=(0,))),
        ),
    )
    result = PlainReadingOrderResolver().resolve_order(layout)
    assert result.outcome == "partial" and result.unresolved_region_ids == ("flowing",)
    assert result.findings[-1].code == "layout.order.no_geometry"


def test_maps_without_page_geometry_are_not_applicable():
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=(LayoutSurface(id_="body", kind="flow", location=DocxBodyLocation(part="word/document.xml")),),
        regions=(LayoutRegion(id="a", surface_id="body", kind="text", location=DocxElementLocation(part="word/document.xml", child_indexes=(0,))),),
    )
    result = PlainReadingOrderResolver().resolve_order(layout)
    assert result.outcome == "not_applicable" and result.findings[-1].code == "layout.order.no_geometry"


def test_discovery_gaps_make_the_order_partial():
    gap = LayoutFinding(code="layout.pdf.image_content_unanalyzed", message="Pixels remain unanalyzed.")
    result = PlainReadingOrderResolver().resolve_order(page(("a", (20, 20, 580, 750)), findings=(gap,)))
    assert result.outcome == "partial" and result.findings == (gap,)


@pytest.mark.parametrize("outcome", ["failed", "not_applicable"])
def test_unusable_analysis_stays_unusable(outcome):
    finding = LayoutFinding(code="layout.pdf.unavailable", message="No map available.")
    result = PlainReadingOrderResolver().resolve_order(LayoutAnalysisResult(outcome=outcome, findings=(finding,)))
    assert result.outcome == outcome and result.edges == ()


def test_protocol_name_and_serialization():
    resolver = PlainReadingOrderResolver()
    assert isinstance(resolver, ReadingOrderResolver)
    assert resolver.name == "layout_analysis_plain_reading_order"
    result = resolver.resolve_order(page(TITLE, *COLUMNS, FOOTER))
    assert ReadingOrderResult.model_validate_json(result.model_dump_json()) == result


def test_bad_inputs_are_caller_errors():
    with pytest.raises(TypeError, match="LayoutAnalysisResult"):
        PlainReadingOrderResolver().resolve_order(object())
    with pytest.raises(ValueError, match="direction"):
        PlainReadingOrderResolver(direction="up")
