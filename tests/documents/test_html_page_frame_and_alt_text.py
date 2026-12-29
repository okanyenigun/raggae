"""Menus and the page's header and footer are left out, and a picture in another file gives its alt text."""

import base64
from io import BytesIO

import pytest
from PIL import Image

from raggae.documents.layout_analysis import HtmlLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.text_reader import HtmlTextReader

FRAMED = """<html><body>
<header><p>Site name</p><nav><ul><li>Home</li></ul></nav></header>
<main><nav><a href="#a">On this page</a></nav>
<article><header><h2>Title</h2><p>By the team</p></header><p>Words.</p>
<footer><p>Note 1</p></footer></article></main>
<footer><p>Address</p></footer></body></html>"""


def texts(html, *, layout=True):
    regions = HtmlLayoutAnalyzer().analyze(html.encode()) if layout else None
    result = HtmlTextReader().read(html.encode(), layout=regions)
    assert result.outcome == "success"
    return [block.text for block in result.blocks], [f.code.value for f in result.findings]


def picture():
    data = BytesIO()
    Image.new("RGB", (60, 40), "green").save(data, "PNG")
    return "data:image/png;base64," + base64.b64encode(data.getvalue()).decode()


@pytest.mark.parametrize("layout", [False, True])
def test_only_the_pages_own_frame_is_left_out(layout):
    blocks, findings = texts(FRAMED, layout=layout)
    assert blocks == ["Title", "By the team", "Words.", "Note 1"]
    assert findings == ["other_parts_unread"]


@pytest.mark.parametrize("layout", [False, True])
@pytest.mark.parametrize(
    "html, expected",
    [
        ("<header><h1>Title</h1><nav>Menu</nav></header><p>Words</p>", ["Title", "Words"]),
        ("<nav>Menu<main><p>Never closed the menu</p></main>", ["Menu", "Never closed the menu"]),
        ("<div>Loose<nav>Menu</nav><p>Words</p></div>", ["Loose", "Words"]),
    ],
)
def test_a_frame_with_the_title_or_the_content_is_read(html, expected, layout):
    blocks, _ = texts(html, layout=layout)
    assert blocks == expected


@pytest.mark.parametrize("layout", [False, True])
def test_a_page_with_only_a_menu_has_no_text(layout):
    blocks, findings = texts("<nav><p>Menu</p></nav>", layout=layout)
    assert blocks == [] and "other_parts_unread" in findings


def test_a_picture_in_another_file_gives_its_alt_text_once():
    html = (
        "<p>Before</p><img src='map.png' alt='Floor plan'><img src='x.png'>"
        "<img src='data:image/svg+xml,x' alt='Drawing'>"
        f"<img src='{picture()}' alt='Embedded'><img hidden src='y.png' alt='Hidden'>"
        "<p>See <img src='i.png' alt='inline'> here</p>"
        "<table><tr><td><img src='c.png' alt='In a cell'></td></tr></table>"
    )
    blocks, _ = texts(html)
    assert blocks == ["Before", "Floor plan", "Drawing", "See inline here"]


def test_the_alt_text_stands_in_the_pictures_place_in_the_pipeline(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(
        "<p>Before</p><figure><img src='map.png' alt='Floor plan'>"
        "<figcaption>Figure 1. The museum</figcaption></figure><p>After</p>"
    )
    content, = DocumentPipeline().run(path).contents
    places = [content.text.index(t) for t in ("Before", "Floor plan", "Figure 1.", "After")]
    assert places == sorted(places)
