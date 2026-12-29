"""A PDF table that continues on the next page is one table; tables that only look like it stay apart."""

import asyncio
from io import BytesIO
from typing import Any, cast

import pytest
from PIL import Image

from raggae.documents.layout_analysis import (
    DocumentLayoutAnalyzer,
    LayoutAnalysisResult,
    LayoutRegion,
    LayoutSurface,
    PdfPageLocation,
)
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.table_extractor import DocumentTableExtractor, ExtractedTable, PdfplumberTableExtractor, TableCell
from raggae.documents.table_extractor.coordinators.page_breaks import join_over_pages

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
utils = pytest.importorskip("reportlab.lib.utils")

SIZE = 600
HEAD = ("Trip", "From", "Seats")
FIRST = [("T-1", "Old Quay", "38"), ("T-2", "Mill Pier", "55"), ("T-3", "North Dock", "61")]
SECOND = [("T-4", "Old Quay", "44"), ("T-5", "Garden Pier", "39")]
THIRD = [("T-6", "Mill Pier", "70"), ("T-7", "Old Quay", "12")]
PROSE = "The boats were charged at night, and it lasted for the whole of the next day."


class Pdf:
    """Pages of 600 x 600 points, drawn from the top. Each has a header and its number unless ``plain``."""

    def __init__(self, *, plain=False):
        self.output = BytesIO()
        self.canvas = canvas.Canvas(self.output, pagesize=(SIZE, SIZE), invariant=1)
        self.plain, self.number = plain, 0
        self.page()

    def page(self):
        if self.number:
            self.canvas.showPage()
        self.number += 1
        if not self.plain:
            self.text(24, "North River Ferries").text(590, str(self.number), left=300)
        return self

    def text(self, down, text, left=50):
        self.canvas.setFont("Helvetica", 10)
        self.canvas.drawString(left, SIZE - down, text)
        return self

    def table(self, down, rows, *, left=50, widths=(160, 160, 160), upright=True):
        """Rows of 20 points with lines around the cells, or only horizontal ones when not ``upright``."""
        right = left + sum(widths)
        for at in range(len(rows) + 1):
            if upright or at in (0, 1, len(rows)):
                self.canvas.line(left, SIZE - down - 20 * at, right, SIZE - down - 20 * at)
        edges = [left + sum(widths[:at]) for at in range(len(widths) + 1)]
        if upright:
            for edge in edges:
                self.canvas.line(edge, SIZE - down, edge, SIZE - down - 20 * len(rows))
        for at, row in enumerate(rows):
            for edge, text in zip(edges, row):
                self.text(down + 20 * at + 14, text, left=edge + 6)
        return self

    def picture(self, left, down, colour="red"):
        self.canvas.drawImage(utils.ImageReader(Image.new("RGB", (20, 20), colour)), left, SIZE - down - 20, 20, 20)
        return self

    def data(self):
        self.canvas.save()
        return self.output.getvalue()


def tables(data, *, margins=True):
    report = DocumentLayoutAnalyzer().analyze(data, source_format="pdf")
    result = DocumentTableExtractor().extract(
        data, source_format="pdf", layout=report.layout, margins=report.repeated_margins if margins else None
    )
    assert result.outcome == "success"
    return result.tables


def grid(table):
    rows = [[None] * table.column_count for _ in range(table.row_count)]
    for cell in table.cells:
        rows[cell.row][cell.column] = " ".join(cell.text.split())
    return [tuple(row) for row in rows]


def two_pages(first=(HEAD, *FIRST), second=(HEAD, *SECOND), **options):
    return Pdf().text(60, PROSE).table(400, first).page().table(60, second, **options)


def test_the_parts_become_one_table_with_the_repeated_row_as_its_header():
    (table,) = tables(two_pages().text(200, PROSE).data())
    assert grid(table) == [HEAD, *FIRST, *SECOND]
    assert table.header_row_count() == 1 and table.column_labels() == HEAD
    assert table.page_index == 0 and table.region_id is not None and table.region_id.startswith("page-1-")
    assert table.model_validate(table.model_dump()) == table


def test_the_pipeline_gives_one_tag_with_the_caption(tmp_path):
    path = tmp_path / "trips.pdf"
    pdf = Pdf().text(60, PROSE).text(392, "Table 3. Counted trips").table(400, [HEAD, *FIRST])
    path.write_bytes(pdf.page().table(60, [HEAD, *SECOND]).text(200, PROSE).data())
    result = DocumentPipeline().run(path)
    assert result.tables is not None and [table.row_count for table in result.tables.tables] == [6]
    assert result.sequence is not None and [item.kind for item in result.sequence.items] == ["text", "table", "text"]
    text = "\n".join(content.text for content in result.contents)
    assert text.count("<asset") == 1 and "Table 3. Counted trips\n\n5 rows, 3 columns:\n- Trip: text" in text
    assert asyncio.run(DocumentPipeline().run_async(path)) == result


def test_async_gives_the_same():
    data = two_pages().data()
    report = DocumentLayoutAnalyzer().analyze(data, source_format="pdf")
    options: dict[str, Any] = {"source_format": "pdf", "layout": report.layout, "margins": report.repeated_margins}
    result = asyncio.run(DocumentTableExtractor().extract_async(data, **options))
    assert len(result.tables) == 1 and result == DocumentTableExtractor().extract(data, **options)


def test_without_a_repeated_header_the_rows_are_added():
    (table,) = tables(two_pages(second=SECOND).data())
    assert grid(table) == [HEAD, *FIRST, *SECOND] and table.header_row_count() == 0


@pytest.mark.parametrize("repeats", [True, False])
def test_a_table_over_three_pages(repeats):
    head = [HEAD] if repeats else []
    pdf = Pdf().table(400, [HEAD, *FIRST]).page().table(60, [*head, *SECOND]).page().table(60, [*head, *THIRD])
    (table,) = tables(pdf.text(200, PROSE).data())
    assert grid(table) == [HEAD, *FIRST, *SECOND, *THIRD] and table.header_row_count() == int(repeats)


def test_a_header_of_two_rows():
    units = ("no.", "pier", "people")
    (table,) = tables(two_pages((HEAD, units, *FIRST), (HEAD, units, *SECOND)).data())
    assert grid(table) == [HEAD, units, *FIRST, *SECOND] and table.header_row_count() == 2


def test_a_table_with_horizontal_lines_only():
    pdf = Pdf().table(400, [HEAD, *FIRST], upright=False).page().table(60, [HEAD, *SECOND], upright=False)
    (table,) = tables(pdf.data())
    assert grid(table) == [HEAD, *FIRST, *SECOND] and table.header_row_count() == 1


def test_a_table_moved_sideways_as_in_a_book():
    (table,) = tables(two_pages(left=80).data())
    assert table.row_count == 6


@pytest.mark.parametrize("title", ["Table 3 (continued)", "Table 3. Counted trips", "TABLE 3 - continued"])
def test_a_caption_with_the_same_number_over_the_second_part(title):
    pdf = Pdf().text(392, "Table 3. Counted trips").table(400, [HEAD, *FIRST]).page()
    (table,) = tables(pdf.text(52, title).table(60, [HEAD, *SECOND]).data())
    assert table.row_count == 6


@pytest.mark.parametrize("title", ["Table 4. Counted trips", "Trips in the second half", PROSE])
@pytest.mark.parametrize("caption", ["Table 3. Counted trips", "Trips"])
def test_another_title_over_the_second_table_keeps_it_apart(title, caption):
    pdf = Pdf().text(392, caption).table(400, [HEAD, *FIRST]).page()
    assert len(tables(pdf.text(52, title).table(60, [HEAD, *SECOND]).data())) == 2


def test_a_text_on_two_lines_over_the_second_table_is_not_its_caption():
    pdf = Pdf().text(392, "Table 3. Counted trips").table(400, [HEAD, *FIRST]).page()
    pdf.text(48, "Table 3 has all trips that were counted by").text(60, "hand; these are the others.")
    assert len(tables(pdf.table(70, [HEAD, *SECOND]).data())) == 2


def test_the_repeated_caption_must_be_alone_over_the_second_part():
    pdf = Pdf().text(392, "Table 3. Counted trips").table(400, [HEAD, *FIRST]).page()
    pdf.text(48, "Table 3 (continued)").text(80, "Trips counted in May").table(100, [HEAD, *SECOND])
    assert len(tables(pdf.data())) == 2


@pytest.mark.parametrize("margins", [True, False])
@pytest.mark.parametrize("numbers", [(1, 2), (3, 4)])
def test_two_captioned_tables_at_the_same_place_stay_apart(numbers, margins):
    pdf = Pdf(plain=True).text(52, f"Table {numbers[0]}. Counted trips").table(60, [HEAD, *FIRST]).page()
    pdf.text(52, f"Table {numbers[1]}. Counted trips").table(60, [HEAD, *SECOND])
    assert len(tables(pdf.data(), margins=margins)) == 2


@pytest.mark.parametrize("down", [30, 560])
def test_a_logo_on_both_pages_is_not_between_them(down):
    pdf = Pdf().picture(500, down).table(400, [HEAD, *FIRST]).page().picture(500, down)
    assert len(tables(pdf.table(60, [HEAD, *SECOND]).data())) == 1


def test_a_picture_in_a_cell_of_the_second_part_stays_in_its_cell():
    (table,) = tables(two_pages().picture(260, 80).data())
    assert [at for at in table.image_cells()] == [(4, 1)]


APART = {
    "text under the first": lambda: Pdf().table(400, [HEAD, *FIRST]).text(500, PROSE).page().table(60, [HEAD, *SECOND]),
    "text beside the first": lambda: Pdf()
    .table(400, [HEAD, *FIRST], widths=(60, 90, 60))
    .text(420, PROSE[:40], left=320)
    .page()
    .table(60, [HEAD, *SECOND], widths=(60, 90, 60)),
    "text beside the second": lambda: Pdf()
    .table(400, [HEAD, *FIRST], widths=(60, 90, 60))
    .page()
    .table(60, [HEAD, *SECOND], widths=(60, 90, 60))
    .text(80, PROSE[:40], left=320),
    "picture over the second": lambda: Pdf().table(400, [HEAD, *FIRST]).page().picture(60, 40).table(70, [HEAD, *SECOND]),
    "pictures at other places": lambda: Pdf()
    .picture(60, 40)
    .table(400, [HEAD, *FIRST])
    .page()
    .picture(200, 40)
    .table(70, [HEAD, *SECOND]),
    "a page between them": lambda: Pdf().table(400, [HEAD, *FIRST]).page().text(60, PROSE).page().table(60, [HEAD, *SECOND]),
    "another width": lambda: two_pages(widths=(160, 160, 140)),
    "another number of columns": lambda: two_pages(second=[(*HEAD, "Crew"), *((*row, "2") for row in SECOND)], widths=(120,) * 4),
    "another header": lambda: Pdf()
    .table(400, [HEAD, *FIRST], upright=False)
    .page()
    .table(60, [("Boat", "Built", "Length"), *SECOND], upright=False),
    "only the header again": lambda: two_pages(second=[HEAD]),
    "a form on every page": lambda: two_pages(
        [("Name", "Ann", ""), ("Street", "Quay 1", ""), ("Phone", "12", "")],
        [("Name", "Bo", ""), ("Street", "Pier 9", ""), ("Phone", "34", "")],
    ),
}


@pytest.mark.parametrize("pages", APART.values(), ids=APART)
def test_tables_that_stay_apart(pages):
    assert len(tables(pages().data())) == 2


def test_the_same_first_column_on_both_pages_is_not_a_form():
    pages = two_pages([HEAD, *(("2025", *row[1:]) for row in FIRST)], [HEAD, *(("2025", *row[1:]) for row in SECOND)])
    assert len(tables(pages.data())) == 1


def test_a_page_number_keeps_the_parts_apart_only_without_the_margins():
    data = two_pages().data()
    assert len(tables(data, margins=False)) == 2 and len(tables(data)) == 1
    assert len(tables(Pdf(plain=True).table(400, [HEAD, *FIRST]).page().table(60, [HEAD, *SECOND]).data(), margins=False)) == 1


def test_the_worker_and_a_read_without_a_layout_give_each_page_its_own():
    data = two_pages().data()
    layout = DocumentLayoutAnalyzer().analyze(data, source_format="pdf").layout
    assert len(PdfplumberTableExtractor().extract(data, layout=layout).tables) == 2
    assert len(DocumentTableExtractor().extract(data, source_format="pdf").tables) == 2


def made(rows, page, *, header_rows=0, region=None, merged=()):
    """A table with these texts on a page; ``merged`` cells of the first row also cover the one under them."""
    cells = [
        TableCell(row=r, column=c, text=text, header=r < header_rows, row_span=2 if r == 0 and c in merged else 1)
        for r, row in enumerate(rows)
        for c, text in enumerate(row)
        if not (r == 1 and c in merged)
    ]
    return ExtractedTable(
        cells=tuple(cells), row_count=len(rows), column_count=len(rows[0]), page_index=page, region_id=region or f"r{page}", method="ruled"
    )


def joined(*found):
    """The tables after joining, each region alone on its page."""
    regions = {table.region_id: table.page_index for table in found}
    layout = LayoutAnalysisResult(
        outcome="success",
        surfaces=tuple(
            LayoutSurface(id_=f"p{page}", location=PdfPageLocation(page_number=page + 1), width=600, height=600)
            for page in sorted(set(regions.values()))
        ),
        regions=tuple(
            LayoutRegion(id=region or "", surface_id=f"p{page}", kind="table", bbox=(50, 50, 500, 300))
            for region, page in regions.items()
        ),
    )
    return join_over_pages(found, layout, None, lambda regions: {})


def test_only_the_known_header_is_left_out_of_the_second_part():
    same = ("Old Quay", "closed", "0")
    (table,) = joined(made([HEAD, same, FIRST[1]], 0, header_rows=1), made([HEAD, same, SECOND[1]], 1, header_rows=1))
    assert grid(table) == [HEAD, same, FIRST[1], same, SECOND[1]] and table.header_row_count() == 1


def test_a_merged_cell_that_goes_on_under_the_repeated_row_is_kept():
    first, second = made([HEAD, *FIRST], 0, merged=(0,)), made([HEAD, *SECOND], 1, merged=(0,))
    (table,) = joined(first, second)
    assert table.row_count == 7 and table.header_row_count() == 0


def test_empty_first_rows_are_not_a_header():
    empty = ("", "", "")
    (table,) = joined(made([empty, *FIRST], 0), made([empty, *SECOND], 1))
    assert grid(table) == [empty, *FIRST, empty, *SECOND] and table.header_row_count() == 0


def test_a_form_is_told_by_its_labels_also_without_its_header_again():
    first = made([("Field", "Value"), ("Name", "Ann"), ("Street", "Quay 1"), ("Phone", "12")], 0, header_rows=1)
    second = made([("Name", "Bo"), ("Street", "Pier 9"), ("Phone", "34")], 1)
    assert joined(first, second) == (first, second)


def test_a_region_with_several_tables_does_not_say_which_comes_first():
    found = made([HEAD, *FIRST], 0), made([HEAD, *SECOND], 1, region="both"), made([HEAD, *THIRD], 1, region="both")
    assert joined(*found) == found


def test_margins_must_be_the_layout_stages():
    with pytest.raises(TypeError, match="margins"):
        DocumentTableExtractor().extract(b"", source_format="pdf", margins=cast(Any, ("page-1-r1",)))
