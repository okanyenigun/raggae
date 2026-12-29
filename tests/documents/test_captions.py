"""Captions of tables and pictures, told by their style or their start, in every format that has them."""

from io import BytesIO

import pytest
from PIL import Image

from raggae.documents.layout_analysis import DocumentLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.shared.captions import is_caption

ROWS = [["Name", "Hours"], ["Ada", "12"], ["Linus", "30"]]


@pytest.mark.parametrize("text", [
    "Table 1: Staff", "Table 1", "TABLE 1. Staff hours", "Table 1 Staff hours", "  Figure 2.1 - Plan", "Fig. 3a) Plan", "Table A.1: Staff",
    "Figure S2 | Plan", "Table IV: Staff", "Figure 4–2. Plan", "Table 1\nStaff hours", "Abb. 2: Grundriss", "Tableau 3 : Personnel",
    "Şekil 1: Plan", "TABLO 2. Çalışanlar", "Çizelge 1.1 Çalışanlar", "Рис. 1. План", "表1：人员", "图 2：平面图", "Gráfico 4. Ventas",
])
def test_a_label_and_a_number_start_a_caption(text):
    assert is_caption(text)


@pytest.mark.parametrize("text", [
    "", "Table", "Table 1 shows the staff.", "Figure 2 and Table 3 agree.", "Tables 1 and 2: Staff", "Table of contents", "Step 1: Open the box",
    "See Table 1: it lists the staff.", "Table 1.2.x: Staff", "Table 12th: Staff", "Tablet 1: Staff", "Table mix: Staff", "1. Table: Staff",
    "Table 1: " + "Staff " * 60,
])
def test_other_texts_are_not_captions(text):
    assert not is_caption(text)


def picture(color="red"):
    with BytesIO() as output:
        Image.new("RGB", (160, 100), color).save(output, format="PNG")
        return output.getvalue()


def markdown(path):
    import base64

    data = base64.b64encode(picture()).decode()
    path.write_text(
        "Table 1: Staff *hours*\n\n| Name | Hours |\n|---|---|\n| Ada | 12 |\n| Linus | 30 |\n\nTable 1 shows\nthe hours.\n\n"
        f"![]({'data:image/png;base64,' + data})\n\nFigure 1: The plan\n"
    )
    return "Table 1: Staff *hours*"


def html(path):
    import base64

    data = base64.b64encode(picture()).decode()
    rows = "".join("<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in ROWS)
    path.write_text(
        f"<p>Table <b>1</b>:\n Staff hours</p><table>{rows}</table><p>Table 1\n shows the hours.</p>"
        f'<div><img src="data:image/png;base64,{data}"></div><p>Figure 1: The plan</p>'
    )
    return "Table 1: Staff hours"


def docx(path):
    from docx import Document

    document = Document()
    # In Word's Caption style, whatever its words.
    document.styles.add_style("Tabellen", 1).base_style = document.styles["Caption"]
    document.add_paragraph("Staff hours", style="Tabellen")
    table = document.add_table(3, 2)
    for row, values in enumerate(ROWS):
        for column, value in enumerate(values):
            table.cell(row, column).text = value
    document.add_paragraph("Table 1 shows the hours.")
    document.add_picture(BytesIO(picture()))
    document.add_paragraph("Figure 1: The plan")
    document.save(path)
    return "Staff hours"


def pptx(path):
    from pptx import Presentation
    from pptx.util import Inches

    def write(text, top):
        slide.shapes.add_textbox(Inches(1), Inches(top), Inches(4), Inches(0.4)).text_frame.text = text

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    write("Table 1: Staff hours", 0.5)
    table = slide.shapes.add_table(3, 2, Inches(1), Inches(1), Inches(4), Inches(1.2)).table
    for row, values in enumerate(ROWS):
        for column, value in enumerate(values):
            table.cell(row, column).text = value
    write("Table 1 shows the hours.", 3)
    slide.shapes.add_picture(BytesIO(picture()), Inches(1), Inches(4.5), Inches(4), Inches(1.8)).name = "plan"
    write("Figure 1: The plan", 6.4)
    presentation.save(path)
    return "Table 1: Staff hours"


def pdf(path):
    styles = pytest.importorskip("reportlab.lib.styles")
    from reportlab.platypus import Image as Picture, Paragraph, SimpleDocTemplate, Spacer, Table

    normal = styles.getSampleStyleSheet()["Normal"]
    SimpleDocTemplate(str(path)).build([
        Paragraph("Table 1: Staff hours", normal), Spacer(1, 6),
        Table(ROWS, hAlign="LEFT", style=[("GRID", (0, 0), (-1, -1), 1, "black")]), Spacer(1, 60),
        Paragraph("Table 1 shows the hours.", normal), Spacer(1, 60),
        Picture(BytesIO(picture()), 160, 100, hAlign="LEFT"), Paragraph("Figure 1: The plan", normal),
    ])
    return "Table 1: Staff hours"


@pytest.mark.parametrize("write", [markdown, html, docx, pptx, pdf])
def test_a_caption_is_marked_linked_and_written_with_its_asset(tmp_path, write):
    suffix = {"markdown": "md"}.get(write.__name__, write.__name__)
    caption = write(path := tmp_path / f"report.{suffix}")
    kinds = [region.kind for region in DocumentLayoutAnalyzer().analyze(path).layout.regions]
    assert sorted(kinds) == ["caption", "caption", "image", "table", "text"]

    result = DocumentPipeline(chunker=False).run(path)
    assert [item.kind for item in result.sequence.items] == ["table", "text", "image"]
    table, words, image = (content.text for content in result.contents)
    assert f">\n{caption}\n\n2 rows, 2 columns:\n- Name:" in table or f">\n{caption}\n\n3 rows, 2 columns:\n- Column 1:" in table
    assert " ".join(words.split()) == "Table 1 shows the hours."
    assert "Figure 1: The plan" in image
    assert [len(content.metadata.origins) for content in result.contents] == [2, 1, 2]
