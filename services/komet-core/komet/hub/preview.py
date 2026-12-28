"""Looking at a file of a conversation's folder in the hub page, without trusting what the agent wrote.

Until now every file came as a download only. A picture, a text or a page KOMET made is worth seeing where it
was made, so three ways of looking are added, each decided here by the file's ending, never by its content:

* a picture (png, jpg, gif, webp, svg) is served as that picture type and nothing else: the answer may not be
  sniffed into another type, and its own policy runs no script, so an SVG with a script is a still picture;
* a text (code, notes, tables, logs) is handed to the page as text, cut to a size the page can hold, and the
  page shows it as text;
* a web page (html) is shown as text first. Only when the person asks is it rendered, in a frame that has no
  origin: it cannot read the hub, has no cookie, and its policy lets it load nothing from anywhere, only what
  is written in the file itself. Scripts in it run inside that box, as a page the agent built needs them.

A document (docx, xlsx, pptx, odt, ods, odp, pdf) is shown as the text it holds. komet-core does not open it: the engine's own
reader does, beside the agent's work and with no more rights (services/komet-engine/doctext.py), and what comes
back is shown as text. When the reader says why it cannot, only a sentence it is known to say is passed on.
The reader cannot read the formats of Office 97 to 2003 (doc, xls, ppt) or rtf (WORDED): there the text is what the
drawn pages say, so it goes only as far as they do. A csv is text itself and is shown as that, under its pages.

Above its text a document is shown as it looks: its first pages as pictures, laid out in the engine as well
(services/komet-engine/docpages.py). komet-core only fetches them, checks that each is a PNG picture of a bounded
size, keeps the last few documents' pages in memory (Sheets) so that a page is not laid out once per picture, and
serves them as PNG and nothing else, with the still policy every other picture has. "Save as PDF" is the same layout
of the whole document, made when it is asked for and handed on as a download, never shown from here.
"""
from __future__ import annotations

import json
from collections import OrderedDict
from typing import NamedTuple

PICTURES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml"}
PAGES = ("html", "htm")
TEXTS = ("txt", "md", "tsv", "json", "jsonl", "py", "js", "ts", "css", "log", "yaml", "yml", "toml", "xml", "sh", "sql", "ini", "cfg",
         "conf", "rst", "tex", "c", "h", "cpp", "rs", "go", "java", "rb", "php", "ps1", "bat", "env", "diff", "patch", *PAGES)
WORDED = ("doc", "xls", "ppt", "rtf")  # documents whose text is that of their drawn pages
DOCUMENTS = ("docx", "xlsx", "pptx", "odt", "ods", "odp", "csv", "pdf", *WORDED)
CUT = "[Only the beginning is shown.]"  # the reader's last line when it stopped early
UNREAD = "This document could not be read."
READER_SAYS = ("A part of this document is too large to show.", "This document declares its own entities; it is not shown.",
               "This is not a Word document KOMET can read.", "This is not an Excel workbook KOMET can read.",
               "This is not a PowerPoint presentation KOMET can read.", "This engine cannot read PDF files.", "This PDF is locked with a password.",
               "This is not an OpenDocument text KOMET can read.", "This is not an OpenDocument spreadsheet KOMET can read.",
               "This is not an OpenDocument presentation KOMET can read.", "This document is locked with a password.",
               "This document is too large to show. Download it instead.", "This file is not the document its name says.", UNREAD)
UNLAID = "This document could not be laid out."
PAGER_SAYS = ("This file is not the document its name says.", "This document is too large to lay out.",
              "This document carries macros, so KOMET does not lay it out.", "This document takes too long to lay out.",
              "KOMET is laying out another document. Try again in a moment.", "This PDF is locked with a password.",
              "KOMET cannot tell whether this document carries macros, so it does not lay it out.",
              "This document is in a format from before Office 97, which KOMET does not lay out.",
              "This document is locked with a password.", "This document is a PDF already.",
              "This document has more than 500 pages, so KOMET does not save it as a PDF.",
              "The PDF of this document would be too large to save.", UNLAID)
MAX_SHEETS, KEPT_DOCUMENTS, KEPT_BYTES = 10, 6, 48 * 1024 * 1024  # pages of one document; documents whose pages are kept; their bytes
MAX_COUNT, MAX_SAVED_PAGES, MAX_PDF = 1_000_000, 500, 64 * 1024 * 1024  # pages a document may say it has; of a saved PDF: its pages, its bytes
MAX_PICTURE, MAX_TEXT, MAX_PAGE = 20 * 1024 * 1024, 200 * 1024, 2 * 1024 * 1024
STILL = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
BOXED = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; "
         "font-src data:; media-src data: blob:; form-action 'none'; base-uri 'none'; frame-ancestors 'self'")
_SIGNS = {"image/png": (b"\x89PNG\r\n\x1a\n",), "image/jpeg": (b"\xff\xd8\xff",), "image/gif": (b"GIF87a", b"GIF89a"), "image/webp": (b"RIFF",)}


def ending(path) -> str:
    name = path.rsplit("/", 1)[-1] if isinstance(path, str) else ""
    return name.rsplit(".", 1)[-1].lower() if "." in name.strip(".") else ""


def kind_of(path) -> str | None:
    """"picture", "page", "text", "document" or None (a file that is only ever a download)."""
    end = ending(path)
    return "picture" if end in PICTURES else "page" if end in PAGES else "text" if end in TEXTS else "document" if end in DOCUMENTS else None


def document(code: int, printed: str) -> tuple[str, bool]:
    """(the document's text, whether it was cut) from what the engine's reader answered; raises ValueError with a sentence to show."""
    if code == 0:
        text = printed.rstrip("\n")
        cut = text.endswith(CUT)
        return (text[:-len(CUT)].rstrip("\n") if cut else text)[:MAX_TEXT], cut
    if code == 3:
        said = printed.strip()
        raise ValueError(said if said in READER_SAYS else UNREAD)
    raise ValueError("This KOMET cannot show documents yet. Download it instead.")


def pages(code: int, printed: str) -> dict:
    """What the engine's program answered about a document's pages: {"stamp", "same": True} when the caller's kept
    pictures are still the file's, else {"stamp", "pages", "more"}, with "count" when the program knows how many pages
    the whole document has; raises ValueError with a sentence to show."""
    if code == 0:
        try:
            said = json.loads(printed.strip().splitlines()[-1])
            stamp = said["stamp"]
            if not isinstance(stamp, str) or not 0 < len(stamp) <= 64:
                raise KeyError
            if said.get("same") is True:
                return {"stamp": stamp, "same": True}
            count, more = said["pages"], said["more"]
            if type(count) is not int or not 0 < count <= MAX_SHEETS or type(more) is not bool:
                raise KeyError
            whole = said.get("count")
            if whole is None:
                return {"stamp": stamp, "pages": count, "more": more}
            if type(whole) is not int or not count <= whole <= MAX_COUNT or more is not (whole > count):
                raise KeyError
            return {"stamp": stamp, "pages": count, "more": more, "count": whole}
        except (ValueError, IndexError, KeyError, AttributeError, TypeError):
            raise ValueError(UNLAID) from None
    refused(code, printed)
    # 2, 126, 127: the program is not in this engine's image (one built before the preview had pages); 4: it says so itself.
    raise ValueError("This KOMET cannot show a document's pages yet." if code in (2, 4, 126, 127) else UNLAID)


def refused(code: int, printed: str) -> None:
    if code == 3:
        said = printed.strip()
        raise ValueError(said if said in PAGER_SAYS else UNLAID)


def saved(code: int, printed: str) -> dict:
    """What the engine's program answered when it made the whole document's PDF: {"stamp", "pages", "bytes"}; raises
    ValueError with a sentence to show."""
    if code == 0:
        try:
            said = json.loads(printed.strip().splitlines()[-1])
            stamp, count, size = said["stamp"], said["pages"], said["bytes"]
            if (isinstance(stamp, str) and 0 < len(stamp) <= 64 and type(count) is int and 0 < count <= MAX_SAVED_PAGES
                    and type(size) is int and 0 < size <= MAX_PDF):
                return {"stamp": stamp, "pages": count, "bytes": size}
        except (ValueError, IndexError, KeyError, AttributeError, TypeError):
            pass
        raise ValueError(UNLAID)
    refused(code, printed)
    # An engine image from before "Save as PDF" takes the word --pdf for a file and prints its usage: 2.
    raise ValueError("This KOMET cannot save PDFs yet." if code in (2, 4, 126, 127) else UNLAID)


def pdf_name(path: str) -> str:
    """What a document's PDF is called: `report (docx).pdf` for report.docx. The kind is in the name so that the PDF
    never takes the place of a report.pdf that is there already (desktop/komet_window.py has the same rule)."""
    name, end = path.rsplit("/", 1)[-1].rsplit(".", 1)
    return f"{name} ({end.lower()}).pdf"


class Laid(NamedTuple):
    """The pages of one document, as they are kept."""
    stamp: str
    pictures: tuple[bytes, ...]
    more: bool                # whether the document has more pages than these
    count: int | None = None  # how many it has, when that is known
    text: str | None = None   # what these pages say, for a kind in WORDED


class Sheets:
    """The pages of the documents looked at last, in memory and nowhere else: at most KEPT_DOCUMENTS documents and
    KEPT_BYTES bytes, the one looked at longest ago going first. Whose a document is, is part of its key (the folder
    komet-core made from the account), so no account is ever handed another's pages."""

    def __init__(self, documents: int = KEPT_DOCUMENTS, size: int = KEPT_BYTES):
        self._kept: OrderedDict[tuple[str, str], Laid] = OrderedDict()
        self._documents, self._size = documents, size

    def get(self, folder: str, path: str) -> Laid | None:
        found = self._kept.get((folder, path))
        if found is not None:
            self._kept.move_to_end((folder, path))
        return found

    def put(self, folder: str, path: str, laid: Laid) -> None:
        self._kept.pop((folder, path), None)
        self._kept[(folder, path)] = laid
        while self._kept and (len(self._kept) > self._documents or self.size() > self._size):
            self._kept.popitem(last=False)

    def drop(self, folder: str, path: str) -> None:
        self._kept.pop((folder, path), None)

    def forget(self, folder: str) -> None:
        """A folder that was removed: none of its documents' pages stay."""
        for key in [key for key in self._kept if key[0] == folder]:
            del self._kept[key]

    def size(self) -> int:
        return sum(len(picture) for laid in self._kept.values() for picture in laid.pictures)

    def __len__(self) -> int:
        return len(self._kept)


def picture_type(path, start: bytes) -> str | None:
    """The picture type to answer with, when the file's first bytes are what its ending says; else None."""
    kind = PICTURES.get(ending(path))
    if kind is None:
        return None
    if kind == "image/svg+xml":
        return kind if b"<svg" in start[:4096].lower() else None
    return kind if any(start.startswith(sign) for sign in _SIGNS[kind]) else None


def as_text(data: bytes, limit: int = MAX_TEXT) -> tuple[str, bool]:
    """(the text, whether it was cut). Bytes that are not text are shown as replacement marks, never run or guessed at."""
    cut = len(data) > limit
    return data[:limit].decode("utf-8", "replace"), cut
