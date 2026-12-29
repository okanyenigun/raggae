"""Markdown blocks located by source lines, and the readers and extractors that work by them."""

import sys
from base64 import b64encode
from io import BytesIO

import pytest
from PIL import Image
from pydantic import ValidationError

from raggae.documents.image_extractor import MarkdownImageExtractor
from raggae.documents.layout_analysis import (
    DocumentLayoutAnalyzer, HtmlDocumentLocation, LayoutAnalysisResult, LayoutRegion, LayoutSurface,
    MarkdownDocumentLocation, MarkdownLayoutAnalyzer, MarkdownLinesLocation,
)
from raggae.documents.shared.artifacts import Artifact
from raggae.documents.table_extractor import MarkdownTableExtractor
from raggae.documents.text_reader import MarkdownTextReader, RawMarkdownTextReader


def picture(color):
    with BytesIO() as output:
        Image.new("RGB", (4, 3), color).save(output, "PNG")
        return f"data:image/png;base64,{b64encode(output.getvalue()).decode()}"


RED, BLUE = picture("red"), picture("blue")
PAGE = f"""# Lamp

It was installed
in March.

![Red]({RED})

| Part | Count |
|------|-------|
| Cable | 1 |

- first
- second

The end.
"""


def analyze(text, **settings):
    return MarkdownLayoutAnalyzer(**settings).analyze(text.encode() if isinstance(text, str) else text)


def regions(text):
    """Each region's kind, first and last line; and for a picture its position in them."""
    found = []
    for region in analyze(text).regions:
        place = region.location
        picture_position = () if place.image_index is None else (place.image_index,)
        found.append((region.kind, place.first_line, place.last_line, *picture_position))
    return found


def hand_made(*items):
    """A layout of our own lines: (id, kind, first line, last line[, picture position])."""
    return LayoutAnalysisResult(
        outcome="success",
        surfaces=(LayoutSurface(id_="md", kind="flow", location=MarkdownDocumentLocation()),),
        regions=tuple(
            LayoutRegion(
                id=id_, surface_id="md", kind=kind,
                location=MarkdownLinesLocation(first_line=first, last_line=last, image_index=index[0] if index else None),
            )
            for id_, kind, first, last, *index in items
        ),
    )


# The map -----------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["path", "string", "bytes", "artifact"])
def test_blocks_are_mapped_in_order_by_their_lines(tmp_path, kind):
    path = tmp_path / "lamp.md"
    path.write_text(PAGE)
    source = {"path": path, "string": str(path), "bytes": PAGE.encode(), "artifact": Artifact(path=path)}[kind]
    result = MarkdownLayoutAnalyzer().analyze(source)
    assert result.outcome == "success" and not result.findings
    assert [surface.kind for surface in result.surfaces] == ["flow"]
    assert [(r.kind, r.location.first_line, r.location.last_line) for r in result.regions] == [
        ("heading", 1, 1), ("text", 3, 4), ("image", 6, 6), ("table", 8, 10), ("text", 12, 13), ("text", 15, 15),
    ]
    assert [region.native_order for region in result.regions] == [0, 1, 2, 3, 4, 5]
    assert path.read_text() == PAGE
    assert LayoutAnalysisResult.model_validate_json(result.model_dump_json()) == result


def test_every_block_kind():
    assert regions("Title\n=====\n\n> a quote\n\n```\ncode\n\nmore\n```\n\n    indented\n\n<div>\nraw\n</div>\n") == [
        ("heading", 1, 2), ("text", 4, 4), ("text", 6, 10), ("text", 12, 12), ("unknown", 14, 16),
    ]


def test_separators_are_not_mapped_and_link_definitions_are():
    assert regions("One [a][x].\n\n---\n\nTwo.\n\n[x]: https://example.com\n[y]: https://example.org\n") == [
        ("text", 1, 1), ("text", 5, 5), ("text", 7, 8),
    ]
    assert regions("---\ntitle: Lamp\n---\n\nText.\n") == [("heading", 2, 3), ("text", 5, 5)]


def test_a_table_or_picture_inside_a_list_or_quote_splits_it():
    listed = f"1. Start.\n\n   ![Red]({RED})\n\n2. Read:\n\n   | a |\n   |---|\n   | 1 |\n\n   Then go on.\n"
    assert regions(listed) == [("text", 1, 1), ("image", 3, 3, 0), ("text", 5, 5), ("table", 7, 9), ("text", 11, 11)]
    quoted = "> Before.\n>\n> | a |\n> |---|\n> | 1 |\n"
    assert regions(quoted) == [("text", 1, 1), ("table", 3, 5)]


def test_a_picture_with_text_around_it_follows_its_paragraph():
    assert regions(f"See ![Red]({RED}) and ![Blue]({BLUE}).\n\nEnd.\n") == [
        ("text", 1, 1), ("image", 1, 1, 0), ("image", 1, 1, 1), ("text", 3, 3),
    ]
    assert regions(f"| a | b |\n|---|---|\n| ![Red]({RED}) | ![Blue]({BLUE}) |\n") == [
        ("table", 1, 3), ("image", 3, 3, 0), ("image", 3, 3, 1),
    ]


def test_a_paragraph_of_pictures_is_text_too_unless_they_are_in_the_file():
    assert regions(f"![Red]({RED})\n[![Blue]({BLUE})](https://example.com)\n") == [("image", 1, 2, 0), ("image", 1, 2, 1)]
    # The line is all the document holds of a picture kept in another file.
    assert regions("![Pump](photos/pump.png)\n") == [("text", 1, 1), ("image", 1, 1, 0)]
    # A reference-style picture: its bytes stand in the definition, which is not text.
    assert regions(f"![Red][r]\n\nEnd.\n\n[r]: {RED}\n") == [("image", 1, 1, 0), ("text", 3, 3)]


def test_code_is_never_a_table_or_a_picture():
    assert regions(f"```\n| a |\n|---|\n| 1 |\n![Red]({RED})\n```\n") == [("text", 1, 6)]


@pytest.mark.parametrize("html,reported", [
    ("<table><tr><td>1</td></tr></table>", True), ("Text <img src='x.png'> here.", True),
    ("<!-- a note -->", False), ("Text<br>here.", False),
])
def test_tables_and_pictures_written_as_html_are_reported(html, reported):
    result = analyze(html)
    assert [f.code for f in result.findings] == (["layout.markdown.raw_html"] if reported else [])
    assert result.outcome == ("partial" if reported else "success") and len(result.regions) == 1


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"])
def test_lines_are_numbered_the_same_for_every_line_ending(ending):
    # U+2028 and a form feed end a line in Python's splitlines, but not in Markdown.
    text = "One\u2028still\x0cone.\n\n| a |\n|---|\n| 1 |\n\nEnd.\n".replace("\n", ending)
    layout = analyze(text)
    assert [(r.kind, r.location.first_line) for r in layout.regions] == [("text", 1), ("table", 3), ("text", 7)]
    blocks = RawMarkdownTextReader().read(text.encode(), layout=layout).blocks
    assert [block.text for block in blocks] == ["One\u2028still\x0cone.", "End."]


def test_empty_documents_and_a_byte_order_mark():
    for text in ("", "\n\n", "---\n"):
        assert analyze(text).outcome == "success" and not analyze(text).regions
    assert regions("\ufeff# Lamp\n") == [("heading", 1, 1)]


def test_limits_and_failures(tmp_path):
    limited = analyze(PAGE, max_regions=2)
    assert limited.outcome == "partial" and len(limited.regions) == 2
    assert [f.code for f in limited.findings] == ["layout.markdown.region_limit"]
    path = tmp_path / "lamp.md"
    path.write_text(PAGE)
    for result, code in (
        (analyze(PAGE, max_source_bytes=10), "source_too_large"),
        (MarkdownLayoutAnalyzer(max_source_bytes=10).analyze(path), "source_too_large"),
        (MarkdownLayoutAnalyzer().analyze(tmp_path / "missing.md"), "source_unreadable"),
        (MarkdownLayoutAnalyzer().analyze(tmp_path), "source_unreadable"),
        (analyze("Café".encode("cp1252")), "encoding_unsupported"),
    ):
        assert result.outcome == "failed" and [f.code for f in result.findings] == [f"layout.markdown.{code}"]


def test_a_parser_failure_is_a_finding_and_a_missing_parser_names_the_extra(monkeypatch):
    import markdown_it

    def broken(*args, **kwargs):
        raise RecursionError("private details")

    with monkeypatch.context() as patch:
        patch.setattr(markdown_it.MarkdownIt, "parse", broken)
        result = analyze(PAGE)
    assert [f.code for f in result.findings] == ["layout.markdown.parse_failed"]
    assert "private" not in result.model_dump_json()
    monkeypatch.setitem(sys.modules, "markdown_it", None)
    with pytest.raises(ImportError, match=r"raggae\[layout-markdown\]"):
        analyze(PAGE)


def test_locations_are_checked():
    for wrong in ({"first_line": 0, "last_line": 1}, {"first_line": 3, "last_line": 2}, {"first_line": 1, "last_line": 1, "image_index": -1}):
        with pytest.raises(ValidationError):
            MarkdownLinesLocation(**wrong)
    lines = MarkdownLinesLocation(first_line=1, last_line=1)
    html = LayoutSurface(id_="s", kind="flow", location=HtmlDocumentLocation(element="document"))
    with pytest.raises(ValidationError, match="HTML flow regions"):
        LayoutAnalysisResult(
            outcome="success", surfaces=(html,), regions=(LayoutRegion(id="r", surface_id="s", kind="text", location=lines),)
        )


def test_the_coordinator_maps_markdown_and_studies_the_map():
    report = DocumentLayoutAnalyzer().analyze(f"Intro.\n\n| a |\n|---|\n| ![Red]({RED}) |\n".encode(), source_format="md")
    assert report.analyzer == "layout_analysis_markdown" and report.outcome == "success"
    assert [(e.before_region_id, e.after_region_id) for e in report.reading_order.edges] == [
        ("markdown-r1", "markdown-r2"), ("markdown-r2", "markdown-r3"),
    ]
    assert [(r.kind, r.source_region_id, r.target_region_id, r.basis) for r in report.relationships.relationships] == [
        ("contains", "markdown-r2", "markdown-r3", "line_containment"),
    ]


# Reading and extracting by region -------------------------------------------------


def test_the_raw_reader_returns_each_regions_lines_as_written():
    layout = analyze(PAGE)
    result = RawMarkdownTextReader().read(PAGE.encode(), layout=layout)
    assert result.outcome == "success" and not result.findings
    assert [(block.region_id, block.text) for block in result.blocks] == [
        ("markdown-r1", "# Lamp"), ("markdown-r2", "It was installed\nin March."),
        ("markdown-r5", "- first\n- second"), ("markdown-r6", "The end."),
    ]
    assert {block.content_format for block in result.blocks} == {"markdown"}
    table = RawMarkdownTextReader().read(PAGE.encode(), layout=layout, region_ids=["markdown-r4"])
    assert table.blocks[0].text == "| Part | Count |\n|------|-------|\n| Cable | 1 |"


def test_the_parsed_reader_returns_the_same_blocks_as_without_a_layout_each_with_its_region():
    source = "# Lamp\n\n- first\n- **second**\n\n```\ncode\n```\n"
    whole = MarkdownTextReader().read(source.encode())
    result = MarkdownTextReader().read(source.encode(), layout=analyze(source))
    assert [block.text for block in result.blocks] == [block.text for block in whole.blocks] == ["Lamp", "first", "second", "code\n"]
    assert [block.region_id for block in result.blocks] == ["markdown-r1", "markdown-r2", "markdown-r2", "markdown-r3"]
    page = MarkdownTextReader().read(PAGE.encode(), layout=analyze(PAGE))
    assert "Cable" not in [block.text for block in page.blocks]


def test_the_parsed_reader_reports_raw_html_and_regions_without_text():
    source = "Fine.\n\n<div>raw</div>\n\n[x]: https://example.com\n"
    result = MarkdownTextReader().read(source.encode(), layout=analyze(source))
    assert result.outcome == "partial" and [block.text for block in result.blocks] == ["Fine."]
    assert [(f.code, f.region_id) for f in result.findings] == [("html_omitted", "markdown-r2"), ("empty", "markdown-r3")]


def test_tables_and_pictures_name_their_region():
    layout = analyze(PAGE)
    tables = MarkdownTableExtractor().extract(PAGE.encode(), layout=layout)
    whole = MarkdownTableExtractor().extract(PAGE.encode())
    assert [table.region_id for table in tables.tables] == ["markdown-r4"] and tables.outcome == "success"
    assert tables.tables[0].model_copy(update={"region_id": None}) == whole.tables[0]
    images = MarkdownImageExtractor().extract(PAGE.encode(), layout=layout)
    assert [(image.region_id, image.alt_text) for image in images.images] == [("markdown-r3", "Red")]


def test_a_quoted_table_with_too_many_cells_says_so_for_its_region():
    source = "> | a |\n> |---|\n> | 1 | 2 |\n"
    result = MarkdownTableExtractor().extract(source.encode(), layout=analyze(source))
    assert [[cell.text for cell in table.cells] for table in result.tables] == [["a", "1"]]
    assert [(f.code, f.region_id) for f in result.findings] == [("fields_dropped", "markdown-r1")]


def test_pictures_of_the_same_lines_go_to_their_own_regions():
    source = f"![Red]({RED}) ![Blue]({BLUE})\n\n![Pump](photos/pump.png)\n"
    result = MarkdownImageExtractor().extract(source.encode(), layout=analyze(source))
    assert [(image.region_id, image.alt_text) for image in result.images] == [("markdown-r1", "Red"), ("markdown-r2", "Blue")]
    assert [(f.code, f.region_id) for f in result.findings] == [("reference_unresolved", "markdown-r4")]


def test_named_regions_of_any_kind_give_what_is_inside_them_to_the_innermost():
    source = f"| a |\n|---|\n| ![Red]({RED}) |\n\nWords.\n"
    layout = analyze(source)  # r1 the table, r2 its picture, r3 the words
    extract = MarkdownImageExtractor().extract
    assert [i.region_id for i in extract(source.encode(), layout=layout, region_ids=["markdown-r1"]).images] == ["markdown-r1"]
    both = extract(source.encode(), layout=layout, region_ids=["markdown-r1", "markdown-r2"])
    assert [i.region_id for i in both.images] == ["markdown-r2"] and not both.findings
    for worker in (MarkdownImageExtractor(), MarkdownTableExtractor()):
        nothing = worker.extract(source.encode(), layout=layout, region_ids=["markdown-r3"])
        assert nothing.outcome == "success" and [(f.code, f.region_id) for f in nothing.findings] == [("empty", "markdown-r3")]


@pytest.mark.parametrize("work", [
    RawMarkdownTextReader().read, MarkdownTextReader().read, MarkdownTableExtractor().extract, MarkdownImageExtractor().extract,
], ids=["raw", "parsed", "table", "image"])
def test_regions_that_do_not_fit_the_document_are_findings(work):
    layout = hand_made(("far", "text", 40, 41), ("a", "text", 1, 1), ("b", "text", 1, 1))
    result = work(b"One line.\n", layout=layout, region_ids=["far", "a", "b"])
    assert result.outcome == "failed" and [(f.code, f.region_id) for f in result.findings] == [
        ("region_unresolved", "far"), ("selection_overlap", "a"), ("selection_overlap", "b"),
    ]


def test_picture_regions_are_for_the_image_extractor():
    layout = hand_made(("photo", "image", 1, 1, 0), ("gone", "image", 1, 1, 7))
    source = f"![Red]({RED})\n".encode()
    for work in (RawMarkdownTextReader().read, MarkdownTextReader().read, MarkdownTableExtractor().extract):
        refused = work(source, layout=layout, region_ids=["photo"])
        assert refused.outcome == "failed" and [f.code for f in refused.findings] == ["selection_unsupported"]
    result = MarkdownImageExtractor().extract(source, layout=layout)
    assert result.outcome == "partial" and [image.region_id for image in result.images] == ["photo"]
    assert [(f.code, f.region_id) for f in result.findings] == [("region_unresolved", "gone")]


def test_a_blank_region_is_empty():
    layout = hand_made(("blank", "text", 2, 2))
    for reader in (RawMarkdownTextReader(), MarkdownTextReader()):
        result = reader.read(b"One.\n\nTwo.\n", layout=layout)
        assert result.outcome == "success" and [(f.code, f.region_id) for f in result.findings] == [("empty", "blank")]
