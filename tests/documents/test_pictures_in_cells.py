"""A picture inside a table's cell is described first, told in its cell, and placed right after its table."""

import asyncio
import base64
from io import BytesIO

import pytest
from PIL import Image

from raggae.documents import table_extractor
from raggae.documents.image_extractor.models import ExtractedImage, ImageExtractResult
from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.sequencing import ContentSequencer
from raggae.documents.table_extractor import DocumentTableExtractor, ExtractedTable, TableCell
from raggae.documents.table_extractor.models import LazyCells, TableExtractResult
from raggae.documents.table_extractor.utils import pictures_by_cell
from raggae.documents.text_reader.models import TextBlock, TextReadResult
from raggae.documents.unification import ContentUnifier
from raggae.documents.unification.tables import table_parts, with_pictures

COLOURS = {"red": (255, 0, 0), "blue": (0, 0, 255)}


def png(colour, size=(60, 60)):
    with BytesIO() as output:
        Image.new("RGB", size, COLOURS[colour]).save(output, "PNG")
        return output.getvalue()


def url(colour):
    return "data:image/png;base64," + base64.b64encode(png(colour)).decode()


class Captioner:
    """Tells a picture by its colour, and keeps what it was asked, in order."""

    def __init__(self, failing=()):
        self.asked = []
        self._failing = failing

    def describe_image(self, image, *, caption=None):
        with Image.open(BytesIO(image)) as picture:
            colour = "red" if picture.convert("RGB").getpixel((0, 0)) == COLOURS["red"] else "blue"
        self.asked.append(colour)
        if colour in self._failing:
            raise RuntimeError("refused")
        return f"A {colour} square.\nIt is plain."

    def describe_table(self, table):
        self.asked.append(table)
        return "A table."

    def describe_columns(self, summary):
        self.asked.append(summary)
        return "A long table.", {}

    async def describe_image_async(self, image, *, caption=None):
        await asyncio.sleep(0)
        return self.describe_image(image)

    async def describe_table_async(self, table):
        return self.describe_table(table)

    async def describe_columns_async(self, summary):
        return self.describe_columns(summary)


# One small document per format: "red" in the cell (1, 1), "blue" after "dusty" in (2, 1).


def html_file(path):
    path.write_text(
        "<p>Before.</p><table><tr><th>Room</th><th>Photo</th></tr>"
        f"<tr><td>Hall</td><td><img src='{url('red')}'></td></tr><tr><td>Attic</td><td>dusty <img src='{url('blue')}'></td></tr></table><p>After.</p>"
    )


def md_file(path):
    path.write_text(f"Before.\n\n| Room | Photo |\n|---|---|\n| Hall | ![]({url('red')}) |\n| Attic | dusty ![]({url('blue')}) |\n\nAfter.\n")


def docx_file(path):
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Before.")
    table = document.add_table(3, 2)
    for row, texts in enumerate([("Room", "Photo"), ("Hall", ""), ("Attic", "dusty")]):
        for column, text in enumerate(texts):
            table.cell(row, column).text = text
    for row, colour in ((1, "red"), (2, "blue")):
        table.cell(row, 1).paragraphs[0].add_run().add_picture(BytesIO(png(colour)))
    document.add_paragraph("After.")
    document.save(path)


def xlsx_file(path, rows=((("Room"), "Photo"), ("Hall", None), ("Attic", "dusty")), at=("B2", "B3")):
    openpyxl = pytest.importorskip("openpyxl")
    from openpyxl.drawing.image import Image as Picture

    workbook = openpyxl.Workbook()
    for row in rows:
        workbook.active.append(row)
    for cell, colour in zip(at, ("red", "blue")):
        workbook.active.add_image(Picture(BytesIO(png(colour))), cell)
    workbook.save(path)


def pptx_file(path):
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    presentation = pptx.Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    table = slide.shapes.add_table(3, 2, Inches(1), Inches(1), Inches(6), Inches(3)).table
    for row, texts in enumerate([("Room", "Photo"), ("Hall", ""), ("Attic", "dusty")]):
        for column, text in enumerate(texts):
            table.cell(row, column).text = text
    for top, colour in ((2.1, "red"), (3.1, "blue")):
        slide.shapes.add_picture(BytesIO(png(colour)), Inches(5), Inches(top), Inches(0.8), Inches(0.8))
    presentation.save(path)


def pdf_file(path):
    pytest.importorskip("reportlab")
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Image as Picture
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

    style = getSampleStyleSheet()["Normal"]
    rows = [["Room", "Photo"], ["Hall", Picture(BytesIO(png("red")), 50, 50)], ["Attic", [Paragraph("dusty", style), Picture(BytesIO(png("blue")), 50, 50)]]]
    table = Table(rows, colWidths=[200, 200], style=[("GRID", (0, 0), (-1, -1), 1, "black")])
    SimpleDocTemplate(str(path)).build([Paragraph("Before. " * 20, style), table, Paragraph("After. " * 20, style)])


FILES = {"html": html_file, "md": md_file, "docx": docx_file, "xlsx": xlsx_file, "pptx": pptx_file, "pdf": pdf_file}

WORKERS = {"html": "Html", "md": "Markdown", "docx": "Docx", "xlsx": "Xlsx", "pptx": "Pptx", "pdf": "Pdfplumber"}


def run(path, captioner=None, **options):
    return DocumentPipeline(unifier=ContentUnifier(captioner), chunker=False, **options).run(path, document_id="d")


@pytest.mark.parametrize("format_", FILES)
def test_a_description_is_written_in_its_cell_in_every_format(tmp_path, format_):
    path = tmp_path / f"rooms.{format_}"
    FILES[format_](path)
    captioner = Captioner()
    result = run(path, captioner)

    (table,) = result.tables.tables
    regions = [image.region_id for image in result.images.images]
    assert table.image_cells() == {(1, 1): (regions[0],), (2, 1): (regions[1],)}
    assert [cell.text.strip() for cell in table.cells if cell.image_region_ids] == ["", "dusty"]

    kinds = [item.kind for item in result.sequence.items]
    start = kinds.index("table")
    assert kinds[start : start + 3] == ["table", "image", "image"]

    # The pictures come first; then the table, with their descriptions on one line each.
    assert captioner.asked[:2] == ["red", "blue"] and len(captioner.asked) == 3
    assert "<td>[image: A red square. It is plain.]</td>" in captioner.asked[2]
    assert "<td>dusty [image: A blue square. It is plain.]</td>" in captioner.asked[2]

    # The pictures keep contents of their own, and the asset's cells their own text.
    told = [content for content in result.contents if content.metadata.assets]
    assert [content.metadata.assets[0].kind for content in told] == ["table", "image", "image"]
    assert "A red square." in told[1].text and "A blue square." in told[2].text
    assert "[image:" not in told[0].metadata.assets[0].table.model_dump_json()


def test_a_text_next_to_a_table_is_no_caption_of_a_picture_in_it(tmp_path):
    path = tmp_path / "rooms.pdf"
    pdf_file(path)
    result = run(path)
    assert [item.kind for item in result.sequence.items] == ["text", "table", "image", "image", "text"]
    pictures = {image.region_id for image in result.images.images}
    links = [link for link in result.layout.relationships.relationships if link.kind == "caption_candidate"]
    assert not pictures & {link.target_region_id for link in links}


@pytest.mark.parametrize("format_", FILES)
def test_async_gives_the_same(tmp_path, format_):
    path = tmp_path / f"rooms.{format_}"
    FILES[format_](path)
    captioner = Captioner()
    pipeline = DocumentPipeline(unifier=ContentUnifier(captioner), chunker=False)
    result = asyncio.run(pipeline.run_async(path, document_id="d"))
    assert result.contents == run(path, Captioner()).contents
    assert "[image: A red square. It is plain.]" in captioner.asked[-1]


@pytest.mark.parametrize("format_", FILES)
def test_without_a_layout_a_cell_names_no_pictures(tmp_path, format_):
    path = tmp_path / f"rooms.{format_}"
    FILES[format_](path)
    assert not DocumentTableExtractor().extract(path).tables[0].image_cells()
    # With one, asking for the table alone is enough.
    layout = DocumentLayoutAnalyzer().analyze(path).layout
    (region,) = [region.id for region in layout.regions if region.kind == "table"]
    worker = getattr(table_extractor, f"{WORKERS[format_]}TableExtractor")()
    (table,) = worker.extract(path, layout=layout, region_ids=[region]).tables
    assert len(table.image_cells()) == 2
    assert ExtractedTable.model_validate_json(table.model_dump_json()) == table


def test_a_picture_without_a_description_leaves_its_cell_as_it_is(tmp_path):
    path = tmp_path / "rooms.html"
    html_file(path)
    captioner = Captioner(failing=("red",))
    result = run(path, captioner)
    assert "<td>Hall</td><td></td>" in captioner.asked[-1] and "[image: A blue" in captioner.asked[-1]
    assert [finding.code for finding in result.unification.findings] == ["unification.description_failed"]
    # Without a captioner nothing is described, so nothing is added.
    assert "[image:" not in "".join(content.text for content in run(path).contents)


def tables(path):
    layout = DocumentLayoutAnalyzer().analyze(path).layout
    return DocumentTableExtractor().extract(path, layout=layout).tables


def test_word_merged_cells_nested_tables_and_several_pictures(tmp_path):
    docx = pytest.importorskip("docx")
    document = docx.Document()
    table = document.add_table(3, 3)
    table.cell(0, 0).text = "Room"
    for colour in ("red", "blue"):
        table.cell(0, 1).paragraphs[0].add_run().add_picture(BytesIO(png(colour)))
    # Pictures in both rows of a vertical merge belong to the one cell it makes.
    for row, colour in ((1, "red"), (2, "blue")):
        table.cell(row, 0).paragraphs[0].add_run().add_picture(BytesIO(png(colour, (50, 50))))
    table.cell(1, 0).merge(table.cell(2, 0))
    inner = table.cell(2, 2).add_table(1, 1)
    inner.cell(0, 0).paragraphs[0].add_run("in").add_picture(BytesIO(png("red", (40, 40))))
    document.save(tmp_path / "a.docx")
    (found,) = tables(tmp_path / "a.docx")
    assert {at: len(regions) for at, regions in found.image_cells().items()} == {(0, 1): 2, (1, 0): 2, (2, 2): 1}


def test_markdown_pictures_are_told_apart_in_a_row_and_across_tables(tmp_path):
    row = f"| ![]({url('red')}) ![]({url('blue')}) | x | ![](file:///c.png) |"
    path = tmp_path / "a.md"
    path.write_text(f"> | a | b | c |\n> |---|---|---|\n> {row}\n\ntext ![](p.png)\n\n| d | e |\n|---|---|\n| y | ![](q.png) |\n")
    layout = DocumentLayoutAnalyzer().analyze(path).layout
    pictures = [region.id for region in layout.regions if region.kind == "image"]
    first, second = tables(path)
    assert first.image_cells() == {(1, 0): (pictures[0], pictures[1]), (1, 2): (pictures[2],)}
    assert second.image_cells() == {(1, 1): (pictures[4],)}


def test_a_picture_belongs_to_the_cell_that_holds_more_than_half_of_it():
    cells = {(0, 0): (0, 0, 100, 50), (0, 1): (100, 0, 200, 50), (1, 0): (0, 50, 200, 100)}
    pictures = [
        ("inside", (10, 10, 40, 40)),
        ("leaning", (80, 10, 160, 40)),
        ("halved", (90, 10, 110, 40)),
        ("background", (0, 0, 200, 100)),
        ("beside", (210, 10, 240, 40)),
        ("second", (50, 10, 90, 40)),
    ]
    assert pictures_by_cell(cells, pictures) == {(0, 0): ("inside", "second"), (0, 1): ("leaning",)}


def test_powerpoint_merged_cells_and_pictures_on_other_slides(tmp_path):
    pptx = pytest.importorskip("pptx")
    from pptx.util import Inches

    presentation = pptx.Presentation()
    for slide_number in range(2):
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        table = slide.shapes.add_table(2, 2, Inches(1), Inches(1), Inches(4), Inches(2)).table
        table.cell(0, 0).text = f"Rooms {slide_number}"
        table.cell(0, 0).merge(table.cell(0, 1))
        if slide_number:  # In the middle of the merged cell, over the line between its columns.
            slide.shapes.add_picture(BytesIO(png("red")), Inches(2.6), Inches(1.1), Inches(0.8), Inches(0.8))
        slide.shapes.add_picture(BytesIO(png("blue")), Inches(6), Inches(1.1), Inches(0.8), Inches(0.8))
    presentation.save(tmp_path / "a.pptx")
    first, second = tables(tmp_path / "a.pptx")
    assert not first.image_cells() and list(second.image_cells()) == [(0, 0)]


def test_excel_merged_cells_other_sheets_and_pictures_outside_the_table(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    from openpyxl.drawing.image import Image as Picture

    workbook = openpyxl.Workbook()
    for sheet in (workbook.active, workbook.create_sheet("Other")):
        for row in (["Room", "Photo", "Size"], ["Hall", None, 40], ["Attic", None, 12]):
            sheet.append(row)
    sheet = workbook.active
    sheet.merge_cells("B2:B3")
    for cell in ("B3", "F2"):
        sheet.add_image(Picture(BytesIO(png("red"))), cell)
    workbook.save(tmp_path / "a.xlsx")
    first, second = tables(tmp_path / "a.xlsx")
    assert list(first.image_cells()) == [(1, 1)] and not second.image_cells()


def test_a_pdf_row_with_only_a_picture_is_kept(tmp_path):
    pytest.importorskip("reportlab")
    from raggae.documents.table_extractor.pdf import PdfplumberTableExtractor

    cells = [
        TableCell(row=0, column=0, text="Room"),
        TableCell(row=1, column=0, text=""),
        TableCell(row=2, column=0, text="", image_region_ids=("r1",)),
    ]
    kept, count = PdfplumberTableExtractor._text_rows(cells, 3)
    assert count == 2 and [(cell.row, cell.image_region_ids) for cell in kept] == [(0, ()), (1, ("r1",))]


# What the unifier and the sequencer do with the cells' pictures, whatever the format.


def picture(region, colour="red"):
    return ExtractedImage(data=png(colour), media_type="image/png", width=60, height=60, method="original", region_id=region)


def grid(rows, images=None, region="t"):
    images = images or {}
    return ExtractedTable(
        cells=tuple(
            TableCell(row=r, column=c, text=text, header=r == 0, image_region_ids=images.get((r, c), ()))
            for r, row in enumerate(rows)
            for c, text in enumerate(row)
        ),
        row_count=len(rows),
        column_count=len(rows[0]),
        method="declared",
        region_id=region,
    )


def sequence(*contents):
    kinds = {TextBlock: [], ExtractedImage: [], ExtractedTable: []}
    for content in contents:
        kinds[type(content)].append(content)
    results = [
        TextReadResult(reader="t", outcome="success", blocks=tuple(kinds[TextBlock])),
        ImageExtractResult(extractor="i", outcome="success", images=tuple(kinds[ExtractedImage])),
        TableExtractResult(extractor="g", outcome="success", tables=tuple(kinds[ExtractedTable])),
    ]
    return ContentSequencer().sequence(results)


def test_pictures_follow_their_own_table_cell_by_cell():
    first = grid([["a", "b"], ["c", "d"]], {(1, 0): ("p3",), (0, 1): ("p2", "p1")}, "t1")
    second = grid([["e"], ["f"]], {(1, 0): ("p4", "p1")}, "t2")
    pictures = [picture(name) for name in ("p1", "p2", "p3", "p4", "alone")]
    order = [item.content.region_id for item in sequence(*pictures, first, second, TextBlock(text="x", region_id="x")).items]
    assert order == ["x", "alone", "t1", "p2", "p1", "p3", "t2", "p4"]


def test_one_picture_in_two_cells_is_described_once_and_told_in_both():
    table = grid([["Room", "Photo"], ["Hall", ""], ["Attic", ""]], {(1, 1): ("p1",), (2, 1): ("p2",)})
    captioner = Captioner()
    ContentUnifier(captioner).unify(sequence(picture("p1"), picture("p2"), table))
    assert captioner.asked[:-1] == ["red"] and captioner.asked[-1].count("[image: A red square.") == 2


def test_only_the_tables_that_hold_pictures_come_last():
    plain, holding = grid([["a"], ["plain"]], region="t1"), grid([["b"], ["held"]], {(1, 0): ("p1",)}, "t2")
    captioner = Captioner()
    ContentUnifier(captioner).unify(sequence(holding, plain, picture("p1")))
    assert ["held" in asked for asked in captioner.asked] == [False, False, True]
    # A region that gave no picture is not waited for.
    captioner = Captioner()
    ContentUnifier(captioner).unify(sequence(grid([["b"], ["held"]], {(1, 0): ("gone",)}), plain))
    assert ["held" in asked for asked in captioner.asked] == [True, False]


LONG = [["Room", "Visits", "Photo"], *([f"Room {number}", str(number), ""] for number in range(20))]


@pytest.mark.parametrize("lazy", [False, True])
def test_a_long_tables_columns_tell_the_pictures_and_keep_their_numbers(lazy):
    table = grid(LONG, {(1, 2): ("p1",), (2, 2): ("p2",), (3, 1): ("p1",), (4, 0): ("p2",)})
    if lazy:
        cells = LazyCells(lambda: iter([tuple(row) for row in LONG]), length=63, header_rows=1, images=table.image_cells())
        assert cells == table.cells and tuple(cells) == table.cells
        table = table.model_copy(update={"cells": cells})
    captioner = Captioner()
    result = ContentUnifier(captioner).unify(sequence(picture("p1"), picture("p2", "blue"), table))
    summary = captioner.asked[-1]
    assert "Visits: number, 0 to 19" in summary
    assert "Photo: text, 2 different values: [image: A red square. It is plain.], [image: A blue square. It is plain.], 18 missing" in summary
    assert "Room 0,0,[image: A red square. It is plain.]" in summary
    columns = result.contents[0].metadata.assets[0].columns
    assert [column.type_ for column in columns] == ["text", "number", "text"]


def test_with_pictures_leaves_the_table_alone_without_descriptions():
    table = grid(LONG, {(1, 2): ("p1",)})
    assert with_pictures(table, {}) is table and with_pictures(table, {"other": "x"}) is table
    assert with_pictures(table, {"p1": "A lamp."}).cells[5].text == "[image: A lamp.]"
    assert table_parts(table)[0].columns[2].values == "no values"


def test_a_long_excel_table_is_still_read_later(tmp_path):
    path = tmp_path / "a.xlsx"
    xlsx_file(path, rows=[("Room", "Photo", "Size"), *((f"Room {n}", None, n) for n in range(4000))], at=("B2", "B4001"))
    captioner = Captioner()
    result = run(path, captioner)
    (table,) = result.tables.tables
    assert isinstance(table.cells, LazyCells) and list(table.image_cells()) == [(1, 1), (4000, 1)]
    assert "2 different values: [image: A red square. It is plain.], [image: A blue square. It is plain.], 3998 missing" in captioner.asked[-1]
    assert table.cells[4].image_region_ids and not table.cells[4].text


def test_a_table_waits_for_its_pictures_and_errors_still_stop_the_run():
    table = grid([["b"], ["held"]], {(1, 0): ("p1",)})

    class Broken(Captioner):
        async def describe_image_async(self, image, *, caption=None):
            raise ConnectionError("down")

    captioner = Broken()
    with pytest.raises(ConnectionError):
        asyncio.run(ContentUnifier(captioner).unify_async(sequence(picture("p1"), table)))
    assert not captioner.asked
