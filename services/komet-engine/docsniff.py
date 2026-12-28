"""What a document is, looked at before LibreOffice is: is it the file its name says, and does it carry macros?

Used by docpages.py, beside it in the engine's image. Only the standard library, nothing is run, nothing is written.
`sniff(path, ending)` returns when the document may be laid out and raises Unshown with one plain sentence when not:

* docx, xlsx, pptx: an archive with one known main part; a macro part or a macro type in its list of parts is refused;
* odt, ods, odp: an archive whose `mimetype` is the one of its name; a Basic, Python or other script in it, and a
  part of it that would start one (its own, or one of the program that opens it), is refused;
* doc, xls, ppt: a compound file, which is a small disk of streams in one file. A macro project (VBA) has a place with
  a known name in Word's and Excel's, and a record of a known kind in PowerPoint's; Excel's older macro sheets are
  listed with the sheets. Only the formats of Office 97 to 2003 are read: what came before keeps its macros in places
  this does not know, so it is refused as too old. One this cannot follow from end to end is refused as well, and the
  sentence says that it could not be told: never laid out on a guess;
* rtf: text that begins as RTF does. The format has no macros;
* csv: text. It has no macros, and docpages.py has every cell read as the text it is, never as a formula.

What is not looked for: macros inside a file that a docx, xlsx, pptx, odt, ods, odp or rtf carries inside it (an
embedded workbook, say). Such a file is not opened to draw a page: the picture kept of it is drawn.
"""
import struct
import zipfile
import zlib
from xml.parsers import expat

MAX_UNPACKED = 300 * 1024**2    # bytes of all an archive's parts, unpacked
MAX_PARTS = 5000
MAX_XML = 100 * 1024**2         # bytes of one OpenDocument part that is read through for scripts
MAX_INNER = 64 * 1024**2        # bytes of one file inside a presentation, unpacked
MAIN = {"docx": "word/document.xml", "xlsx": "xl/workbook.xml", "pptx": "ppt/presentation.xml"}
OPEN = {"odt": b"application/vnd.oasis.opendocument.text", "ods": b"application/vnd.oasis.opendocument.spreadsheet",
        "odp": b"application/vnd.oasis.opendocument.presentation"}
OLD = {"doc": "worddocument", "xls": "workbook", "ppt": "powerpoint document"}  # the stream each keeps its content in
NOT_IT = "This file is not the document its name says."
TOO_LARGE = "This document is too large to lay out."
MACROS = "This document carries macros, so KOMET does not lay it out."
UNTOLD = "KOMET cannot tell whether this document carries macros, so it does not lay it out."
TOO_OLD = "This document is in a format from before Office 97, which KOMET does not lay out."
LOCKED = "This document is locked with a password."


class Unshown(Exception):
    """The document is not laid out; the text says why."""


def sniff(path: str, end: str) -> None:
    if end in MAIN:
        archive_of_office(path, end)
    elif end in OPEN:
        open_document(path, end)
    elif end in OLD:
        with open(path, "rb") as file:
            old_office(file.read(), end)
    elif end == "rtf":
        with open(path, "rb") as file:
            if not file.read(64).lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{\\rtf"):
                raise Unshown(NOT_IT)
    elif end == "csv":
        with open(path, "rb") as file:  # a table is text: no byte of zero in it, as every other kind here has
            while block := file.read(1024**2):
                if b"\0" in block:
                    raise Unshown(NOT_IT)
    else:
        raise Unshown(NOT_IT)


def small_enough(parts) -> None:
    if len(parts) > MAX_PARTS or sum(part.file_size for part in parts) > MAX_UNPACKED:
        raise Unshown(TOO_LARGE)


def archive_of_office(path: str, end: str) -> None:
    """A Word, Excel or PowerPoint file is an archive with one known main part. Anything else under that name, an
    archive that would unpack without end, and one that carries macros (what a .docm is) are not handed on."""
    with open(path, "rb") as file:
        if file.read(8) == SIGN:  # not an archive: a locked one is kept whole, packed, in a compound file; anything else is misnamed
            raise Unshown(LOCKED if "encryptedpackage" in names_in(file) else NOT_IT)
    try:
        with zipfile.ZipFile(path) as archive:
            parts = archive.infolist()
            names = {part.filename for part in parts}
            if MAIN[end] not in names or "[Content_Types].xml" not in names:
                raise Unshown(NOT_IT)
            small_enough(parts)
            with archive.open("[Content_Types].xml") as handle:
                kinds = handle.read(1024**2).decode("utf-8", "replace").lower()
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError, NotImplementedError, EOFError):
        raise Unshown(NOT_IT) from None
    if any(word in kinds for word in ("macroenabled", "vbaproject", "macrosheet")) \
            or any(name.lower().endswith(("vbaproject.bin", "vbadata.xml")) for name in names):
        raise Unshown(MACROS)


# ---------------------------------------------------------------- OpenDocument
def open_document(path: str, end: str) -> None:
    """An OpenDocument file names its kind in its `mimetype` part. Its macros are files under Basic/ or Scripts/; what
    starts one (its own, or one that came with LibreOffice, which no part of the file would show) is an event of a
    part, so every XML part is read through for those. One name twice is refused: LibreOffice might read the other."""
    try:
        with zipfile.ZipFile(path) as archive:
            parts = archive.infolist()
            names = [part.filename for part in parts]
            if not {"mimetype", "META-INF/manifest.xml"} <= set(names) or len(set(names)) != len(names):
                raise Unshown(NOT_IT)
            small_enough(parts)
            with archive.open("mimetype") as handle:
                if handle.read(200).strip() != OPEN[end]:
                    raise Unshown(NOT_IT)
            if any(folder in "/" + name.lower() for name in names for folder in ("/basic/", "/scripts/")):
                raise Unshown(MACROS)
            look_through(archive, "META-INF/manifest.xml")  # first: a locked file's other parts are not XML to read
            if "content.xml" not in names:
                raise Unshown(NOT_IT)
            for name in names:
                if name.lower().endswith(".xml") and name != "META-INF/manifest.xml":
                    look_through(archive, name)
    except (zipfile.BadZipFile, KeyError, OSError, RuntimeError, NotImplementedError, EOFError, zlib.error):
        raise Unshown(NOT_IT) from None


def look_through(archive: zipfile.ZipFile, name: str) -> None:
    if archive.getinfo(name).file_size > MAX_XML:
        raise Unshown(TOO_LARGE)

    def element(tag, attributes):
        space, _, word = tag.rpartition("}")
        if word == "encryption-data":
            raise Unshown(LOCKED)
        if (word in ("event-listener", "event") and "script" in space) or (word == "script" and "office" in space):
            raise Unshown(MACROS)
        for key, value in attributes.items():
            value = value.strip()[:24].lower()
            if value.startswith("vnd.sun.star.script:") or (value.startswith("macro:") and key.endswith("}href")):
                raise Unshown(MACROS)

    def declared(*_):  # entities could spell a script's address, or swell without end; no document needs them
        raise Unshown(UNTOLD)
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartElementHandler, parser.EntityDeclHandler = element, declared
    try:
        with archive.open(name) as handle:
            parser.ParseFile(handle)
    except expat.ExpatError:
        raise Unshown(UNTOLD) from None


# ---------------------------------------------------------------- Office 97 to 2003
FREE, END, FAT_SECTOR, DIFAT_SECTOR = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFC
SIGN = bytes.fromhex("d0cf11e0a1b11ae1")


class Odd(Exception):
    """A compound file that does not add up."""


class Compound:
    """A compound file's streams, read strictly: whatever does not add up raises Odd, nothing is repaired.

    `names` are all its entries, in every storage, in small letters; `top` the streams and storages of the first level."""

    def __init__(self, data: bytes):
        if len(data) < 1536 or data[:8] != SIGN:
            raise Odd
        shift, small = struct.unpack_from("<HH", data, 30)
        if shift not in (9, 12) or small != 6:
            raise Odd
        self.data, self.size = data, 1 << shift
        fats, first, _, _, small_first, _, more, count = struct.unpack_from("<IIIIIIII", data, 44)
        sectors = [number for number in struct.unpack_from("<109I", data, 76) if number != FREE]
        seen = 0
        while more not in (END, FREE):  # where the table's own sectors are, when 109 places are not enough
            seen += 1
            if seen > count:
                raise Odd
            words = struct.unpack(f"<{self.size // 4}I", self.sector(more))
            sectors += [number for number in words[:-1] if number != FREE]
            more = words[-1]
        if len(sectors) != fats:
            raise Odd
        self.table = [word for number in sectors for word in struct.unpack(f"<{self.size // 4}I", self.sector(number))]
        listing = self.chain(first)
        self.small_table = [word for (word,) in struct.iter_unpack("<I", self.chain(small_first))] if small_first not in (END, FREE) else []
        self.entries = [self.entry(listing[at:at + 128]) for at in range(0, len(listing), 128)]
        if not self.entries or self.entries[0][1] != 5:
            raise Odd
        self.small = self.chain(self.entries[0][5])[:self.entries[0][6]] if self.entries[0][6] else b""
        self.names, self.top = [], {}
        self.walk()

    def sector(self, number: int) -> bytes:
        block = self.data[(number + 1) * self.size:(number + 2) * self.size]
        if number >= DIFAT_SECTOR or not block:
            raise Odd
        return block.ljust(self.size, b"\0")  # some programs leave the last one short

    def chain(self, number: int) -> bytes:
        blocks, limit = [], len(self.data) // self.size + 1
        while number != END:
            if number >= len(self.table) or len(blocks) > limit:
                raise Odd
            blocks.append(self.sector(number))
            number = self.table[number]
        return b"".join(blocks)

    def entry(self, raw: bytes) -> tuple:
        length, kind = struct.unpack_from("<H", raw, 64)[0], raw[66]
        if kind and (length < 2 or length > 64 or length % 2):
            raise Odd
        name = raw[:length - 2].decode("utf-16-le", "replace").lower() if kind else ""
        left, right, child = struct.unpack_from("<III", raw, 68)
        start, size = struct.unpack_from("<II", raw, 116)
        return name, kind, left, right, child, start, size

    def walk(self) -> None:
        """Every entry, from the first level down. One reached twice, one that is none, and one name twice in a storage are odd."""
        reached, waiting = {0}, [(self.entries[0][4], True)]
        while waiting:
            first, top = waiting.pop()
            level, names = [first], set()
            while level:
                number = level.pop()
                if number == FREE:
                    continue
                if number >= len(self.entries) or number in reached or self.entries[number][1] not in (1, 2):
                    raise Odd
                reached.add(number)
                name, kind, left, right, child, _, _ = self.entries[number]
                if name in names:
                    raise Odd
                names.add(name)
                self.names.append(name)
                if top:
                    self.top[name] = self.entries[number]
                level += [left, right]
                if kind == 1:
                    waiting.append((child, False))
        if any(entry[1] for number, entry in enumerate(self.entries) if number not in reached):
            raise Odd  # an entry nothing leads to: another reader might find it

    def stream(self, name: str) -> bytes:
        found = self.top.get(name)
        if found is None or found[1] != 2:
            raise Odd
        start, size = found[5], found[6]
        if size >= 4096:
            data = self.chain(start)
        else:
            blocks, number = [], start
            while len(blocks) * 64 < size:
                if number >= len(self.small_table):
                    raise Odd
                blocks.append(self.small[number * 64:number * 64 + 64])
                number = self.small_table[number]
            data = b"".join(blocks)
        if len(data) < size:
            raise Odd
        return data[:size]


def names_in(file) -> set:
    file.seek(0)
    try:
        return set(Compound(file.read()).top)
    except (Odd, struct.error, IndexError):
        return set()


def macro_names(names) -> bool:
    """Whether a compound file has the storage of a macro project: `Macros` in Word's, `_VBA_PROJECT_CUR` in Excel's,
    `VBA` with `_VBA_PROJECT` in it wherever one is kept, that of a file inside this one too."""
    return any(name in ("macros", "vba") or name.startswith("_vba_project") for name in names)


def old_office(data: bytes, end: str) -> None:
    if data[:8] != SIGN:
        raise Unshown(TOO_OLD if end == "xls" and data[:2] in (b"\x09\x00", b"\x09\x02", b"\x09\x04") and data[3:4] == b"\0" else NOT_IT)
    try:
        file = Compound(data)
        if macro_names(file.names):
            raise Unshown(MACROS)
        if OLD[end] not in file.top:
            raise Unshown(TOO_OLD if end == "xls" and "book" in file.top else NOT_IT)
        {"doc": word, "xls": excel, "ppt": powerpoint}[end](file)
    except (Odd, struct.error, zlib.error, IndexError):
        raise Unshown(UNTOLD) from None


def word(file: Compound) -> None:
    start = file.stream("worddocument")[:32]
    sign, version = struct.unpack_from("<HH", start)
    flags = struct.unpack_from("<H", start, 10)[0]
    if sign != 0xA5EC or version < 0x00C1:  # Word 97 is 193; Word 6 and 95 kept macros of their own kind elsewhere
        raise Unshown(TOO_OLD)
    if flags & 0x0100:
        raise Unshown(LOCKED)


def excel(file: Compound) -> None:
    """The workbook is a row of records. Its first part lists the sheets with their kinds: 1 is a macro sheet (Excel 4),
    6 a module. The whole stream must be records from end to end, and a sheet's own part is not listed anywhere else."""
    if "book" in file.top:  # two workbooks in one, for two versions of Excel: which one is read is not known here
        raise Unshown(UNTOLD)
    book, at, sheets, depth = file.stream("workbook"), 0, 0, 0
    if struct.unpack_from("<H", book)[0] != 0x0809:
        raise Odd
    if struct.unpack_from("<H", book, 4)[0] != 0x0600:
        raise Unshown(TOO_OLD)
    while at + 4 <= len(book):
        kind, length = struct.unpack_from("<HH", book, at)
        body = book[at + 4:at + 4 + length]
        if len(body) < length:
            raise Odd
        if kind == 0x0809:    # a part begins; its own kind is in it: 0x0040 is a macro sheet, 0x0006 a module
            depth += 1
            if struct.unpack_from("<H", body, 2)[0] in (0x0040, 0x0006):
                raise Unshown(MACROS)
        elif kind == 0x000A:  # and ends
            depth -= 1
            if depth < 0:
                raise Odd
        elif depth == 0:
            if kind or any(book[at:]):  # between the parts and after the last there is nothing but zeros
                raise Odd
            break
        elif kind == 0x002F:
            raise Unshown(LOCKED)
        elif kind == 0x00D3:  # "this workbook has a macro project"
            raise Unshown(MACROS)
        elif kind == 0x0085:
            sheets += 1
            if body[5] in (1, 6):
                raise Unshown(MACROS)
        at += 4 + length
    if depth or not sheets or any(book[at:]):
        raise Odd


def powerpoint(file: Compound) -> None:
    """A presentation is a tree of records in one stream. A macro project is named by one kind of record and kept, packed,
    in another, which also keeps the files inside the presentation: each of those is unpacked and looked at."""
    if "encryptedsummary" in file.top or ("current user" in file.top and file.stream("current user")[12:16] == b"\xdf\xc4\xd1\xf3"):
        raise Unshown(LOCKED)
    if "pp97_dualstorage" in file.top:  # two presentations in one, for two versions of PowerPoint
        raise Unshown(UNTOLD)
    show = file.stream("powerpoint document")
    if "text_content" in file.top or "persistentstorage directory" in file.top:
        raise Unshown(TOO_OLD)
    ends, at, found = [len(show)], 0, False
    while ends:
        if at == ends[-1]:
            ends.pop()
            continue
        if at + 8 > ends[-1]:
            raise Odd
        version, kind, length = struct.unpack_from("<HHI", show, at)
        at += 8
        if at + length > ends[-1]:
            raise Odd
        if kind == 0x0400 and (length < 8 or any(show[at:at + 8])):  # which project, and whether it has macros: both nothing, or refused
            raise Unshown(MACROS)
        if kind == 0x1011:
            inner_file(show[at:at + length], version >> 4)
        found = found or kind == 0x03E8
        if version & 15 == 15 and kind != 0x0428:  # that one says it holds records and holds a zip: newer PowerPoints' table styles
            ends.append(at + length)
            if len(ends) > 60:
                raise Odd
        else:
            at += length
    if not found:
        raise Odd


def inner_file(body: bytes, packed: int) -> None:
    if packed:
        opened = zlib.decompressobj()
        size = struct.unpack_from("<I", body)[0]
        body = opened.decompress(body[4:], MAX_INNER)
        if not opened.eof and len(body) != size:  # some writers leave the packing's last bytes out; the size says all is here
            raise Odd
    if macro_names(Compound(body).names):
        raise Unshown(MACROS)
