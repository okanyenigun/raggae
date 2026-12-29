"""A CSV file's cells are read when they are asked for: never kept, and never read by surprise."""

from itertools import count

import pytest

from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.table_extractor import CsvTableExtractor, ExtractedTable, TableCell
from raggae.documents.table_extractor import models
from raggae.documents.table_extractor.models import LazyCells
from raggae.documents.unification import LLMCaptioner
from raggae.documents.unification.tables import table_parts

DATA = b"part,replaced,note\ncable,1,\nbulb,2\npump,3,old,extra\n"


def extract(source, **options):
    (table,) = CsvTableExtractor(**options).extract(source).tables
    return table


def loaded(table):
    """The same table with its cells in memory."""
    return ExtractedTable(**{**dict(table), "cells": tuple(table.cells)})


@pytest.fixture
def parts(tmp_path):
    path = tmp_path / "parts.csv"
    path.write_bytes(DATA)
    return path


@pytest.fixture
def no_cells(monkeypatch):
    """Making any cell fails, so what works does not go through the cells."""

    def refuse(**_):
        raise AssertionError("a cell was read")

    monkeypatch.setattr(models, "TableCell", refuse)


def test_the_cells_work_like_the_tuple_they_stand_for(parts):
    cells = extract(parts).cells
    every = tuple(cells)
    assert isinstance(cells, LazyCells) and all(isinstance(cell, TableCell) for cell in every)
    assert len(cells) == len(every) == 12 and list(cells) == list(every)
    assert (cells[0], cells[-1], cells[5]) == (every[0], every[-1], every[5])
    for wanted in (slice(2, 5), slice(None, None, 3), slice(None, None, -2), slice(-3, None), slice(5, 2), slice(2, 5, -1)):
        assert cells[wanted] == every[wanted]
    for outside in (12, -13):
        with pytest.raises(IndexError):
            cells[outside]
    assert cells == every and every == cells and hash(cells) == hash(every)
    assert cells != every[:-1] and cells != (*every[:-1], every[0]) and cells != "cells"
    assert repr(cells) == "<12 cells, read when asked for>"


def test_the_table_is_the_same_as_one_with_its_cells_in_memory(parts):
    table = extract(parts)
    other = loaded(table)
    assert isinstance(other.cells, tuple) and table == other and other == table
    assert table.column_labels() == other.column_labels() == ("part", "replaced", "note", "Column 4")
    assert list(table.data_rows()) == list(other.data_rows())
    for form in ("to_html", "to_markdown", "to_json", "to_xml"):
        assert getattr(table, form)() == getattr(other, form)()
    assert table.to_dataframe().equals(other.to_dataframe())
    assert table_parts(table) == table_parts(other)
    assert ExtractedTable.model_validate_json(table.model_dump_json()) == table
    assert table.model_dump() == other.model_dump() and table.model_copy(deep=True) == table


def test_extraction_labels_rows_and_statistics_do_not_make_cells(parts, no_cells):
    table = extract(parts)
    assert (table.row_count, table.column_count, len(table.cells)) == (4, 4, 12)
    assert [row[0] for row in table.data_rows()] == ["cable", "bulb", "pump"]
    with pytest.raises(AssertionError, match="a cell was read"):
        tuple(table.cells)


def test_a_long_csv_goes_through_the_pipeline_without_loading_its_rows(tmp_path, monkeypatch):
    path = tmp_path / "long.csv"
    path.write_text("part,replaced\n" + "".join(f"part {row},{row}\n" for row in range(500)))
    made = count()
    cell = models.TableCell
    monkeypatch.setattr(models, "TableCell", lambda **fields: next(made) and None or cell(**fields))
    (chunk,) = DocumentPipeline().run(path).contents
    # Only the header's cells, for the columns' names.
    assert "500 rows, 2 columns" in chunk.text and next(made) <= 3


def test_only_the_first_rows_are_read_for_the_names():
    read = []

    def rows():
        for number in range(1000):
            read.append(number)
            yield (f"a{number}", f"b{number}")

    table = ExtractedTable(
        cells=LazyCells(rows, length=2000, header_rows=1), row_count=1000, column_count=2, method="declared"
    )
    assert read == [] and table.column_labels() == ("a0", "b0") and read == [0, 1]


def test_a_changed_file_is_refused_and_a_deleted_one_is_missing(parts):
    table = extract(parts)
    parts.write_bytes(DATA + b"lamp,4,new\n")
    with pytest.raises(RuntimeError, match="changed after its table was extracted"):
        tuple(table.cells)
    parts.unlink()
    with pytest.raises(FileNotFoundError):
        list(table.data_rows())


@pytest.mark.parametrize("source", [DATA, Artifact(data=DATA)])
def test_a_table_from_bytes_needs_no_file(source):
    assert extract(source).cells[3].text == "cable"


def test_a_short_csvs_chunk_does_not_need_the_file(parts):
    (chunk,) = DocumentPipeline().run(parts).contents
    parts.unlink()
    (asset,) = chunk.metadata.assets
    assert isinstance(asset.table.cells, tuple) and asset.table.cells[3].text == "cable"


def test_rows_end_where_the_extraction_stopped():
    result = CsvTableExtractor().extract(b'A,B\n1,2\n3,"open\n')
    assert result.outcome == "partial" and [cell.text for cell in result.tables[0].cells] == ["A", "B", "1", "2"]


@pytest.mark.parametrize("data", [
    b"A\n" + b"ok\n" * 100_000 + b"\xff\n",  # far behind the first rows
    b'A\n1\n2,"open' + b" " * 100_000 + b"\xff\n",  # behind a record that ends the read
])
def test_text_that_cannot_be_decoded_fails_wherever_it_is(data):
    result = CsvTableExtractor().extract(data)
    assert result.outcome == "failed" and [finding.code for finding in result.findings] == ["decode_failed"]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "utf-32", "utf-16-le", "utf-32-le", "cp1252"])
def test_encodings_are_read_as_bytes_decode_reads_them(encoding):
    data = "Café,Prix\nthé,2\n".encode(encoding)
    # UTF-16 and UTF-32 may come without a byte order mark.
    given = encoding.removesuffix("-le")
    table = extract(data, encoding=given)
    assert table.cells[0].text == data.decode(given).split(",")[0] == "Café"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_line_breaks_are_read_alike_over_read_buffers(newline):
    rows = [f'"note {row}{newline}more",{row}' for row in range(3000)]
    table = extract(newline.join(["note,row", *rows, ""]).encode())
    given = list(table.data_rows())
    assert table.row_count == 3001 and given[-1] == [f"note 2999{newline}more", "2999"]


def test_a_csv_said_to_have_no_header_gets_none():
    data = b"Part,Count\ncable,1\nbulb,2\n"
    (part,) = table_parts(extract(data, header=False))
    assert [column.name for column in part.columns] == ["Column 1", "Column 2"] and part.row_count == 3


def test_rows_said_to_have_no_header_get_none():
    class Client:
        def query(self, **_):
            raise AssertionError("a long table is described by its columns")

    captioner = LLMCaptioner(llm=Client(), max_table_rows=1)
    summaries = []
    captioner.describe_columns = lambda summary: summaries.append(summary) or ("Parts.", {})
    captioner.describe_table([["Part", "Count"], ["cable", 1], ["bulb", 2]], header=False)
    assert "- Column 1: text" in summaries[0]
