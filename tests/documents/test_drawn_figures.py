"""Charts and diagrams that a PDF draws with lines, bars and curves: found as pictures, with their words; nothing alike taken for one."""

import asyncio
from io import BytesIO

import pytest

from raggae.documents.layout_analysis import (
    GeometricReadingOrderResolver,
    NativePdfLayoutAnalyzer,
    RuleBasedRegionRelationshipDetector,
)
from raggae.documents.layout_analysis.models import (
    LayoutAnalysisResult,
    LayoutRegion,
    LayoutSurface,
    PdfPageLocation,
)
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.text_reader import PdfplumberTextReader

canvas = pytest.importorskip("reportlab.pdfgen.canvas")

SIZE = 600
PROSE = "the boats were charged at night and it lasted for the whole of the next day"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May")


class Page:
    """A PDF page of 600 x 600 points, drawn from the top."""

    def __init__(self):
        self.output = BytesIO()
        self.canvas = canvas.Canvas(self.output, pagesize=(SIZE, SIZE), invariant=1)

    def text(self, left, down, text, size=10):
        self.canvas.setFont("Helvetica", size)
        self.canvas.drawString(left, SIZE - down, text)
        return self

    def sideways(self, left, down, text):
        self.canvas.saveState()
        self.canvas.translate(left, SIZE - down)
        self.canvas.rotate(90)
        self.canvas.setFont("Helvetica", 10)
        self.canvas.drawString(0, 0, text)
        self.canvas.restoreState()
        return self

    def line(self, x0, y0, x1, y1):
        self.canvas.line(x0, SIZE - y0, x1, SIZE - y1)
        return self

    def box(self, left, top, right, bottom, fill=None):
        if fill is not None:
            self.canvas.setFillGray(fill)
        self.canvas.rect(left, SIZE - bottom, right - left, bottom - top, stroke=fill is None, fill=fill is not None)
        self.canvas.setFillGray(0)
        return self

    def bars(self, heights=(40, 70, 100, 60, 30), left=100, base=300):
        """Bars on an axis, with a month under each and numbers beside."""
        self.line(left, base, left + 250, base).line(left, base - 120, left, base)
        for at, height in enumerate(heights):
            x = left + 10 + at * 48
            self.box(x, base - height, x + 30, base, fill=0.4)
            self.text(x + 4, base + 13, MONTHS[at])
        for number in range(0, 101, 50):
            self.text(left - 22, base - number + 3, str(number))
        return self

    def data(self):
        self.canvas.save()
        return self.output.getvalue()


def regions(data):
    result = NativePdfLayoutAnalyzer().analyze(data)
    return [(region.kind, region.bbox) for region in result.regions]


def kinds(data):
    return sorted(kind for kind, _ in regions(data))


def only_figure(data):
    (box,) = [box for kind, box in regions(data) if kind == "image"]
    return box


def texts(data):
    result = PdfplumberTextReader().read(data, layout=NativePdfLayoutAnalyzer().analyze(data))
    assert not result.findings
    return [" ".join(block.text.split()) for block in result.blocks]


def test_a_bar_chart_is_one_picture_with_its_words_as_one_text():
    data = Page().text(50, 60, PROSE).bars().text(50, 400, PROSE).data()
    assert kinds(data) == ["image", "text", "text", "text"]
    left, top, right, bottom = only_figure(data)
    assert left < 80 and top < 205 and right == pytest.approx(350, abs=2) and bottom > 312
    before, chart, after = texts(data)
    assert before == after == PROSE
    assert sorted(chart.split()) == sorted([*MONTHS, "0", "50", "100"])


def test_lying_bars_are_a_chart():
    page = Page().line(100, 100, 100, 260)
    for at, length in enumerate((200, 120, 60, 160)):
        page.box(100, 110 + at * 38, 100 + length, 130 + at * 38, fill=0.4)
    assert kinds(page.data()) == ["image"]


def test_stacked_bars_are_a_chart():
    page = Page()
    for at, (low, high) in enumerate(((30, 50), (50, 40), (80, 66))):
        page.box(100 + at * 60, 300 - low, 140 + at * 60, 300, fill=0.3)
        page.box(100 + at * 60, 300 - low - high, 140 + at * 60, 300 - low, fill=0.6)
    page.line(95, 300, 300, 300)
    assert kinds(page.data()) == ["image"]


def test_a_line_chart_and_a_circle_are_figures():
    plot = Page().line(100, 300, 300, 300).line(100, 200, 100, 300).line(100, 290, 180, 220).line(180, 220, 300, 250)
    assert kinds(plot.data()) == ["image"]
    page = Page()
    page.canvas.circle(200, 400, 50)
    assert kinds(page.data()) == ["image"]


def test_many_strokes_without_text_are_a_figure():
    page = Page()
    for at in range(120):
        page.line(100 + at, 300, 100 + at, 200 + at % 7 * 10)
    assert kinds(page.data()) == ["image"]


def test_the_grid_of_a_chart_is_not_a_table():
    page = Page()
    for at in range(5):
        page.line(100, 100 + at * 40, 340, 100 + at * 40).line(100 + at * 60, 100, 100 + at * 60, 260)
    grid = Page()
    for at in range(5):
        grid.line(100, 100 + at * 40, 340, 100 + at * 40).line(100 + at * 60, 100, 100 + at * 60, 260)
    assert kinds(grid.data()) == ["table"]
    page.line(100, 250, 200, 150).line(200, 150, 340, 120).text(110, 125, "High").text(110, 245, "Low")
    data = page.data()
    assert kinds(data) == ["image", "text"]
    assert texts(data) == ["High Low"]


def test_axis_names_and_the_legend_are_in_but_not_the_caption_or_a_paragraph():
    page = Page().text(50, 150, PROSE).bars().sideways(68, 270, "Passengers")
    page.text(180, 330, "Weekdays only").text(100, 350, "Figure 2: Passengers per month").text(50, 380, PROSE)
    data = page.data()
    left, top, _, bottom = only_figure(data)
    assert left < 62 and top > 151 and 328 < bottom < 343
    assert kinds(data) == ["caption", "image", "text", "text", "text"]
    chart = texts(data)[1]
    assert "Weekdays only" in chart and "Passengers" in chart


def test_a_table_with_shaded_cells_of_several_heights_and_widths_stays_a_table():
    page = Page()
    tops, lefts = (100, 120, 150, 190, 240), (100, 160, 250, 380)
    for top, bottom in zip(tops, tops[1:]):
        for left, right in zip(lefts, lefts[1:]):
            page.box(left, top, right, bottom, fill=0.9).box(left, top, right, bottom)
            page.text(left + 5, top + 12, "two words")
    assert kinds(page.data()) == ["table"]


def test_a_row_of_shaded_cells_is_not_bars():
    page = Page().text(50, 60, PROSE)
    for left, right in ((100, 140), (140, 200), (200, 290), (290, 420)):
        page.box(left, 100, right, 145, fill=0.9)
    assert "image" not in kinds(page.data())


def test_shaded_cells_in_rows_of_several_heights_are_not_bars():
    page = Page()
    for top, bottom in ((100, 118), (122, 150), (154, 192), (196, 250)):
        for left in (100, 154, 208):
            page.box(left, top, left + 50, bottom, fill=0.9).text(left + 5, top + 12, "12")
    assert "image" not in kinds(page.data())


def test_text_boxes_and_small_or_invisible_drawings_are_not_figures():
    rounded = Page()
    rounded.canvas.roundRect(50, 400, 300, 120, 12)
    assert "image" not in kinds(rounded.text(60, 110, "Good to know").data())
    shaded = Page().box(40, 90, 560, 190, fill=0.9)
    for at in range(4):
        shaded.text(50, 110 + at * 20, PROSE)
    assert "image" not in kinds(shaded.data())
    bullet = Page()
    bullet.canvas.circle(100, 500, 15)
    assert kinds(bullet.data()) == []
    white = Page()
    white.canvas.setFillGray(1)
    white.canvas.circle(200, 400, 60, stroke=0, fill=1)
    assert kinds(white.data()) == []


def test_running_text_in_a_drawing_keeps_it_out():
    balloon = Page()
    balloon.canvas.ellipse(20, 200, 580, 420)
    assert "image" not in kinds(balloon.text(120, 270, PROSE).text(120, 295, PROSE).data())
    framed = Page()  # A frame of zigzag lines.
    for at in range(20):
        for down in (200, 330):
            framed.line(50 + at * 25, down, 62 + at * 25, down + 12).line(62 + at * 25, down + 12, 75 + at * 25, down)
    framed.line(50, 200, 50, 330).line(550, 200, 550, 330)
    for at in range(4):
        framed.text(100, 240 + at * 20, PROSE)
    assert "image" not in kinds(framed.data())


def test_a_sentence_near_a_chart_is_not_one_of_its_labels():
    data = Page().bars().text(100, 334, PROSE).data()
    assert only_figure(data)[3] < 320
    assert texts(data)[-1] == PROSE


def test_a_word_across_the_edge_is_in_whole():
    data = Page().bars().text(330, 250, "Heron-and-Swan and two or three of the old boats").data()
    assert 395 < only_figure(data)[2] < 420
    chart, sentence = texts(data)
    assert "Heron-and-Swan" in chart and sentence == "and two or three of the old boats"


def test_two_charts_side_by_side_are_two_pictures():
    data = Page().bars((40, 70, 100, 60), left=50).bars((30, 60, 90, 45), left=340).data()
    assert kinds(data) == ["image", "image", "text", "text"]


def test_the_pipeline_puts_the_words_right_after_the_picture_and_keeps_the_caption_on_it(tmp_path):
    page = Page().text(50, 100, PROSE).bars().text(100, 335, "Figure 2: Passengers per month")
    data = page.text(50, 400, PROSE).data()
    path = tmp_path / "chart.pdf"
    path.write_bytes(data)
    result = DocumentPipeline().run(path)
    text = "\n".join(content.text for content in result.contents)
    places = [text.index(PROSE), text.index("<asset"), text.index("Figure 2"), text.index("</asset>"), text.index("Jan"), text.rindex(PROSE)]
    assert places == sorted(places)
    assert text.count("<asset") == 1 and text.count("Jan") == 1
    other = asyncio.run(DocumentPipeline().run_async(path))
    assert [content.text for content in other.contents] == [content.text for content in result.contents]


def page_map(*boxes):
    return LayoutAnalysisResult(
        outcome="success",
        surfaces=(LayoutSurface(id_="page-1", location=PdfPageLocation(page_number=1), width=600, height=800),),
        regions=tuple(LayoutRegion(id=name, surface_id="page-1", kind=kind, bbox=box) for name, kind, box in boxes),
    )


def test_a_picture_is_read_before_the_text_in_it_and_two_texts_stay_unresolved():
    inner, outer = (60, 150, 280, 180), (40, 100, 400, 300)
    result = GeometricReadingOrderResolver().resolve_order(page_map(("a", "text", inner), ("b", "image", outer)))
    assert [(e.before_region_id, e.after_region_id, e.basis) for e in result.edges] == [("b", "a", "position")]
    assert result.outcome == "success"
    for kind, box in (("text", outer), ("image", (100, 100, 400, 300))):
        unclear = GeometricReadingOrderResolver().resolve_order(page_map(("a", "text", inner), ("b", kind, box)))
        assert set(unclear.unresolved_region_ids) == {"a", "b"}


def test_a_picture_is_read_before_its_text_beside_text_that_no_gap_separates():
    boxes = (("near", (20, 90, 90, 320), 0), ("b", (40, 100, 400, 300), None), ("a", (60, 150, 280, 180), 1), ("after", (300, 200, 500, 310), 2))
    document = page_map(*((name, "image" if name == "b" else "text", box) for name, box, _ in boxes))
    orders = {name: order for name, _, order in boxes}
    document = document.model_copy(update={"regions": tuple(r.model_copy(update={"native_order": orders[r.id]}) for r in document.regions)})
    result = GeometricReadingOrderResolver().resolve_order(document)
    assert [(e.before_region_id, e.after_region_id, e.basis) for e in result.edges] == [
        ("near", "b", "position"), ("b", "a", "position"), ("a", "after", "native_order"),
    ]
    assert result.outcome == "success"


def test_the_words_in_a_picture_are_not_the_caption_of_the_next_one():
    boxes = [("first", "image", (40, 100, 400, 300)), ("words", "text", (60, 280, 380, 298)), ("second", "image", (40, 306, 400, 500))]
    links = RuleBasedRegionRelationshipDetector().detect(page_map(*boxes)).relationships
    assert [(link.kind, link.source_region_id) for link in links] == [("contains", "first")]
    # On a page with a picture behind everything, captions still work.
    behind = page_map(("back", "image", (0, 0, 600, 800)), ("photo", "image", (40, 306, 400, 500)), ("words", "caption", (60, 280, 380, 298)))
    links = RuleBasedRegionRelationshipDetector().detect(behind).relationships
    assert ("words", "photo") in [(link.source_region_id, link.target_region_id) for link in links]
