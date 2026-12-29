"""A Word document's footnotes, endnotes and text boxes are content, read where they belong; its headers are not."""

import asyncio
from io import BytesIO

import pytest
from PIL import Image

docx = pytest.importorskip("docx")
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.opc.packuri import PackURI
from docx.opc.part import Part
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from raggae.documents.image_extractor import DocxImageExtractor
from raggae.documents.layout_analysis import DocxLayoutAnalyzer, DocxLayoutPolicy, DocxRegionRenderer, DocumentLayoutAnalyzer
from raggae.documents.pipeline import DocumentPipeline
from raggae.documents.table_extractor import DocxTableExtractor
from raggae.documents.text_reader import DocxTextReader

NS = nsdecls("w", "wp", "a", "pic", "r") + (
    ' xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    ' xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" xmlns:v="urn:schemas-microsoft-com:vml"'
)


def run(text):
    return f"<w:r><w:t xml:space='preserve'>{text}</w:t></w:r>"


def para(*inner, style=None):
    properties = f"<w:pPr><w:pStyle w:val='{style}'/></w:pPr>" if style else ""
    return f"<w:p {NS}>{properties}{''.join(inner)}</w:p>"


def table(*rows):
    return f"<w:tbl {NS}><w:tblPr/><w:tblGrid/>" + "".join(
        "<w:tr>" + "".join(f"<w:tc>{value if value.startswith('<w:p') else para(run(value))}</w:tc>" for value in row) + "</w:tr>" for row in rows
    ) + "</w:tbl>"


def refer(number, kind="footnote"):
    return f"<w:r><w:{kind}Reference w:id='{number}'/></w:r>"


def box(*blocks, beside=""):
    """A text box as Word writes it: a drawing, and a second copy for older versions."""
    content = f"<w:txbxContent>{''.join(blocks)}</w:txbxContent>"
    return (
        "<w:r><mc:AlternateContent><mc:Choice Requires='wps'><w:drawing><wp:anchor><wp:docPr id='9' name='tb' descr='a frame'/>"
        f"<a:graphic><a:graphicData uri='x'>{beside}<wps:wsp><wps:txbx>{content}</wps:txbx></wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing></mc:Choice>"
        f"<mc:Fallback><w:pict><v:shape><v:textbox>{content}</v:textbox></v:shape></w:pict></mc:Fallback></mc:AlternateContent></w:r>"
    )


def picture(name):
    return f"<pic:pic><pic:nvPicPr/><pic:blipFill><a:blip r:embed='{name}'/></pic:blipFill></pic:pic>"


def inline(name, alt):
    return f"<w:r><w:drawing><wp:inline><wp:docPr id='3' name='p' descr='{alt}'/><a:graphic><a:graphicData uri='x'>{picture(name)}</a:graphicData></a:graphic></wp:inline></w:drawing></w:r>"


def build(*blocks, footnotes=None, endnotes=None, pictures=0, header=None):
    """A document with these blocks; notes are texts by their number, or raw blocks. Pictures are named rIdP0, rIdP1, …"""
    document = docx.Document()
    for index in range(pictures):
        stream = BytesIO()
        Image.new("RGB", (40, 40 + index), "red").save(stream, "PNG")
        stream.seek(0)
        name, _ = document.part.get_or_add_image(stream)
        document.part.rels[f"rIdP{index}"] = document.part.rels[name]
        document.part.rels[f"rIdP{index}"]._rId = f"rIdP{index}"
        del document.part.rels[name]
    for kind, notes in (("footnote", footnotes), ("endnote", endnotes)):
        if notes is None:
            continue
        written = "".join(
            f"<w:{kind} w:id='{number}'>" + (note if note.startswith("<w:") else para(f"<w:r><w:{kind}Ref/></w:r>", run(" " + note))) + f"</w:{kind}>"
            for number, note in notes.items()
        )
        separator = f"<w:{kind} w:type='separator' w:id='-1'><w:p><w:r><w:separator/></w:r></w:p></w:{kind}>"
        part = Part(
            PackURI(f"/word/{kind}s.xml"), f"application/vnd.openxmlformats-officedocument.wordprocessingml.{kind}s+xml",
            f"<w:{kind}s {NS}>{separator}{written}</w:{kind}s>".encode(), document.part.package,
        )
        document.part.relate_to(part, getattr(RELATIONSHIP_TYPE, f"{kind}s".upper()))
    if header:
        document.sections[0].header.paragraphs[0].text = header
    body = document.element.body
    for block in blocks:
        body.insert(len(body) - 1, parse_xml(block))
    with BytesIO() as output:
        document.save(output)
        return output.getvalue()


def texts(data, **options):
    return [block.text for block in DocxTextReader().read(data, **options).blocks]


def both_ways(data):
    """The text without a layout, checked to be the same with one."""
    alone = texts(data)
    layout = DocxLayoutAnalyzer().analyze(data)
    assert texts(data, layout=layout) == alone
    return alone


def test_notes_follow_the_paragraph_that_refers_to_them():
    data = build(
        para(run("Visits rose."), refer(2), run(" Loans fell."), refer(1), refer(7, "endnote")), para(run("End.")),
        footnotes={1: "Without renewals.", 2: "Counted at the door.", 3: "Never used."}, endnotes={7: "See the archive."},
    )
    assert both_ways(data) == ["Visits rose. Loans fell.", "Counted at the door.", "Without renewals.", "See the archive.", "End."]
    layout = DocxLayoutAnalyzer().analyze(data)
    assert layout.outcome == "success" and not layout.findings
    assert [(region.kind, region.location.part, region.location.child_indexes) for region in layout.regions[1:4]] == [
        ("text", "word/footnotes.xml", (2,)), ("text", "word/footnotes.xml", (1,)), ("text", "word/endnotes.xml", (1,)),
    ]
    assert type(layout).model_validate_json(layout.model_dump_json()) == layout


def test_a_note_can_have_several_paragraphs_and_a_table():
    note = para(run(" First.")) + table(["a", "b"]) + para(run("Last."))
    assert both_ways(build(para(run("Text"), refer(1)), footnotes={1: note})) == ["Text", "First.\na | b\nLast."]


def test_a_tables_notes_follow_the_table_and_leave_its_values_alone():
    data = build(table(["Loans", para(run("14431"), refer(1))]), para(run("End.")), footnotes={1: "Without renewals."})
    assert texts(data) == ["Loans | 14431", "Without renewals.", "End."]
    result = DocumentPipeline(chunker=False).run(write(data), document_id="x")
    assert [item.kind for item in result.sequence.items] == ["table", "text", "text"]
    assert "14431" in result.contents[0].text and result.contents[1].text == "Without renewals."


@pytest.fixture(autouse=True)
def folder(tmp_path):
    write.path = tmp_path / "report.docx"


def write(data):
    write.path.write_bytes(data)
    return write.path


def test_a_captions_note_does_not_come_between_it_and_its_table():
    data = build(
        para(run("Table 1: Loans"), refer(1)), para(), table(["Loans", "14431"]), para(run("End.")),
        footnotes={1: "Without renewals."},
    )
    kinds = [region.kind for region in DocxLayoutAnalyzer().analyze(data).regions]
    assert kinds == ["caption", "table", "text", "text"]
    table_text, note, end = (content.text for content in DocumentPipeline(chunker=False).run(write(data)).contents)
    assert "\nTable 1: Loans\n" in table_text and (note, end) == ("Without renewals.", "End.")


def test_a_reference_without_its_note_is_reported():
    for data in (build(para(run("Text"), refer(4))), build(para(run("Text"), refer(4)), footnotes={1: "Other."})):
        for layout in (None, DocxLayoutAnalyzer().analyze(data)):
            result = DocxTextReader().read(data, layout=layout)
            assert result.outcome == "success" and [block.text for block in result.blocks] == ["Text"]
            assert [finding.code for finding in result.findings] == ["other_parts_unread"]


def test_a_damaged_notes_part_counts_as_missing_notes():
    data = build(para(run("Text"), refer(1)), footnotes={1: "<w:p><w:broken></w:p>"})
    assert both_ways(data) == ["Text"]
    assert [finding.code for finding in DocxTextReader().read(data).findings] == ["other_parts_unread"]


def test_a_note_is_read_once_where_it_comes_first():
    twice = build(para(run("One"), refer(1)), para(run("Two"), refer(1)), footnotes={1: "Noted."})
    assert both_ways(twice) == ["One", "Noted.", "Two"]
    circular = build(para(run("One"), refer(1)), footnotes={1: para(run("Noted."), refer(1))})
    assert both_ways(circular) == ["One", "Noted."]


def test_a_note_in_deleted_text_is_left_out():
    deleted = f"<w:del w:id='1' w:author='a'>{refer(1)}</w:del>"
    assert both_ways(build(para(run("Text"), deleted), footnotes={1: "Gone."})) == ["Text"]


def test_a_text_boxs_paragraphs_and_tables_are_regions_of_their_own():
    data = build(
        para(run("Main."), box(para(run("Opening hours"), style="Heading2"), para(run("Closed on Monday.")), table(["Tue", "10-18"]))),
        para(run("End.")),
    )
    assert texts(data) == ["Main.", "Opening hours", "Closed on Monday.", "Tue | 10-18", "End."]
    layout = DocxLayoutAnalyzer().analyze(data)
    assert layout.outcome == "success"
    assert [region.kind for region in layout.regions] == ["text", "heading", "text", "table", "text"]
    assert texts(data, layout=layout) == ["Main.", "Opening hours", "Closed on Monday.", "End."]
    for result in (DocxTableExtractor().extract(data), DocxTableExtractor().extract(data, layout=layout)):
        assert [[cell.text for cell in found.cells] for found in result.tables] == [["Tue", "10-18"]]
    result = DocumentPipeline(chunker=False).run(write(data))
    assert [item.kind for item in result.sequence.items] == ["text", "text", "text", "table", "text"]


def test_a_text_box_in_a_table_cell_follows_the_table():
    data = build(table(["Cell", para(run("Value"), box(para(run("Boxed."))))]), para(run("End.")))
    assert texts(data) == ["Cell | Value", "Boxed.", "End."]
    layout = DocxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["table", "text", "text"]
    assert texts(data, layout=layout) == ["Boxed.", "End."]


def test_a_text_box_inside_a_text_box_and_a_content_control_in_one():
    inner = box(para(run("C")))
    assert both_ways(build(para(run("A"), box(para(run("B"), inner))))) == ["A", "B", "C"]
    data = build(para(box(f"<w:sdt><w:sdtContent>{para(run('Controlled.'))}</w:sdtContent></w:sdt>")))
    assert both_ways(data) == ["Controlled."]
    for made in (build(para(run("A"), box(para(run("B"), inner)))), data):
        assert not DocxTextReader().read(made, layout=DocxLayoutAnalyzer().analyze(made)).findings


def test_only_the_first_of_several_alternatives_is_read():
    def choice(name):
        drawing = f"<w:drawing><wps:txbx><w:txbxContent>{para(run(name))}</w:txbxContent></wps:txbx></w:drawing>"
        return f"<mc:Choice Requires='wps'>{drawing}</mc:Choice>"
    data = build(para(f"<w:r><mc:AlternateContent>{choice('First')}{choice('Second')}</mc:AlternateContent></w:r>"))
    assert both_ways(data) == ["First"]


def test_an_old_drawing_with_a_picture_and_a_text_box_keeps_both():
    shapes = f"<v:shape><v:imagedata r:id='rIdP0'/></v:shape><v:shape><v:textbox><w:txbxContent>{para(run('Boxed.'))}</w:txbxContent></v:textbox></v:shape>"
    data = build(para(f"<w:r><w:pict><v:group>{shapes}</v:group></w:pict></w:r>"), pictures=1)
    assert both_ways(data) == ["Boxed."]
    assert [region.kind for region in DocxLayoutAnalyzer().analyze(data).regions] == ["unknown", "text"]


@pytest.mark.parametrize("wrapped", [
    f"<w:ins w:id='1' w:author='a'>{run('Wrapped.')}</w:ins>",
    f"<w:sdt><w:sdtContent>{run('Wrapped.')}</w:sdtContent></w:sdt>",
    f"<w:fldSimple w:instr='DATE'>{run('Wrapped.')}</w:fldSimple>",
])
def test_a_paragraph_whose_text_is_all_inserted_or_controlled_has_a_region(wrapped):
    data = build(para(wrapped), para(run("End.")))
    assert both_ways(data) == ["Wrapped.", "End."]
    layout = DocxLayoutAnalyzer().analyze(data)
    assert layout.outcome == "success" and "Wrapped." in DocxRegionRenderer().render(data, layout)


def test_a_mark_between_blocks_is_not_content():
    data = build(para(run("One.")), f"<w:bookmarkEnd {NS} w:id='0'/>", para(run("End.")))
    layout = DocxLayoutAnalyzer().analyze(data)
    assert layout.outcome == "success" and [region.kind for region in layout.regions] == ["text", "text"]
    assert DocxTextReader().read(data, layout=layout).outcome == "success"


def test_an_equation_makes_the_map_partial():
    equation = "<m:oMath xmlns:m='http://schemas.openxmlformats.org/officeDocument/2006/math'><m:r><m:t>x</m:t></m:r></m:oMath>"
    layout = DocxLayoutAnalyzer().analyze(build(para(equation), para(run("End."))))
    assert [finding.code for finding in layout.findings] == ["layout.docx.additional_content"]


def test_a_paragraph_selected_alone_says_what_it_leaves_out():
    data = build(para(run("Main."), box(para(run("Boxed."))), refer(1)), footnotes={1: "Noted."})
    layout = DocxLayoutAnalyzer().analyze(data)
    result = DocxTextReader().read(data, layout=layout, region_ids=[layout.regions[0].id])
    assert [block.text for block in result.blocks] == ["Main."]
    assert [finding.code for finding in result.findings] == ["other_parts_unread", "text_boxes_unread"]


def test_a_picture_grouped_with_its_caption_box_gets_the_caption():
    data = build(para(run("Main."), box(para(run("Figure 1: The plan"), style="Caption"), beside=picture("rIdP0"))), para(run("End.")), pictures=1)
    layout = DocxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["text", "image", "caption", "text"]
    result = DocumentPipeline(chunker=False).run(write(data))
    assert [item.kind for item in result.sequence.items] == ["text", "image", "text"]
    assert result.sequence.items[1].caption.content.text == "Figure 1: The plan"


def test_pictures_inside_a_text_box_are_found_once():
    inside = box(para(run("Boxed.")), para(inline("rIdP0", "a lamp")))
    data = build(para(inside), pictures=1)
    layout = DocxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["text", "image"]
    images = DocxImageExtractor().extract(data, layout=layout).images
    assert [image.alt_text for image in images] == ["a lamp"] and images[0].region_id == layout.regions[1].id
    # Beside another picture, both are found through the drawing that holds them.
    data = build(para(box(para(run("Boxed.")), para(inline("rIdP0", "a lamp")), beside=picture("rIdP1"))), pictures=2)
    layout = DocxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["image", "text"]
    assert len(DocxImageExtractor().extract(data, layout=layout).images) == 2


def test_headers_are_left_out_and_told_by_the_reader_alone():
    data = build(para(run("Main.")), header="Confidential")
    report = DocumentLayoutAnalyzer().analyze(write(data))
    assert report.layout.outcome == "success" and report.relationships.outcome == "success"
    for layout in (None, report.layout):
        result = DocxTextReader().read(data, layout=layout)
        assert result.outcome == "success" and [block.text for block in result.blocks] == ["Main."]
        assert [(finding.code, finding.region_id) for finding in result.findings] == [("other_parts_unread", None)]


def test_a_content_control_is_read_with_its_boxes_and_notes_once():
    control = f"<w:sdt {NS}><w:sdtContent>{para(run('Inside.'), box(para(run('Boxed.'))), refer(1))}</w:sdtContent></w:sdt>"
    data = build(control, para(run("End.")), footnotes={1: "Noted."})
    assert texts(data) == ["Inside.", "Boxed.", "Noted.", "End."]
    layout = DocxLayoutAnalyzer().analyze(data)
    assert [region.kind for region in layout.regions] == ["unknown", "text"]
    assert texts(data, layout=layout) == ["Inside.\nBoxed.\nNoted.", "End."]


def test_the_region_limit_counts_notes_and_boxes():
    data = build(para(run("Main."), box(para(run("Boxed."))), refer(1)), para(run("End.")), footnotes={1: "Noted."})
    assert len(DocxLayoutAnalyzer().analyze(data).regions) == 4
    for limit in (1, 2, 3):
        layout = DocxLayoutAnalyzer(DocxLayoutPolicy(max_regions=limit)).analyze(data)
        assert len(layout.regions) == limit and [finding.code for finding in layout.findings] == ["layout.docx.region_limit"]


def test_the_rendered_layout_shows_notes_and_boxes():
    data = build(para(run("Main."), box(para(run("Boxed."))), refer(1)), footnotes={1: "Noted."})
    shown = DocxRegionRenderer().render(data, DocxLayoutAnalyzer().analyze(data))
    assert shown.index("Main.") < shown.index("Boxed.") < shown.index("Noted.")


def test_async_gives_the_same_map_and_text():
    data = build(para(run("Main."), box(para(run("Boxed."))), refer(1)), footnotes={1: "Noted."})
    layout = asyncio.run(DocxLayoutAnalyzer().analyze_async(data))
    assert layout == DocxLayoutAnalyzer().analyze(data)
    assert asyncio.run(DocxTextReader().read_async(data, layout=layout)) == DocxTextReader().read(data, layout=layout)
