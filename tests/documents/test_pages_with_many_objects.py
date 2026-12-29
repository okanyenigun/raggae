"""PDF pages with very many drawn objects: their text is read, whatever is drawn on them."""

import random
from io import BytesIO

import pytest
from PIL import Image

from raggae.documents.layout_analysis import (
    DocumentLayoutAnalyzer,
    NativePdfLayoutAnalyzer,
    PdfRepeatedMarginDetector,
)
from raggae.documents.layout_analysis.region_discovery.pdf.drawings import _GAP, _near, _touching
from raggae.documents.text_reader import PdfplumberTextReader

canvas = pytest.importorskip("reportlab.pdfgen.canvas")
utils = pytest.importorskip("reportlab.lib.utils")


def pdf(strokes=200, pages=1):
    """Pages with a header, a sentence, a picture, a small table and a plot of many strokes."""
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(600, 600), invariant=1)
    for _ in range(pages):
        page.drawString(50, 580, "River report")
        page.drawString(50, 500, "The boats ran all year.")
        page.drawImage(utils.ImageReader(Image.new("RGB", (20, 20), "red")), 400, 450, 60, 60)
        for at in range(3):
            page.line(50, 400 - at * 20, 250, 400 - at * 20)
            page.line(50 + at * 100, 400, 50 + at * 100, 360)
        for left, down, text in ((60, 386, "Pier"), (160, 386, "Trips"), (60, 366, "Old"), (160, 366, "12")):
            page.drawString(left, down, text)
        for at in range(strokes):
            page.line(300 + at % 250, 100, 301 + at % 250, 150 + at * 7 % 50)  # Beside the table.
        page.showPage()
    page.save()
    return output.getvalue()


def found(data, **settings):
    result = NativePdfLayoutAnalyzer(**settings).analyze(data)
    return sorted(region.kind for region in result.regions), [finding.code for finding in result.findings], result


def test_above_the_limit_text_and_stored_pictures_are_found_but_no_tables_or_figures():
    data = pdf()
    assert found(data)[0] == ["image", "image", "table", "text", "text"]
    kinds, codes, layout = found(data, max_objects_per_page=150)
    assert set(kinds) == {"image", "text"} and kinds.count("image") == 1
    assert codes == ["layout.pdf.object_limit"] and layout.outcome == "partial"
    text = " ".join(block.text for block in PdfplumberTextReader().read(data, layout=layout).blocks)
    assert "The boats ran all year." in text and "Trips" in text


def test_more_characters_than_the_limit_skip_the_page():
    kinds, codes, layout = found(pdf(), max_objects_per_page=20)
    assert kinds == [] and codes == ["layout.pdf.object_limit"] and len(layout.surfaces) == 1


def test_many_stored_pictures_count_as_well():
    output = BytesIO()
    page = canvas.Canvas(output, pagesize=(600, 600), invariant=1)
    picture = utils.ImageReader(Image.new("RGB", (2, 2), "red"))
    for at in range(30):
        page.drawImage(picture, 10 + at * 15, 100, 5, 5)
    page.save()
    assert found(output.getvalue(), max_objects_per_page=30)[0] == ["image"] * 30
    assert found(output.getvalue(), max_objects_per_page=29)[0] == []


def test_repeated_headers_are_found_on_pages_with_many_drawings():
    data = pdf(pages=3)
    layout = NativePdfLayoutAnalyzer().analyze(data)
    result = PdfRepeatedMarginDetector(max_objects_per_page=100).detect(layout, data)
    assert [(group.kind, len(group.region_ids)) for group in result.groups] == [("header", 3)]
    assert not any(finding.code == "layout.margin.object_limit" for finding in result.findings)


def test_a_page_of_more_than_ten_thousand_strokes_is_read_by_default():
    report = DocumentLayoutAnalyzer().analyze(pdf(strokes=10_100), source_format="pdf")
    assert "layout.pdf.object_limit" not in [finding.code for finding in report.layout.findings]
    assert {"table", "text", "image"} <= {region.kind for region in report.layout.regions}


def test_shapes_are_grouped_as_when_every_pair_is_compared():
    chance = random.Random(5)
    for _ in range(300):
        wide, high = chance.choice((3, 30, 200)), chance.choice((0, 3, 30, 200))
        boxes = []
        for _ in range(chance.randint(1, 30)):
            left, top = chance.randint(0, 300), chance.randint(-20, 300)
            boxes.append((left, top, left + chance.randint(0, wide), top + chance.randint(0, high)))
        expected = []
        for index, box in enumerate(boxes):
            near = [group for group in expected if any(_near(box, boxes[other], _GAP) for other in group)]
            expected = [group for group in expected if group not in near] + [sorted([index, *(i for group in near for i in group)])]
        assert sorted(sorted(group) for group in _touching(boxes)) == sorted(expected)
