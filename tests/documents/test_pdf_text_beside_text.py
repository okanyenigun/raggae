"""Text blocks of a PDF never share characters, so none is refused, and a table keeps its border column."""

from io import BytesIO

import pytest

from raggae.documents.layout_analysis import NativePdfLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.table_extractor import PdfplumberTableExtractor
from raggae.documents.text_reader import PdfplumberTextReader

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
WORDS = "The boat was charged at night and it lasted for the whole day."


def pdf(*texts, lines=()):
    """One page of 400 x 400 points with (left, distance from the top, size, text), and drawn lines."""
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(400, 400))
    for left, down, size, text in texts:
        page.setFont("Helvetica", size)
        page.drawString(left, 400 - down, text)
    for left, down, right, below in lines:
        page.line(left, 400 - down, right, 400 - below)
    page.save()
    return output.getvalue()


def read(data):
    layout = NativePdfLayoutAnalyzer().analyze(data)
    result = PdfplumberTextReader().read(data, layout=layout)
    assert result.outcome == "success" and not result.findings
    return [" ".join(block.text.split()) for block in result.blocks]


@pytest.mark.parametrize("raised, size", [(7, 5), (6, 6.5), (5, 8), (3, 6.5)])
def test_a_raised_mark_stays_in_its_paragraph(raised, size):
    lines = [(40, 100 + 14 * n, 10, WORDS) for n in range(3)]
    blocks = read(pdf(*lines, (200, 114 - raised, size, "1")))
    assert len(blocks) == 1
    assert blocks[0].count("charged") == blocks[0].count("lasted") == 3 and "1" in blocks[0]


def test_a_paragraph_that_widens_below_a_neighbour_does_not_cover_it():
    beside = [(40, 100 + 14 * n, 10, f"Short line {n} of the text") for n in range(4)]
    below = [(40, 156 + 14 * n, 10, WORDS) for n in range(2)]
    note = [(230, 114, 10, "Figure 1. A boat at the pier")]
    assert read(pdf(*beside, *note, *below)) == [
        " ".join(f"Short line {n} of the text" for n in range(4)),
        "Figure 1. A boat at the pier",
        f"{WORDS} {WORDS}",
    ]


def test_blocks_that_cross_are_read_together_and_turned_text_too():
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(400, 400))
    page.setFont("Helvetica", 10)
    page.drawString(40, 300, WORDS)
    page.saveState()
    page.translate(150, 280)
    page.rotate(90)
    page.drawString(0, 0, "turned words")
    page.restoreState()
    page.save()
    data = output.getvalue()
    layout = NativePdfLayoutAnalyzer().analyze(data)
    result = PdfplumberTextReader().read(data, layout=layout)
    assert len(layout.regions) == 1 and not result.findings
    assert "charged" in result.blocks[0].text


def test_a_plain_paragraph_and_columns_are_as_before():
    left = [(40, 100 + 14 * n, 10, f"Left column line {n}") for n in range(3)]
    right = [(220, 100 + 14 * n, 10, f"Right column line {n}") for n in range(3)]
    assert read(pdf(*left, *right)) == [
        "Left column line 0 Left column line 1 Left column line 2",
        "Right column line 0 Right column line 1 Right column line 2",
    ]


ROWS = [(100 + 20 * n, 100, 300) for n in range(4)]
GRID = [(left, down, right, down) for down, left, right in ROWS] + [(x, 100, x, 160) for x in (100, 200, 300)]
CELLS = [(105 + 100 * c, 114 + 20 * r, 10, f"r{r}c{c}") for r in range(3) for c in range(2)]


@pytest.mark.parametrize("sides", [(1, 0, 0, 0), (0, 0, 1, 0), (0, 1, 0, 1), (1, 1, 1, 1)])
@pytest.mark.parametrize("cut", [1e-13, 0.4])
def test_a_table_keeps_the_cells_at_a_region_edge_that_is_rounded(cut, sides):
    data = pdf(*CELLS, lines=GRID)
    layout = NativePdfLayoutAnalyzer().analyze(data)
    region, = (r for r in layout.regions if r.kind == "table")
    inwards = zip(region.bbox, (1, 1, -1, -1), sides)
    tight = region.model_copy(update={"bbox": tuple(edge + way * cut * side for edge, way, side in inwards)})
    layout = layout.model_copy(update={"regions": (tight,)})
    table, = PdfplumberTableExtractor().extract(data, layout=layout).tables
    assert table.method == "ruled"
    assert [cell.text for cell in table.cells] == [f"r{r}c{c}" for r in range(3) for c in range(2)]


def test_the_pipeline_keeps_a_paragraph_with_a_footnote_mark(tmp_path):
    path = tmp_path / "report.pdf"
    path.write_bytes(pdf(*[(40, 100 + 14 * n, 10, WORDS) for n in range(3)], (200, 108, 6.5, "1")))
    content, = DocumentPipeline().run(path).contents
    assert content.text.count("charged") == 3
