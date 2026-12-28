#!/usr/bin/env python3
"""The first pages of a document as pictures, for KOMET's preview.

`docpages.py <file> <folder for the pictures> [<stamp>]` lays a document out with LibreOffice, which works without a
screen, and writes its first PAGES pages as 1.png, 2.png and so on into the folder; a .pdf is drawn as it is. Laid
out are Word, Excel and PowerPoint files of today (docx, xlsx, pptx) and of Office 97 to 2003 (doc, xls, ppt),
OpenDocument (odt, ods, odp), rtf and csv. For the kinds doctext.py cannot read (WORDED) the words of the drawn pages
are written beside the pictures, as text.txt.

`docpages.py --pdf <file> <folder>` writes the whole document into the folder as document.pdf instead: "Save as PDF".
It is laid out in the same way and with the same refusals, and one with more than SAVED_PAGES pages is refused rather
than cut: half a document saved under its name would look whole.

KOMET's gateway runs it (komet/hub/engine.py), fetches what was written and removes the folder. It is not one of the
agent's tools.

It runs in the engine, beside the agent's own work and with its rights, because a document may be anything:
komet-core never opens one. What keeps a document from doing more than being drawn:

* it is drawn from a copy in a temporary folder, so nothing is written beside it and a link it carries to "the file
  next to me" finds nothing;
* a file must be what its name says, and one that carries macros, or of which that cannot be told, is not laid out
  (docsniff.py, beside this one);
* LibreOffice is started to convert and to do nothing else: such a load runs no macro and updates no link, it is told
  to read the file only as the kind its name says (a Writer file under a Word name is refused), and its settings,
  written new each time (SETTINGS), turn macros, linked content and embedded programs off as well;
* LibreOffice is given no proxy and none of the caller's surroundings, a time limit, and limits on what it may write
  and use; one document is laid out at a time.

Exit 0 with one line of JSON: {"stamp", "pages", "more"} and the pictures written, with "count", the pages the whole
document has, when that is known; or {"stamp", "same": true} and nothing written when the caller's stamp says it has
this file's pictures already; for --pdf {"stamp", "pages", "bytes"}. Exit 3 with one plain line when the document is
not laid out. Any other exit: this engine cannot do it.
"""
import contextlib
import csv
import fcntl
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import sys
import time

from docsniff import NOT_IT, TOO_LARGE, Unshown, sniff

ROOM = "/tmp/komet-pages"  # noqa: S108  the engine's own temporary place, outside every conversation's folder
OUT = re.compile(r"/tmp/komet-pages/[0-9a-f]{32}")  # noqa: S108  the only kind of folder pictures are written into
PAGES = 10                      # pages drawn; a longer document says it has more
MAX_FILE = 50 * 1024**2         # bytes of the document itself (the same as the text reader's)
MAX_PDF = 100 * 1024**2         # bytes LibreOffice may write
MAX_PICTURE = 3 * 1024**2       # bytes of one page's picture
MAX_ALL = 24 * 1024**2          # bytes of all of them
WIDTH, HEIGHT, DOTS = 1100, 1600, 110   # a page is at most this many pixels, drawn at up to DOTS per inch
LAY_SECONDS, SECONDS, HARD, WAIT = 15.0, 25.0, 35, 8.0  # LibreOffice; the whole run; the run is ended outright; waiting for one's turn
STALE = 600.0                   # seconds after which what an ended run left behind is cleared away
# To name the page count, a small document is laid out whole first (as far as COUNTED pages); one that is large, or not
# done with that in COUNT_SECONDS, only as far as is drawn, and its count is then not known.
COUNTED, MAX_COUNTED, COUNT_SECONDS = 500, 4 * 1024**2, 5.0
# "Save as PDF": pages and bytes of the whole document's PDF; seconds for LibreOffice; the run is ended outright.
SAVED_PAGES, MAX_SAVED, SAVE_SECONDS, SAVE_HARD = 500, 64 * 1024**2, 60.0, 75
MAX_COLUMNS, MAX_WORDS = 300, 100_000   # columns of a csv; characters of the drawn pages' words
# How LibreOffice is told what the file is, so that it does not decide by looking inside, and what it writes. The names
# are those its own registry gives them (share/registry in the image).
READ_AS = {"docx": "MS Word 2007 XML", "xlsx": "Calc MS Excel 2007 XML", "pptx": "Impress MS PowerPoint 2007 XML",
           "doc": "MS Word 97", "xls": "MS Excel 97", "ppt": "MS PowerPoint 97", "odt": "writer8", "ods": "calc8", "odp": "impress8",
           "rtf": "Rich Text Format", "csv": "Text - txt - csv (StarCalc)"}
WRITE_AS = {**dict.fromkeys(("docx", "doc", "odt", "rtf"), "writer_pdf_Export"), **dict.fromkeys(("xlsx", "xls", "ods", "csv"), "calc_pdf_Export"),
            **dict.fromkeys(("pptx", "ppt", "odp"), "impress_pdf_Export")}
WORDED = ("doc", "xls", "ppt", "rtf")   # formats doctext.py cannot read: their text is that of the pages drawn
OFFICE = "/usr/lib/libreoffice/program"
INET = "/org.openoffice.Inet/Settings"
SCRIPTING = "/org.openoffice.Office.Common/Security/Scripting"
# LibreOffice's own settings for this one run. A conversion already runs no macro and updates no link; these say so
# a second time, for every way a document is opened.
SETTINGS = (
    (SCRIPTING, "DisableMacrosExecution", "true"),       # no Basic, BeanShell, JavaScript or Python script runs
    (SCRIPTING, "MacroSecurityLevel", "3"),              # and were that undone: only from trusted places, and there are none
    (SCRIPTING, "BlockUntrustedRefererLinks", "true"),   # a document may not load what it links to: a picture, a file, an address
    (SCRIPTING, "DisableActiveContent", "true"),         # no embedded program (OLE) is started, no DDE link followed
    (SCRIPTING, "DisablePythonRuntime", "true"),
    ("/org.openoffice.Office.Writer/Content/Update", "Link", "0"),  # links in a text are never updated on loading
    ("/org.openoffice.Office.Calc/Content/Update", "Link", "1"),    # nor in a table (there 1 is "never")
    # Whatever still asks for an address is sent to a port where nobody listens. The reader of the old Word format does ask:
    # it looks for a linked picture before the rules above are applied (seen: two requests per picture, nothing shown of it).
    # The list of addresses to be asked without a proxy is emptied, because this computer's own are on it.
    (INET, "ooInetProxyType", "1"),
    (INET, "ooInetHTTPProxyName", "127.0.0.1"), (INET, "ooInetHTTPProxyPort", "9"),
    (INET, "ooInetHTTPSProxyName", "127.0.0.1"), (INET, "ooInetHTTPSProxyPort", "9"),
    (INET, "ooInetNoProxy", ""),
)
SLOW = "This document takes too long to lay out."
BUSY = "KOMET is laying out another document. Try again in a moment."
LOCKED = "This PDF is locked with a password."
UNSHOWN = "This document could not be laid out."
TOO_MANY = f"This document has more than {SAVED_PAGES} pages, so KOMET does not save it as a PDF."
TOO_HEAVY = "The PDF of this document would be too large to save."


ADOPTED = False  # whether this run collects what LibreOffice leaves behind (set by `main`)


class Cannot(Exception):
    """This engine has not what it takes (an image built before the preview had pages)."""


def ending(path: str) -> str:
    name = os.path.basename(path)
    return name.rsplit(".", 1)[-1].lower() if "." in name.strip(".") else ""


def stamp_of(path: str) -> str:
    """What the file is right now, as far as a caller that kept its pictures needs to know: changed or not."""
    try:
        found = os.lstat(path)
    except OSError:
        raise Unshown("There is no such file.") from None
    if not os.path.isfile(path) or os.path.islink(path):
        raise Unshown("There is no such file.")
    if found.st_size > MAX_FILE:
        raise Unshown(TOO_LARGE)
    return f"{found.st_mtime_ns:x}-{found.st_size:x}"


def table_as(path: str) -> str:
    """How LibreOffice is to read a csv: the sign between the cells, the quotes, the letters, from the first line on,
    and every column as text. So "007" stays "007", a date is not turned around, and "=..." is never a formula."""
    with open(path, "rb") as file:
        data = file.read()
    try:
        text, letters = data.decode("utf-8-sig"), 76
    except UnicodeDecodeError:
        text, letters = data.decode("cp1252", "replace"), 1
    start = text[:65536].splitlines()[:20]

    def cells(sign: str) -> tuple[int, int]:  # a sign that is in every one of the first lines is likelier than one in a few
        counts = [line.count(sign) for line in start if line.strip()] or [0]
        return min(counts), sum(counts)
    sign = max(",;\t", key=cells)
    csv.field_size_limit(MAX_FILE)
    try:
        columns = max((len(row) for row in csv.reader(text.splitlines(keepends=True), delimiter=sign)), default=1) or 1
    except csv.Error:
        raise Unshown(NOT_IT) from None
    if columns > MAX_COLUMNS:
        raise Unshown(TOO_LARGE)
    return f":{ord(sign)},34,{letters},1," + "/".join(f"{number}/2" for number in range(1, columns + 1))


def settings() -> str:
    rows = "".join(f'<item oor:path="{path}"><prop oor:name="{name}" oor:op="fuse"><value>{value}</value></prop></item>'
                   for path, name, value in SETTINGS)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<oor:items xmlns:oor="http://openoffice.org/2001/registry" '
            'xmlns:xs="http://www.w3.org/2001/XMLSchema" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">' + rows + "</oor:items>\n")


def command(work: str, end: str, last: int = PAGES + 1) -> list[str]:
    """LibreOffice, to turn work/document.<end> into work/document.pdf and stop. One page more than is wanted is asked for (`last`),
    to know whether there are more; no file name of anyone's is in the command."""
    pages = json.dumps({"PageRange": {"type": "string", "value": f"1-{last}"}}, separators=(",", ":"))
    how = table_as(f"{work}/document.{end}") if end == "csv" else ""
    return [OFFICE + "/soffice", "--headless", "--invisible", "--norestore", "--nolockcheck", "--nodefault", "--nologo",
            "--nofirststartwizard", f"-env:UserInstallation=file://{work}/office", "--infilter=" + READ_AS[end] + how,
            "--convert-to", f"pdf:{WRITE_AS[end]}:{pages}", "--outdir", work, f"{work}/document.{end}"]


def surroundings(work: str) -> dict:
    """What LibreOffice is started with: nothing of the caller's. KOMET's proxy is not named, so even a document that got
    past everything else has no way out of an engine whose only way out is that proxy. Its own folder comes first among
    the libraries: the engine image names others, and LibreOffice then does not find its own."""
    return {"PATH": "/usr/bin:/bin", "HOME": f"{work}/office", "TMPDIR": work, "LANG": "C.UTF-8", "LD_LIBRARY_PATH": OFFICE,
            "SAL_USE_VCLPLUGIN": "svp"}


def lay_out(work: str, end: str, seconds: float = LAY_SECONDS, last: int = PAGES + 1, run=subprocess.Popen) -> str:
    """The PDF LibreOffice makes of work/document.<end>. Whatever it started is ended with it."""
    if run is subprocess.Popen and not os.path.exists(OFFICE + "/soffice"):
        raise Cannot
    shutil.rmtree(f"{work}/office", ignore_errors=True)  # an earlier try that was ended may have left half of its own there
    os.makedirs(f"{work}/office/user")
    with open(f"{work}/office/user/registrymodifications.xcu", "w", encoding="utf-8") as file:
        file.write(settings())
    process = run(command(work, end, last), env=surroundings(work), cwd=work, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        raise Unshown(SLOW) from None
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)  # its own group: LibreOffice and whatever it left running
        except (OSError, AttributeError):
            pass
        try:
            process.wait(timeout=5)
        except Exception:  # noqa: BLE001, S110  (ended above; nothing more can be done about it here)
            pass
        bury()
    made = f"{work}/document.pdf"
    if not os.path.isfile(made) or os.path.islink(made):
        raise Unshown(UNSHOWN)
    return made


def adopt() -> bool:
    """LibreOffice starts a program that starts another. When they are ended, the last one would be left to the engine's
    first process as a dead entry nobody collects; this makes such leftovers this run's, so that `bury` can collect them."""
    try:
        import ctypes
        return ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # 36: PR_SET_CHILD_SUBREAPER
    except Exception:  # noqa: BLE001  (without it the pictures are made all the same)
        return False


def bury(seconds: float = 3.0) -> None:
    """Collect what LibreOffice left behind. Only in a run of its own (`main`), never inside another program."""
    until = time.monotonic() + seconds
    while ADOPTED and time.monotonic() < until:
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                time.sleep(0.02)
        except OSError:
            return


def opened(pdf: str):
    """The PDF, to draw or to count its pages."""
    try:
        import pypdfium2
    except ImportError:
        raise Cannot from None
    with open(pdf, "rb") as file:
        if b"%PDF-" not in file.read(1024):
            raise Unshown(NOT_IT)
    try:
        return pypdfium2.PdfDocument(pdf)
    except pypdfium2.PdfiumError as exc:
        raise Unshown(LOCKED if "password" in str(exc).lower() else UNSHOWN) from None


def draw(pdf: str, out: str, deadline: float, words: bool = False) -> tuple[int, int]:
    """The PDF's first pages as PNG files in `out`: (how many were written, how many the PDF has). With `words`, what
    those pages say as well, in text.txt."""
    document = opened(pdf)
    count, written, total, said = len(document), 0, 0, []
    for index in range(min(count, PAGES)):
        if time.monotonic() > deadline:
            raise Unshown(SLOW)
        page = document[index]
        width, height = page.get_size()
        if width < 1 or height < 1:
            break
        scale = min(WIDTH / width, HEIGHT / height, DOTS / 72)
        target, size = f"{out}/{index + 1}.png", MAX_PICTURE + 1
        for attempt in (scale, scale / 2):  # a page of photographs may be too heavy at full size: once more, smaller
            page.render(scale=attempt).to_pil().convert("RGB").save(target, "PNG")
            size = os.path.getsize(target)
            if size <= MAX_PICTURE:
                break
        if size > MAX_PICTURE or total + size > MAX_ALL:
            os.remove(target)
            break
        written, total = written + 1, total + size
        if words:
            text = page.get_textpage().get_text_range().replace("\r\n", "\n").strip()
            said.append(f"Page {written}\n\n" + (text or "(no text on this page)"))
    if words:
        with open(f"{out}/text.txt", "w", encoding="utf-8", errors="replace") as file:
            file.write("\n\n".join(said)[:MAX_WORDS])
    return written, count


def pages_in(pdf: str) -> int:
    return len(opened(pdf))


def sweep(room: str = ROOM, now: float | None = None) -> None:
    """What a run that was ended outright left behind is cleared away once it is old enough to be nobody's."""
    now = time.time() if now is None else now
    for name in os.listdir(room):
        path = os.path.join(room, name)
        try:
            if name != ".turn" and now - os.lstat(path).st_mtime > STALE:
                shutil.rmtree(path, ignore_errors=True)
        except OSError:
            continue


def turn(room: str = ROOM, wait: float = WAIT):
    """One document at a time: the open file that says it is this run's turn (closing it ends the turn)."""
    handle = open(os.path.join(room, ".turn"), "a")  # noqa: SIM115  held open for the whole run
    until = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except OSError:
            if time.monotonic() > until:
                handle.close()
                raise Unshown(BUSY) from None
            time.sleep(0.1)


def copy(source: str, target: str) -> None:
    """The document's bytes into the run's own folder; a link standing where the file was is not followed."""
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, "rb") as given, open(target, "wb") as kept:
        left = MAX_FILE + 1
        while left > 0:
            block = given.read(min(1024**2, left))
            if not block:
                return
            kept.write(block)
            left -= len(block)
    raise Unshown(TOO_LARGE)


def known(path: str) -> str:
    if ending(path) not in (*READ_AS, "pdf"):
        raise Unshown("That kind of file is not a document KOMET lays out.")
    return path


@contextlib.contextmanager
def working(path: str, out: str, room: str, hard: int):
    """This run's turn, its folder for what is asked for (`out`, which stays when all went well) and one for its work,
    with a copy of the document in it that was looked at: (the work folder, the copy, the document's kind)."""
    end = ending(path)
    os.makedirs(room, mode=0o700, exist_ok=True)
    held = turn(room)
    work = out + ".work"
    try:
        sweep(room)
        signal.alarm(hard)  # whatever hangs where no check is reached: the run ends, and the next one clears up
        os.mkdir(out, 0o700)
        os.mkdir(work, 0o700)
        kept = f"{work}/document.{end}"
        copy(path, kept)
        if end != "pdf":
            sniff(kept, end)
        yield work, kept, end
    except BaseException:
        shutil.rmtree(out, ignore_errors=True)
        raise
    finally:
        signal.alarm(0)
        shutil.rmtree(work, ignore_errors=True)
        held.close()


def as_pdf(work: str, end: str, lay) -> tuple[str, int]:
    """(the PDF of work/document.<end>, how many pages were asked for at most): the whole document when that is quickly done."""
    if os.path.getsize(f"{work}/document.{end}") <= MAX_COUNTED:
        try:
            return lay(work, end, COUNT_SECONDS, COUNTED + 1), COUNTED + 1
        except Unshown as exc:
            if str(exc) != SLOW:
                raise
    return lay(work, end, LAY_SECONDS, PAGES + 1), PAGES + 1


def pages_of(path: str, out: str, have: str | None = None, *, room: str = ROOM, lay=lay_out, drawn=draw) -> dict:
    """What `main` prints. Raises Unshown with the sentence to print instead."""
    stamp = stamp_of(known(path))
    if have and have == stamp:
        return {"stamp": stamp, "same": True}
    with working(path, out, room, HARD) as (work, kept, end):
        deadline, last = time.monotonic() + SECONDS, None
        if end != "pdf":
            kept, last = as_pdf(work, end, lay)
            if os.path.getsize(kept) > MAX_PDF:
                raise Unshown(TOO_LARGE)
        written, count = drawn(kept, out, deadline, end in WORDED)
        if not written:
            raise Unshown(UNSHOWN)
        said = {"stamp": stamp, "pages": written, "more": count > written}
        return said if last is not None and count >= last else {**said, "count": count}  # as many as were asked for: there may be more


def pdf_of(path: str, out: str, *, room: str = ROOM, lay=lay_out, counted=pages_in) -> dict:
    """What `main` prints for --pdf: the whole document is out/document.pdf then, or a sentence says why there is none."""
    if ending(known(path)) == "pdf":
        raise Unshown("This document is a PDF already.")
    stamp = stamp_of(path)
    with working(path, out, room, SAVE_HARD) as (work, _, end):
        made = lay(work, end, SAVE_SECONDS, SAVED_PAGES + 1)
        size, pages = os.path.getsize(made), counted(made)
        if pages > SAVED_PAGES:
            raise Unshown(TOO_MANY)
        if size > MAX_SAVED:
            raise Unshown(TOO_HEAVY)
        if not pages:
            raise Unshown(UNSHOWN)
        os.replace(made, f"{out}/document.pdf")
        return {"stamp": stamp, "pages": pages, "bytes": size}


def limits(largest: int = MAX_PDF) -> None:
    """For this run and all it starts: no file larger than a PDF may be, a bound on processor time, no core file."""
    resource.setrlimit(resource.RLIMIT_FSIZE, (largest, largest))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 120))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def main(arguments) -> int:
    whole = arguments[:1] == ["--pdf"]
    arguments = arguments[1:] if whole else arguments
    if len(arguments) not in ((2,) if whole else (2, 3)) or not OUT.fullmatch(arguments[1]):
        print("usage: docpages.py [--pdf] <file> /tmp/komet-pages/<32 hex digits> [<stamp>, without --pdf]")
        return 2
    global ADOPTED  # noqa: PLW0603  (one run, one process)
    try:
        limits(2 * MAX_PDF if whole else MAX_PDF)  # one that is too heavy to save is made, and then refused in words
        ADOPTED = adopt()
        said = pdf_of(*arguments) if whole else pages_of(arguments[0], arguments[1], arguments[2] if len(arguments) == 3 else None)
        print(json.dumps(said))
        return 0
    except Unshown as exc:
        print(str(exc))
        return 3
    except Cannot:
        print("This engine cannot lay documents out.")
        return 4
    except Exception:  # noqa: BLE001  (a broken document must end as one plain line, never as a traceback with its content)
        print(UNSHOWN)
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
