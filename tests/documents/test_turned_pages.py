"""PDF text is read in the direction it is written, whatever the page's stored turn (/Rotate) says."""

from io import BytesIO

import pikepdf
import pytest

from raggae.documents.layout_analysis import NativePdfLayoutAnalyzer
from raggae.documents.shared.pdf_geometry import main_turn, text_turn
from raggae.documents.table_extractor import PdfplumberTableExtractor
from raggae.documents.text_reader import (
    MarkItDownPdfTextReader,
    PdfiumTextReader,
    PdfminerTextReader,
    PdfplumberTextReader,
    PyMuPdf4LlmTextReader,
    PyMuPdfTextReader,
    PypdfTextReader,
)

canvas = pytest.importorskip("reportlab.pdfgen.canvas")

LINES = ["The boats left on time", "and came back at noon"]
TURNS = (0, 90, 180, 270)
# Draws a 600 x 600 page turned, so that a viewer that applies /Rotate shows it upright.
DRAWN = {0: "1 0 0 1 0 0", 90: "0 1 -1 0 600 0", 180: "-1 0 0 -1 600 600", 270: "0 -1 1 0 0 600"}
WHOLE_PAGE_READERS = (MarkItDownPdfTextReader, PyMuPdf4LlmTextReader, PypdfTextReader)
REGION_READERS = (PdfplumberTextReader, PdfminerTextReader, PdfiumTextReader, PyMuPdfTextReader)


def page(*, lines=LINES, sideways="", up=200, ruled=False):
    output = BytesIO()
    drawn = canvas.Canvas(output, pagesize=(600, 600), invariant=1)
    drawn.setFont("Helvetica", 12)
    for at, line in enumerate(lines):
        drawn.drawString(60, 500 - 15 * at, line)
    if ruled:
        for at in range(3):
            drawn.line(50, 400 - 20 * at, 450, 400 - 20 * at)
        for left in (50, 250, 450):
            drawn.line(left, 360, left, 400)
        for left, down, text in ((60, 386, "Boat"), (260, 386, "Trips made"), (60, 366, "Heron"), (260, 366, "1,410")):
            drawn.drawString(left, down, text)
    if sideways:
        drawn.translate(40, up)
        drawn.rotate(90)
        drawn.drawString(0, 0, sideways)
    drawn.save()
    return output.getvalue()


def turned(data, *, drawn=0, rotate=0):
    """The page with its content drawn turned, and with that /Rotate."""
    with pikepdf.open(BytesIO(data)) as document, BytesIO() as output:
        only = document.pages[0]
        only.contents_add(f"q {DRAWN[drawn]} cm".encode(), prepend=True)
        only.contents_add(b"Q")
        only.obj.Rotate = rotate
        document.save(output)
        return output.getvalue()


def words(result):
    assert result.outcome == "success"
    return " ".join(" ".join(block.text for block in result.blocks).split())


@pytest.mark.parametrize("reader", WHOLE_PAGE_READERS + REGION_READERS)
@pytest.mark.parametrize("turn", TURNS)
def test_a_page_stored_turned_is_read_as_shown(reader, turn):
    if reader is PyMuPdf4LlmTextReader:
        pytest.importorskip("pymupdf4llm")
    assert words(reader().read(turned(page(), drawn=turn, rotate=turn))) == " ".join(LINES)


# Not pdfium: it orders the lines of such a page its own way.
@pytest.mark.parametrize(
    "reader", [reader for reader in WHOLE_PAGE_READERS + REGION_READERS if reader is not PdfiumTextReader]
)
@pytest.mark.parametrize("turn", TURNS[1:])
@pytest.mark.parametrize("by", ["drawn", "rotate"])
def test_a_page_that_shows_sideways_is_read_too(reader, turn, by):
    assert words(reader().read(turned(page(), **{by: turn}))) == " ".join(LINES)


@pytest.mark.parametrize("reader", REGION_READERS)
@pytest.mark.parametrize("turn", TURNS)
def test_by_region(reader, turn):
    data = turned(page(), drawn=turn, rotate=turn)
    layout = NativePdfLayoutAnalyzer().analyze(data)
    assert words(reader().read(data, layout=layout)) == " ".join(LINES)


@pytest.mark.parametrize("turn", TURNS)
def test_a_table_on_a_page_stored_turned(turn):
    data = turned(page(ruled=True), drawn=turn, rotate=turn)
    for layout in (None, NativePdfLayoutAnalyzer().analyze(data)):
        (table,) = PdfplumberTableExtractor().extract(data, layout=layout).tables
        assert [cell.text for cell in table.cells] == ["Boat", "Trips made", "Heron", "1,410"]


@pytest.mark.parametrize(("reader", "between"), [(PdfplumberTextReader, "\n"), (PdfminerTextReader, "\n\n")])
@pytest.mark.parametrize("rotate", TURNS)
def test_sideways_text_beside_upright_text_is_apart_from_it(reader, between, rotate):
    (block,) = reader().read(turned(page(sideways="Draft of March"), drawn=rotate, rotate=rotate)).blocks
    assert block.text == between.join(["\n".join(LINES), "Draft of March"])
    # What starts higher on the page as shown comes first.
    (block,) = reader().read(turned(page(sideways="Draft of March", up=480), drawn=rotate, rotate=rotate)).blocks
    assert block.text == between.join(["Draft of March", "\n".join(LINES)])


@pytest.mark.parametrize(
    ("matrix", "turn"),
    [
        ((12, 0, 0, 12, 60, 500), 0),
        ((12, 0, 4, 12, 0, 0), 0),  # slanted
        ((-12, 0, 0, 12, 0, 0), 0),  # mirrored
        ((9, 5, -5, 9, 0, 0), 0),  # a little uphill
        ((0, -1, 1, 0, 0, 0), 90),
        ((-1, 0, 0, -1, 0, 0), 180),
        ((0, 1, -1, 0, 0, 0), 270),
        ((0, 1, 1, 0, 0, 0), 0),  # turned and mirrored
        ((0, -1, -1, 0, 0, 0), 0),
    ],
)
def test_the_turn_of_a_text_matrix(matrix, turn):
    assert text_turn(matrix) == turn


def test_most_characters_decide_a_pages_turn():
    assert main_turn([90, 0, 90]) == 90
    assert main_turn([270, 0]) == 0 and main_turn([]) == 0
