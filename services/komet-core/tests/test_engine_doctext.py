"""The engine's document reader (services/komet-engine/doctext.py): what it prints for a Word, Excel or PowerPoint file, and how it ends on a bad one.

The files are made here part by part, as the archives of XML they are; the reader uses the standard library for them."""
import importlib.util
import io
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_doctext", REPO / "services" / "komet-engine" / "doctext.py")
doctext = importlib.util.module_from_spec(spec)
spec.loader.exec_module(doctext)

WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DRAW = "http://schemas.openxmlformats.org/drawingml/2006/main"
RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
DOCUMENT = (f'<?xml version="1.0"?><w:document xmlns:w="{WORD}"><w:body>'
            '<w:p><w:r><w:t>Shopping </w:t></w:r><w:r><w:t>List</w:t></w:r></w:p>'
            '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Item</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Price</w:t></w:r></w:p></w:tc></w:tr>'
            '<w:tr><w:tc><w:p><w:r><w:t>Milk</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>3.50</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
            '<w:p><w:r><w:t>One</w:t><w:tab/><w:t>two</w:t><w:br/><w:t>three &amp; &lt;b&gt;four&lt;/b&gt;</w:t></w:r></w:p>'
            '<w:sectPr/></w:body></w:document>')
WORKBOOK = (f'<workbook xmlns="{SHEET}" xmlns:r="{RELS}"><sheets><sheet name="Budget" sheetId="1" r:id="rId1"/>'
            '<sheet name="Chart" sheetId="2" r:id="rId9"/></sheets></workbook>')
WORKBOOK_RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                 '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
STRINGS = f'<sst xmlns="{SHEET}"><si><t>Item</t></si><si><r><t>Pri</t></r><r><t>ce</t></r></si><si><t>Milk</t></si></sst>'
SHEET1 = (f'<worksheet xmlns="{SHEET}"><sheetData>'
          '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
          '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>3.5</v></c><c r="C2" t="b"><v>1</v></c></row>'
          '<row r="3"><c r="A3" t="inlineStr"><is><t>Total</t></is></c><c r="B3"><f>SUM(B2:B2)</f><v>3.5</v></c><c r="C3"><f>NOW()</f></c>'
          '<c r="D3" t="s"><v>99</v></c></row></sheetData></worksheet>')
SLIDE = (f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" xmlns:a="{DRAW}"><p:cSld><p:spTree>'
         '<p:sp><p:txBody><a:p><a:r><a:t>{title}</a:t></a:r></a:p>'
         '<a:p><a:r><a:t>First </a:t></a:r><a:r><a:t>point</a:t></a:r></a:p><a:p/></p:txBody></p:sp>'
         '</p:spTree></p:cSld></p:sld>')


DOCTYPE = '<!DOCTYPE d [<!ENTITY a "aaaa">]>'
BOOK = {"xl/workbook.xml": WORKBOOK, "xl/_rels/workbook.xml.rels": WORKBOOK_RELS, "xl/sharedStrings.xml": STRINGS, "xl/worksheets/sheet1.xml": SHEET1}


def made(tmp_path, name, parts) -> str:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for inner, text in parts.items():
            archive.writestr(inner, text)
    (tmp_path / name).write_bytes(raw.getvalue())
    return str(tmp_path / name)


def test_a_word_document_is_its_paragraphs_and_its_tables_row_by_row(tmp_path):
    text = doctext.text_of(made(tmp_path, "list.docx", {"word/document.xml": DOCUMENT}))
    assert text == "Shopping List\n\nItem\tPrice\nMilk\t3.50\n\nOne\ttwo\nthree & <b>four</b>"  # marks in the text stay text


def test_a_workbook_is_its_sheets_with_values_and_the_formulas_as_written(tmp_path):
    parts = BOOK
    text = doctext.text_of(made(tmp_path, "Budget.XLSX", parts))
    assert text == "Sheet: Budget\n\nItem\tPrice\nMilk\t3.5\tTRUE\nTotal\t3.5 (=SUM(B2:B2))\t=NOW()\n\nSheet: Chart\n\n(not a sheet of cells)"


def test_a_presentation_is_its_slides_in_their_order(tmp_path):
    parts = {f"ppt/slides/slide{n}.xml": SLIDE.replace("{title}", f"Title {n}") for n in (10, 2, 1)}
    parts["ppt/slides/_rels/slide1.xml.rels"] = "<x/>"
    text = doctext.text_of(made(tmp_path, "deck.pptx", parts))
    assert text == "Slide 1\n\nTitle 1\nFirst point\n\nSlide 2\n\nTitle 2\nFirst point\n\nSlide 10\n\nTitle 10\nFirst point"


def test_long_text_is_cut_and_says_so_and_long_sheets_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(doctext, "LIMIT", 20)
    text = doctext.text_of(made(tmp_path, "list.docx", {"word/document.xml": DOCUMENT}))
    assert text == "Shopping List\n\nItem\n" + doctext.CUT  # the first 20 characters, without the tab they ended on
    monkeypatch.setattr(doctext, "LIMIT", 100_000)
    monkeypatch.setattr(doctext, "MAX_ROWS", 2)
    parts = BOOK
    assert "Milk\t3.5\tTRUE\n[Only the first 2 rows of this sheet are shown.]" in doctext.text_of(made(tmp_path, "b.xlsx", parts))


@pytest.mark.parametrize("name, parts, says", [
    ("empty.docx", {"other.xml": "<x/>"}, "not a Word document"),
    ("empty.xlsx", {"word/document.xml": DOCUMENT}, "not an Excel workbook"),
    ("empty.pptx", {"word/document.xml": DOCUMENT}, "not a PowerPoint presentation"),
    ("entities.docx", {"word/document.xml": '<?xml version="1.0"?>' + DOCTYPE + DOCUMENT[21:]}, "declares its own entities"),
    # the declaration hidden behind a long comment is met by the parser all the same
    ("late.docx", {"word/document.xml": '<?xml version="1.0"?><!--' + "x" * 5000 + '-->' + DOCTYPE + DOCUMENT[21:]}, "declares its own"),
    ("broken.docx", {"word/document.xml": "<w:document"}, "could not be read"),
    ("notes.txt", {"word/document.xml": DOCUMENT}, "not a document KOMET shows"),
    ("noending", {"word/document.xml": DOCUMENT}, "not a document KOMET shows"),
])
def test_what_is_not_such_a_document_ends_as_one_plain_line(tmp_path, capsys, name, parts, says):
    assert doctext.main([made(tmp_path, name, parts)]) == 3
    printed = capsys.readouterr()
    assert says in printed.out and printed.out.count("\n") == 1 and printed.err == "" and "Traceback" not in printed.out


def test_a_file_that_is_not_an_archive_a_missing_one_and_a_part_too_large_are_refused(tmp_path, capsys, monkeypatch):
    (tmp_path / "fake.docx").write_bytes(b"MZ this is a program, not a document")
    assert doctext.main([str(tmp_path / "fake.docx")]) == 3 and "not the document its name says" in capsys.readouterr().out
    assert doctext.main([str(tmp_path / "missing.docx")]) == 3 and "no such file" in capsys.readouterr().out
    monkeypatch.setattr(doctext, "MAX_PART", 200)  # an archive whose part unpacks to far more than it weighs
    assert doctext.main([made(tmp_path, "bomb.docx", {"word/document.xml": DOCUMENT + " " * 5000})]) == 3
    assert "too large to show" in capsys.readouterr().out
    monkeypatch.setattr(doctext, "MAX_FILE", 10)
    assert doctext.main([made(tmp_path, "big.docx", {"word/document.xml": DOCUMENT})]) == 3 and "too large to show" in capsys.readouterr().out
    assert doctext.main([]) == 2 and doctext.main(["a", "b"]) == 2


def test_the_sentences_the_reader_says_are_the_ones_the_hub_passes_on_and_the_image_has_the_reader():
    from komet.hub import preview
    from komet.hub.engine import READER

    source = (REPO / "services" / "komet-engine" / "doctext.py").read_text(encoding="utf-8")
    for sentence in preview.READER_SAYS:
        assert f'"{sentence}"' in source, sentence
    assert doctext.CUT == preview.CUT and READER == "python3 /opt/komet/doctext.py"
    docker = (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chown=root:root --chmod=0555 services/komet-engine/doctext.py /opt/komet/doctext.py" in docker
    assert "import subprocess" not in source and "os.system" not in source and "open(path, \"w" not in source  # it reads; it runs and writes nothing


NAMES = " ".join(f'xmlns:{short}="urn:oasis:names:tc:opendocument:xmlns:{long}:1.0"' for short, long in (
    ("office", "office"), ("text", "text"), ("table", "table"), ("draw", "drawing"), ("presentation", "presentation"), ("manifest", "manifest")))


def opened(folder, name, kind, body, manifest=""):
    parts = {"content.xml": (f"<office:document-content {NAMES}><office:body><office:{kind}>{body}</office:{kind}>"
                             "</office:body></office:document-content>"),
             "META-INF/manifest.xml": f"<manifest:manifest {NAMES}>{manifest}</manifest:manifest>"}
    return made(folder, name, parts)


def test_an_opendocument_text_is_its_paragraphs_lists_and_tables_in_order_without_remarks_and_what_was_struck_out(tmp_path):
    body = ("<text:tracked-changes><text:p>struck out</text:p></text:tracked-changes><text:h>Trip</text:h>"
            '<text:p>One<text:tab/>two<text:s text:c="3"/>three<text:line-break/><text:span>four</text:span> five'
            "<office:annotation><text:p>a remark</text:p></office:annotation>.</text:p>"
            "<text:list><text:list-item><text:p>Item</text:p></text:list-item></text:list>"
            "<table:table><table:table-header-rows><table:table-row><table:table-cell><text:p>a</text:p></table:table-cell>"
            "<table:table-cell><text:p>b</text:p><text:p>c</text:p></table:table-cell></table:table-row></table:table-header-rows></table:table>")
    assert doctext.text_of(opened(tmp_path, "a.odt", "text", body)) == "Trip\nOne\ttwo   three\nfour five.\nItem\n\na\tb c"


def test_an_opendocument_table_shows_its_sheets_formulas_and_repeated_cells_and_not_a_million_empty_rows(tmp_path, monkeypatch):
    row = ('<table:table-row table:number-rows-repeated="2"><table:table-cell table:number-columns-repeated="2"><text:p>x</text:p></table:table-cell>'
           '<table:table-cell table:formula="of:=SUM([.A1:.B1])"><text:p>2</text:p></table:table-cell>'
           '<table:table-cell table:number-columns-repeated="16000"/></table:table-row>')
    empty = '<table:table-row table:number-rows-repeated="1048000"><table:table-cell table:number-columns-repeated="16384"/></table:table-row>'
    path = opened(tmp_path, "a.ods", "spreadsheet", f'<table:table table:name="Costs">{row}{empty}</table:table>')
    assert doctext.text_of(path) == "Sheet: Costs\n\nx\tx\t2 (=SUM([.A1:.B1]))\nx\tx\t2 (=SUM([.A1:.B1]))"
    monkeypatch.setattr(doctext, "MAX_ROWS", 3)
    many = opened(tmp_path, "b.ods", "spreadsheet", '<table:table table:name="A">' + row.replace('"2"', '"999999999999999"', 1).replace(
        'number-rows-repeated="999999999999999"', 'number-rows-repeated="900000000"') + "</table:table>")
    assert doctext.text_of(many).endswith("[Only the first 3 rows of this sheet are shown.]") and doctext.text_of(many).count("SUM") == 3


def test_an_opendocument_presentation_is_its_slides_without_the_speakers_notes(tmp_path):
    slide = ("<draw:page><draw:frame><draw:text-box><text:p>Hello</text:p></draw:text-box></draw:frame>"
             "<presentation:notes><draw:frame><text:p>secret note</text:p></draw:frame></presentation:notes></draw:page>")
    assert doctext.text_of(opened(tmp_path, "a.odp", "presentation", slide * 2)) == "Slide 1\n\nHello\n\nSlide 2\n\nHello"


def test_an_opendocument_file_that_is_locked_another_kind_or_built_to_swell_is_one_plain_line(tmp_path, capsys):
    deep = "<text:section>" * 5000 + "<text:p>x</text:p>" + "</text:section>" * 5000
    for name, kind, body, manifest, line in (
            ("a.odt", "text", "", "<manifest:encryption-data/>", "This document is locked with a password."),
            ("a.odt", "spreadsheet", "", "", "This is not an OpenDocument text KOMET can read."),
            ("a.ods", "text", "", "", "This is not an OpenDocument spreadsheet KOMET can read."),
            ("a.odp", "text", "", "", "This is not an OpenDocument presentation KOMET can read.")):
        assert doctext.main([opened(tmp_path, name, kind, body, manifest)]) == 3 and capsys.readouterr().out == line + "\n"
        from komet.hub.preview import READER_SAYS
        assert line in READER_SAYS
    assert doctext.main([opened(tmp_path, "deep.odt", "text", deep)]) == 0 and capsys.readouterr().out == "\n"
