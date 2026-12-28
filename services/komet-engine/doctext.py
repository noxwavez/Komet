#!/usr/bin/env python3
"""The text of a document, for KOMET's preview: `doctext.py <file>` prints what a .docx, .xlsx, .pptx, .odt, .ods, .odp or .pdf
says.

It runs in the engine, beside the agent's own work and with its rights, because a document is something the agent
or the person made and may be anything: komet-core never opens one itself. Word, Excel, PowerPoint and
OpenDocument files are read as what they are, zip archives of XML, with the standard library alone; a PDF is read with pypdf, which the
engine's image has. Nothing is written, nothing is run, no macro, link or picture is followed.

Exit 0 with the text on standard output (cut at LIMIT characters, the last line then says so); exit 3 with one
plain line on standard output when the file is not such a document or cannot be read.
"""
import sys
import zipfile
from xml.etree import ElementTree
from xml.parsers import expat

LIMIT = 100_000           # characters printed
MAX_FILE = 50 * 1024**2   # bytes of the document itself
MAX_PART = 30 * 1024**2   # bytes of one part inside it, unpacked
MAX_CELLS, MAX_SHEETS, MAX_DEEP = 300, 200, 40   # OpenDocument: cells of a row, tables, sections in sections
MAX_ROWS, MAX_SLIDES, MAX_PAGES = 2000, 300, 300
CUT = "[Only the beginning is shown.]"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
OFF = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"
T = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
B = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
D = "{urn:oasis:names:tc:opendocument:xmlns:drawing:1.0}"
P = "{urn:oasis:names:tc:opendocument:xmlns:presentation:1.0}"
M = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}"


class Unreadable(Exception):
    pass


def part(archive: zipfile.ZipFile, name: str):
    """One XML part of the archive as a tree; None when it is not there. A part that unpacks too large is refused."""
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_PART:
        raise Unreadable("A part of this document is too large to show.")
    with archive.open(info) as handle:
        data = handle.read(MAX_PART + 1)
    if len(data) > MAX_PART:
        raise Unreadable("A part of this document is too large to show.")
    return tree(data)


def tree(data: bytes):
    """The XML as a tree of elements named {namespace}name.

    A part that declares a document type or entities is refused where the parser meets the declaration: no document
    needs one, and they are how XML is made to swell without end or to read other files."""
    def refuse(*_):
        raise Unreadable("This document declares its own entities; it is not shown.")

    def name(raw: str) -> str:
        return "{" + raw if "}" in raw else raw

    builder = ElementTree.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = parser.EntityDeclHandler = parser.UnparsedEntityDeclHandler = parser.ExternalEntityRefHandler = refuse
    parser.StartElementHandler = lambda tag, attributes: builder.start(name(tag), {name(key): value for key, value in attributes.items()})
    parser.EndElementHandler = lambda tag: builder.end(name(tag))
    parser.CharacterDataHandler = builder.data
    parser.buffer_text = True
    parser.Parse(data, True)
    return builder.close()


def paragraph(node) -> str:
    out = []
    for item in node.iter():
        if item.tag == W + "t":
            out.append(item.text or "")
        elif item.tag == W + "tab":
            out.append("\t")
        elif item.tag in (W + "br", W + "cr"):
            out.append("\n")
    return "".join(out)


def table(node) -> list[str]:
    lines = []
    for row in node.iter(W + "tr"):
        cells = [" ".join(filter(None, (paragraph(p).strip() for p in cell.iter(W + "p")))) for cell in row.findall(W + "tc")]
        lines.append("\t".join(cells))
    return lines


def docx(archive) -> list[str]:
    root = part(archive, "word/document.xml")
    body = root.find(W + "body") if root is not None else None
    if body is None:
        raise Unreadable("This is not a Word document KOMET can read.")
    lines = []
    for item in body:
        if item.tag == W + "p":
            lines.append(paragraph(item))
        elif item.tag == W + "tbl":
            lines += ["", *table(item), ""]
    return lines


def xlsx(archive) -> list[str]:
    book = part(archive, "xl/workbook.xml")
    if book is None:
        raise Unreadable("This is not an Excel workbook KOMET can read.")
    links = part(archive, "xl/_rels/workbook.xml.rels")
    where = {item.get("Id"): item.get("Target", "") for item in links.iter(PR + "Relationship")} if links is not None else {}
    shared = part(archive, "xl/sharedStrings.xml")
    strings = ["".join(t.text or "" for t in item.iter(S + "t")) for item in shared.iter(S + "si")] if shared is not None else []
    lines = []
    for sheet in book.iter(S + "sheet"):
        target = where.get(sheet.get(R + "id"), "")
        name = target.lstrip("/") if target.startswith("/") else "xl/" + target
        lines += [f"Sheet: {sheet.get('name', '')}", ""]
        tree = part(archive, name) if target else None
        if tree is None:
            lines += ["(not a sheet of cells)", ""]
            continue
        for count, row in enumerate(tree.iter(S + "row")):
            if count >= MAX_ROWS:
                lines.append(f"[Only the first {MAX_ROWS} rows of this sheet are shown.]")
                break
            cells = []
            for cell in row.findall(S + "c"):
                kind, value, formula = cell.get("t"), cell.find(S + "v"), cell.find(S + "f")
                text = value.text or "" if value is not None else ""
                if kind == "s":
                    text = strings[int(text)] if text.isdigit() and int(text) < len(strings) else ""
                elif kind == "inlineStr":
                    text = "".join(t.text or "" for t in cell.iter(S + "t"))
                elif kind == "b":
                    text = "TRUE" if text == "1" else "FALSE"
                if formula is not None and formula.text:
                    text = f"{text} (={formula.text})" if text else f"={formula.text}"
                cells.append(text)
            lines.append("\t".join(cells).rstrip("\t"))
        lines.append("")
    return lines


def pptx(archive) -> list[str]:
    numbers = sorted(int(name[len("ppt/slides/slide"):-4]) for name in archive.namelist()
                     if name.startswith("ppt/slides/slide") and name.endswith(".xml") and name[len("ppt/slides/slide"):-4].isdigit())
    if not numbers:
        raise Unreadable("This is not a PowerPoint presentation KOMET can read.")
    lines = []
    for number in numbers[:MAX_SLIDES]:
        tree = part(archive, f"ppt/slides/slide{number}.xml")
        lines += [f"Slide {number}", ""]
        for block in tree.iter(A + "p"):
            text = "".join(run.text or "" for run in block.iter(A + "t"))
            if text.strip():
                lines.append(text)
        lines.append("")
    if len(numbers) > MAX_SLIDES:
        lines.append(f"[Only the first {MAX_SLIDES} slides are shown.]")
    return lines


# ---------------------------------------------------------------- OpenDocument: one part, content.xml, says it all
UNSAID = {T + "tracked-changes", OFF + "annotation", T + "note-citation", P + "notes", OFF + "forms", D + "glue-point"}  # not the document's own words


def often(node, attribute: str, most: int) -> int:
    """How many times a space, a cell or a row stands for itself; a file may say a million, for a whole empty sheet."""
    text = node.get(attribute, "1")
    return min(int(text), most) if text.isascii() and text.isdigit() and len(text) < 12 else 1


def words(node, deep: int = 0) -> str:
    """The words of a paragraph in their order: OpenDocument writes tabs, line ends and rows of spaces as elements."""
    if node.tag in UNSAID or deep > MAX_DEEP:
        return ""
    if node.tag == T + "s":
        return " " * often(node, T + "c", 200)
    if node.tag == T + "tab":
        return "\t"
    if node.tag == T + "line-break":
        return "\n"
    return (node.text or "") + "".join(words(item, deep + 1) + (item.tail or "") for item in node)


def cell_text(cell) -> str:
    text = " ".join(filter(None, (line.strip() for line in flow(cell))))
    formula = cell.get(B + "formula", "")
    if formula:
        formula = "=" + formula.partition("=")[2]  # "of:=SUM(...)": the part before says which language of formulas it is
        return f"{text} ({formula})" if text else formula
    return text


def rows_of(node, deep: int = 0):
    """A table's rows, those in groups and headings too, but not those of a table inside a cell."""
    for item in node if deep <= MAX_DEEP else ():
        if item.tag == B + "table-row":
            yield item
        elif item.tag != B + "table":
            yield from rows_of(item, deep + 1)


def grid(node) -> list[str]:
    """The rows of a table, one line each. Empty cells and rows at an end are what a sheet's unused rest is made of."""
    lines = []
    for row in rows_of(node):
        cells = []
        for cell in row:
            if cell.tag in (B + "table-cell", B + "covered-table-cell") and len(cells) < MAX_CELLS:
                cells += [cell_text(cell)] * often(cell, B + "number-columns-repeated", MAX_CELLS - len(cells))
        line = "\t".join(cells).rstrip("\t")
        lines += [line] * often(row, B + "number-rows-repeated", MAX_ROWS + 1 - len(lines) if line else 1)
        if len(lines) > MAX_ROWS:
            return lines[:MAX_ROWS] + [f"[Only the first {MAX_ROWS} rows of this sheet are shown.]"]
    return lines


def flow(node, deep: int = 0) -> list[str]:
    """What stands in a text or on a slide, from top to bottom: paragraphs, lists, tables, boxes in one another."""
    lines = []
    for item in node if deep <= MAX_DEEP else ():
        if item.tag in UNSAID:
            continue
        if item.tag in (T + "p", T + "h"):
            lines.append(words(item))
        elif item.tag == B + "table":
            lines += ["", *grid(item), ""]
        else:
            lines += flow(item, deep + 1)
    return lines


def content(archive, kind: str, says: str):
    papers = part(archive, "META-INF/manifest.xml")
    if papers is not None and next(papers.iter(M + "encryption-data"), None) is not None:
        raise Unreadable("This document is locked with a password.")
    root = part(archive, "content.xml")
    body = root.find(OFF + "body/" + OFF + kind) if root is not None else None
    if body is None:
        raise Unreadable(says)
    return body


def odt(archive) -> list[str]:
    return flow(content(archive, "text", "This is not an OpenDocument text KOMET can read."))


def ods(archive) -> list[str]:
    lines = []
    sheets = content(archive, "spreadsheet", "This is not an OpenDocument spreadsheet KOMET can read.").findall(B + "table")
    for sheet in sheets[:MAX_SHEETS]:
        lines += [f"Sheet: {sheet.get(B + 'name', '')}", "", *grid(sheet), ""]
    if len(sheets) > MAX_SHEETS:
        lines.append(f"[Only the first {MAX_SHEETS} sheets are shown.]")
    return lines


def odp(archive) -> list[str]:
    lines = []
    slides = content(archive, "presentation", "This is not an OpenDocument presentation KOMET can read.").findall(D + "page")
    for number, slide in enumerate(slides[:MAX_SLIDES], 1):
        lines += [f"Slide {number}", "", *(line for line in flow(slide) if line.strip()), ""]
    if len(slides) > MAX_SLIDES:
        lines.append(f"[Only the first {MAX_SLIDES} slides are shown.]")
    return lines


def pdf(path: str) -> list[str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        raise Unreadable("This engine cannot read PDF files.") from None
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise Unreadable("This PDF is locked with a password.")
    lines, size = [], 0
    for number, page in enumerate(reader.pages, 1):
        if number > MAX_PAGES:
            lines.append(f"[Only the first {MAX_PAGES} pages are shown.]")
            break
        text = (page.extract_text() or "").strip()
        lines += [f"Page {number}", "", text or "(no text on this page)", ""]
        size += len(text)
        if size > LIMIT:
            break
    return lines


def text_of(path: str) -> str:
    import os
    end = path.rsplit(".", 1)[-1].lower() if "." in os.path.basename(path) else ""
    readers = {"docx": docx, "xlsx": xlsx, "pptx": pptx, "odt": odt, "ods": ods, "odp": odp}
    if end not in readers and end != "pdf":
        raise Unreadable("That kind of file is not a document KOMET shows.")
    if not os.path.isfile(path):
        raise Unreadable("There is no such file.")
    if os.path.getsize(path) > MAX_FILE:
        raise Unreadable("This document is too large to show. Download it instead.")
    if end == "pdf":
        lines = pdf(path)
    else:
        try:
            with zipfile.ZipFile(path) as archive:
                lines = readers[end](archive)
        except zipfile.BadZipFile:
            raise Unreadable("This file is not the document its name says.") from None
    text = "\n".join(lines).strip("\n")
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text[:LIMIT].rstrip() + "\n" + CUT if len(text) > LIMIT else text


def main(arguments) -> int:
    if len(arguments) != 1:
        print("usage: doctext.py <file>")
        return 2
    try:
        sys.stdout.write(text_of(arguments[0]) + "\n")
        return 0
    except Unreadable as exc:
        print(str(exc))
    except Exception:  # noqa: BLE001  (a broken document must end as one plain line, never as a traceback with its content)
        print("This document could not be read.")
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
