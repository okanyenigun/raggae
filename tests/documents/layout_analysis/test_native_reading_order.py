"""Order flows by native_order and sheets by cell position, without inventing order."""

import pytest

from raggae.documents.layout_analysis import (
    DocxBodyLocation, DocxElementLocation, HtmlDocumentLocation, HtmlElementLocation,
    LayoutAnalysisResult, LayoutFinding, LayoutRegion, LayoutSurface, NativeReadingOrderResolver,
    PdfPageLocation, ReadingOrderEdge, ReadingOrderResolver, ReadingOrderResult,
    XlsxDrawingLocation, XlsxRangeLocation, XlsxSheetLocation,
)


def flow(*orders, format_="docx", outcome="success", findings=()):
    """One flow surface; region r<n> sits at child index n-1 with the given native_order."""
    if format_ == "docx":
        surface = LayoutSurface(id_="body", kind="flow", location=DocxBodyLocation(part="word/document.xml"))
    else:
        surface = LayoutSurface(id_="html", kind="flow", location=HtmlDocumentLocation(element="document"))

    def locate(index):
        if format_ == "docx":
            return DocxElementLocation(part="word/document.xml", child_indexes=(index,))
        return HtmlElementLocation(child_indexes=(index,), tag="p")

    regions = tuple(
        LayoutRegion(id=f"r{index + 1}", surface_id=surface.id_, kind="text", location=locate(index), native_order=order)
        for index, order in enumerate(orders)
    )
    return LayoutAnalysisResult(outcome=outcome, surfaces=(surface,), regions=regions, findings=findings)


def workbook(**sheets):
    """One sheet per keyword. A region is (id, cell_range) or (id, "drawing", anchor_cell)."""
    surfaces, regions = [], []
    for number, (name, specs) in enumerate(sheets.items(), start=1):
        surface_id = f"sheet-{number}"
        surfaces.append(LayoutSurface(
            id_=surface_id, kind="sheet", location=XlsxSheetLocation(sheet_number=number, sheet_name=name),
        ))
        for drawing_index, spec in enumerate(specs):
            if len(spec) == 3:
                identifier, _, anchor = spec
                location = XlsxDrawingLocation(
                    sheet_name=name, drawing_kind="image", drawing_index=drawing_index, anchor_cell=anchor,
                )
                kind = "image"
            else:
                identifier, cell_range = spec
                location = XlsxRangeLocation(sheet_name=name, cell_range=cell_range)
                kind = "unknown"
            regions.append(LayoutRegion(id=identifier, surface_id=surface_id, kind=kind, location=location))
    return LayoutAnalysisResult(outcome="success", surfaces=tuple(surfaces), regions=tuple(regions))


def pairs(result):
    return [(edge.before_region_id, edge.after_region_id) for edge in result.edges]


@pytest.mark.parametrize("format_", ["docx", "html"])
def test_flow_follows_native_order_not_map_order(format_):
    result = NativeReadingOrderResolver().resolve_order(flow(2, 0, 1, format_=format_))
    assert result.outcome == "success"
    assert pairs(result) == [("r2", "r3"), ("r3", "r1")]
    assert {edge.basis for edge in result.edges} == {"native_order"}
    assert result.unresolved_region_ids == () and result.findings == ()


def test_region_without_native_order_stays_unordered():
    result = NativeReadingOrderResolver().resolve_order(flow(0, None, 1))
    assert result.outcome == "partial"
    assert pairs(result) == [("r1", "r3")]
    assert result.unresolved_region_ids == ("r2",)
    assert [(finding.code, finding.surface_id) for finding in result.findings] == [("layout.order.unresolved", "body")]


def test_shared_native_order_is_an_unresolved_group():
    result = NativeReadingOrderResolver().resolve_order(flow(0, 1, 1, 2))
    assert result.outcome == "partial"
    assert set(pairs(result)) == {("r1", "r2"), ("r1", "r3"), ("r2", "r4"), ("r3", "r4")}
    assert set(result.unresolved_region_ids) == {"r2", "r3"}
    assert result.findings[0].code == "layout.order.unresolved"


def test_two_adjacent_unresolved_groups_are_not_linked_all_to_all():
    result = NativeReadingOrderResolver().resolve_order(flow(0, 0, 1, 1))
    assert result.outcome == "partial" and result.edges == ()
    assert set(result.unresolved_region_ids) == {"r1", "r2", "r3", "r4"}


def test_sheet_orders_by_row_then_column_and_links_sheets_in_workbook_order():
    document = workbook(
        Prices=[("sales", "A10:B12"), ("note", "E2"), ("prices", "A1:B3"), ("picture", "drawing", "G10")],
        Stock=[("stock", "A1:B3")],
    )
    result = NativeReadingOrderResolver().resolve_order(document)
    assert result.outcome == "success"
    assert pairs(result) == [("prices", "note"), ("note", "sales"), ("sales", "picture"), ("picture", "stock")]
    assert [edge.basis for edge in result.edges] == ["cell_position"] * 3 + ["page_order"]


def test_columns_compare_as_numbers_not_letters():
    result = NativeReadingOrderResolver().resolve_order(workbook(Sheet=[("aa", "AA1"), ("z", "Z1"), ("b", "B1")]))
    assert pairs(result) == [("b", "z"), ("z", "aa")]


def test_direction_reverses_sheet_columns_but_not_native_order():
    resolver = NativeReadingOrderResolver()
    sheet = workbook(Sheet=[("a1", "A1"), ("c1", "C1"), ("b2", "B2")])
    assert pairs(resolver.resolve_order(sheet)) == [("a1", "c1"), ("c1", "b2")]
    right_to_left = NativeReadingOrderResolver(direction="rtl")
    assert (resolver.direction, right_to_left.direction) == ("ltr", "rtl")
    assert pairs(right_to_left.resolve_order(sheet)) == [("c1", "a1"), ("a1", "b2")]
    document = flow(1, 0)
    assert right_to_left.resolve_order(document) == resolver.resolve_order(document)


def test_drawing_without_anchor_cell_stays_unordered():
    result = NativeReadingOrderResolver().resolve_order(
        workbook(Sheet=[("table", "A1:B3"), ("picture", "drawing", None), ("note", "D5")])
    )
    assert result.outcome == "partial"
    assert pairs(result) == [("table", "note")]
    assert result.unresolved_region_ids == ("picture",)


def test_blank_sheets_are_skipped_in_page_order():
    result = NativeReadingOrderResolver().resolve_order(
        workbook(First=[("first", "A1")], Blank=[], Third=[("third", "A1")])
    )
    assert pairs(result) == [("first", "third")]
    assert result.edges[0].basis == "page_order"


def pages(*regions):
    """PDF pages p1, p2; each region is (id, page number, native_order)."""
    return LayoutAnalysisResult(
        outcome="success",
        surfaces=tuple(
            LayoutSurface(id_=f"p{number}", location=PdfPageLocation(page_number=number), width=600, height=800)
            for number in (1, 2)
        ),
        regions=tuple(
            LayoutRegion(id=name, surface_id=f"p{number}", kind="text", bbox=(10, 10 + index * 40, 100, 30 + index * 40), native_order=order)
            for index, (name, number, order) in enumerate(regions)
        ),
    )


def test_page_maps_without_native_positions_are_not_applicable():
    result = NativeReadingOrderResolver().resolve_order(pages(("a", 1, None), ("b", 2, None)))
    assert result.outcome == "not_applicable" and result.edges == ()
    assert result.findings[-1].code == "layout.order.no_native_order"


def test_tagged_page_maps_follow_native_order_and_leave_untagged_regions_unordered():
    result = NativeReadingOrderResolver().resolve_order(
        pages(("top", 1, 1), ("bottom", 1, 0), ("header", 1, None), ("next", 2, 2))
    )
    assert result.outcome == "partial"
    assert [(edge.before_region_id, edge.after_region_id, edge.basis) for edge in result.edges] == [
        ("bottom", "top", "native_order"), ("top", "next", "page_order"),
    ]
    assert result.unresolved_region_ids == ("header",)
    assert [(finding.code, finding.surface_id) for finding in result.findings] == [("layout.order.unresolved", "p1")]


def test_discovery_gaps_make_the_order_partial():
    gap = LayoutFinding(code="layout.docx.example_gap", message="Part of the body was not mapped.")
    result = NativeReadingOrderResolver().resolve_order(flow(0, 1, outcome="partial", findings=(gap,)))
    assert result.outcome == "partial"
    assert pairs(result) == [("r1", "r2")]
    assert result.findings == (gap,) and not result.unresolved_region_ids


@pytest.mark.parametrize("outcome", ["failed", "not_applicable"])
def test_unusable_analysis_stays_unusable(outcome):
    finding = LayoutFinding(code="layout.docx.unavailable", message="No map available.")
    result = NativeReadingOrderResolver().resolve_order(LayoutAnalysisResult(outcome=outcome, findings=(finding,)))
    assert result.outcome == outcome and result.edges == ()


def test_blank_document_has_nothing_to_order():
    result = NativeReadingOrderResolver().resolve_order(flow())
    assert result.outcome == "success" and result.edges == ()


def test_protocol_name_and_serialization():
    resolver = NativeReadingOrderResolver()
    assert isinstance(resolver, ReadingOrderResolver)
    assert resolver.name == "layout_analysis_native_reading_order"
    result = resolver.resolve_order(workbook(Sheet=[("a", "A1"), ("b", "B1")]))
    assert ReadingOrderResult.model_validate_json(result.model_dump_json()) == result


@pytest.mark.parametrize("basis", ["native_order", "cell_position"])
def test_new_edge_bases_are_valid(basis):
    assert ReadingOrderEdge(before_region_id="a", after_region_id="b", basis=basis).basis == basis


def test_bad_inputs_are_caller_errors():
    with pytest.raises(TypeError, match="LayoutAnalysisResult"):
        NativeReadingOrderResolver().resolve_order(object())
    with pytest.raises(ValueError, match="direction"):
        NativeReadingOrderResolver(direction="up")
