"""PDF tables drawn with horizontal lines only: found by layout, read with their header, and nothing alike taken for one."""

import asyncio
from io import BytesIO

import pikepdf
import pytest
from PIL import Image

from raggae.documents.layout_analysis import NativePdfLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.table_extractor import PdfplumberTableExtractor

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
utils = pytest.importorskip("reportlab.lib.utils")

SIZE = 600
COLUMNS = (60, 220, 380)
ROWS = [("Cost", "2024", "2025"), ("Staff", "1,410", "1,586"), ("Energy and fuel", "388", "301"), ("Repairs", "214", "246")]
PROSE = "the boats were charged at night and it lasted for the whole of the next day"


class Page:
    """A PDF page of 600 x 600 points, drawn from the top."""

    def __init__(self):
        self.output = BytesIO()
        self.canvas = canvas.Canvas(self.output, pagesize=(SIZE, SIZE), invariant=1)

    def text(self, left, down, text, size=10):
        self.canvas.setFont("Helvetica", size)
        self.canvas.drawString(left, SIZE - down, text)
        return self

    def centred(self, middle, down, text, size=10):
        self.canvas.setFont("Helvetica", size)
        self.canvas.drawCentredString(middle, SIZE - down, text)
        return self

    def line(self, down, left=50, right=500):
        self.canvas.line(left, SIZE - down, right, SIZE - down)
        return self

    def bar(self, left, top, bottom):
        self.canvas.line(left, SIZE - top, left, SIZE - bottom)
        return self

    def rows(self, rows, down, step=16, columns=COLUMNS):
        """Rows of texts, the first one's baseline at ``down``."""
        for at, row in enumerate(rows):
            for left, text in zip(columns, row):
                if text:
                    self.text(left, down + at * step, text)
        return self

    def table(self, down=100, rows=ROWS, columns=COLUMNS, left=50, right=500):
        """A line above and below the first row, and one below the last."""
        self.rows(rows, down + 14, columns=columns)
        for line in (down, down + 20, down + 20 + 16 * (len(rows) - 1) + 2):
            self.line(line, left, right)
        return self

    def sideways(self, left, down, text):
        self.canvas.saveState()
        self.canvas.translate(left, SIZE - down)
        self.canvas.rotate(90)
        self.canvas.drawString(0, 0, text)
        self.canvas.restoreState()
        return self

    def shade(self, down, height, columns=((50, 500),)):
        self.canvas.setFillGray(0.85)
        for left, right in columns:
            self.canvas.rect(left, SIZE - down - height, right - left, height, stroke=0, fill=1)
        self.canvas.setFillGray(0)
        return self

    def data(self):
        self.canvas.save()
        return self.output.getvalue()


def layout_tables(data):
    return [r for r in NativePdfLayoutAnalyzer().analyze(data).regions if r.kind == "table"]


def extracted(data, *, layout=True, **options):
    result = PdfplumberTableExtractor(**options).extract(data, layout=NativePdfLayoutAnalyzer().analyze(data) if layout else None)
    assert result.outcome == "success"
    return result.tables


def grid(table):
    """The rows as texts, None where another cell reaches over."""
    rows = [[None] * table.column_count for _ in range(table.row_count)]
    for cell in table.cells:
        rows[cell.row][cell.column] = " ".join(cell.text.split())
    return [tuple(row) for row in rows]


def only(data, **options):
    (table,) = extracted(data, **options)
    return table


def test_layout_marks_the_table_and_the_text_around_it_stays_text():
    data = Page().text(50, 60, PROSE).table().text(50, 200, PROSE).data()
    regions = NativePdfLayoutAnalyzer().analyze(data).regions
    assert [region.kind for region in regions] == ["text", "table", "text"]
    assert regions[1].bbox == pytest.approx((50, 100, 500, 170), abs=1)


@pytest.mark.parametrize("options", [{}, {"layout": False}, {"strategy": "lines"}, {"strategy": "all"}])
def test_the_table_is_read_with_its_header(options):
    table = only(Page().table().data(), **options)
    assert grid(table) == ROWS
    assert table.method == "aligned" and table.header_row_count() == 1
    assert [cell.text for cell in table.cells if cell.header] == ["Cost", "2024", "2025"]


def test_async_gives_the_same():
    data = Page().table().data()
    assert asyncio.run(PdfplumberTableExtractor().extract_async(data)) == PdfplumberTableExtractor().extract(data)


def test_the_pipeline_keeps_the_table_together_with_its_caption(tmp_path):
    path = tmp_path / "costs.pdf"
    path.write_bytes(Page().text(50, 60, PROSE).text(50, 92, "Table 2. Costs in two years").table().text(50, 200, PROSE).data())
    result = DocumentPipeline().run(path)
    assert result.sequence is not None and [item.kind for item in result.sequence.items] == ["text", "table", "text"]
    caption = result.sequence.items[1].caption
    assert caption is not None and "Costs in two years" in caption.content.text
    assert result.text is not None and not any("1,410" in block.text for block in result.text.blocks)
    text = "\n".join(content.text for content in result.contents)
    assert text.count("1,410") == 1 and "Table 2. Costs in two years\n\n3 rows, 3 columns:" in text


def test_a_paragraph_between_two_tables_leaves_each_its_caption(tmp_path):
    path = tmp_path / "costs.pdf"
    page = Page().text(50, 92, "Table 1. Costs of the first boat").table().text(50, 186, "The next boat was used less.")
    path.write_bytes(page.table(200).text(50, 284, "Table 2. Costs of the second boat").data())
    result = DocumentPipeline().run(path)
    assert result.sequence is not None
    captions = [item.caption.content.text for item in result.sequence.items if item.caption]
    assert captions == ["Table 1. Costs of the first boat", "Table 2. Costs of the second boat"]


@pytest.mark.parametrize(
    ("rotation", "drawn"), [(0, "1 0 0 1 0 0"), (90, "0 1 -1 0 600 0"), (180, "-1 0 0 -1 600 600"), (270, "0 -1 1 0 0 600")]
)
def test_a_cropped_page_that_is_turned_when_shown(rotation, drawn):
    with pikepdf.open(BytesIO(Page().table().data())) as document, BytesIO() as output:
        page = document.pages[0]
        page.contents_add(f"q {drawn} cm".encode(), prepend=True)
        page.contents_add(b"Q")
        page.cropbox = [30, 40, 580, 590]
        page.obj.Rotate = rotation
        document.save(output)
        data = output.getvalue()
    assert len(layout_tables(data)) == 1
    table = only(data)
    assert grid(table) == ROWS and table.header_row_count() == 1


def test_a_line_under_each_row_keeps_wrapped_text_in_its_row():
    page = Page().line(100).line(120).line(160).line(200)
    page.rows([("Rule", "Meaning", "Since")], 114)
    page.rows([("Bicycles", "One bicycle for each", "2019"), ("", "passenger, if there is room", "")], 134, step=14)
    page.rows([("Dogs", "On a lead, and not on", "2021"), ("", "the upper deck", "")], 174, step=14)
    assert grid(only(page.data())) == [
        ("Rule", "Meaning", "Since"),
        ("Bicycles", "One bicycle for each passenger, if there is room", "2019"),
        ("Dogs", "On a lead, and not on the upper deck", "2021"),
    ]


def test_rows_in_groups_between_lines_stay_rows():
    page = Page().line(100).line(120).line(154).line(188)
    page.rows([("Boat", "Trips", "Seats")], 114)
    page.rows([("Heron", "310", "120"), ("Otter", "290", "80")], 133)
    page.rows([("Swan", "120", "64"), ("Teal", "115", "64")], 167)
    assert [row[0] for row in grid(only(page.data()))] == ["Boat", "Heron", "Otter", "Swan", "Teal"]


def test_lines_drawn_in_pieces_under_the_columns():
    page = Page().line(100).line(120)
    page.rows([*ROWS, ("Total", "2,012", "2,133")], 114)
    for down in (170, 186):
        page.line(down, 215, 300).line(down, 375, 460)
    assert grid(only(page.data())) == [*ROWS, ("Total", "2,012", "2,133")]


def test_names_over_groups_of_columns():
    columns = (60, 180, 260, 340, 420)
    page = Page().line(100).line(134).line(190).centred(230, 113, "Weekday").centred(390, 113, "Weekend")
    page.line(117, 175, 290).line(117, 335, 450)
    page.rows([("Pier", "2024", "2025", "2024", "2025"), ("North", "11", "12", "13", "14"), ("South", "21", "22", "23", "24")], 129, columns=columns)
    table = only(page.data())
    assert table.header_row_count() == 2
    assert grid(table)[:2] == [("", "Weekday", None, "Weekend", None), ("Pier", "2024", "2025", "2024", "2025")]
    assert table.to_markdown().splitlines()[0] == "| Pier | Weekday / 2024 | Weekday / 2025 | Weekend / 2024 | Weekend / 2025 |"


def test_a_line_under_several_names_groups_none_of_them():
    page = Page().line(100).line(134).line(190).line(117, 215, 500)
    page.rows([("Cost", "2024", "2025"), ("", "Trips", "Trips")], 113).rows(ROWS[1:], 150)
    assert grid(only(page.data()))[:2] == [("Cost", "2024", "2025"), ("", "Trips", "Trips")]


def test_a_name_at_the_start_of_its_group_is_over_all_of_it():
    columns = (60, 180, 260, 340, 420)
    page = Page().line(100).line(134).line(174).line(117, 175, 290).line(117, 335, 450)
    page.rows([("", "Week", "", "Weekend", ""), ("Pier", "2024", "2025", "2024", "2025")], 113, columns=columns)
    page.rows([("North", "11", "12", "13", "14"), ("South", "21", "22", "23", "24")], 148, columns=columns)
    assert grid(only(page.data()))[0] == ("", "Week", None, "Weekend", None)


def test_names_as_close_as_words_go_to_their_columns():
    page = Page().line(100).line(120).line(170)
    names = ["Passengers", "Cancelled", "Punctuality"]
    page.canvas.setFont("Helvetica", 10)
    page.text(60, 114, "Pier")
    middles, left = [], 200
    for name in names:
        width = page.canvas.stringWidth(name, "Helvetica", 10)
        middles.append(left + width / 2)
        page.text(left, 114, name)
        left += width + 4
    for at, row in enumerate([("North", "81", "12", "98"), ("South", "72", "15", "97"), ("West", "63", "11", "99")]):
        page.text(60, 134 + at * 16, row[0])
        for middle, value in zip(middles, row[1:]):
            page.centred(middle, 134 + at * 16, value)
    assert grid(only(page.data()))[0] == ("Pier", *names)


def test_a_note_over_several_columns_stays_whole():
    page = Page().line(100).line(120).line(190)
    page.rows(ROWS[:1], 114).centred(310, 134, "(all amounts are in thousands of euros, before tax)").rows(ROWS[1:], 150)
    rows = grid(only(page.data()))
    assert rows[1] == ("", "(all amounts are in thousands of euros, before tax)", None) and rows[2:] == ROWS[1:]


def test_a_remark_over_two_columns_of_a_long_table():
    columns = (60, 180, 260, 340)
    rows = [("Boat", "Trips", "Seats", "Crew"), *((f"Boat {at}", str(at), str(2 * at), str(3 * at)) for at in range(1, 13))]
    rows[5] = ("Boat 5", "not in use for most of this year", "", "15")
    table = only(Page().table(rows=rows, columns=columns).data())
    assert table.column_count == 4 and grid(table)[5] == ("Boat 5", "not in use for most of this year", None, "15")


def test_words_written_sideways_are_not_lost():
    rows = grid(only(Page().table().sideways(300, 168, "First estimate").data()))
    assert rows == [*ROWS[:2], ("Energy and fuel", "First estimate 388", "301"), ROWS[3]]
    rows = grid(only(Page().table().sideways(300, 136, "Up").sideways(450, 152, "Up").data()))
    assert rows == [ROWS[0], ("Staff", "1,410 Up", "1,586"), ("Energy and fuel", "388", "301 Up"), ROWS[3]]


def test_a_group_title_between_lines_and_a_name_on_two_lines():
    page = Page().line(100).line(134).line(152).line(206)
    page.rows([("Boat", "Trips", "Seats"), ("", "in 2025", "")], 113, step=14).centred(275, 146, "Electric boats")
    page.rows([("Heron", "310", "120"), ("Otter", "290", "80"), ("Swan", "120", "64")], 166)
    rows = grid(only(page.data()))
    assert rows[0] == ("Boat", "Trips in 2025", "Seats") and "Electric boats" in rows[1] and len(rows) == 5


def test_a_drawn_bar_between_columns_and_a_framed_row():
    rows = [("Model", "Size", "Score"), ("Small one", "3B", "71"), ("Large one", "72B", "84"), ("Ours, large", "7B", "93")]
    page = Page().table(rows=rows, columns=(60, 114, 380))
    for at in range(4):
        page.bar(112, 103 + at * 16, 117 + at * 16)
    page.canvas.rect(50, SIZE - 168, 450, 15)  # Closed on all sides, like a table of its own.
    page.bar(300, 153, 168)
    data = page.data()
    assert len(layout_tables(data)) == 1
    assert grid(only(data)) == rows


@pytest.mark.parametrize("cells", [((50, 500),), ((50, 210), (210, 370), (370, 500))], ids=["whole", "by cell"])
@pytest.mark.parametrize("shaded", [(0,), (0, 1, 3), (1, 3), (0, 2)], ids=str)
def test_shaded_rows_are_rows_of_the_table(cells, shaded):
    page = Page()
    for at in shaded:
        page.shade(100 if at == 0 else 104 + 16 * at, 20 if at == 0 else 16, cells)
    assert grid(only(page.table().data())) == ROWS


def test_a_raised_mark_is_in_its_row():
    page = Page().table()
    page.text(92, 126, "a", size=6)
    rows = grid(only(page.data()))
    assert len(rows) == 4 and rows[1][1:] == ROWS[1][1:]


def test_a_picture_in_a_cell_is_named_by_it():
    page = Page().table()
    page.canvas.drawImage(utils.ImageReader(Image.new("RGB", (20, 20), "red")), 150, SIZE - 135, 10, 10)
    data = page.data()
    (picture,) = [r.id for r in NativePdfLayoutAnalyzer().analyze(data).regions if r.kind == "image"]
    assert [(c.row, c.column) for c in only(data).cells if c.image_region_ids == (picture,)] == [(1, 0)]


def test_two_tables_stay_two():
    one_above_the_other = Page().table(100).text(50, 190, "Table 2. Costs of the second boat").table(200).data()
    assert [grid(table) for table in extracted(one_above_the_other)] == [ROWS, ROWS]
    short = [row[:2] for row in ROWS]
    side_by_side = Page().table(rows=short, columns=(60, 200), right=270).table(rows=short, columns=(330, 470), left=320, right=540).data()
    assert [grid(table) for table in extracted(side_by_side)] == [short, short]


def test_two_tables_without_a_caption_between_them_stay_two():
    data = Page().table(100).table(176, left=40, right=540).data()
    assert [grid(table) for table in extracted(data)] == [ROWS, ROWS]


def test_a_short_text_between_two_tables_of_the_same_width_keeps_them_apart():
    data = Page().table(100).text(50, 188, "The next boat was used less.").table(200).data()
    assert [grid(table) for table in extracted(data)] == [ROWS, ROWS]
    kinds = [region.kind for region in NativePdfLayoutAnalyzer().analyze(data).regions]
    assert kinds == ["table", "text", "table"]


def test_a_source_line_with_a_line_under_it_is_not_part_of_the_table():
    data = Page().table().text(50, 182, "Source: the harbour office").line(188).data()
    (region,) = layout_tables(data)
    assert region.bbox[3] == pytest.approx(170, abs=1) and grid(only(data)) == ROWS


def test_columns_of_text_under_the_table_are_not_part_of_it():
    page = Page().table()
    for down in range(195, 560, 13):
        page.text(50, down, PROSE[:44]).text(285, down, PROSE[:40])
    data = page.line(575).data()
    assert [region.bbox[3] for region in layout_tables(data)] == [pytest.approx(170, abs=1)]
    assert grid(only(data)) == ROWS


def test_an_underlined_link_under_the_table_is_not_part_of_it():
    page = Page().table().text(50, 185, "More figures are on our page").line(187, 120, 180)
    assert grid(only(page.data())) == ROWS


def magazine():
    page = Page().line(40).text(55, 52, "River Review").text(420, 52, "March 2026").line(60).line(580)
    for down in range(80, 560, 13):
        for left in (55, 210, 365):
            page.text(left, down, PROSE[:28])
    return page


def headings():
    page = Page()
    for top in (100, 220, 340):
        page.text(50, top - 5, "A section").line(top)
        for at in range(5):
            page.text(50, top + 15 + 13 * at, PROSE)
    return page


def form():
    page = Page()
    for at in range(6):
        page.text(50, 112 + 25 * at, "Name of the applicant, and the address").line(115 + 25 * at)
    return page


def chart():
    page = Page()
    for at in range(6):
        page.line(100 + 40 * at).text(20, 103 + 40 * at, str(100 - 20 * at))
    for at, (left, down) in enumerate(zip(range(80, 480, 50), (130, 190, 170, 250, 230, 120, 210, 270))):
        page.text(left, down, str(40 + at)).text(left, 315, f"Q{at + 1}")
    return page


def boxes_of_text():
    page = Page()
    for top in (100, 160, 220):
        page.canvas.rect(50, SIZE - top - 45, 450, 45)
        page.text(60, top + 18, PROSE).text(60, top + 32, PROSE)
    return page


def table_with_two_lines():
    return Page().rows(ROWS, 114).line(120).line(172)


@pytest.mark.parametrize("page", [magazine, headings, form, chart, boxes_of_text, table_with_two_lines])
def test_other_pages_with_lines_have_no_table(page):
    data = page().data()
    assert not layout_tables(data) and not extracted(data, layout=False)


def test_boxes_apart_from_each_other_stay_apart():
    page = Page()
    for at, row in enumerate([("Name", "Date"), ("Street", "City"), ("Phone", "Mail")]):
        page.canvas.rect(50, SIZE - 120 - 40 * at, 450, 20)
        page.bar(250, 100 + 40 * at, 120 + 40 * at)
        page.rows([row], 114 + 40 * at, columns=(60, 260))
    assert [(table.method, len(grid(table))) for table in extracted(page.data())] == [("ruled", 1)] * 3


def test_a_table_with_closed_cells_between_page_lines_stays_as_it_is():
    page = Page().line(40).text(55, 52, "Yearly report").text(420, 52, "Page 4").line(60)
    for down in range(100, 181, 20):
        page.line(down)
    for left in (50, 210, 370, 500):
        page.bar(left, 100, 180)
    data = page.rows(ROWS, 114, step=20).line(200).data()
    table = only(data)
    assert table.method == "ruled" and grid(table) == ROWS and len(layout_tables(data)) == 1
