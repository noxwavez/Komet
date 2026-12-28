"""What the engine looks at before it lays a document out (services/komet-engine/docsniff.py): is the file what its name
says, and does it carry macros? Refused is what carries them, and what this cannot tell of.

The old Office files here are built byte by byte, as small as they can be. The same checks were run over the Apache POI
project's collection of real files by hand; none of those is in this repository."""
import importlib.util
import io
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_docsniff", REPO / "services" / "komet-engine" / "docsniff.py")
docsniff = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docsniff)

FREE, END = 0xFFFFFFFF, 0xFFFFFFFE
ODF = 'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:script="urn:oasis:names:tc:opendocument:xmlns:script:1.0" ' \
      'xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"'


def compound(content, hidden=None) -> bytes:
    """A compound file with these streams (bytes) and storages (dicts). Every stream is in the large table or the small
    one by its size, as the format has it. `hidden`: the name of an entry that is there and that nothing leads to."""
    entries, small, blocks = [], b"", []   # an entry: [name, kind, right, child, start, size]
    table, small_table = [], []

    def put(data: bytes) -> int:
        first = len(table)
        parts = [data[at:at + 512].ljust(512, b"\0") for at in range(0, len(data), 512)]
        blocks.extend(parts)
        table.extend([first + at + 1 for at in range(len(parts) - 1)] + [END])
        return first

    def level(items: dict) -> int:
        nonlocal small
        first, before = FREE, None
        for name, value in items.items():
            number = len(entries)
            entries.append([name, 1 if isinstance(value, dict) else 2, FREE, FREE, 0, 0])
            if before is None:
                first = number
            else:
                entries[before][2] = number
            before = number
            if isinstance(value, dict):
                entries[number][3] = level(value)
            elif len(value) >= 4096:
                entries[number][4:] = [put(value), len(value)]
            else:
                start = len(small_table)
                pieces = max(1, -(-len(value) // 64))
                small += value.ljust(pieces * 64, b"\0")
                small_table.extend([start + at + 1 for at in range(pieces - 1)] + [END])
                entries[number][4:] = [start, len(value)]
        return first

    entries.append(["Root Entry", 5, FREE, FREE, 0, 0])
    entries[0][3] = level(content)
    if hidden:
        entries.append([hidden, 1, FREE, FREE, 0, 0])
    entries[0][4:] = [put(small), len(small)] if small else [END, 0]
    small_first = put(b"".join(struct.pack("<I", word) for word in small_table)) if small_table else END
    raw = b""
    for name, kind, right, child, start, size in entries:
        text = name.encode("utf-16-le")
        raw += text.ljust(64, b"\0") + struct.pack("<HBBIII", len(text) + 2, kind, 1, FREE, right, child) + bytes(36) + struct.pack("<IQ", start, size)
    listing = put(raw.ljust(-(-len(raw) // 512) * 512, b"\0"))
    fats = -(-(len(table) + 4) // 128)
    places = list(range(len(table), len(table) + fats))
    words = table + [0xFFFFFFFD] * fats
    words += [FREE] * (fats * 128 - len(words))
    blocks.append(struct.pack(f"<{len(words)}I", *words))
    head = docsniff.SIGN + bytes(16) + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + bytes(10)
    head += struct.pack("<IIIIIIII", fats, listing, 0, 4096, small_first, 1, END, 0) + struct.pack("<109I", *places, *[FREE] * (109 - fats))
    return head + b"".join(blocks)


def record(kind: int, body: bytes = b"") -> bytes:
    return struct.pack("<HH", kind, len(body)) + body


def workbook(sheet: int = 0, extra: bytes = b"", version: int = 0x0600, part: int = 0x0010) -> bytes:
    begin = struct.pack("<HH", version, 0x0005)
    return (record(0x0809, begin) + extra + record(0x0085, struct.pack("<IBB", 0, 0, sheet) + b"\1\0A") + record(0x000A)
            + record(0x0809, struct.pack("<HH", version, part)) + record(0x000A))


def atom(kind: int, body: bytes = b"", version: int = 0) -> bytes:
    return struct.pack("<HHI", version, kind, len(body)) + body


def show(*inside: bytes) -> bytes:
    return atom(0x03E8, b"".join(inside), 15)


def word(version: int = 0x00C1, flags: int = 0, sign: int = 0xA5EC) -> bytes:
    return struct.pack("<HHIHH", sign, version, 0, 0, flags) + bytes(500)


def archive(parts) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as file:
        for name, text in parts:
            file.writestr(name, text)
    return raw.getvalue()


def odf(kind: str = "text", content: str = "<x/>", manifest: str = "", more=()) -> bytes:
    return archive([("mimetype", "application/vnd.oasis.opendocument." + kind),
                    ("content.xml", f"<office:document-content {ODF}>{content}</office:document-content>"),
                    ("META-INF/manifest.xml", f"<manifest:manifest {ODF}>{manifest}</manifest:manifest>"), *more])


def said(tmp_path, name: str, data: bytes) -> str:
    """What it says of a file: a refusal's sentence, or "" when it may be laid out."""
    path = tmp_path / name
    path.write_bytes(data)
    try:
        docsniff.sniff(str(path), name.rsplit(".", 1)[1])
    except docsniff.Unshown as exc:
        return str(exc)
    return ""


BIG = atom(0x0FA0, bytes(5000))  # so that a stream is kept in the large table
VBA = {"VBA": {"_VBA_PROJECT": b"x", "dir": b"y"}}


@pytest.mark.parametrize(("name", "data"), [
    ("a.doc", compound({"WordDocument": word(), "1Table": b"x" * 5000, "\x05SummaryInformation": b"s"})),
    ("a.doc", compound({"WordDocument": word(), "ObjectPool": {"_1": {"Workbook": workbook()}}})),   # a table inside a text, without macros
    ("a.xls", compound({"Workbook": workbook()})),
    ("a.xls", compound({"WORKBOOK": workbook(sheet=2)})),                                          # a chart; and a name in capitals
    ("a.xls", compound({"Workbook": workbook() + bytes(4096)})),                                    # filled up with zeros, as Excel does
    ("a.ppt", compound({"Current User": bytes(20), "PowerPoint Document": show(atom(0x0400, bytes(12)))})),
    ("a.ppt", compound({"PowerPoint Document": show(atom(0x0428, b"PK\3\4 not records at all", 15), BIG)})),  # what newer PowerPoints leave
    ("a.ppt", compound({"PowerPoint Document": show() + atom(0x1011, struct.pack("<I", 0) + zlib.compress(compound({"Workbook": b"x"})), 16)})),
    ("a.rtf", b"{\\rtf1 Hello}"), ("a.rtf", b"\xef\xbb\xbf{\\rtf1 Hello}"),
    ("a.csv", b"a,b\n1,=WEBSERVICE(1)\n"), ("a.csv", b""),
    ("a.odt", odf()), ("a.ods", odf("spreadsheet")), ("a.odp", odf("presentation", '<a xlink:href="https://example.org/macro:x"/>')),
])
def test_a_plain_document_of_each_kind_may_be_laid_out(tmp_path, name, data):
    assert said(tmp_path, name, data) == ""


@pytest.mark.parametrize(("name", "data"), [
    ("a.doc", compound({"WordDocument": word(), "Macros": VBA})),
    ("a.doc", compound({"WordDocument": word(), "MACROS": {}})),
    ("a.doc", compound({"WordDocument": word(), "ObjectPool": {"_1": {"Workbook": b"x", "_VBA_PROJECT_CUR": VBA}}})),  # in a table inside the text
    ("a.xls", compound({"Workbook": workbook(), "_VBA_PROJECT_CUR": VBA})),
    ("a.xls", compound({"Workbook": workbook(sheet=1)})),                     # a sheet of Excel 4 macros, which are no VBA
    ("a.xls", compound({"Workbook": workbook(sheet=6)})),
    ("a.xls", compound({"Workbook": workbook(part=0x0040)})),                  # one the list of sheets calls something else
    ("a.xls", compound({"Workbook": workbook(extra=record(0x00D3))})),         # says it has a project, and the project is not found
    ("a.ppt", compound({"PowerPoint Document": show(atom(0x07D0, atom(0x03FF, atom(0x0400, struct.pack("<III", 2, 1, 2), 2), 15), 15))})),
    ("a.ppt", compound({"PowerPoint Document": show() + atom(0x1011, struct.pack("<I", 0) + zlib.compress(compound(VBA)), 16)})),
    ("a.ppt", compound({"PowerPoint Document": show() + atom(0x1011, compound(VBA))})),   # kept as it is instead of packed
    ("a.odt", odf(more=[("Basic/Standard/Module1.xml", "<x/>")])),
    ("a.ods", odf("spreadsheet", more=[("Object 1/Basic/script-lc.xml", "<x/>")])),
    ("a.odt", odf(more=[("Scripts/python/a.py", "print(1)")])), ("a.odt", odf(more=[("./basic/a.xml", "<x/>")])),
    ("a.odt", odf(content='<office:scripts><script:event-listener script:event-name="dom:load" xlink:href="x"/></office:scripts>')),
    ("a.odt", odf(content='<office:script script:language="ooo:Basic"/>')),
    ("a.odp", odf("presentation", '<a xlink:href=" vnd.sun.star.script:Standard.M.Main?language=Basic&amp;location=application"/>')),
    ("a.odt", odf(content='<a xlink:href="macro:///Standard.Module1.Main"/>')),
    ("a.odt", odf(more=[("styles.xml", f'<a {ODF} xlink:href="vnd.sun.star.script:x"/>')])),   # in any part, not in the first alone
    ("a.xlsx", archive([("[Content_Types].xml", '<Override ContentType="application/vnd.ms-excel.macrosheet+xml"/>'), ("xl/workbook.xml", "<x/>")])),
])
def test_one_that_carries_macros_or_would_start_one_is_refused(tmp_path, name, data):
    assert said(tmp_path, name, data) == docsniff.MACROS


def broken(data: bytes, at: int, value: bytes) -> bytes:
    return data[:at] + value + data[at + len(value):]


PLAIN = compound({"Workbook": workbook()})


@pytest.mark.parametrize(("name", "data"), [
    ("a.doc", compound({"WordDocument": word()}, hidden="Other")),             # an entry nothing leads to: another reader might find it
    ("a.doc", compound({"WordDocument": word(), "worddocument": word()})),      # one name twice: which is read?
    ("a.xls", PLAIN[:1024]), ("a.xls", broken(PLAIN, 44, b"\x09")),              # cut short; says it has more tables than it has
    ("a.xls", compound({"Workbook": workbook(), "Book": b"x"})),                 # two workbooks in one, for two versions of Excel
    ("a.xls", compound({"Workbook": workbook()[:-2]})), ("a.xls", compound({"Workbook": workbook() + b"\1" * 8})),
    ("a.xls", compound({"Workbook": record(0x0809, struct.pack("<HH", 0x0600, 5)) + record(0x000A)})),  # lists no sheet
    ("a.ppt", compound({"PowerPoint Document": show(atom(0x0FA0, b"x" * 9)[:-3])})), ("a.ppt", compound({"PowerPoint Document": show() + b"\1\2\3"})),
    ("a.ppt", compound({"PowerPoint Document": atom(0x0FA0, b"x")})),            # records, and no presentation among them
    ("a.ppt", compound({"PowerPoint Document": show() + atom(0x1011, struct.pack("<I", 9) + b"not packed", 16)})),
    ("a.ppt", compound({"PowerPoint Document": show() + atom(0x1011, b"no compound file at all")})),
    ("a.ppt", compound({"PowerPoint Document": show(), "PP97_DUALSTORAGE": {}})),
    ("a.odt", odf(content="<open>")),                                          # not XML to the end
    ("a.odt", archive([("mimetype", "application/vnd.oasis.opendocument.text"), ("META-INF/manifest.xml", "<x/>"),
                       ("content.xml", '<!DOCTYPE x [<!ENTITY s "vnd.sun.star.script:x">]><x a="&s;"/>')])),   # an address spelled in pieces
])
def test_one_it_cannot_follow_to_the_end_is_refused_and_the_sentence_says_that_it_could_not_be_told(tmp_path, name, data):
    assert said(tmp_path, name, data) == docsniff.UNTOLD == "KOMET cannot tell whether this document carries macros, so it does not lay it out."


@pytest.mark.parametrize(("name", "data", "why"), [
    ("a.doc", compound({"WordDocument": word(version=0x0068)}), docsniff.TOO_OLD),
    ("a.doc", compound({"WordDocument": word(sign=0xA5DC)}), docsniff.TOO_OLD),
    ("a.xls", compound({"Book": b"x"}), docsniff.TOO_OLD), ("a.xls", compound({"Workbook": workbook(version=0x0500)}), docsniff.TOO_OLD),
    ("a.xls", b"\x09\x04\x06\x00" + bytes(2000), docsniff.TOO_OLD),             # Excel 4 and before: records without a compound file
    ("a.ppt", compound({"PowerPoint Document": b"x", "PersistentStorage Directory": b"x"}), docsniff.TOO_OLD),
    ("a.doc", compound({"WordDocument": word(flags=0x0100)}), docsniff.LOCKED),
    ("a.xls", compound({"Workbook": workbook(extra=record(0x002F, b"xx"))}), docsniff.LOCKED),
    ("a.ppt", compound({"PowerPoint Document": b"x", "EncryptedSummary": b"x"}), docsniff.LOCKED),
    ("a.ppt", compound({"PowerPoint Document": b"x", "Current User": bytes(12) + b"\xdf\xc4\xd1\xf3" + bytes(9)}), docsniff.LOCKED),
    ("a.docx", compound({"EncryptedPackage": b"x", "EncryptionInfo": b"x"}), docsniff.LOCKED),
    ("a.odt", odf(manifest="<manifest:encryption-data/>"), docsniff.LOCKED),
    ("a.doc", b"plain words", docsniff.NOT_IT), ("a.doc", b"{\\rtf1 x}", docsniff.NOT_IT), ("a.xls", b"a,b\n1,2\n", docsniff.NOT_IT),
    ("a.doc", PLAIN, docsniff.NOT_IT), ("a.ppt", PLAIN, docsniff.NOT_IT), ("a.xls", compound({"WordDocument": word()}), docsniff.NOT_IT),
    ("a.docx", compound({"WordDocument": word()}), docsniff.NOT_IT), ("a.doc", odf(), docsniff.NOT_IT),
    ("a.odt", odf("spreadsheet"), docsniff.NOT_IT), ("a.ods", odf(), docsniff.NOT_IT),
    ("a.odt", odf("text-template"), docsniff.NOT_IT), ("a.odt", b"PK", docsniff.NOT_IT),
    ("a.odt", archive([("content.xml", "<x/>")]), docsniff.NOT_IT), ("a.odt", odf(more=[("content.xml", "<x/>")]), docsniff.NOT_IT),
    ("a.rtf", PLAIN, docsniff.NOT_IT), ("a.rtf", b"words {\\rtf1", docsniff.NOT_IT),
    ("a.csv", PLAIN, docsniff.NOT_IT), ("a.csv", "a,b".encode("utf-16"), docsniff.NOT_IT),
    ("a.docm", odf(), docsniff.NOT_IT),
])
@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_one_from_before_office_97_a_locked_one_and_a_misnamed_one_each_say_so(tmp_path, name, data, why):
    assert said(tmp_path, name, data) == why


def test_an_archive_or_a_packed_part_that_swells_is_refused_before_it_is_unpacked(tmp_path, monkeypatch):
    monkeypatch.setattr(docsniff, "MAX_UNPACKED", 10_000)
    assert said(tmp_path, "a.odt", odf(more=[("Pictures/x", "0" * 20_000)])) == docsniff.TOO_LARGE
    monkeypatch.setattr(docsniff, "MAX_XML", 1000)
    assert said(tmp_path, "a.odt", odf(more=[("styles.xml", " " * 2000)])) == docsniff.TOO_LARGE
    monkeypatch.setattr(docsniff, "MAX_PARTS", 3)
    assert said(tmp_path, "a.odt", odf(more=[("a", "")])) == docsniff.TOO_LARGE
    monkeypatch.setattr(docsniff, "MAX_INNER", 1000)
    swelling = atom(0x1011, struct.pack("<I", 5_000_000) + zlib.compress(bytes(5_000_000)), 16)
    assert said(tmp_path, "a.ppt", compound({"PowerPoint Document": show() + swelling})) == docsniff.UNTOLD


def test_a_compound_file_that_goes_round_in_a_circle_ends_in_a_refusal(tmp_path):
    fat = 512 + (len(PLAIN) - 1024)   # the last block is the table of blocks: every block leads to itself
    assert said(tmp_path, "a.xls", broken(PLAIN, fat, struct.pack("<128I", *range(128)))) == docsniff.UNTOLD
    listing = 512 * (struct.unpack_from("<I", PLAIN, 48)[0] + 1)
    assert said(tmp_path, "a.xls", broken(PLAIN, listing + 128 + 72, struct.pack("<I", 1))) == docsniff.UNTOLD   # an entry beside itself


def test_a_file_cut_off_or_changed_anywhere_never_ends_in_anything_but_an_answer(tmp_path):
    plain = {"a.xls": PLAIN, "a.ppt": compound({"PowerPoint Document": show(BIG)}), "a.doc": compound({"WordDocument": word()}), "a.odt": odf()}
    for name, data in plain.items():
        for at in range(0, len(data), 37):
            said(tmp_path, name, data[:at])
            said(tmp_path, name, broken(data, at, b"\xff\xfe\x7f"))
