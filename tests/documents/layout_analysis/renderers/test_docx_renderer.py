"""A Word layout shown as HTML: each region's content in a box colored by its kind."""

import re
import sys
from base64 import b64decode
from io import BytesIO
from zipfile import ZipFile

import pytest
from PIL import Image

from raggae.documents import DocxRegionRenderer
from raggae.documents.layout_analysis import DocxLayoutAnalyzer

docx = pytest.importorskip("docx")


def picture(width=40, height=20):
    output = BytesIO()
    Image.new("RGB", (width, height), "orange").save(output, format="PNG")
    output.seek(0)
    return output


def word(build):
    document = docx.Document()
    build(document)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def report(document):
    document.add_heading("Sun lamp", level=1)
    document.add_paragraph("The lamp was installed in March.")
    document.add_picture(picture())
    table = document.add_table(rows=2, cols=2)
    for row, (part, replaced) in enumerate([("Part", "Replaced"), ("Cable", "Once")]):
        table.cell(row, 0).text = part
        table.cell(row, 1).text = replaced


def render(data, **options):
    return DocxRegionRenderer(**options).render(data, DocxLayoutAnalyzer().analyze(data))


def labels(html):
    return re.findall(r">(body-r\d+ \w+)</div>", html)


def test_every_region_is_a_labelled_box_in_layout_order():
    html = render(word(report))
    assert labels(html) == ["body-r1 heading", "body-r2 text", "body-r3 image", "body-r4 table"]
    assert "Sun lamp" in html and "The lamp was installed in March." in html
    assert "<td" in html and ">Cable</td>" in html and ">Once</td>" in html
    assert html.count('<img src="data:image/png;base64,') == 1


def test_document_text_is_escaped():
    html = render(word(lambda document: document.add_paragraph('<script>alert("x")</script> & more')))
    assert "<script>" not in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; more" in html


def test_a_picture_inside_a_table_gets_a_box_after_the_table():
    def build(document):
        cell = document.add_table(rows=1, cols=1).cell(0, 0)
        cell.paragraphs[0].add_run().add_picture(picture())

    assert labels(render(word(build))) == ["body-r1 table", "body-r2 image"]


def test_pictures_are_scaled_down_and_embedded_as_png():
    html = render(word(lambda document: document.add_picture(picture(2000, 1000))), max_picture_pixels=100)
    data = re.search(r'src="data:image/png;base64,([^"]+)"', html).group(1)
    with Image.open(BytesIO(b64decode(data))) as shown:
        assert shown.size == (100, 50)


def test_a_picture_pillow_cannot_open_is_shown_as_a_note():
    data = word(lambda document: document.add_picture(picture()))
    damaged = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(damaged, "w") as target:
        for entry in source.infolist():
            target.writestr(entry, b"not a picture" if entry.filename.startswith("word/media/") else source.read(entry))
    html = render(damaged.getvalue())
    assert "<img" not in html and "picture that cannot be shown" in html


def test_a_layout_of_another_document_is_rejected():
    short = word(lambda document: document.add_paragraph("Only one paragraph."))
    layout = DocxLayoutAnalyzer().analyze(word(report))
    with pytest.raises(ValueError, match="does not match"):
        DocxRegionRenderer().render(short, layout)


@pytest.mark.parametrize("layout,error", [
    (object(), TypeError),
    (DocxLayoutAnalyzer().analyze(b"not a Word file"), ValueError),
])
def test_only_a_word_layout_can_be_rendered(layout, error):
    with pytest.raises(error):
        DocxRegionRenderer().render(word(report), layout)


def test_a_missing_python_docx_names_its_extra(monkeypatch):
    data = word(report)
    layout = DocxLayoutAnalyzer().analyze(data)
    monkeypatch.setitem(sys.modules, "docx", None)
    with pytest.raises(ImportError, match="layout-docx"):
        DocxRegionRenderer().render(data, layout)


@pytest.mark.parametrize("value,error", [(0, ValueError), (True, TypeError), ("360", TypeError)])
def test_bad_picture_sizes_are_caller_errors(value, error):
    with pytest.raises(error):
        DocxRegionRenderer(max_picture_pixels=value)


def test_the_renderer_is_exported_with_the_others():
    from raggae import documents
    from raggae.documents.layout_analysis.renderers import DocxRegionRenderer as utility_renderer

    assert DocxRegionRenderer is utility_renderer
    assert "DocxRegionRenderer" in documents.__all__
