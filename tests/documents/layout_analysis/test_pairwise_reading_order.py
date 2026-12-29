"""Pairwise precedence: decide every pair, keep only the links others don't imply."""

from itertools import permutations

import pytest

from raggae.documents.layout_analysis import (
    DocxBodyLocation, DocxElementLocation, LayoutAnalysisResult, LayoutFinding, LayoutRegion,
    LayoutSurface, PairwiseReadingOrderPolicy, PairwiseReadingOrderResolver, PdfPageLocation,
    ReadingOrderResolver, ReadingOrderResult,
)


def page(*boxes, findings=(), width=600, height=800):
    return LayoutAnalysisResult(
        outcome="partial" if findings else "success",
        surfaces=(LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=width, height=height),),
        regions=tuple(LayoutRegion(id=name, surface_id="page-1", kind="text", bbox=box) for name, box in boxes),
        findings=findings,
    )


def links(result):
    return [(edge.before_region_id, edge.after_region_id, edge.basis) for edge in result.edges]


def pairs(result):
    return [(edge.before_region_id, edge.after_region_id) for edge in result.edges]


TITLE, FOOTER = ("title", (20, 10, 580, 30)), ("footer", (20, 730, 580, 750))
COLUMNS = (("a", (40, 60, 260, 100)), ("b", (40, 250, 260, 290)), ("c", (330, 60, 550, 100)), ("d", (330, 250, 550, 290)))


def test_single_column_keeps_only_links_not_implied_by_others():
    boxes = [("a", (40, 20, 550, 50)), ("b", (40, 120, 550, 180)), ("c", (40, 230, 550, 280))]
    for order in permutations(boxes):
        result = PairwiseReadingOrderResolver().resolve_order(page(*order))
        assert result.outcome == "success" and not result.unresolved_region_ids
        assert links(result) == [("a", "b", "above"), ("b", "c", "above")]


@pytest.mark.parametrize("direction,expected", [
    ("ltr", [("title", "a"), ("a", "b"), ("b", "c"), ("c", "d"), ("d", "footer")]),
    ("rtl", [("title", "c"), ("c", "d"), ("d", "a"), ("a", "b"), ("b", "footer")]),
])
def test_columns_are_read_one_after_the_other(direction, expected):
    result = PairwiseReadingOrderResolver(direction=direction).resolve_order(page(TITLE, *COLUMNS, FOOTER))
    assert result.outcome == "success"
    assert pairs(result) == expected
    assert [edge.basis for edge in result.edges] == ["above", "above", "beside", "above", "above"]


def test_spanning_region_between_columns_separates_the_sections():
    result = PairwiseReadingOrderResolver().resolve_order(page(
        ("left_top", (40, 40, 260, 100)), ("right_top", (330, 40, 550, 100)),
        ("table", (20, 200, 580, 350)),
        ("left_bottom", (40, 450, 260, 510)), ("right_bottom", (330, 450, 550, 510)),
    ))
    assert links(result) == [
        ("left_top", "right_top", "beside"), ("right_top", "table", "above"),
        ("table", "left_bottom", "above"), ("left_bottom", "right_bottom", "beside"),
    ]


def test_pinwheel_that_whitespace_cuts_cannot_split_is_fully_ordered():
    result = PairwiseReadingOrderResolver().resolve_order(page(
        ("title", (50, 47, 143, 63)),
        ("A", (50, 102, 287, 151)), ("B", (370, 102, 448, 333)),
        ("C", (260, 362, 425, 411)), ("D", (50, 172, 123, 403)),
    ))
    assert result.outcome == "success" and not result.unresolved_region_ids
    assert links(result) == [
        ("title", "A", "above"), ("A", "D", "above"), ("D", "B", "beside"), ("B", "C", "above"),
    ]


def test_overlapping_regions_stay_unresolved_between_known_neighbours():
    result = PairwiseReadingOrderResolver().resolve_order(page(
        TITLE, ("image", (40, 100, 400, 300)), ("overlay", (60, 150, 280, 180)), FOOTER,
    ))
    assert result.outcome == "partial"
    assert set(result.unresolved_region_ids) == {"image", "overlay"}
    assert set(pairs(result)) == {("title", "image"), ("title", "overlay"), ("image", "footer"), ("overlay", "footer")}
    assert result.findings[0].code == "layout.order.unresolved"


def test_rules_that_contradict_in_a_cycle_leave_an_acyclic_result():
    # Found by random search: these boxes make the two rules contradict in a cycle.
    boxes = [(12, 75, 40, 78), (45, 8, 88, 23), (2, 21, 35, 44), (20, 88, 26, 101), (81, 88, 99, 108), (38, 26, 72, 33), (30, 42, 48, 45)]
    result = PairwiseReadingOrderResolver().resolve_order(
        page(*((f"c{index}", box) for index, box in enumerate(boxes)), width=120, height=120)
    )
    assert result.outcome == "partial"  # ReadingOrderResult itself rejects a cycle
    assert set(result.unresolved_region_ids) == {"c0", "c1", "c2", "c3", "c5", "c6"}
    assert {first for first, second in pairs(result) if second == "c4"} == {"c0", "c1", "c3", "c5", "c6"}


def test_pages_link_last_to_first_and_blank_pages_are_skipped():
    surfaces = tuple(LayoutSurface(id_=f"p{n}", location=PdfPageLocation(page_number=n), width=600, height=800) for n in (1, 2, 3))
    regions = (
        LayoutRegion(id="first", surface_id="p1", kind="text", bbox=(10, 10, 100, 30)),
        LayoutRegion(id="last", surface_id="p1", kind="text", bbox=(10, 700, 100, 730)),
        LayoutRegion(id="next", surface_id="p3", kind="text", bbox=(10, 10, 100, 30)),
    )
    result = PairwiseReadingOrderResolver().resolve_order(LayoutAnalysisResult(outcome="success", surfaces=surfaces, regions=regions))
    assert links(result) == [("first", "last", "above"), ("last", "next", "page_order")]


def test_pages_over_the_region_limit_stay_unresolved():
    result = PairwiseReadingOrderResolver(policy=PairwiseReadingOrderPolicy(max_regions_per_surface=2)).resolve_order(
        page(*COLUMNS[:3])
    )
    assert result.outcome == "partial" and result.edges == ()
    assert set(result.unresolved_region_ids) == {"a", "b", "c"}
    assert [(finding.code, finding.surface_id) for finding in result.findings] == [("layout.order.region_limit", "page-1")]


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
    result = PairwiseReadingOrderResolver().resolve_order(layout)
    assert result.outcome == "partial" and result.unresolved_region_ids == ("flowing",)
    assert result.findings[-1].code == "layout.order.no_geometry"


def test_maps_without_page_geometry_are_not_applicable():
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=(LayoutSurface(id_="body", kind="flow", location=DocxBodyLocation(part="word/document.xml")),),
        regions=(LayoutRegion(id="a", surface_id="body", kind="text", location=DocxElementLocation(part="word/document.xml", child_indexes=(0,))),),
    )
    result = PairwiseReadingOrderResolver().resolve_order(layout)
    assert result.outcome == "not_applicable" and result.findings[-1].code == "layout.order.no_geometry"


def test_discovery_gaps_make_the_order_partial():
    gap = LayoutFinding(code="layout.pdf.image_content_unanalyzed", message="Pixels remain unanalyzed.")
    result = PairwiseReadingOrderResolver().resolve_order(page(("a", (20, 20, 580, 750)), findings=(gap,)))
    assert result.outcome == "partial" and result.findings == (gap,)


@pytest.mark.parametrize("outcome", ["failed", "not_applicable"])
def test_unusable_analysis_stays_unusable(outcome):
    finding = LayoutFinding(code="layout.pdf.unavailable", message="No map available.")
    result = PairwiseReadingOrderResolver().resolve_order(LayoutAnalysisResult(outcome=outcome, findings=(finding,)))
    assert result.outcome == outcome and result.edges == ()


def test_protocol_name_and_serialization():
    resolver = PairwiseReadingOrderResolver()
    assert isinstance(resolver, ReadingOrderResolver)
    assert resolver.name == "layout_analysis_pairwise_reading_order"
    result = resolver.resolve_order(page(TITLE, *COLUMNS, FOOTER))
    assert ReadingOrderResult.model_validate_json(result.model_dump_json()) == result


def test_bad_inputs_are_caller_errors():
    with pytest.raises(TypeError, match="LayoutAnalysisResult"):
        PairwiseReadingOrderResolver().resolve_order(object())
    with pytest.raises(ValueError, match="direction"):
        PairwiseReadingOrderResolver(direction="up")


def ordered(*boxes, policy=None):
    """Resolve one page; each box is (id, bbox, native_order)."""
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=(LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=600, height=800),),
        regions=tuple(
            LayoutRegion(id=name, surface_id="page-1", kind="text", bbox=box, native_order=order)
            for name, box, order in boxes
        ),
    )
    return PairwiseReadingOrderResolver(policy=policy).resolve_order(layout)


IMAGE, OVERLAY, BADGE = (40, 100, 400, 300), (60, 150, 280, 180), (100, 160, 300, 260)


def test_native_order_orders_pairs_the_rules_leave_open():
    result = ordered(("title", TITLE[1], 0), ("image", IMAGE, 2), ("overlay", OVERLAY, 1), ("footer", FOOTER[1], 3))
    assert result.outcome == "success" and not result.unresolved_region_ids
    assert links(result) == [
        ("title", "overlay", "above"), ("overlay", "image", "native_order"), ("image", "footer", "above"),
    ]


def test_regions_without_native_order_stay_unresolved():
    result = ordered(
        ("title", TITLE[1], 0), ("image", IMAGE, 1), ("overlay", OVERLAY, 2), ("badge", BADGE, None), ("footer", FOOTER[1], 3),
    )
    # image and overlay are ordered against each other, but none of the three against
    # badge, so all three stay unresolved: unknown against at least one region.
    assert result.outcome == "partial"
    assert set(result.unresolved_region_ids) == {"image", "overlay", "badge"}
    assert set(links(result)) == {
        ("title", "image", "above"), ("image", "overlay", "native_order"), ("overlay", "footer", "above"),
        ("title", "badge", "above"), ("badge", "footer", "above"),
    }


def test_native_order_never_contradicts_the_rules():
    # The rules put "upper" before "lower"; "cover" overlaps both. native_order says
    # lower(0) < cover(1) < upper(2): only cover -> upper agrees with one overall order.
    result = ordered(
        ("upper", (40, 40, 300, 100), 2), ("lower", (40, 200, 300, 260), 0), ("cover", (100, 50, 250, 250), 1),
    )
    assert result.outcome == "success"
    assert links(result) == [("cover", "upper", "native_order"), ("upper", "lower", "above")]


def test_pairwise_tiebreak_can_be_switched_off():
    result = ordered(
        ("title", TITLE[1], 0), ("image", IMAGE, 2), ("overlay", OVERLAY, 1), ("footer", FOOTER[1], 3),
        policy=PairwiseReadingOrderPolicy(native_order_tiebreak=False),
    )
    assert result.outcome == "partial"
    assert set(result.unresolved_region_ids) == {"image", "overlay"}
    assert all(edge.basis != "native_order" for edge in result.edges)
