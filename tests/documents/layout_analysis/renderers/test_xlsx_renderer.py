"""An Excel layout shown as HTML: each sheet's regions as small grids or pictures, boxed by kind."""

import re
import sys
from base64 import b64decode
from io import BytesIO

import pytest
from PIL import Image as PillowImage

from raggae.documents.layout_analysis import XlsxLayoutAnalyzer, XlsxRegionRenderer

openpyxl = pytest.importorskip("openpyxl")
from openpyxl.drawing.image import Image  # noqa: E402
from openpyxl.worksheet.table import Table  # noqa: E402


def png(width=40, height=20):
    output = BytesIO()
    PillowImage.new("RGB", (width, height), "orange").save(output, format="PNG")
    output.seek(0)
    return output


def workbook(build):
    book = openpyxl.Workbook()
    build(book)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def report(book):
    sheet = book.active
    sheet.title = "Report"
    sheet["A1"] = "Sun lamp: field report"
    sheet.merge_cells("A1:C1")
    for row, values in enumerate([("Part", "Replaced"), ("Cable", "Once")], start=3):
        sheet.cell(row=row, column=1, value=values[0])
        sheet.cell(row=row, column=2, value=values[1])
    sheet.add_table(Table(displayName="Parts", ref="A3:B4"))
    sheet.add_image(Image(png()), "E3")
    readings = book.create_sheet("Readings")
    readings.append(["Month", "Output"])
    readings.append(["March", 41.2])


def render(data, **options):
    return XlsxRegionRenderer(**options).render(data, XlsxLayoutAnalyzer().analyze(data))


def test_each_sheet_gets_a_title_and_its_regions_follow_in_boxes():
    html = render(workbook(report))
    assert re.findall(r">Sheet (\d): (\w+)</div>", html) == [("1", "Report"), ("2", "Readings")]
    assert re.findall(r">(sheet-\d-r\d) · ", html) == ["sheet-1-r1", "sheet-1-r2", "sheet-1-r3", "sheet-2-r1"]
    assert "sheet-1-r1 · A3:B4 table" in html and "sheet-1-r3 · image at E3 image" in html


def test_a_range_is_a_grid_with_letters_row_numbers_and_merged_spans():
    html = render(workbook(report))
    assert '<td style="border:1px solid #ccc;padding:2px 6px" colspan="3">Sun lamp: field report</td>' in html
    assert ">Cable</td>" in html and ">41.2</td>" in html
    assert re.search(r">A</th>.*?>B</th>", html) and re.search(r">3</th>", html)


def test_pictures_are_embedded_scaled_down():
    def big(book):
        book.active.add_image(Image(png(2000, 1000)), "A1")

    html = render(workbook(big), max_picture_pixels=100)
    data = re.search(r'src="data:image/png;base64,([^"]+)"', html).group(1)
    with PillowImage.open(BytesIO(b64decode(data))) as shown:
        assert shown.size == (100, 50)


def test_a_long_range_shows_its_first_rows_and_says_how_many_are_left_out():
    def long(book):
        for row in range(1, 13):
            book.active.cell(row=row, column=1, value=f"row {row}")

    html = render(workbook(long), max_rows=5)
    assert ">row 5</td>" in html and ">row 6</td>" not in html
    assert "… 7 more rows not shown" in html


def test_values_are_escaped():
    def script(book):
        book.active["A1"] = "<script>alert(1)</script>"

    html = render(workbook(script))
    assert "<script>" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_formulas_show_their_stored_result():
    def formula(book):
        book.active["A1"] = 2
        book.active["A2"] = "=A1*3"

    # openpyxl never calculates, so a formula it wrote has no stored result: the cell is blank.
    html = render(workbook(formula))
    assert "=A1*3" not in html and ">2</td>" in html


def test_a_layout_of_another_workbook_is_rejected():
    layout = XlsxLayoutAnalyzer().analyze(workbook(report))
    with pytest.raises(ValueError, match="does not match"):
        XlsxRegionRenderer().render(workbook(lambda book: None), layout)


def test_only_an_excel_layout_can_be_rendered():
    with pytest.raises(TypeError):
        XlsxRegionRenderer().render(workbook(report), object())
    with pytest.raises(ValueError, match="Excel layout"):
        XlsxRegionRenderer().render(workbook(report), XlsxLayoutAnalyzer().analyze(b"not a workbook"))


@pytest.mark.parametrize("settings,error", [
    ({"max_rows": 0}, ValueError), ({"max_rows": True}, TypeError), ({"max_picture_pixels": 0}, ValueError),
])
def test_bad_settings_are_caller_errors(settings, error):
    with pytest.raises(error):
        XlsxRegionRenderer(**settings)


def test_a_missing_openpyxl_names_its_extra(monkeypatch):
    data = workbook(report)
    layout = XlsxLayoutAnalyzer().analyze(data)
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    with pytest.raises(ImportError, match="layout-xlsx"):
        XlsxRegionRenderer().render(data, layout)
