"""DocumentTableExtractor(ocr=...): tables on scanned PDF pages are found in the picture, and the text around them is read apart."""

import asyncio
from io import BytesIO
from typing import Any, cast

import numpy
import pytest
from PIL import Image, ImageDraw, ImageFont

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer, NativePdfLayoutAnalyzer, VisualLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.shared.scans import before_turning, scanned_regions, skew, turned
from raggae.documents.table_extractor import DocumentTableExtractor, Img2TableExtractor
from raggae.documents.text_reader import DocumentTextReader, OcrTextReader
from raggae.documents.unification import ContentUnifier
from tests.documents.test_ocr_setting import WORDS, Captioner, Detector, items, saved

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
utils = pytest.importorskip("reportlab.lib.utils")
pytest.importorskip("img2table", reason="Install raggae[table-ocr]")

# A page of 400 x 400 points, drawn at 200 dots per inch.
SCALE = 200 / 72
SIDE = round(400 * SCALE)
ROWS = [["Item", "Count"], ["Boats", "12"], ["Rafts", "7"]]


def draw(*parts):
    """A page's picture: ("text", left, top, words) and ("table", left, top, right, rows), in points."""
    image = Image.new("RGB", (SIDE, SIDE), "white")
    pen = ImageDraw.Draw(image)
    font = ImageFont.load_default(28)
    for kind, left, top, *rest in parts:
        x, y = left * SCALE, top * SCALE
        if kind == "text":
            pen.text((x, y), rest[0], fill="black", font=font)
            continue
        right, rows = rest
        width, height = (right - left) * SCALE / len(rows[0]), 24 * SCALE
        for r, row in enumerate(rows):
            for c, words in enumerate(row):
                box = (x + c * width, y + r * height, x + (c + 1) * width, y + (r + 1) * height)
                pen.rectangle(box, outline="black", width=3)
                pen.text((box[0] + 16, box[1] + 14), words, fill="black", font=font)
    return image


def panel():
    """A page with a dark panel of nine squares, as in a photo of a building."""
    image = Image.new("RGB", (SIDE, SIDE), "white")
    pen = ImageDraw.Draw(image)
    pen.rectangle((130, 270, 928, 669), fill=(60, 60, 60))
    for x in range(130, 931, 266):
        pen.line((x, 270, x, 670), fill=(230, 230, 230), width=4)
    for y in range(270, 671, 133):
        pen.line((130, y, 928, y), fill=(230, 230, 230), width=4)
    for x in range(170, 800, 266):
        for y in range(310, 600, 133):
            pen.rectangle((x, y, x + 80, y + 40), fill=(230, 230, 230))
    return image


ABOVE = ("text", 40, 60, "Safety report of the harbour office")
TABLE = ("table", 40, 120, 360, ROWS)
BELOW = ("text", 40, 260, "The next inspection is in March")
PAGE = draw(ABOVE, TABLE, BELOW)


def pdf(*pages):
    """Pages of 400 x 400 points, each a stored text or a picture that covers it."""
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(400, 400))
    for content in pages:
        if isinstance(content, str):
            page.setFont("Helvetica", 10)
            page.drawString(40, 360, content)
        else:
            page.drawImage(utils.ImageReader(content), 0, 0, 400, 400)
        page.showPage()
    page.save()
    return output.getvalue()


class Service:
    """Stand-in OCR service: numbers the pictures it reads, and fails on the ones listed."""

    def __init__(self, failing=()):
        self.sizes, self.failing = [], failing

    def recognize(self, image):
        self.sizes.append(image.size)
        if len(self.sizes) in self.failing:
            raise RuntimeError("no answer")
        return f"words {len(self.sizes)}"

    async def recognize_async(self, image):
        return self.recognize(image)


class TableService(Service):
    """One that reads a table at once: it gives ``answer``, or raises it."""

    def __init__(self, answer=ROWS):
        super().__init__()
        self.answer, self.tables = answer, []

    def recognize_table(self, image, cells):
        self.tables.append((image.size, cells))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    async def recognize_table_async(self, image, cells):
        return self.recognize_table(image, cells)


def layout_of(data, **settings):
    return NativePdfLayoutAnalyzer(scanned_tables=True, **settings).analyze(data)


def run(path, *, service=None, words=None, asynchronous=False, **stages):
    """The pipeline's result with both ``ocr`` settings, the text and table services, and how many pictures were described."""
    words, service, captioner = words or Service(), service or TableService(), Captioner()
    stages.setdefault("text_reader", DocumentTextReader(ocr=OcrTextReader(service=words)))
    stages.setdefault("table_extractor", DocumentTableExtractor(ocr=Img2TableExtractor(service=service)))
    pipeline = DocumentPipeline(unifier=ContentUnifier(captioner), **stages)
    result = asyncio.run(pipeline.run_async(path)) if asynchronous else pipeline.run(path)
    return result, words, service, captioner.count


def grid(table):
    rows = [[""] * table.column_count for _ in range(table.row_count)]
    for cell in table.cells:
        rows[cell.row][cell.column] = cell.text
    return rows


def codes(result):
    return [(f.code.value, f.region_id) for f in result.findings]


# Layout ---------------------------------------------------------------------


def test_a_scanned_page_has_its_tables_and_the_parts_around_them():
    regions = layout_of(pdf(PAGE)).regions
    assert [(r.id, r.kind, r.native_order) for r in regions] == [
        ("page-1-r1", "image", 0), ("page-1-r2", "unknown", 1), ("page-1-r3", "table", 2), ("page-1-r4", "unknown", 3),
    ]
    above, table, below = (region.bbox for region in regions[1:])
    assert table == pytest.approx((40, 120, 360, 192), abs=4)
    # The parts are as wide as the page, and touch nothing.
    assert above[:3] == (0, 0, 400) and below[2:] == (400, 400)
    assert above[3] < table[1] and table[3] < below[1]


def test_without_the_setting_the_page_is_one_picture():
    assert [r.kind for r in NativePdfLayoutAnalyzer().analyze(pdf(PAGE)).regions] == ["image"]


@pytest.mark.parametrize("degrees", [-1.5, 0.6, 1.5])
def test_a_crooked_page(degrees):
    page = draw(("text", 40, 40, "Safety report"), TABLE, ("text", 40, 300, "Signed"))
    kinds = [r.kind for r in layout_of(pdf(turned(page, degrees))).regions]
    assert kinds == ["image", "unknown", "table", "unknown"]


def test_several_tables_and_parts_without_writing():
    second = ("table", 40, 300, 360, ROWS)
    # Nothing is written above the first table or below the second.
    kinds = [r.kind for r in layout_of(pdf(draw(TABLE, ("text", 40, 240, "Also:"), second))).regions]
    assert kinds == ["image", "table", "unknown", "table"]


@pytest.mark.parametrize(
    "page",
    [
        draw(("text", 5, 150, "Note"), ("table", 120, 120, 360, ROWS)),  # Writing beside the table.
        draw(("table", 20, 120, 180, ROWS), ("table", 220, 120, 380, ROWS)),  # Two tables side by side.
        panel(),
        draw(("table", 40, 120, 360, [["Only"], ["one"], ["column"]])),
        draw(("table", 40, 120, 360, [["Only", "one", "row"]])),
        draw(ABOVE, BELOW),
    ],
)
def test_pages_without_a_usable_table_stay_one_picture(page):
    assert [r.kind for r in layout_of(pdf(page)).regions] == ["image"]


def test_dust_is_not_writing():
    page = draw(TABLE)
    pen = ImageDraw.Draw(page)
    for place in range(30, SIDE - 30, 40):
        pen.rectangle((40, place, 42, place + 2), fill="black")
    assert [r.kind for r in layout_of(pdf(page)).regions] == ["image", "table"]


def test_a_line_that_just_fits_between_two_tables_is_kept():
    page = draw(TABLE, ("table", 40, 207, 360, ROWS))
    # The letters "llll", as high as the part between the tables.
    for x in range(120, 200, 20):
        ImageDraw.Draw(page).rectangle((x, 194.8 * SCALE, x + 4, 203.4 * SCALE), fill="black")
    assert [r.kind for r in layout_of(pdf(page)).regions] == ["image", "table", "unknown", "table"]


@pytest.mark.parametrize("width", [4, 20, 60])
def test_a_dark_edge_is_not_writing(width):
    page = draw(TABLE)
    ImageDraw.Draw(page).rectangle((SIDE - width, 0, SIDE, SIDE), fill="black")
    assert [r.kind for r in layout_of(pdf(page)).regions] == ["image", "table"]


def test_only_scanned_pages_are_searched():
    data = pdf(WORDS, PAGE, WORDS)
    layout = layout_of(data)
    kinds = [(r.surface_id, r.kind) for r in layout.regions]
    assert kinds == [
        ("page-1", "text"), ("page-2", "image"), ("page-2", "unknown"), ("page-2", "table"), ("page-2", "unknown"), ("page-3", "text"),
    ]
    orders = [r.native_order for r in layout.regions]
    assert orders == sorted(orders) and len(set(orders)) == len(orders)


def test_the_angle_of_a_page():
    assert skew(PAGE) == 0
    for degrees in (-3, 0.5, 2):
        assert skew(turned(PAGE, degrees)) == pytest.approx(-degrees, abs=0.15)
    # A point of the turned picture, back where it was, and there again.
    first = before_turning((30, 50), (200, 100), 7)
    assert before_turning(first, (200, 100), -7) == pytest.approx((30, 50))
    dot = Image.new("L", (200, 100), "white")
    dot.paste(0, (28, 48, 33, 53))
    y, x = numpy.argwhere(numpy.array(turned(dot, 7)) < 60).mean(axis=0)
    assert before_turning((x + 0.5, y + 0.5), dot.size, 7) == pytest.approx((30.5, 50.5), abs=0.6)


def test_a_page_with_stored_text_is_not_a_scan():
    layout = layout_of(pdf(PAGE))
    assert [r.id for r in scanned_regions(layout)] == [r.id for r in layout.regions]
    caption = layout.regions[1].model_copy(update={"kind": "caption"})
    stored = layout.model_copy(update={"regions": (layout.regions[0], caption, *layout.regions[2:])})
    assert scanned_regions(stored) == []


# Pipeline -------------------------------------------------------------------


@pytest.mark.parametrize("asynchronous", [False, True])
def test_the_table_stands_between_the_text_around_it(tmp_path, asynchronous):
    result, words, service, described = run(saved(tmp_path / "scan.pdf", pdf(PAGE)), asynchronous=asynchronous)
    (table,) = result.tables.tables
    assert grid(table) == ROWS and (table.page_index, table.region_id) == (0, "page-1-r3")
    assert result.tables.outcome == result.text.outcome == "success"
    assert not result.tables.findings and not result.text.findings
    # One call for each part of the page, one for the table, and no description of the page's picture.
    assert len(words.sizes) == 2 and len(service.tables) == 1 and not service.sizes
    assert described == 0 and len(result.images.images) == 1
    assert [(i.kind, i.content.region_id) for i in result.sequence.items] == [
        ("text", "page-1-r2"), ("table", "page-1-r3"), ("text", "page-1-r4"),
    ]
    text = result.contents[0].text
    assert text.index("words 1") < text.index("<asset") < text.index("words 2")


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "answer, expected",
    [
        (ROWS[:2], ["grid_mismatch"]),
        ([[*row, ""] for row in ROWS], ["grid_mismatch"]),
        ([ROWS[0], ROWS[1], ["Rafts"]], ["grid_mismatch"]),
        (RuntimeError("private"), ["empty_table", "ocr_failed"]),
        ([["", ""]] * 3, ["empty_table"]),
    ],
)
def test_a_table_that_cannot_be_read_stays_lines_of_text(tmp_path, answer, expected, asynchronous):
    path = saved(tmp_path / "scan.pdf", pdf(PAGE))
    result, words, _, described = run(path, service=TableService(answer), asynchronous=asynchronous)
    assert not result.tables.tables and codes(result.tables) == [(code, "page-1-r3") for code in expected]
    assert "private" not in result.tables.model_dump_json()
    assert len(words.sizes) == 3 and described == 0
    assert [(i.kind, i.content.region_id) for i in result.sequence.items] == [
        ("text", "page-1-r2"), ("text", "page-1-r3"), ("text", "page-1-r4"),
    ]


def test_a_cell_that_cannot_be_read_is_empty_and_said_so(tmp_path):
    answer = [["Item", "Count"], ["Boats", None], ["Rafts", "7"]]
    result, *_ = run(saved(tmp_path / "scan.pdf", pdf(PAGE)), service=TableService(answer))
    assert grid(result.tables.tables[0]) == [["Item", "Count"], ["Boats", ""], ["Rafts", "7"]]
    assert codes(result.tables) == [("ocr_failed", "page-1-r3")]
    assert len(result.text.blocks) == 2


def test_a_service_without_tables_reads_cell_by_cell(tmp_path):
    result, _, service, _ = run(saved(tmp_path / "scan.pdf", pdf(PAGE)), service=Service())
    assert len(service.sizes) == 6
    assert grid(result.tables.tables[0]) == [["words 1", "words 2"], ["words 3", "words 4"], ["words 5", "words 6"]]


@pytest.mark.parametrize("asynchronous", [False, True])
def test_stored_and_scanned_pages_in_one_file(tmp_path, asynchronous):
    path = saved(tmp_path / "mixed.pdf", pdf(WORDS, PAGE, draw(ABOVE)))
    result, words, _, described = run(path, asynchronous=asynchronous)
    assert [(b.page_index, b.method) for b in result.text.blocks] == [(0, "native"), (1, "ocr"), (1, "ocr"), (2, "ocr")]
    assert items(result) == [("text", 0), ("text", 1), ("table", 1), ("text", 1), ("text", 2)]
    assert result.text.outcome == "success" and not result.text.findings
    assert described == 0 and len(words.sizes) == 3


def test_a_page_with_a_part_that_failed_is_still_described(tmp_path):
    result, _, _, described = run(saved(tmp_path / "scan.pdf", pdf(PAGE)), words=Service(failing=(2,)))
    assert described == 1 and codes(result.text) == [("ocr_failed", "page-1-r4")]
    assert result.tables.tables


def test_without_ocr_for_text_the_picture_stays(tmp_path):
    result, _, _, described = run(saved(tmp_path / "scan.pdf", pdf(PAGE)), text_reader=DocumentTextReader())
    assert result.tables.tables and described == 1
    assert [i.kind for i in result.sequence.items] == ["image", "table"]


def test_a_table_over_two_scanned_pages_is_one(tmp_path):
    rows = [["Item", "Count"]] + [[f"Boat {n}", str(n)] for n in range(9)]
    first = ("table", 40, 140, 360, rows)
    more = [["Item", "Count"], ["Rafts", "7"], ["Buoys", "3"]]

    class Both(TableService):
        def recognize_table(self, image, cells):
            return rows if len(cells) == len(rows) else more

    path = saved(tmp_path / "scan.pdf", pdf(draw(ABOVE, first), draw(("table", 40, 30, 360, more))))
    result, words, _, described = run(path, service=Both())
    (table,) = result.tables.tables
    assert table.row_count == 12 and table.header_row_count() == 1
    # The second page has nothing but its part of the table: it is not read as text, nor described.
    assert len(words.sizes) == 1 and described == 0
    assert [(i.kind, i.content.page_index) for i in result.sequence.items] == [("text", 0), ("table", 0)]


def test_without_the_table_setting_nothing_changes(tmp_path):
    path = saved(tmp_path / "scan.pdf", pdf(PAGE))
    result, words, _, described = run(path, table_extractor=DocumentTableExtractor())
    assert len(words.sizes) == 1 and len(result.text.blocks) == 1 and described == 0
    assert not result.tables.tables and [r.kind for r in result.layout.layout.regions] == ["image"]


@pytest.mark.parametrize("extractor", [DocumentTableExtractor(), False])
def test_tables_that_nothing_reads_as_tables_are_read_as_text(tmp_path, extractor):
    path = saved(tmp_path / "scan.pdf", pdf(PAGE))
    analyzer = DocumentLayoutAnalyzer(analyzers={"pdf": NativePdfLayoutAnalyzer(scanned_tables=True)})
    result, words, _, described = run(path, table_extractor=extractor, layout_analyzer=analyzer)
    assert [b.region_id for b in result.text.blocks] == ["page-1-r2", "page-1-r4", "page-1-r3"]
    assert [i.content.region_id for i in result.sequence.items] == ["page-1-r2", "page-1-r3", "page-1-r4"]
    assert len(words.sizes) == 3 and described == 0


# The stages alone -----------------------------------------------------------


def test_a_crooked_table_is_read_straight(tmp_path):
    page = turned(draw(("text", 40, 40, "Safety report"), TABLE), 1.5)
    service = TableService()
    data = pdf(page)
    extractor = DocumentTableExtractor(ocr=Img2TableExtractor(service=service))
    layout = layout_of(data)
    result = extractor.extract(data, source_format="pdf", layout=layout)
    assert grid(result.tables[0]) == ROWS
    assert asyncio.run(extractor.extract_async(data, source_format="pdf", layout=layout)) == result
    ((size, cells), _) = service.tables
    # The table fills its picture, and each cell's box is inside it.
    assert size == pytest.approx((320 / 72 * 300, 72 / 72 * 300), abs=12)
    assert cells[0][0][:2] == (0, 0) and cells[-1][-1][2:] == size


def test_a_merged_cell_is_read_once():
    from tests.documents.table_extractor.conftest import RULED, make_pdf

    answer = [["Part", "Price", ""], ["", "2025", "2026"], ["Motor", "110", "120"]]
    (table,) = Img2TableExtractor(service=TableService(answer)).extract(make_pdf(RULED)).tables
    spans = {c.text: (c.row, c.column, c.row_span, c.column_span) for c in table.cells}
    assert spans["Part"] == (0, 0, 2, 1) and spans["Price"] == (0, 1, 1, 2) and len(table.cells) == 7


@pytest.mark.parametrize("found", ["words", ""])
def test_a_model_layout_of_an_image_file_is_read_once(tmp_path, found):
    path = tmp_path / "page.png"
    PAGE.save(path)
    parts = [("image", 0, 1), ("unknown", 0.6, 1)]
    analyzer = DocumentLayoutAnalyzer(analyzers={"image": VisualLayoutAnalyzer(service=Detector(*cast(Any, parts)))})
    words = Service()
    if not found:
        words.recognize = lambda image: words.sizes.append(image.size) or ""
    run(path, words=words, layout_analyzer=analyzer)
    assert len(words.sizes) == 1


def test_ocr_is_an_extractor_not_a_service():
    with pytest.raises(TypeError, match=r"Img2TableExtractor\(service=...\)"):
        DocumentTableExtractor(ocr=cast(Any, TableService()))
    assert DocumentTableExtractor().ocr is None
