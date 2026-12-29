"""A chart on a slide is a table of the numbers it is drawn from, whatever its type."""

import asyncio
from copy import deepcopy
from datetime import date
from io import BytesIO

import pytest
from lxml import etree
from pptx import Presentation
from pptx.chart.data import BubbleChartData, CategoryChartData, XyChartData
from pptx.enum.chart import XL_CHART_TYPE as TYPE
from pptx.util import Inches

from raggae.documents.layout_analysis import PptxLayoutAnalyzer, PptxRegionRenderer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.table_extractor import PptxTableExtractor

C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
NS = {"c": C}


def save(presentation):
    output = BytesIO()
    presentation.save(output)
    return output.getvalue()


def add_chart(slide, data, type_=TYPE.COLUMN_CLUSTERED):
    return slide.shapes.add_chart(type_, Inches(1), Inches(1.5), Inches(6), Inches(4), data)


def slide_with(data, type_=TYPE.COLUMN_CLUSTERED):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    return presentation, add_chart(slide, data, type_)


def by_category(categories, **series):
    data = CategoryChartData()
    data.categories = categories
    for name, values in series.items():
        data.add_series(name.replace("_", " "), values)
    return data


def rows(table):
    """The grid as texts, a merged cell's in its first position."""
    texts = {(cell.row, cell.column): cell.text for cell in table.cells}
    return [[texts.get((row, column)) for column in range(table.column_count)] for row in range(table.row_count)]


def only(presentation, **options):
    result = PptxTableExtractor().extract(save(presentation), **options)
    assert result.outcome == "success" and not result.findings
    table, = result.tables
    return table


HOURS = by_category(["Winter", "Spring"], Hours_2025=(310, 720.5), Hours_2026=(365, None))


@pytest.mark.parametrize("type_", [
    TYPE.COLUMN_CLUSTERED, TYPE.BAR_STACKED, TYPE.LINE_MARKERS, TYPE.AREA, TYPE.RADAR, TYPE.DOUGHNUT,
])
def test_a_chart_has_a_row_per_category_and_a_column_per_series(type_):
    presentation, frame = slide_with(HOURS, type_)
    frame.chart.has_title = True
    frame.chart.chart_title.text_frame.text = "Volunteer hours\nby season"
    table = only(presentation)
    assert rows(table) == [["", "Hours 2025", "Hours 2026"], ["Winter", "310", "365"], ["Spring", "720.5", ""]]
    assert [cell.header for cell in table.cells] == [True] * 3 + [False] * 6
    assert (table.caption, table.method, table.page_index, table.region_id) == ("Volunteer hours by season", "declared", 0, None)


def test_a_pie_has_one_column_of_values():
    presentation, _ = slide_with(by_category(["Plots", "Paths"], Share=(0.8, 0.2)), TYPE.PIE)
    assert rows(only(presentation)) == [["", "Share"], ["Plots", "0.8"], ["Paths", "0.2"]]


def test_axis_titles_name_the_first_column_and_stand_over_the_series():
    presentation, frame = slide_with(HOURS)
    frame.chart.category_axis.axis_title.text_frame.text = "Season"
    frame.chart.value_axis.axis_title.text_frame.text = "Hours worked"
    table = only(presentation)
    assert rows(table)[:3] == [["Season", "Hours worked", None], [None, "Hours 2025", "Hours 2026"], ["Winter", "310", "365"]]
    assert table.column_labels() == ("Season", "Hours worked / Hours 2025", "Hours worked / Hours 2026")
    assert list(table.data_rows())[1] == ["Spring", "720.5", ""]


def test_a_second_value_axis_has_its_own_title():
    presentation, frame = slide_with(by_category(["Q1", "Q2"], Sales=(5, 6), Costs=(3, 4), Margin=(0.4, 0.33)))
    frame.chart.value_axis.axis_title.text_frame.text = "Million euros"
    area = frame.chart._chartSpace.find(".//c:plotArea", NS)
    bars = area.find("c:barChart", NS)
    line = etree.SubElement(area, f"{{{C}}}lineChart")
    line.append(bars.findall("c:ser", NS)[-1])
    axis = deepcopy(area.find("c:valAx", NS))
    axis.find("c:axId", NS).set("val", "77")
    axis.find("c:title//{http://schemas.openxmlformats.org/drawingml/2006/main}t", NS).text = "Share"
    area.append(axis)
    for number in (bars.find("c:axId", NS).get("val"), "77"):
        etree.SubElement(line, f"{{{C}}}axId").set("val", number)
    table = only(presentation)
    assert table.column_labels() == ("Column 1", "Million euros / Sales", "Million euros / Costs", "Share / Margin")
    assert list(table.data_rows()) == [["Q1", "5", "3", "0.4"], ["Q2", "6", "4", "0.33"]]


def test_grouped_categories_have_a_column_per_level():
    data = CategoryChartData()
    for year, months in (("2025", ("Nov", "Dec")), ("2026", ("Jan",))):
        group = data.add_category(year)
        for month in months:
            group.add_sub_category(month)
    data.add_series("Members", (60, 61, 64))
    presentation, _ = slide_with(data)
    assert rows(only(presentation)) == [
        ["", "", "Members"], ["2025", "Nov", "60"], ["2025", "Dec", "61"], ["2026", "Jan", "64"],
    ]


def test_dates_are_iso_and_numbers_as_stored():
    data = CategoryChartData(number_format="0%")
    data.categories = [date(2026, 1, 1), date(2026, 2, 1)]
    data.add_series("Share", (0.42, 1))
    presentation, frame = slide_with(data, TYPE.LINE)
    assert rows(only(presentation))[1:] == [["2026-01-01", "0.42"], ["2026-02-01", "1"]]
    space = frame.chart._chartSpace
    old = space.find("c:date1904", NS)
    old.set("val", "1")
    assert rows(only(presentation))[1][0] == "2030-01-02"  # The same numbers, counted from 1904.


def test_points_that_share_their_x_values_are_side_by_side():
    data = XyChartData()
    for name, ys in (("Tomatoes", (2, 4)), ("Beans", (1, 3))):
        one = data.add_series(name)
        for x, y in zip((10, 20.5), ys):
            one.add_data_point(x, y)
    presentation, frame = slide_with(data, TYPE.XY_SCATTER)
    frame.chart.category_axis.axis_title.text_frame.text = "Water, l"
    frame.chart.value_axis.axis_title.text_frame.text = "Harvest, kg"
    table = only(presentation)
    assert table.column_labels() == ("Water, l", "Harvest, kg / Tomatoes", "Harvest, kg / Beans")
    assert list(table.data_rows()) == [["10", "2", "1"], ["20.5", "4", "3"]]


def test_points_with_their_own_x_values_and_bubbles_are_listed():
    data = XyChartData()
    for name, points in (("Tomatoes", ((10, 2), (10, 3))), ("Beans", ((5, 1),))):
        one = data.add_series(name)
        for x, y in points:
            one.add_data_point(x, y)
    presentation, _ = slide_with(data, TYPE.XY_SCATTER)
    assert rows(only(presentation)) == [["Series", "X", "Y"], ["Tomatoes", "10", "2"], ["Tomatoes", "10", "3"], ["Beans", "5", "1"]]
    data = BubbleChartData()
    data.add_series("Plots").add_data_point(1, 2, 30)
    presentation, _ = slide_with(data, TYPE.BUBBLE)
    assert rows(only(presentation)) == [["Series", "X", "Y", "Size"], ["Plots", "1", "2", "30"]]


def test_errors_and_missing_labels_or_names_do_not_stop_the_chart():
    presentation, frame = slide_with(by_category(["a", "b"], One=(1, 2), Two=(3, 4)))
    space = frame.chart._chartSpace
    first, second = space.findall(".//c:ser", NS)
    first.find("c:val//c:pt/c:v", NS).text = "#N/A"
    second.remove(second.find("c:cat", NS))  # The first series' categories hold for it.
    second.remove(second.find("c:tx", NS))
    assert rows(only(presentation)) == [["", "One", ""], ["a", "", "3"], ["b", "2", "4"]]
    first.remove(first.find("c:cat", NS))
    assert [row[0] for row in rows(only(presentation))] == ["", "1", "2"]


@pytest.mark.parametrize("missing", ["numbers", "part"])
def test_a_chart_without_its_numbers_is_reported(missing):
    presentation, frame = slide_with(HOURS)
    if missing == "numbers":
        for saved in frame.chart._chartSpace.findall(".//c:numCache", NS):
            saved.getparent().remove(saved)
    else:
        frame._element.find(".//c:chart", NS).set(
            "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id", "rId99")
    result = PptxTableExtractor().extract(save(presentation))
    assert (result.outcome, result.tables) == ("success", ())
    assert [(finding.code, finding.page_index) for finding in result.findings] == [("empty_table", 0)]


def test_a_chart_is_a_table_region_also_in_a_group():
    presentation, frame = slide_with(HOURS)
    slide = presentation.slides[0]
    frame._element.xpath("./p:nvGraphicFramePr/p:cNvPr")[0].set("descr", "Hours, as bars")
    slide.shapes.add_group_shape([add_chart(slide, by_category(["x"], Units=(1,)))])
    slide._element.set("show", "0")
    data = save(presentation)
    layout = PptxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["table", "table"]
    result = PptxTableExtractor().extract(data, layout=layout)
    assert [table.region_id for table in result.tables] == [region.id for region in layout.regions]
    assert [table.caption for table in result.tables] == ["Hours, as bars", None]  # Without a title, the alt text.
    assert [finding.code for finding in result.findings] == ["hidden_slide"]
    assert asyncio.run(PptxTableExtractor().extract_async(data, layout=layout)) == result
    PptxRegionRenderer().render(data, layout)[1].close()


def test_the_pipeline_puts_a_chart_and_its_caption_in_one_table_asset(tmp_path):
    presentation, frame = slide_with(HOURS)
    frame.chart.has_title = True
    frame.chart.chart_title.text_frame.text = "Volunteer hours"
    box = presentation.slides[0].shapes.add_textbox(Inches(1), Inches(5.6), Inches(6), Inches(0.4))
    box.text_frame.text = "Figure 1: Hours by season"
    path = tmp_path / "hours.pptx"
    path.write_bytes(save(presentation))
    result = DocumentPipeline().run(path)
    assert result.layout.outcome == result.text.outcome == result.tables.outcome == "success"
    content, = result.contents
    asset, = content.metadata.assets
    assert content.text.startswith('<asset kind="table"') and content.text.endswith("</asset>")
    assert "\nFigure 1: Hours by season\nVolunteer hours\n" in content.text
    assert "- Hours 2025: number, 310 to 720.5" in content.text
    assert asset.kind == "table" and rows(asset.table)[1] == ["Winter", "310", "365"]
