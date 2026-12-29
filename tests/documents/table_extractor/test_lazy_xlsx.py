"""An Excel workbook's cells are gone through row by row: read as openpyxl reads them, and never all kept."""

import asyncio
import copy
import datetime
import pickle
import warnings
from io import BytesIO
from itertools import count
from zipfile import ZipFile

import openpyxl
import pytest
from openpyxl.styles import Font
from openpyxl.worksheet import _reader
from openpyxl.worksheet.table import Table

from raggae.documents.image_extractor import XlsxImageExtractor
from raggae.documents.layout_analysis import XlsxLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.shared import xlsx_book
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.shared.xlsx_book import XlsxBook
from raggae.documents.shared.xlsx_text import MISSING
from raggae.documents.table_extractor import ExtractedTable, XlsxTableExtractor, models
from raggae.documents.table_extractor.models import LazyCells
from raggae.documents.table_extractor.xlsx import book as extractor
from raggae.documents.text_reader import XlsxTextReader
from raggae.documents.text_reader.xlsx.book import Book
from raggae.documents.unification.tables import table_parts

NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def save(workbook):
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def rezip(data, sheet, strings=None):
    """The workbook with another first worksheet and, as Excel writes them, texts its cells refer to by number."""
    output = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(output, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                content = sheet
            if strings and item.filename == "[Content_Types].xml":
                kind = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"
                part = f'<Override PartName="/xl/sharedStrings.xml" ContentType="{kind}"/></Types>'
                content = content.replace(b"</Types>", part.encode())
            target.writestr(item, content)
        if strings:
            target.writestr("xl/sharedStrings.xml", strings)
    return output.getvalue()


def written(rows, after="", prefix=""):
    """A workbook whose first sheet has these rows, given as XML."""
    workbook = openpyxl.Workbook()
    workbook.active["A1"] = "text"
    name = f"xmlns:{prefix[:-1]}" if prefix else "xmlns"
    sheet = f'<{prefix}worksheet {name}="{NS}"><{prefix}sheetData>{rows}</{prefix}sheetData>{after}</{prefix}worksheet>'
    strings = f'<sst xmlns="{NS}"><si><t>shared</t></si><si><r><t>two </t></r><r><t>runs</t></r></si></sst>'
    return rezip(save(workbook), sheet=sheet.encode(), strings=strings.encode())


def read(data, cell_values="cached"):
    """Every filled cell of the first sheet, by its position."""
    book = XlsxBook(Artifact(data=data), data, cell_values)
    return {(row, cell.column): cell.value for row, cells in book.rows("Sheet") for cell in cells}


def loaded(data, cell_values="cached"):
    """The same as openpyxl gives it."""
    formulas, saved = (openpyxl.load_workbook(BytesIO(data), data_only=only)["Sheet"]._cells for only in (False, True))
    return {
        at: cell.value if cell.data_type != "f" or cell_values == "formulas"
        else MISSING if saved[at].value is None else saved[at].value
        for at, cell in formulas.items() if cell.value is not None
    }


def report():
    """Two tables, one with its months merged down, and more rows than the other."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Sales"
    sheet["A1"] = "Sales by month"
    rows = [("Month", "Part", "Sold"), *((f"Month {row // 3}", f"part {row}", row) for row in range(30))]
    for number, row in enumerate(rows, 2):
        for column, value in enumerate(row, 1):
            sheet.cell(number, column, value).font = Font(bold=number == 2)
    for top in range(3, 33, 3):
        sheet.merge_cells(start_row=top, end_row=top + 2, start_column=1, end_column=1)
    for number, row in enumerate([("Name", "Hours"), ("Moss", 12), ("Fern", 8)], 2):
        for column, value in enumerate(row, 6):
            sheet.cell(number, column, value).font = Font(bold=number == 2)
    return save(workbook)


@pytest.fixture
def path(tmp_path):
    path = tmp_path / "report.xlsx"
    path.write_bytes(report())
    return path


@pytest.fixture
def nothing_kept(monkeypatch):
    """Every table is long enough to be read from the workbook when it is used."""
    monkeypatch.setattr(extractor, "_KEPT_CELLS", 0)


def tables(source, **options):
    return XlsxTableExtractor(**options).extract(source).tables


# Reading ----------------------------------------------------------------------------------


@pytest.mark.parametrize("cell_values", ["cached", "formulas"])
def test_values_are_those_of_openpyxl(cell_values):
    workbook = openpyxl.Workbook()
    for row in [
        ["text", 1, 2.5, True, None, "two\nlines"], [None] * 3,
        [datetime.date(2026, 1, 2), datetime.datetime(2026, 1, 2, 3, 4), datetime.timedelta(hours=30), "=A1", "#N/A"],
    ]:
        workbook.active.append(row)
    data = save(workbook)
    assert read(data, cell_values) == loaded(data, cell_values) and len(read(data)) == 10


@pytest.mark.parametrize("prefix", ["", "x:"])
def test_unusual_xml_is_read_as_openpyxl_reads_it(prefix):
    rows = (
        '<row r="1"><c r="A1" t="s"><v>1</v></c><c r="C1" t="inlineStr"><is><t>inline</t></is></c><c r="D1"><f>1+1</f><v>2</v></c>'
        '<c r="E1"><f>1+2</f></c><c r="F1" t="e"><v>#DIV/0!</v></c><c r="G1" t="str"><f>A1</f><v></v></c></row>'
        '<row><c><v>5</v></c><c t="b"><v>1</v></c></row>'  # Without positions: the next row, from its first column.
    )
    if prefix:
        rows = rows.replace("</", "</x:").replace("<", "<x:").replace("<x:/x:", "</x:")
    data = written(rows, prefix=prefix)
    assert read(data) == loaded(data) and read(data, "formulas") == loaded(data, "formulas")
    assert read(data)[1, 1] == "two runs" and read(data)[1, 5] is MISSING and read(data)[2, 2] is True


def test_rows_and_cells_in_any_order_are_given_from_the_top_left():
    rows = "".join(f'<row r="{row}"><c r="B{row}"><v>{row}</v></c><c r="A{row}"><v>1</v></c></row>' for row in (3, 1, 2))
    data = written(rows)
    assert list(read(data)) == [(1, 1), (1, 2), (2, 1), (2, 2), (3, 1), (3, 2)] and read(data) == loaded(data)
    (table,) = tables(data)
    assert [cell.text for cell in table.cells] == ["1", "1", "1", "2", "1", "3"]


def test_a_value_under_a_merged_cell_is_left_out_as_openpyxl_does():
    rows = "".join(f'<row r="{row}"><c r="A{row}"><v>{row}</v></c><c r="B{row}"><v>{row}</v></c></row>' for row in (1, 2, 3))
    data = written(rows, after='<mergeCells count="1"><mergeCell ref="A1:A2"/></mergeCells>')
    assert read(data) == loaded(data) and (2, 1) not in read(data)


@pytest.mark.parametrize("chunk", [1, 7, 100, 1 << 20])
def test_the_rest_of_a_sheet_is_found_however_the_file_is_cut(chunk, monkeypatch):
    monkeypatch.setattr(xlsx_book, "_CHUNK", chunk)
    rows = '<row r="1"><c r="A1"><v>1</v></c></row><row r="2" hidden="1"><c r="B2"><v>2</v></c></row>'
    data = written(rows, after='<mergeCells count="1"><mergeCell ref="D1:E1"/></mergeCells>')
    frame = XlsxBook(Artifact(data=data), data, "cached").frame["Sheet"]
    assert [str(area) for area in frame.merged_cells.ranges] == ["D1:E1"]
    assert [row for row, look in frame.row_dimensions.items() if look.hidden] == [2]
    assert read(data) == {(1, 1): 1, (2, 2): 2}


def test_the_workbook_is_opened_without_making_cells(path, monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("a cell was made")

    monkeypatch.setattr(_reader, "Cell", refuse)
    assert len(DocumentPipeline().run(path).contents) == 2


@pytest.mark.parametrize("rows", ['<row r="1"><c r="A1"><v>1</v></c>', '<row r="1"><c r="A1"><v>one</v></c></row>', '<row r="x"/>'])
def test_a_sheet_that_cannot_be_read_fails_safely(rows):
    data = written(rows)
    for result in (XlsxLayoutAnalyzer().analyze(data), XlsxTableExtractor().extract(data), XlsxTextReader().read(data)):
        assert result.outcome == "failed" and result.findings[0].code.split(".")[-1] == "decode_failed"


def test_pictures_are_found_without_reading_the_cells():
    assert XlsxImageExtractor().extract(written('<row r="1"><c r="A1"><v>one</v></c></row>')).outcome == "success"


def test_the_text_reader_keeps_the_cells_it_was_asked_for(path):
    data = path.read_bytes()
    book = XlsxBook(Artifact(data=data), data, "cached")
    assert Book(book, {"Sales": [(1, 1, 1, 1), (6, 2, 6, 3)]}).values("Sales") == {(1, 1): "Sales by month", (2, 6): "Name", (3, 6): "Moss"}
    assert len(Book(book).values("Sales")) == 1 + 3 + 10 + 60 + 6


# Tables -----------------------------------------------------------------------------------


def test_a_long_table_is_read_again_and_is_the_same_as_a_kept_one(path, monkeypatch):
    kept = tables(path)
    monkeypatch.setattr(extractor, "_KEPT_CELLS", 0)
    later = tables(path)
    assert later == kept and all(isinstance(table.cells, LazyCells) for table in (*kept, *later))
    for table, other in zip(later, kept):
        in_memory = ExtractedTable(**{**dict(table), "cells": tuple(table.cells)})
        for one in (other, in_memory):
            assert table == one and one == table and len(table.cells) == len(one.cells)
            assert table.header_row_count() == one.header_row_count() == 1
            assert table.column_labels() == one.column_labels() and table_parts(table) == table_parts(one)
            for fill_down in (False, True):
                assert list(table.data_rows(fill_down=fill_down)) == list(one.data_rows(fill_down=fill_down))
            for form in ("to_html", "to_markdown", "to_json", "to_xml"):
                assert getattr(table, form)() == getattr(one, form)()
        assert ExtractedTable.model_validate_json(table.model_dump_json()) == table
        assert pickle.loads(pickle.dumps(table)) == copy.deepcopy(table) == table
    assert asyncio.run(XlsxTableExtractor().extract_async(path)).tables == kept


def test_merged_cells_keep_their_spans_and_hold_for_each_row(path, nothing_kept):
    sales, _ = tables(path)
    assert [(cell.row, cell.column, cell.row_span, cell.text) for cell in sales.cells[3:8]] == [
        (1, 0, 3, "Month 0"), (1, 1, 1, "part 0"), (1, 2, 1, "0"), (2, 1, 1, "part 1"), (2, 2, 1, "1"),
    ]
    assert list(sales.data_rows())[1] == [None, "part 1", "1"]
    assert [row[0] for row in sales.data_rows(fill_down=True)] == [f"Month {row // 3}" for row in range(30)]
    assert "- Month: text, 10 different values" in table_parts(sales)[0].text("")


def test_a_changed_file_is_refused_and_a_deleted_one_is_missing(path, nothing_kept):
    table, _ = tables(path)
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(RuntimeError, match="The Excel file changed after its table was extracted"):
        tuple(table.cells)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        list(table.data_rows())


def test_a_short_table_and_one_from_bytes_need_no_file(path, monkeypatch):
    short = tables(path)
    monkeypatch.setattr(extractor, "_KEPT_CELLS", 0)
    from_bytes = tables(path.read_bytes())
    path.unlink()
    assert short == from_bytes and short[1].cells[2].text == "Moss"


def test_each_sheet_is_gone_through_twice_however_many_tables_it_has(path, monkeypatch):
    reads = count()
    real = xlsx_book.SheetRows.read
    monkeypatch.setattr(xlsx_book.SheetRows, "read", lambda self, *args, **options: next(reads) and None or real(self, *args, **options))
    layout = XlsxLayoutAnalyzer().analyze(path)
    assert next(reads) == 1  # The layout's.
    assert len(XlsxTableExtractor().extract(path, layout=layout).tables) == 2 and next(reads) == 4


def test_a_long_table_goes_through_the_pipeline_without_loading_its_cells(path, nothing_kept, monkeypatch):
    made = count()
    cell = models.TableCell
    monkeypatch.setattr(models, "TableCell", lambda **fields: next(made) and None or cell(**fields))
    sales, staff = DocumentPipeline().run(path).contents
    assert "30 rows, 3 columns" in sales.text and "Table: Sales by month" in sales.text and "2 rows, 2 columns" in staff.text
    # Of the long table's 73 cells, only its header's, for the columns' names. The short one's
    # are read for its names, for its HTML, and for the chunk that carries it.
    assert next(made) <= (3 + 1) + 3 * 6


def test_a_header_row_over_two_rows_counts_as_both():
    workbook = openpyxl.Workbook()
    for row in [["Item", "Stock", None], [None, "Shelf", "Store"], ["Rake", 1, 2], ["Spade", 3, 4]]:
        workbook.active.append(row)
    for area in ("A1:A2", "B1:C1"):
        workbook.active.merge_cells(area)
    (table,) = tables(save(workbook))
    assert table.header_row_count() == 2 and table.column_labels() == ("Item", "Stock / Shelf", "Stock / Store")
    assert list(table.data_rows(fill_down=True)) == [["Rake", "1", "2"], ["Spade", "3", "4"]]


def test_header_cells_in_the_middle_of_a_range_stay_header_cells():
    workbook = openpyxl.Workbook()
    for row in [["Our parts", None], ["Part", "Count"], ["Box", 2], ["Crate", 4]]:
        workbook.active.append(row)
    workbook.active.add_table(Table(displayName="Parts", ref="A2:B4"))
    data = save(workbook)
    layout = XlsxLayoutAnalyzer().analyze(data)
    region = layout.regions[0]
    wider = region.model_copy(update={"location": region.location.model_copy(update={"cell_range": "A1:B4"})})
    (table,) = XlsxTableExtractor().extract(data, layout=layout.model_copy(update={"regions": (wider,)})).tables
    assert [cell.text for cell in table.cells if cell.header] == ["Part", "Count"] and table.header_row_count() == 0


def test_names_in_the_first_row_are_told_by_the_values_unless_there_are_none():
    workbook = openpyxl.Workbook()
    for top in (1, 40):
        for row, values in enumerate([("Part", "Count"), *((f"part {row}", row) for row in range(20))], top):
            for column, value in enumerate(values, 1):
                workbook.active.cell(row, column, value)
    data = save(workbook)
    for header, names, rows in ((True, ["Part", "Count"], 20), (False, ["Column 1", "Column 2"], 21)):
        table, _ = tables(data, header=header)
        (part,) = table_parts(table)
        assert table.header_row_count() == 0  # Nothing marks it, so the table does not say.
        assert ([column.name for column in part.columns], part.row_count) == (names, rows)


def test_a_date_that_excel_cannot_have_is_reported_once(nothing_kept):
    workbook = openpyxl.Workbook()
    workbook.active.append(["Part", "Since"])
    workbook.active.append(["Box", datetime.date(2026, 1, 2)])
    data = save(workbook)
    with ZipFile(BytesIO(data)) as package:
        sheet = package.read("xl/worksheets/sheet1.xml")
    result = XlsxTableExtractor().extract(rezip(data, sheet=sheet.replace(b"<v>46024</v>", b"<v>1e20</v>")))
    assert [finding.code for finding in result.findings] == ["backend_coverage"]
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert result.tables[0].cells[3].text == "#VALUE!"
