"""A long table is described by its columns, computed from every row; a wide one in parts that share its asset."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from raggae.documents.chunking import DocumentChunker
from raggae.documents.sequencing import SequenceItem
from raggae.documents.shared.content import ASSET_TAG
from raggae.documents.table_extractor.models import ExtractedTable, TableCell
from raggae.documents.unification import ContentUnifier, LLMCaptioner, UnificationFindingCode, UnificationResult
from raggae.documents.unification.tables import table_parts
from raggae.prompts import PromptHub
from tests.documents.enrichment.test_llm_enricher import Model, hiyal  # noqa: F401
from tests.documents.enrichment.test_llm_enricher_async import AsyncModel
from tests.documents.unification.test_unifier import sequence, tag, text


def grid(rows, *, header=True, caption=None):
    """A table from rows of values; the first is its header when ``header``. None leaves a position empty."""
    return ExtractedTable(
        cells=tuple(
            TableCell(row=r, column=c, text=str(value), header=header and r == 0)
            for r, row in enumerate(rows) for c, value in enumerate(row) if value is not None
        ),
        row_count=len(rows), column_count=max(map(len, rows)), method="declared", caption=caption,
    )


def item(table):
    return SequenceItem(kind="table", source="table_extractor_test", content=table)


def column(*values):
    """What is said about a column of these values."""
    (part,) = table_parts(grid([["Name"], *([value] for value in values)]))
    return str(part.columns[0]).removeprefix("Name: ")


PARTS = [["Part", "Replaced", "Since"], *([f"part {row}", row, f"2026-01-{row:02}"] for row in range(1, 31))]
WIDE = [[f"c{index}" for index in range(1, 121)], *([row * index for index in range(1, 121)] for row in range(1, 13))]


class Service:
    """A stand-in captioner: names the parts it was asked about, describes two columns, or fails for one."""

    def __init__(self, failing=None):
        self.failing = failing
        self.summaries = []

    def describe_image(self, image, *, caption=None):
        raise AssertionError("no picture here")

    describe_table = describe_image

    def describe_columns(self, summary):
        self.summaries.append(summary)
        if self.failing and self.failing in summary:
            raise RuntimeError("The model refused.")
        return f"Description {len(self.summaries)}.", {"Part": "The part's\n name.", "c51": "The fifty-first.", "unknown": "Ignored."}

    async def describe_image_async(self, image, *, caption=None):
        return self.describe_image(image)

    describe_table_async = describe_image_async

    async def describe_columns_async(self, summary):
        return self.describe_columns(summary)


@pytest.mark.parametrize("values,facts", [
    ((3, 1, 2), "number, 1 to 3, average 2"),
    (("-1.5", "2.25", "199.99"), "number, -1.5 to 199.99, average 66.91"),
    (("0.013046733784512", "0.195099123456789"), "number, 0.01305 to 0.1951, average 0.1041"),
    (("1234567.123456789", 5), "number, 5 to 1234567, average 617286"),
    ((12345678901234567890, 12345678901234567890), "number, 12345678901234567890 to 12345678901234567890, average 12345678901234567168"),
    (("1e400", 1), "number, 1 to 1e400"),
    (("1,385", 925, "1,705"), "number, 925 to 1,705, average 1,338"),
    (("-12,500.75", "1,234,567.891234", "0"), "number, -12,500.75 to 1,234,568, average 407,356"),
    (("1,200", 0, 0), "number, 0 to 1,200, average 400"),
    (("1234,567", 5), "text, 2 different values: 1234,567, 5"),
    (("1,38", "2,5"), "text, 2 different values: 1,38, 2,5"),
    (("0,385", "012,385"), "text, 2 different values: 0,385, 012,385"),
    (("2026-03-01", "2025-12-31"), "date, 2025-12-31 to 2026-03-01"),
    (("00123", "00456"), "text, 2 different values: 00123, 00456"),
    (("open", "closed", "open"), "text, 2 different values: open, closed"),
    (("12", "n/a"), "text, 2 different values: 12, n/a"),
    (("lamp", " lamp "), "text, always lamp"),
    ((5, "", "  ", 7), "number, 5 to 7, average 6, 2 missing"),
    (("", " "), "no values"),
    (tuple(f"v{index}" for index in range(11)), "text, 11 different values"),
    (tuple(f"v{index}" for index in range(1000)), "text, 1000 different values"),
    ((*(f"v{index}" for index in range(1001)), "v0", ""), "text, more than 1,000 different values, 1 missing"),
    ((*range(2000), "n/a"), "text, more than 1,000 different values"),
    ((3, "2026-01-01"), "text, 2 different values: 3, 2026-01-01"),
    (("a\nb", "x" * 150), f"text, 2 different values: a b, {'x' * 99}…"),
])
def test_a_columns_type_and_values_come_from_every_row(values, facts):
    assert column(*values) == facts


def test_the_text_has_the_description_and_one_line_per_column():
    service = Service()
    content, = ContentUnifier(service).unify(sequence(item(grid(PARTS)))).contents
    body = (
        "Description 1.\n\n30 rows, 3 columns:\n"
        "- Part: The part's name. (text, 30 different values)\n"
        "- Replaced: number, 1 to 30, average 15.5\n"
        "- Since: date, 2026-01-01 to 2026-01-30"
    )
    assert content.text == tag(content, f"\n{body}\n")


def test_a_long_tables_asset_has_its_size_and_columns_but_not_its_cells():
    content, = ContentUnifier(Service()).unify(sequence(item(grid(PARTS)))).contents
    asset, = content.metadata.assets
    assert asset.model_dump(exclude={"id_"}) == {
        "kind": "table", "description": "Description 1.", "row_count": 30, "table": None,
        "columns": (
            {"name": "Part", "type_": "text", "values": "30 different values", "description": "The part's name."},
            {"name": "Replaced", "type_": "number", "values": "1 to 30, average 15.5", "description": None},
            {"name": "Since", "type_": "date", "values": "2026-01-01 to 2026-01-30", "description": None},
        ),
    }


@pytest.mark.parametrize("captioned", [True, False])
def test_a_short_tables_asset_keeps_its_cells_too(captioned):
    table = grid(PARTS[:4])
    service = Service()
    service.describe_table = lambda html: "Three parts."
    content, = ContentUnifier(service if captioned else None).unify(sequence(item(table))).contents
    asset, = content.metadata.assets
    assert asset.table is table and asset.row_count == 3
    assert [(column.name, column.type_) for column in asset.columns] == [("Part", "text"), ("Replaced", "number"), ("Since", "date")]
    assert asset.description == ("Three parts." if captioned else None)


def test_a_column_without_values_has_no_type():
    (part,) = table_parts(grid([["Part", "Note"], ["cable", ""]]))
    assert part.columns[1].type_ is None and part.columns[1].values == "no values"


def test_a_long_tables_metadata_does_not_grow_with_its_rows():
    def size(rows):
        table = grid([["Part", "Kind"], *([f"part {row}", "lamp"] for row in range(rows))])
        return len(ContentUnifier().unify(sequence(item(table)), document_id="doc").contents[0].model_dump_json())

    assert abs(size(5000) - size(1001)) < 10


def test_the_service_gets_a_summary_and_sample_rows_not_the_table():
    service = Service()
    ContentUnifier(service).unify(sequence(item(grid(PARTS, caption="Spare parts"))))
    assert service.summaries == ["""Caption: Spare parts
30 rows, 3 columns.

Columns:
- Part: text, 30 different values, such as part 1, part 2, part 3
- Replaced: number, 1 to 30, average 15.5
- Since: date, 2026-01-01 to 2026-01-30

Sample rows:
Part,Replaced,Since
part 1,1,2026-01-01
part 8,8,2026-01-08
part 15,15,2026-01-15
part 23,23,2026-01-23
part 30,30,2026-01-30"""]


def on_sheet(rows, **options):
    return grid(rows, **options).model_copy(update={"sheet_name": "Sales 2026"})


def test_a_long_table_on_a_sheet_names_it_in_the_text_and_to_the_service():
    service = Service()
    content, = ContentUnifier(service).unify(sequence(item(on_sheet(PARTS, caption="Spare parts")))).contents
    assert service.summaries[0].startswith("Sheet: Sales 2026\nTable: Spare parts\n30 rows, 3 columns.\n")
    assert "\nSheet: Sales 2026\nTable: Spare parts\n\nDescription 1.\n\n30 rows, 3 columns:\n- Part:" in content.text
    assert content.metadata.origins[0].sheet_name == "Sales 2026"
    # The asset's description is the service's alone.
    assert content.metadata.assets[0].description == "Description 1."


def test_every_part_of_a_wide_table_names_its_sheet():
    service = Service()
    contents = ContentUnifier(service).unify(sequence(item(on_sheet(WIDE)))).contents
    assert len(contents) == 3 and all("\nSheet: Sales 2026\n\nDescription " in content.text for content in contents)
    assert all(summary.startswith("Sheet: Sales 2026\n") for summary in service.summaries)


@pytest.mark.parametrize("caption,named", [(None, "Sheet: Sales 2026"), ("Spare parts", "Sheet: Sales 2026\nTable: Spare parts")])
def test_a_short_table_on_a_sheet_names_it_in_the_text_and_to_the_service(caption, named):
    asked = []
    service = Service()
    service.describe_table = lambda html: asked.append(html) or "Three parts."
    table = on_sheet(PARTS[:4], caption=caption)
    content, = ContentUnifier(service).unify(sequence(item(table))).contents
    assert content.text == tag(content, f"\n{named}\n\nThree parts.\n")
    assert asked == [table.model_copy(update={"caption": named.replace("\n", ". ")}).to_html()]
    asset, = content.metadata.assets
    assert asset.description == "Three parts." and asset.table is table


@pytest.mark.parametrize("rows", [PARTS, PARTS[:4]])
def test_a_table_on_a_sheet_names_it_without_a_captioner_too(rows):
    content, = ContentUnifier().unify(sequence(item(on_sheet(rows)))).contents
    assert f"\nSheet: Sales 2026\n\n{len(rows) - 1} rows, 3 columns:\n" in content.text


def test_the_llm_captioner_is_told_the_sheet_of_a_short_table():
    class Client:
        def query(self, user_prompt):
            return SimpleNamespace(status="completed", text=user_prompt)

    asked = LLMCaptioner(llm=Client()).describe_table(on_sheet(PARTS[:4]))
    assert "<caption>Sheet: Sales 2026</caption>" in asked


def test_what_the_service_gets_does_not_grow_with_the_rows():
    def asked(rows):
        service = Service()
        ContentUnifier(service).unify(sequence(item(grid([["Part", "Kind"], *([f"part {row}", "lamp"] for row in range(rows))]))))
        return len(service.summaries[0])

    assert asked(5000) - asked(50) < 30


@pytest.mark.parametrize("rows,long", [(10, False), (11, True)])
def test_a_table_is_long_above_max_table_rows_header_included(rows, long):
    asked = []
    service = Service()
    service.describe_table = lambda table: asked.append(table) or "A table."
    ContentUnifier(service).unify(sequence(item(grid(PARTS[:rows]))))
    assert (len(service.summaries), len(asked)) == ((1, 0) if long else (0, 1))


def test_a_wide_table_is_described_in_parts_that_share_one_asset():
    table = grid(WIDE)
    service = Service()
    result = ContentUnifier(service).unify(sequence(text("Before", "r1"), item(table), text("After", "r2")), document_id="doc")
    parts = result.contents[1:-1]
    assert [content.text.split(":\n")[0].split("\n\n")[1] for content in parts] == [
        "12 rows, columns 1 to 50 of 120", "12 rows, columns 51 to 100 of 120", "12 rows, columns 101 to 120 of 120",
    ]
    assert "- c51: The fifty-first. (number, 51 to 612, average 331.5)" in parts[1].text
    (asset,), *others = (content.metadata.assets for content in parts)
    assert all(other == (asset,) for other in others)
    # The asset is the whole table's, so each part's has all the columns.
    assert asset.row_count == 12 and [column.name for column in asset.columns] == WIDE[0]
    assert asset.columns[50].description == "The fifty-first." and asset.table is None
    assert {ASSET_TAG.search(content.text)[2] for content in parts} == {asset.id_}
    assert asset.description == "Description 1.\n\nDescription 2.\n\nDescription 3."
    # Each part's request says which part it is, names every column, and has the first column in its sample.
    assert "This is one part of the table: columns 51 to 100. All its columns: c1, c2," in service.summaries[1]
    assert "\nc1,c51,c52," in service.summaries[1] and "\n- c1: " not in service.summaries[1]
    assert UnificationResult.model_validate_json(result.model_dump_json()) == result
    # The chunks keep the shared asset, each tag whole.
    chunks = DocumentChunker().chunk(result).contents
    assert {asset.id_ for chunk in chunks for asset in chunk.metadata.assets} == {asset.id_}


@pytest.mark.parametrize("columns,sizes", [
    (120, ["120 columns"]), (119, ["columns 1 to 119 of 120", "column 120 of 120"]), (60, ["columns 1 to 60 of 120", "columns 61 to 120 of 120"]),
])
def test_the_column_limit_can_be_changed(columns, sizes):
    contents = ContentUnifier(max_table_columns=columns).unify(sequence(item(grid(WIDE)))).contents
    assert [content.text.split(":\n")[0].split("12 rows, ")[1] for content in contents] == sizes


def test_a_part_that_fails_keeps_its_columns_and_is_reported():
    result = ContentUnifier(Service(failing="columns 51 to 100.")).unify(sequence(item(grid(WIDE))))
    finding, = result.findings
    assert finding.code == UnificationFindingCode.DESCRIPTION_FAILED
    assert finding.message.startswith("A part of the table (12 rows, columns 51 to 100 of 120) has no description: it could not be described (The model refused.)")
    assert "- c51: number, 51 to 612, average 331.5" in result.contents[1].text and "Description" not in result.contents[1].text
    assert result.contents[1].metadata.assets[0].description == "Description 1.\n\nDescription 3."


def test_without_a_captioner_the_columns_stand_for_the_table_with_one_finding():
    result = ContentUnifier().unify(sequence(item(grid(WIDE, caption="Counts"))))
    assert len(result.contents) == 3 and all("\nCounts\n\n12 rows" in content.text for content in result.contents)
    finding, = result.findings
    assert finding.code == UnificationFindingCode.NOT_DESCRIBED and "names, types and values" in finding.message
    assert result.contents[0].metadata.assets[0].description is None


def test_the_async_twin_gives_the_same_result():
    items = sequence(text("Before", "r1"), item(grid(WIDE)), item(grid(PARTS)))
    unified = ContentUnifier(Service(), max_concurrency=1).unify(items, document_id="doc")
    assert asyncio.run(ContentUnifier(Service(), max_concurrency=1).unify_async(items, document_id="doc")) == unified


@pytest.mark.parametrize("rows,names", [
    ([["Part", "Count"], ["cable", 1], ["bulb", 2]], ("Part", "Count")),
    ([["Part", "Made"], ["cable", "2026-01-01"], ["bulb", ""]], ("Part", "Made")),
    ([["Part", "Colour"], ["cable", "red"], ["bulb", "blue"]], ("Column 1", "Column 2")),   # nothing tells a header from a row
    ([["Part", "2026"], ["cable", 1], ["bulb", 2]], ("Column 1", "Column 2")),               # a number may be a value
    ([["Part", "Part"], ["cable", 1], ["bulb", 2]], ("Column 1", "Column 2")),
    ([["Part", None], ["cable", 1], ["bulb", 2]], ("Column 1", "Column 2")),
    ([["Part", "Count"]], ("Column 1", "Column 2")),
])
def test_an_undeclared_header_names_the_columns_only_when_it_is_clear(rows, names):
    (part,) = table_parts(grid(rows, header=False))
    assert tuple(column.name for column in part.columns) == names


def test_a_table_of_headers_only_and_short_rows_are_described():
    (part,) = table_parts(grid([["Part", "Count"]]))
    assert part.text("") == "0 rows, 2 columns:\n- Part: no values\n- Count: no values"
    (part,) = table_parts(grid([["Part", "Count"], ["cable"], ["bulb", 2]]))
    assert str(part.columns[1]) == "Count: number, 2 to 2, average 2, 1 missing"


@pytest.mark.parametrize("name", ["max_table_rows", "max_table_columns", "max_concurrency"])
@pytest.mark.parametrize("value,error", [(0, ValueError), (True, TypeError), ("10", TypeError)])
def test_bad_limits_are_caller_errors(name, value, error):
    with pytest.raises(error, match=name):
        ContentUnifier(**{name: value})


@pytest.mark.parametrize("answer", ["A table.", ("A table.",), ("A table.", ["Part"]), None])
def test_a_service_that_breaks_its_contract_is_named(answer):
    service = Service()
    service.describe_columns = lambda summary: answer
    with pytest.raises(TypeError, match="describe_columns must return"):
        ContentUnifier(service).unify(sequence(item(grid(PARTS))))


ANSWER = json.dumps({"table": " Parts of the lamp. ", "columns": [{"name": "Part", "description": "The part's name."}]})
EXPECTED = (
    "Parts of the lamp.\n\n30 rows, 3 columns:\n- Part: The part's name. (text, 30 different values)\n"
    "- Replaced: number, 1 to 30, average 15.5\n- Since: date, 2026-01-01 to 2026-01-30"
)


@pytest.mark.usefixtures("hiyal")
def test_the_llm_captioner_describes_a_long_table_by_its_columns():
    model = Model(lambda summary: ANSWER)
    captioner = LLMCaptioner(llm=model)
    assert captioner.describe_table(grid(PARTS)) == captioner.describe_table(PARTS) == EXPECTED
    system, user = model.requests[0]
    assert system == PromptHub().get("caption.columns", "v1").text
    assert user["text"].startswith("30 rows, 3 columns.\n\nColumns:\n- Part:")
    assert captioner.describe_columns("Any summary.") == ("Parts of the lamp.", {"Part": "The part's name."})
    content, = ContentUnifier(captioner).unify(sequence(item(grid(PARTS)))).contents
    assert content.text == tag(content, f"\n{EXPECTED}\n") and content.metadata.assets[0].description == "Parts of the lamp."


@pytest.mark.usefixtures("hiyal")
def test_the_llm_captioners_async_twin_and_its_own_prompt():
    model = AsyncModel(lambda summary: ANSWER)
    captioner = LLMCaptioner(llm=model, columns_prompt="Name the columns.", max_table_rows=30)
    assert asyncio.run(captioner.describe_table_async(grid(PARTS))) == EXPECTED
    assert model.requests[0][0] == "Name the columns."


@pytest.mark.usefixtures("hiyal")
@pytest.mark.parametrize("reply,message", [
    ("not JSON", "could not be read"),
    (json.dumps({"table": "  ", "columns": []}), "no table description"),
    (SimpleNamespace(status="incomplete", text=ANSWER), "could not be read"),
])
def test_an_unreadable_answer_falls_back_to_the_columns(reply, message):
    captioner = LLMCaptioner(llm=Model(lambda summary: reply))
    with pytest.raises(RuntimeError, match=message):
        captioner.describe_table(grid(PARTS))
    result = ContentUnifier(captioner).unify(sequence(item(grid(PARTS))))
    assert message in result.findings[0].message and "- Replaced: number, 1 to 30" in result.contents[0].text


@pytest.mark.parametrize("summary,error", [("  ", ValueError), (7, TypeError)])
def test_a_bad_summary_is_a_caller_error(summary, error):
    with pytest.raises(error, match="summary"):
        LLMCaptioner(llm=Model(lambda _: ANSWER)).describe_columns(summary)
