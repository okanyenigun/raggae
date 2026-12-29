"""An HTML layout shown as clean HTML: each region's content in a box colored by its kind."""

import re
import sys
from base64 import b64decode, b64encode
from io import BytesIO

import pytest
from PIL import Image

from raggae.documents import HtmlRegionRenderer
from raggae.documents.layout_analysis import HtmlLayoutAnalyzer

pytest.importorskip("bs4")


def data_uri(width=40, height=20):
    output = BytesIO()
    Image.new("RGB", (width, height), "orange").save(output, format="PNG")
    return f"data:image/png;base64,{b64encode(output.getvalue()).decode()}"


PAGE = f"""<html><body>
<h1>Sun lamp</h1>
<p>The lamp was installed in <b>March</b>.</p>
<figure><img src="{data_uri()}" alt="The lamp in a field"><figcaption>Figure 1. The lamp.</figcaption></figure>
<table><caption>Parts</caption><tr><th>Part</th><th>Replaced</th></tr><tr><td>Cable</td><td>Once</td></tr></table>
</body></html>"""


def render(page, **options):
    data = page.encode()
    return HtmlRegionRenderer(**options).render(data, HtmlLayoutAnalyzer().analyze(data))


def labels(html):
    return re.findall(r">(html-r\d+ \w+)</div>", html)


def test_every_region_is_a_labelled_box_in_layout_order():
    html = render(PAGE)
    assert labels(html) == ["html-r1 heading", "html-r2 text", "html-r3 image", "html-r4 caption", "html-r5 table"]
    assert "The lamp was installed in March." in html
    assert ">Cable</td>" in html and ">Once</td>" in html and "<em>Parts</em>" in html
    assert html.count('<img src="data:image/png;base64,') == 1 and "alt: The lamp in a field" in html


def test_the_source_markup_never_reaches_the_output():
    html = render('<p style="color:red" onclick="steal()">&lt;script&gt;alert(1)&lt;/script&gt;</p><script>run()</script>')
    assert "onclick" not in html and "steal" not in html and "run()" not in html and "color:red" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_a_picture_behind_a_url_is_not_downloaded():
    html = render('<img src="https://example.com/lamp.png" alt="A lamp">')
    assert "<img" not in html
    assert "a picture at https://example.com/lamp.png, not downloaded" in html and "alt: A lamp" in html


def test_pictures_are_scaled_down_and_damaged_ones_are_a_note():
    html = render(f'<img src="{data_uri(2000, 1000)}">', max_picture_pixels=100)
    data = re.search(r'src="data:image/png;base64,([^"]+)"', html).group(1)
    with Image.open(BytesIO(b64decode(data))) as shown:
        assert shown.size == (100, 50)
    damaged = render('<img src="data:image/png;base64,bm90IGEgcGljdHVyZQ==">')
    assert "<img" not in damaged and "image/png picture that cannot be shown" in damaged


def test_a_layout_of_another_page_is_rejected():
    layout = HtmlLayoutAnalyzer().analyze(PAGE.encode())
    with pytest.raises(ValueError, match="does not match"):
        HtmlRegionRenderer().render(b"<p>Only one paragraph.</p>", layout)


@pytest.mark.parametrize("layout,error", [
    (object(), TypeError),
    (HtmlLayoutAnalyzer().analyze(b"\xff\xfe not UTF-8"), ValueError),
])
def test_only_an_html_layout_can_be_rendered(layout, error):
    with pytest.raises(error):
        HtmlRegionRenderer().render(PAGE.encode(), layout)


def test_a_missing_beautiful_soup_names_its_extra(monkeypatch):
    layout = HtmlLayoutAnalyzer().analyze(PAGE.encode())
    monkeypatch.setitem(sys.modules, "bs4", None)
    with pytest.raises(ImportError, match="layout-html"):
        HtmlRegionRenderer().render(PAGE.encode(), layout)


@pytest.mark.parametrize("value,error", [(0, ValueError), (True, TypeError)])
def test_bad_picture_sizes_are_caller_errors(value, error):
    with pytest.raises(error):
        HtmlRegionRenderer(max_picture_pixels=value)


def test_the_renderer_is_exported_with_the_others():
    from raggae import documents
    from raggae.documents.layout_analysis.renderers import HtmlRegionRenderer as utility_renderer

    assert HtmlRegionRenderer is utility_renderer
    assert "HtmlRegionRenderer" in documents.__all__
