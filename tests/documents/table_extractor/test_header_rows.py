"""Header rows a file does not declare, told by how the rows look, in Word, PowerPoint, HTML and Excel."""

from io import BytesIO

import pytest

from raggae.documents.shared.header_rows import FilledCell, header_rows
from raggae.documents.table_extractor import DocxTableExtractor, HtmlTableExtractor, PptxTableExtractor

GREY, BLUE = "grey", "blue"


def rule(*rows, columns=3, known=False):
    """Rows of cells as (column, look), a merged one as (column, look, width, height); a look is "b", a colour or None."""
    def cells(index):
        found = []
        for column, look, *size in rows[index]:
            width, height = size or (1, 1)
            found.append(FilledCell(column=column, bold=look == "b", colours=frozenset({None if look == "b" else look}),
                                    width=width, height=height, merged=width > 1 or height > 1))
        return found
    return header_rows(cells, len(rows), columns, known=known)


def row(look, *columns):
    return [(column, look) for column in columns or (0, 1, 2)]


@pytest.mark.parametrize("rows,expected", [
    ([row("b"), row(None), row(None)], 1),
    ([row(GREY), row(None)], 1),
    ([row(GREY), row(BLUE), row(None)], 1),
    ([row("b", 1, 2), row(None)], 1),  # an empty corner
    ([row(None), row(None)], 0),
    ([row("b"), row("b")], 0),
    ([[(0, "b"), (1, None)], [(0, "b"), (1, None)]], 0),  # a bold first column
    ([row("b")], 0),
    ([row(GREY), row(None), row(GREY), row(None)], 1),
    ([[(0, GREY), (1, None)], row(None)], 0),
])
def test_a_first_row_unlike_the_next_holds_the_names(rows, expected):
    assert rule(*rows) == expected


TOP = [(0, "b"), (1, "b", 2, 1)]  # A name, then one over two columns.


@pytest.mark.parametrize("rows,expected", [
    ([TOP, row(None, 1, 2), row(None)], 2),  # names just below the merged one
    ([[(0, "b", 1, 2), (1, "b", 2, 1)], row(None, 1, 2), row(None)], 2),
    ([[(1, "b", 2, 1)], row(None), row(None)], 2),  # an empty corner, named below
    ([TOP, row("b"), row(None)], 2),
    ([TOP, row(None), row(None)], 1),  # the second row is data already
    ([TOP, row(None)], 1),
    ([[(0, "b", 3, 1)], row(None), row(None)], 1),  # one name over the whole table
    ([[(0, "b", 3, 1)], row(GREY), row(None)], 2),
    ([[(0, "b", 1, 3), (1, "b", 2, 1)], row("b", 1, 2), row("b", 1, 2), row(None)], 3),
    ([[(0, "b", 1, 4), (1, "b", 2, 1)], row(None, 1, 2), row(None, 1, 2), row(None, 1, 2)], 2),  # a label down the whole table
    ([[(0, None), (1, None, 2, 1)], row(None, 1, 2), row(None)], 0),
])
def test_a_merged_name_has_the_names_of_its_columns_below(rows, expected):
    assert rule(*rows) == expected


def test_known_names_need_no_look():
    assert rule(row(None), row(None), known=True) == 1
    assert rule([(0, None), (1, None, 2, 1)], row(None, 1, 2), row(None), known=True) == 2
    assert rule(row(None), known=True) == 0


def labels(result):
    table, = result.tables
    return list(table.column_labels()), table.header_row_count()


STAFF = [["Name", "Role"], ["Ada", "Lead"], ["Linus", "Support"]]
BOOKINGS = [["Floor", "Bookings", ""], ["", "Adults", "Schools"], ["Ground", "12", "30"], ["First", "8", "15"]]


# Word

docx = pytest.importorskip("docx")


def word_table(rows, look=None, *, look_rows=1, style="Table Grid", merge=False, element=None):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    document = docx.Document()
    if look == "paragraph style":
        document.styles.add_style("Names", 1).font.bold = True
    if look == "character style":
        document.styles.add_style("Loud", 2).font.bold = True
    table = document.add_table(len(rows), len(rows[0]), style=style)
    for y, values in enumerate(rows):
        for x, value in enumerate(values):
            cell = table.cell(y, x)
            run = cell.paragraphs[0].add_run(value)
            if y < look_rows:
                if look == "bold":
                    run.bold = True
                elif look == "paragraph style":
                    cell.paragraphs[0].style = "Names"
                elif look == "character style":
                    run.style = "Loud"
                elif look:
                    shading = OxmlElement("w:shd")
                    shading.set(qn("w:val"), "clear")
                    shading.set(qn("w:fill"), look)
                    cell._tc.get_or_add_tcPr().append(shading)
    if merge:
        table.cell(0, 1).merge(table.cell(0, 2))
    if element is not None:
        element(table)
    output = BytesIO()
    document.save(output)
    return DocxTableExtractor().extract(output.getvalue())


@pytest.mark.parametrize("look", ["bold", "paragraph style", "character style", "D9E2F3"])
def test_a_word_tables_first_row_that_stands_out_is_its_header(look):
    assert labels(word_table(STAFF, look)) == (["Name", "Role"], 1)


@pytest.mark.parametrize("look", [None, "auto", "FFFFFF"])
def test_a_plain_word_table_has_no_header(look):
    # Word's "Header Row" option is on for this grid too, but shows nothing.
    assert labels(word_table(STAFF, look)) == (["Column 1", "Column 2"], 0)


def test_a_word_tables_style_can_show_the_header():
    from docx.oxml.ns import qn

    def option(value=None, hexadecimal=None):
        def change(table):
            look = table._tbl.tblPr.find(qn("w:tblLook"))
            look.attrib.clear()
            if value is not None:
                look.set(qn("w:firstRow"), value)
            if hexadecimal is not None:
                look.set(qn("w:val"), hexadecimal)
        return change

    style = "Light Grid Accent 1"
    assert labels(word_table(STAFF, style=style)) == (["Name", "Role"], 1)
    assert labels(word_table(STAFF, style=style, element=option(hexadecimal="04A0")))[1] == 1
    for off in (option("0", "04A0"), option(hexadecimal="0480"), option(hexadecimal="?"), option()):
        assert labels(word_table(STAFF, style=style, element=off))[1] == 0


def test_a_word_tables_merged_names_have_two_header_rows():
    assert labels(word_table(BOOKINGS, "bold", look_rows=2, merge=True)) == (["Floor", "Bookings / Adults", "Bookings / Schools"], 2)
    assert labels(word_table(BOOKINGS, "bold", merge=True))[1] == 2
    counted = [BOOKINGS[0], ["All", "20", "45"], *BOOKINGS[2:]]
    assert labels(word_table(counted, "bold", merge=True))[1] == 1


def test_a_word_tables_declared_header_rows_are_kept():
    from docx.oxml import OxmlElement

    def repeat_two(table):
        for line in table.rows[:2]:
            line._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))

    assert labels(word_table(STAFF, "bold", element=repeat_two))[1] == 2


# PowerPoint

def slide_table(rows, look=None, *, first_row=False, merge=False):
    pptx = pytest.importorskip("pptx")
    from pptx.dml.color import RGBColor
    from pptx.util import Inches

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    table = slide.shapes.add_table(len(rows), len(rows[0]), 0, 0, Inches(6), Inches(2)).table
    table.first_row = first_row
    for y, values in enumerate(rows):
        for x, value in enumerate(values):
            run = table.cell(y, x).text_frame.paragraphs[0].add_run()
            run.text = value
            if y == 0 and look == "bold":
                run.font.bold = True
            elif y == 0 and look:
                table.cell(y, x).fill.solid()
                table.cell(y, x).fill.fore_color.rgb = RGBColor.from_string(look)
    if merge:
        table.cell(0, 1).merge(table.cell(0, 2))
    output = BytesIO()
    presentation.save(output)
    return PptxTableExtractor().extract(output.getvalue())


@pytest.mark.parametrize("look,first_row,expected", [("bold", False, 1), ("336699", False, 1), ("FFFFFF", False, 0), (None, False, 0), (None, True, 1)])
def test_a_slide_tables_header_is_told_by_its_flag_or_its_look(look, first_row, expected):
    assert labels(slide_table(STAFF, look, first_row=first_row))[1] == expected


def test_a_slide_tables_merged_names_have_two_header_rows():
    assert labels(slide_table(BOOKINGS, first_row=True, merge=True)) == (["Floor", "Bookings / Adults", "Bookings / Schools"], 2)
    counted = [BOOKINGS[0], ["All", "20", "45"], *BOOKINGS[2:]]
    assert labels(slide_table(counted, first_row=True, merge=True))[1] == 1


# HTML

def page(first, rest="<tr><td>Ada</td><td>Lead</td></tr><tr><td>Linus</td><td>Support</td></tr>"):
    return HtmlTableExtractor().extract(f"<table>{first}{rest}</table>".encode())


@pytest.mark.parametrize("first,expected", [
    ("<tr><td><b>Name</b></td><td><strong>Role</strong></td></tr>", 1),
    ("<tr><td><p><b>Na</b><b>me</b></p></td><td style='font-weight: 700'>Role</td></tr>", 1),
    ("<tr style='color: red; FONT-WEIGHT: Bold'><td>Name</td><td>Role</td></tr>", 1),
    ("<tr bgcolor='#ccc'><td>Name</td><td>Role</td></tr>", 1),
    ("<tr><td style='background: #ccc'>Name</td><td style='background-color:#CCC'>Role</td></tr>", 1),
    ("<tr><th>Name</th><td><b>Role</b></td></tr>", 1),
    ("<thead><tr><td>Name</td><td>Role</td></tr></thead>", 1),
    ("<tr><td>Name</td><td>Role</td></tr>", 0),
    ("<tr><td><b>Name</b> of</td><td><b>Role</b></td></tr>", 0),
    ("<tr><th>Name</th><td>Role</td></tr>", 0),
    ("<tr><td><b style='font-weight:normal'>Name</b></td><td><b>Role</b></td></tr>", 0),
    ("<tr bgcolor='white'><td>Name</td><td>Role</td></tr>", 0),
])
def test_an_html_tables_first_row_that_stands_out_is_its_header(first, expected):
    table, = page(first).tables
    assert table.header_row_count() == expected


def test_an_html_tables_merged_names_have_two_header_rows():
    first = "<tr><td rowspan='2'><b>Floor</b></td><td colspan='2'><b>Bookings</b></td></tr><tr><td>Adults</td><td>Schools</td></tr>"
    rest = "<tr><td>Ground</td><td>12</td><td>30</td></tr><tr><td>First</td><td>8</td><td>15</td></tr>"
    assert labels(page(first, rest)) == (["Floor", "Bookings / Adults", "Bookings / Schools"], 2)
