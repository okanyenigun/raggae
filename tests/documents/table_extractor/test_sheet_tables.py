"""Finding the tables on a worksheet: blocks of filled cells, their titles and header rows, and the text around them."""

import random
from io import BytesIO

import pytest
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.worksheet.table import Table

from raggae.documents.layout_analysis import XlsxLayoutAnalyzer
from raggae.documents.shared import xlsx_tables
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.shared.xlsx_book import XlsxBook
from raggae.documents.shared.xlsx_text import range_box
from raggae.documents.table_extractor import XlsxTableExtractor
from raggae.documents.text_reader import XlsxTextReader

PARTS = [["Part", "Count"], ["Box", 2], ["Crate", 4]]


def sheet(blocks, merged=(), bold=(), coloured=(), declared=()):
    """A sheet with blocks of rows, each written from its first cell."""
    workbook = Workbook()
    page = workbook.active
    for start, rows in blocks.items():
        left, top, _, _ = range_box(start)
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                page.cell(top + r, left + c, value)
    for area in merged:
        page.merge_cells(area)
    for area in bold:
        for row in page[area]:
            for cell in row:
                cell.font = Font(bold=True)
    for area, colour in coloured:
        for row in page[area]:
            for cell in row:
                cell.fill = PatternFill("solid", fgColor=colour)
    for number, area in enumerate(declared):
        page.add_table(Table(displayName=f"T{number}", ref=area))
    return page


def book(page):
    output = BytesIO()
    page.parent.save(output)
    return XlsxBook(Artifact(data=output.getvalue()), output.getvalue(), "formulas")


def map_sheet(page, most_cells=None):
    opened = book(page)
    return xlsx_tables.map_sheet(opened.frame[page.title], opened.rows(page.title), most_cells)


def box(area):
    return range_box(area)


def found(page):
    return [table.box for table in map_sheet(page).tables]


def test_an_empty_row_or_column_separates_tables():
    page = sheet({"A1": PARTS, "D1": PARTS, "A5": PARTS})
    assert found(page) == [box("A1:B3"), box("D1:E3"), box("A5:B7")] and map_sheet(page).texts == ()


def test_tables_that_touch_are_one_and_an_empty_row_inside_makes_two():
    assert found(sheet({"A1": PARTS, "A4": PARTS})) == [box("A1:B6")]
    assert found(sheet({"A1": [*PARTS, [None, None], ["Lamp", 1], ["Bulb", 2]]})) == [box("A1:B3"), box("A5:B6")]


def test_a_value_alone_between_empty_cells_stays_in_its_table():
    rows = [["Part", "Count", "Note"], ["Box", None, None], ["Crate", None, "old"], [None, 4, None]]
    assert found(sheet({"A1": rows})) == [box("A1:C4")]


@pytest.mark.parametrize("rows", [[["Part", "Count"]], [["Notes"], ["Buy a lamp."]], [["Part", "Count"], [None, 2]][:1]])
def test_a_row_or_a_column_is_text(rows):
    assert found(sheet({"B2": rows})) == [] and len(map_sheet(sheet({"B2": rows})).texts) == 1


@pytest.mark.parametrize("title_at,rows,titled", [
    ("A1", "A2", True),    # on top of the table
    ("A1", "A3", True),    # one empty row between
    ("A1", "A4", False),   # two
    ("B1", "A3", True),    # above its second column
    ("D1", "A3", False),   # beside it
])
def test_a_lone_text_just_above_a_table_is_its_title(title_at, rows, titled):
    mapped = map_sheet(sheet({title_at: [["Spare parts"]], rows: PARTS}))
    (table,) = mapped.tables
    assert table.box[3] - table.box[1] == 2
    assert (table.title, mapped.texts) == (((box(title_at),), ()) if titled else ((), (box(title_at),)))


def test_a_merged_title_is_given_with_its_whole_range():
    (table,) = map_sheet(sheet({"A1": [["Spare parts"]], "A2": PARTS}, merged=["A1:C1"])).tables
    assert table.box == box("A2:B4") and table.title == (box("A1:C1"),)


def test_a_note_or_a_number_above_a_table_is_not_its_title():
    for value in ("x" * 101, 2026):
        mapped = map_sheet(sheet({"A1": [[value]], "A3": PARTS}))
        assert mapped.tables[0].title == () and mapped.texts == (box("A1"),)


def test_a_first_row_without_a_name_for_the_first_column_is_not_a_title():
    (table,) = map_sheet(sheet({"A1": [[None, "Count"], ["Box", 2], ["Crate", 4]]})).tables
    assert table.box == box("A1:B3") and table.title == ()


def test_a_title_over_two_tables_joins_neither():
    mapped = map_sheet(sheet({"A1": [["Parts of both shops"]], "A2": PARTS, "D2": PARTS}, merged=["A1:E1"]))
    assert [table.box for table in mapped.tables] == [box("A2:B4"), box("D2:E4")]
    assert mapped.texts == (box("A1:E1"),)


def test_the_only_table_on_a_sheet_starts_with_its_names_like_a_csv():
    assert map_sheet(sheet({"A1": PARTS})).tables[0].header_rows == 1
    assert map_sheet(sheet({"A1": [["Notes"]], "A4": PARTS})).tables[0].header_rows == 1


def test_among_several_tables_the_names_are_told_by_how_the_first_row_looks():
    page = sheet(
        {"A1": PARTS, "D1": PARTS, "G1": PARTS, "A6": PARTS},
        bold=["A1:B1", "A6:B8"], coloured=[("D1:E1", "FFDDE8D5"), ("G1:H3", "FFDDE8D5")],
    )
    # Bold; coloured; all of it coloured alike; all of it bold.
    assert [table.header_rows for table in map_sheet(page).tables] == [1, 1, 0, 0]


def test_names_over_several_columns_take_the_rows_below_too():
    rows = [["Item", "Stock", None], [None, "Shelf", "Store"], ["Rake", 25, 12], ["Spade", 36, 149]]
    page = sheet({"A1": rows}, merged=["A1:A2", "B1:C1"])
    (table,) = map_sheet(page).tables
    assert (table.box, table.header_rows) == (box("A1:C4"), 2)
    output = BytesIO()
    page.parent.save(output)
    (extracted,) = XlsxTableExtractor().extract(output.getvalue()).tables
    assert extracted.column_labels() == ("Item", "Stock / Shelf", "Stock / Store")


def test_merged_cells_belong_to_the_table_they_are_in():
    rows = [["Month", "Part"], ["March", "Box"], [None, "Crate"], ["April", "Box"], [None, "Crate"]]
    mapped = map_sheet(sheet({"A1": rows}, merged=["A2:A3", "A4:A5"]))
    assert [table.box for table in mapped.tables] == [box("A1:B5")] and mapped.texts == ()


def test_declared_tables_keep_their_range_and_what_surrounds_them_is_text():
    page = sheet({"A1": [["Around", None, None, "it"]], "B2": PARTS, "A5": [["and", "below", "it", "too"]]}, declared=["B2:C4"])
    mapped = map_sheet(page)
    assert [table.box for table in mapped.tables] == [box("B2:C4")]
    assert set(mapped.texts) == {box("A1"), box("D1"), box("A5:D5")}


def test_a_sheet_of_scattered_cells_has_no_tables(monkeypatch):
    monkeypatch.setattr(xlsx_tables, "_MOST_BLOCKS", 5)
    page = sheet({f"A{row}": [["a", None, "b"]] for row in range(1, 20, 2)})
    assert found(page) == [] and len(map_sheet(page).texts) == 20


def test_on_random_sheets_no_cell_is_lost_and_no_ranges_overlap():
    rng = random.Random(7)
    for _ in range(300):
        page = Workbook().active
        for _ in range(rng.randint(1, 6)):
            top, left, full = rng.randint(1, 15), rng.randint(1, 10), rng.choice([1, 0.8, 0.4])
            for row in range(top, top + rng.randint(1, 8)):
                for column in range(left, left + rng.randint(1, 6)):
                    if rng.random() < full:
                        page.cell(row, column, rng.choice(["a", "Title", 3]))
        if rng.random() < 0.5:
            top, left = rng.randint(1, 15), rng.randint(1, 10)
            page.merge_cells(start_row=top, start_column=left, end_row=top + rng.randint(0, 3), end_column=left + rng.randint(1, 4))
        mapped = map_sheet(page)
        ranges = [table.box for table in mapped.tables] + [area for table in mapped.tables for area in table.title] + list(mapped.texts)
        for row, cells in book(page).rows(page.title):
            for column, *_ in cells:
                assert sum(left <= column <= right and top <= row <= bottom for left, top, right, bottom in ranges) == 1


def test_a_long_run_of_like_rows_is_remembered_as_one():
    page = sheet({"A1": [["Part", "Count"], *([f"part {row}", row] for row in range(500))], "D1": [["note"]] * 500})
    opened = book(page)
    pieces, cut = xlsx_tables._pieces(opened.frame[page.title], opened.rows(page.title), [], None)
    assert [piece.box for piece in pieces] == [box("A1:B501"), box("D1:D500")] and not cut


def test_only_so_many_cells_are_looked_at():
    mapped = map_sheet(sheet({"A1": PARTS, "D1": PARTS}), 9)
    assert mapped.cut and [table.box for table in mapped.tables] == [box("A1:B3"), box("D1:E2")]
    assert not map_sheet(sheet({"A1": PARTS, "D1": PARTS}), 12).cut


@pytest.fixture(scope="module")
def report():
    """A sheet with a title, a note, two tables with titles and one without."""
    page = sheet(
        {"A1": [["Shop report"], ["In euros."]], "A5": [["Sales"], ["Month", "Part", "Sold"], ["March", "Box", 3], [None, "Crate", 5]],
         "F6": [["Name", "Hours"], ["Moss", 12]], "A11": [["Opening hours"]], "A13": [["Monday", "09:00"], ["Sunday", "closed"]]},
        merged=["A7:A8"], bold=["A6:C6", "F6:G6"],
    )
    page.title = "March"
    output = BytesIO()
    page.parent.save(output)
    return output.getvalue()


@pytest.mark.parametrize("with_layout", [True, False])
def test_the_extractor_gives_each_table_its_title_names_and_sheet(report, with_layout):
    layout = XlsxLayoutAnalyzer().analyze(report) if with_layout else None
    tables = XlsxTableExtractor().extract(report, layout=layout).tables
    assert [(table.caption, table.sheet_name, table.header_row_count()) for table in tables] == [
        ("Sales", "March", 1), (None, "March", 1), ("Opening hours", "March", 0),
    ]
    assert list(tables[0].data_rows()) == [["March", "Box", "3"], [None, "Crate", "5"]]
    assert list(tables[0].data_rows(fill_down=True)) == [["March", "Box", "3"], ["March", "Crate", "5"]]


def test_the_text_reader_leaves_a_tables_title_to_the_table(report):
    layout = XlsxLayoutAnalyzer().analyze(report)
    assert [block.text for block in XlsxTextReader().read(report, layout=layout).blocks] == ["Shop report\nIn euros."]
    captions = [region.id for region in layout.regions if region.kind == "caption"]
    asked = XlsxTextReader().read(report, layout=layout, region_ids=captions)
    assert [block.text for block in asked.blocks] == ["Sales", "Opening hours"]


def test_a_title_that_is_a_formula_without_a_saved_result_is_no_caption():
    page = sheet({"A1": [["=UPPER(B9)"]], "A2": PARTS})
    output = BytesIO()
    page.parent.save(output)
    (table,) = XlsxTableExtractor().extract(output.getvalue()).tables
    assert table.caption is None and table.row_count == 3
