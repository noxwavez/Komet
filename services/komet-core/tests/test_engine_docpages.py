"""The engine's page maker (services/komet-engine/docpages.py): which documents it lays out, which it refuses and why,
what LibreOffice is started with, and what is left behind.

LibreOffice and the PDF drawer are not in the test image: they are stood in for here (`lay`, `drawn`, `run`), and the
real ones were run against these same cases in the built engine image."""
import importlib.util
import io
import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_docpages", REPO / "services" / "komet-engine" / "docpages.py")
sys.path.insert(0, str(REPO / "services" / "komet-engine"))  # docsniff.py is beside it, as in the image
docpages = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docpages)
docsniff = sys.modules["docsniff"]

TYPES = '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>'
WORD = {"[Content_Types].xml": TYPES, "word/document.xml": "<w:document/>"}
PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 40


def made(folder, name, parts) -> str:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for inner, text in parts.items():
            archive.writestr(inner, text)
    (folder / name).write_bytes(raw.getvalue())
    return str(folder / name)


@pytest.fixture
def room(tmp_path):
    (tmp_path / "pages").mkdir()
    return tmp_path / "pages"


def lay(work, end, seconds, last):
    """Stands in for LibreOffice: the copy it was given must be there, and a PDF comes out. The copy was called "in":
    LibreOffice prints a csv's file name over its pages, and "document" is a better word there."""
    assert os.path.isfile(f"{work}/document.{end}")
    Path(work, "document.pdf").write_bytes(b"%PDF-1.7 laid out")
    return f"{work}/document.pdf"


def drawn(count, more=False):
    def draw(pdf, out, deadline, words):
        assert Path(pdf).read_bytes().startswith(b"%PDF-") and deadline > time.monotonic()
        for number in range(1, count + 1):
            Path(out, f"{number}.png").write_bytes(PNG)
        return count, 88 if more else count  # the drawer says how many pages the PDF has, no longer only that there are more
    return draw


def run(path, room, have=None, pages=2, more=False, lay=lay):
    out = str(room / ("a" * 32))
    return out, docpages.pages_of(path, out, have, room=str(room), lay=lay, drawn=drawn(pages, more))


def test_a_word_document_becomes_its_pages_as_pictures_and_nothing_else_is_left(tmp_path, room):
    out, said = run(made(tmp_path, "trip.docx", WORD), room, more=True)
    assert said == {"stamp": docpages.stamp_of(str(tmp_path / "trip.docx")), "pages": 2, "more": True, "count": 88}
    assert sorted(os.listdir(out)) == ["1.png", "2.png"] and sorted(os.listdir(room)) == [".turn", "a" * 32]
    assert os.listdir(tmp_path / "pages" / ("a" * 32)) and not (room / ("a" * 32 + ".work")).exists()  # the copy and LibreOffice's own files are gone
    assert sorted(os.listdir(tmp_path)) == ["pages", "trip.docx"]  # nothing was written beside the document


def test_the_same_stamp_draws_nothing_and_a_changed_file_is_drawn_again(tmp_path, room):
    path = made(tmp_path, "trip.docx", WORD)
    stamp = docpages.stamp_of(path)
    out, said = run(path, room, have=stamp)
    assert said == {"stamp": stamp, "same": True} and not os.path.exists(out) and os.listdir(room) == []
    os.utime(path, ns=(1, 1))
    out, said = run(path, room, have=stamp)
    assert said["stamp"] != stamp and said["pages"] == 2 and os.listdir(out)


@pytest.mark.parametrize("name", ["notes.ott", "old.dot", "macro.docm", "sums.xlsb", "flat.fodt", "page.html", "archive.zip", "noending", ".docx"])
def test_no_other_kind_of_file_is_laid_out(tmp_path, room, name):
    with pytest.raises(docpages.Unshown, match="not a document KOMET lays out"):
        run(made(tmp_path, name, WORD), room)
    assert os.listdir(room) == []


def test_a_link_a_folder_and_a_missing_file_are_not_laid_out(tmp_path, room):
    real = made(tmp_path, "real.docx", WORD)
    os.symlink(real, tmp_path / "link.docx")
    (tmp_path / "folder.docx").mkdir()
    for name in ("link.docx", "folder.docx", "gone.docx"):
        with pytest.raises(docpages.Unshown, match="There is no such file"):
            run(str(tmp_path / name), room)
    with pytest.raises(OSError):  # and were a link put where the file was after that look: it is not followed
        docpages.copy(str(tmp_path / "link.docx"), str(tmp_path / "copy"))


def test_a_huge_file_is_refused_before_it_is_copied(tmp_path, room, monkeypatch):
    path = made(tmp_path, "big.docx", WORD)
    monkeypatch.setattr(docpages, "MAX_FILE", os.path.getsize(path) - 1)
    with pytest.raises(docpages.Unshown, match="too large to lay out"):
        run(path, room)
    assert os.listdir(room) == []
    with pytest.raises(docpages.Unshown, match="too large"):  # and a file that grew after the look is cut off at the same size
        docpages.copy(path, str(tmp_path / "copy"))
    assert os.path.getsize(tmp_path / "copy") <= docpages.MAX_FILE + 1


def never(work, end, seconds, last):
    raise AssertionError("LibreOffice was started")


@pytest.mark.parametrize(("name", "parts", "why"), [
    ("plain.docx", None, "not the document its name says"),                                              # not an archive at all
    ("writer.docx", {"mimetype": "application/vnd.oasis.opendocument.text", "content.xml": "<x/>", "Basic/Standard/Module1.xml": "<x/>"},
     "not the document its name says"),                                                                  # a Writer file, where macros run by content
    ("sheet.docx", {"[Content_Types].xml": TYPES, "xl/workbook.xml": "<workbook/>"}, "not the document its name says"),
    ("bare.docx", {"word/document.xml": "<w:document/>"}, "not the document its name says"),
    ("vba.docx", {**WORD, "word/vbaProject.bin": "x"}, "carries macros"),
    ("vba.xlsx", {"[Content_Types].xml": TYPES, "xl/workbook.xml": "<workbook/>", "xl/vbaProject.bin": "x"}, "carries macros"),
    ("docm.docx", {"[Content_Types].xml": TYPES.replace("application/xml", "application/vnd.ms-word.document.macroEnabled.main+xml"),
                   "word/document.xml": "<w:document/>"}, "carries macros"),
    ("bomb.docx", {**WORD, "word/media/huge.bin": "0" * 4096}, "too large to lay out"),
])
def test_what_is_not_the_document_its_name_says_or_carries_macros_never_reaches_libreoffice(tmp_path, room, monkeypatch, name, parts, why):
    monkeypatch.setattr(docsniff, "MAX_UNPACKED", 2048)
    if parts is None:
        (tmp_path / name).write_bytes(b"plain words, no archive")
    with pytest.raises(docpages.Unshown, match=why):
        run(str(tmp_path / name) if parts is None else made(tmp_path, name, parts), room, lay=never)
    assert os.listdir(room) == [".turn"]  # neither the pictures' folder nor the work folder stays


def test_an_archive_of_too_many_parts_is_refused(tmp_path, room, monkeypatch):
    monkeypatch.setattr(docsniff, "MAX_PARTS", 3)
    with pytest.raises(docpages.Unshown, match="too large"):
        run(made(tmp_path, "many.docx", {**WORD, "a": "", "b": ""}), room, lay=never)


def test_a_pdf_is_drawn_as_it_is_without_libreoffice(tmp_path, room):
    (tmp_path / "paper.pdf").write_bytes(b"%PDF-1.7 words")
    out, said = run(str(tmp_path / "paper.pdf"), room, pages=1, lay=never)
    assert said["pages"] == 1 and os.listdir(out) == ["1.png"]


def test_a_document_no_page_came_of_and_one_that_breaks_the_drawer_leave_nothing(tmp_path, room):
    path = made(tmp_path, "empty.docx", WORD)
    with pytest.raises(docpages.Unshown, match="could not be laid out"):
        run(path, room, pages=0)
    assert os.listdir(room) == [".turn"]

    def broken(pdf, out, deadline, words):
        Path(out, "1.png").write_bytes(PNG)
        raise RuntimeError("the drawer fell over")
    with pytest.raises(RuntimeError):
        docpages.pages_of(path, str(room / ("b" * 32)), room=str(room), lay=lay, drawn=broken)
    assert os.listdir(room) == [".turn"]


def test_a_pdf_larger_than_allowed_from_libreoffice_is_not_drawn(tmp_path, room, monkeypatch):
    monkeypatch.setattr(docpages, "MAX_PDF", 4)
    with pytest.raises(docpages.Unshown, match="too large"):
        run(made(tmp_path, "trip.docx", WORD), room)
    assert os.listdir(room) == [".turn"]


def test_pictures_are_only_ever_written_under_the_engines_own_pages_folder(tmp_path, capsys):
    path = made(tmp_path, "trip.docx", WORD)
    for out in (str(tmp_path / "out"), "/tmp/komet-pages/../x", "/tmp/komet-pages/short", "/workspace/a/" + "a" * 32, "/tmp/komet-pages/" + "A" * 32,
                "/tmp/komet-pages/" + "a" * 32 + "/x", "/tmp/komet-pages/" + "a" * 32 + "\n"):
        assert docpages.main([path, out]) == 2
        assert capsys.readouterr().out.startswith("usage:")
    assert docpages.main([path]) == 2 and docpages.main([path, "/tmp/komet-pages/" + "a" * 32, "s", "more"]) == 2
    assert sorted(os.listdir(tmp_path)) == ["trip.docx"]


def test_a_refusal_is_one_plain_line_and_exit_three_and_a_surprise_is_too(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(docpages, "limits", lambda *largest: None)  # the limits are for a run of its own, not for the tests' process
    monkeypatch.setattr(docpages, "adopt", lambda: False)
    out = "/tmp/komet-pages/" + "c" * 32
    assert docpages.main([str(tmp_path / "gone.docx"), out]) == 3
    assert capsys.readouterr().out == "There is no such file.\n"
    assert docpages.main([made(tmp_path, "notes.ott", WORD), out]) == 3
    assert capsys.readouterr().out == "That kind of file is not a document KOMET lays out.\n"

    def surprise(*args, **kwargs):
        raise RuntimeError("a secret from inside the document")
    monkeypatch.setattr(docpages, "pages_of", surprise)
    assert docpages.main([str(tmp_path / "gone.docx"), out]) == 3
    assert capsys.readouterr().out == "This document could not be laid out.\n"  # never the traceback, never the document's words

    def cannot(*args, **kwargs):
        raise docpages.Cannot
    monkeypatch.setattr(docpages, "pages_of", cannot)
    assert docpages.main([str(tmp_path / "gone.docx"), out]) == 4
    assert capsys.readouterr().out == "This engine cannot lay documents out.\n"


def test_libreoffice_is_started_to_convert_one_file_as_the_kind_its_name_says_and_nothing_of_the_callers(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://komet-egress:3128")
    monkeypatch.setenv("http_proxy", "http://komet-egress:3128")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/somewhere/else")
    work = str(tmp_path / "work")
    for end, read, write in (("docx", "MS Word 2007 XML", "writer_pdf_Export"), ("xlsx", "Calc MS Excel 2007 XML", "calc_pdf_Export"),
                             ("pptx", "Impress MS PowerPoint 2007 XML", "impress_pdf_Export"),
                             ("doc", "MS Word 97", "writer_pdf_Export"), ("xls", "MS Excel 97", "calc_pdf_Export"),
                             ("ppt", "MS PowerPoint 97", "impress_pdf_Export"),
                             ("odt", "writer8", "writer_pdf_Export"), ("ods", "calc8", "calc_pdf_Export"), ("odp", "impress8", "impress_pdf_Export"),
                             ("rtf", "Rich Text Format", "writer_pdf_Export")):
        command = docpages.command(work, end)
        assert command[0] == "/usr/lib/libreoffice/program/soffice" and command[-1] == f"{work}/document.{end}"
        assert {"--headless", "--invisible", "--norestore", "--nolockcheck", "--nodefault", "--nologo", "--infilter=" + read} <= set(command)
        assert f"-env:UserInstallation=file://{work}/office" in command  # settings of its own, written new: none of an earlier run's
        chosen = command[command.index("--convert-to") + 1]
        assert chosen.startswith(f"pdf:{write}:") and json.loads(chosen.split(":", 2)[2]) == {"PageRange": {"type": "string", "value": "1-11"}}
        assert command[command.index("--outdir") + 1] == work
        asked = ("http", "--accept", "--script", "macro:")
        assert not [word for word in command if "trip" in word or "macro" in word.lower() or word.startswith(asked)]
    around = docpages.surroundings(work)
    assert set(around) == {"PATH", "HOME", "TMPDIR", "LANG", "LD_LIBRARY_PATH", "SAL_USE_VCLPLUGIN"}  # no proxy, nothing inherited
    assert around["LD_LIBRARY_PATH"] == "/usr/lib/libreoffice/program" and around["HOME"].startswith(work) and around["TMPDIR"] == work
    assert not [key for key in around if "proxy" in key.lower()]


@pytest.mark.parametrize(("data", "how"), [
    (b"Item,Cost\nFlights,420\n", "44,34,76,1,1/2/2/2"),
    ("\ufeffName;Preis\nT\u00fcr;3,50\nTisch;12,00\n".encode(), "59,34,76,1,1/2/2/2"),   # commas inside numbers, a sign for the letters in front
    ("Name;Preis\nT\u00fcr;3\n".encode("cp1252"), "59,34,1,1,1/2/2/2"),
    (b"a\tb\tc\n1\t2\t3\n", "9,34,76,1,1/2/2/2/3/2"),
    (b'x\n"one, two",3\n', "44,34,76,1,1/2/2/2"),
    (b"", "44,34,76,1,1/2"),
])
def test_a_csv_is_read_with_every_column_as_text_so_that_nothing_in_it_is_a_formula(tmp_path, data, how):
    (tmp_path / "document.csv").write_bytes(data)
    assert "--infilter=Text - txt - csv (StarCalc):" + how in docpages.command(str(tmp_path), "csv")
    assert how.count("/2") >= 1 and "/1" not in how.split(",", 4)[4]


def test_a_csv_of_too_many_columns_is_refused(tmp_path):
    (tmp_path / "document.csv").write_text("," * docpages.MAX_COLUMNS)
    with pytest.raises(docpages.Unshown, match="too large"):
        docpages.table_as(str(tmp_path / "document.csv"))


def test_a_small_document_is_laid_out_whole_to_count_its_pages_and_a_large_or_slow_one_only_as_far_as_it_is_drawn(tmp_path, room, monkeypatch):
    asked = []

    def noted(work, end, seconds, last):
        asked.append(last)
        if last > docpages.PAGES + 1 and slow:
            raise docpages.Unshown(docpages.SLOW)
        return lay(work, end, seconds, last)

    def eleven(pdf, out, deadline, words):
        drawn(10)(pdf, out, deadline, words)
        return 10, asked[-1]  # as many pages as were asked for: nobody knows how many more there are
    slow = False
    path = made(tmp_path, "trip.docx", WORD)
    assert run(path, room, lay=noted, more=True)[1]["count"] == 88 and asked == [501]
    slow = True
    said = docpages.pages_of(path, str(room / ("b" * 32)), room=str(room), lay=noted, drawn=eleven)
    assert asked == [501, 501, 11] and said["more"] is True and "count" not in said
    slow = False
    monkeypatch.setattr(docpages, "MAX_COUNTED", 10)
    said = docpages.pages_of(path, str(room / ("c" * 32)), room=str(room), lay=noted, drawn=eleven)
    assert asked[3:] == [11] and "count" not in said
    assert docpages.COUNT_SECONDS + docpages.LAY_SECONDS < docpages.SECONDS  # both tries leave time to draw


def test_the_words_of_the_pages_are_asked_for_only_where_the_reader_has_none(tmp_path, room, monkeypatch):
    monkeypatch.setattr(docpages, "sniff", lambda path, end: None)
    seen = {}
    for number, end in enumerate(docpages.READ_AS):
        def noted(pdf, out, deadline, words, end=end):
            seen[end] = words
            return drawn(1)(pdf, out, deadline, words)
        docpages.pages_of(made(tmp_path, "a." + end, WORD), str(room / f"{number:032x}"), room=str(room), lay=lay, drawn=noted)
    from komet.hub.preview import DOCUMENTS, WORDED
    assert {end for end, words in seen.items() if words} == set(docpages.WORDED) == set(WORDED)
    assert {*docpages.READ_AS, "pdf"} == set(DOCUMENTS)


def test_save_as_pdf_writes_the_whole_document_once_and_nothing_else_stays(tmp_path, room):
    out, asked = str(room / ("a" * 32)), []

    def noted(work, end, seconds, last):
        asked.append((seconds, last))
        return lay(work, end, seconds, last)
    path = made(tmp_path, "trip.docx", WORD)
    said = docpages.pdf_of(path, out, room=str(room), lay=noted, counted=lambda pdf: 88)
    assert said == {"stamp": docpages.stamp_of(path), "pages": 88, "bytes": 17} and asked == [(60.0, 501)]
    assert os.listdir(out) == ["document.pdf"] and sorted(os.listdir(room)) == [".turn", "a" * 32]
    assert sorted(os.listdir(tmp_path)) == ["pages", "trip.docx"]


def test_save_as_pdf_refuses_what_the_preview_refuses_and_what_would_be_cut_and_leaves_nothing(tmp_path, room, monkeypatch):
    def tried(name, parts=WORD, pages=3, lay=lay):
        with pytest.raises(docpages.Unshown) as refused:
            docpages.pdf_of(made(tmp_path, name, parts), str(room / ("a" * 32)), room=str(room), lay=lay, counted=lambda pdf: pages)
        assert os.listdir(room) in ([], [".turn"])
        return str(refused.value)
    assert "carries macros" in tried("a.docx", {**WORD, "word/vbaProject.bin": "x"}, lay=never)
    assert "not the document its name says" in tried("a.odt", lay=never)
    assert "PDF already" in tried("a.pdf", lay=never) and "not a document KOMET lays out" in tried("a.zip", lay=never)
    assert "more than 500 pages" in tried("a.docx", pages=501) and "could not be laid out" in tried("a.docx", pages=0)
    monkeypatch.setattr(docpages, "MAX_SAVED", 4)
    assert "too large to save" in tried("a.docx")


def test_save_as_pdf_is_asked_for_with_a_word_of_its_own_and_no_stamp(tmp_path, capsys, monkeypatch):
    out, given = "/tmp/komet-pages/" + "a" * 32, []
    monkeypatch.setattr(docpages, "limits", given.append)
    monkeypatch.setattr(docpages, "adopt", lambda: False)
    monkeypatch.setattr(docpages, "pdf_of", lambda *words: {"asked": words})
    assert docpages.main(["--pdf", "/w/a.docx", out]) == 0 and json.loads(capsys.readouterr().out) == {"asked": ["/w/a.docx", out]}
    assert given == [2 * docpages.MAX_PDF] and given[0] > docpages.MAX_SAVED  # one too heavy to save can be made, and is then refused in words
    for words in (["--pdf", "/w/a.docx"], ["--pdf", "/w/a.docx", out, "stamp"], ["--pdf", "/w/a.docx", "/tmp/elsewhere"], ["--pdf"]):
        assert docpages.main(words) == 2


def test_the_settings_written_for_each_run_turn_macros_links_and_embedded_programs_off():
    written = docpages.settings()
    scripting = "/org.openoffice.Office.Common/Security/Scripting"
    # It was "no proxy" (type 0). The reader of the old Word format was then seen asking for a linked picture by itself, so all
    # LibreOffice asks for now goes to a port where nobody listens, this computer's own addresses too.
    inet = "/org.openoffice.Inet/Settings"
    proxy = ((inet, "ooInetProxyType", "1"), (inet, "ooInetHTTPProxyName", "127.0.0.1"), (inet, "ooInetHTTPProxyPort", "9"),
             (inet, "ooInetHTTPSProxyName", "127.0.0.1"), (inet, "ooInetHTTPSProxyPort", "9"), (inet, "ooInetNoProxy", ""))
    for path, name, value in ((scripting, "DisableMacrosExecution", "true"), (scripting, "MacroSecurityLevel", "3"),
                              (scripting, "BlockUntrustedRefererLinks", "true"), (scripting, "DisableActiveContent", "true"),
                              (scripting, "DisablePythonRuntime", "true"), ("/org.openoffice.Office.Writer/Content/Update", "Link", "0"),
                              ("/org.openoffice.Office.Calc/Content/Update", "Link", "1"), *proxy):
        assert f'<item oor:path="{path}"><prop oor:name="{name}" oor:op="fuse"><value>{value}</value></prop></item>' in written
    assert written.startswith('<?xml version="1.0" encoding="UTF-8"?>') and written.count("<item ") == len(docpages.SETTINGS) == 13


def state(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return "gone"


def test_a_layout_that_takes_too_long_is_ended_with_everything_it_started(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    seen = {}

    def slow(command, **how):
        seen.update(how, command=command)
        # LibreOffice starts a second program and waits for it: both must be gone afterwards.
        return subprocess.Popen(["/bin/sh", "-c", "sleep 60 & echo $! > child; wait"], **how)
    began = time.monotonic()
    with pytest.raises(docpages.Unshown, match="takes too long"):
        docpages.lay_out(str(work), "docx", 0.6, run=slow)
    assert time.monotonic() - began < 8
    child = int((work / "child").read_text())
    for _ in range(50):
        if state(child) in ("gone", "Z"):
            break
        time.sleep(0.1)
    assert state(child) in ("gone", "Z")
    assert seen["start_new_session"] is True and seen["env"] == docpages.surroundings(str(work)) and seen["cwd"] == str(work)
    assert seen["stdin"] == seen["stdout"] == seen["stderr"] == subprocess.DEVNULL and seen["command"] == docpages.command(str(work), "docx")
    assert (work / "office" / "user" / "registrymodifications.xcu").read_text(encoding="utf-8") == docpages.settings()


def test_a_run_of_libreoffice_that_wrote_no_pdf_or_left_a_link_for_one_is_not_drawn(tmp_path):
    work = tmp_path / "work"
    work.mkdir()

    def quiet(command, **how):
        return subprocess.Popen(["/bin/true"], **how)
    with pytest.raises(docpages.Unshown, match="could not be laid out"):
        docpages.lay_out(str(work), "docx", 5, run=quiet)
    (tmp_path / "elsewhere.pdf").write_bytes(b"%PDF-")
    os.symlink(tmp_path / "elsewhere.pdf", work / "document.pdf")
    with pytest.raises(docpages.Unshown, match="could not be laid out"):
        docpages.lay_out(str(work), "docx", 5, run=quiet)

    def wrote(command, **how):
        os.remove(work / "document.pdf")
        (work / "document.pdf").write_bytes(b"%PDF-")
        return subprocess.Popen(["/bin/true"], **how)
    assert docpages.lay_out(str(work), "docx", 5, run=wrote) == f"{work}/document.pdf"


def test_one_document_is_laid_out_at_a_time_and_the_second_is_told_to_try_again(room):
    held = docpages.turn(str(room), 0.2)
    began = time.monotonic()
    with pytest.raises(docpages.Unshown, match="laying out another document"):
        docpages.turn(str(room), 0.3)
    assert 0.25 < time.monotonic() - began < 3
    held.close()
    docpages.turn(str(room), 0.2).close()  # and once the first is done, the next has its turn


def test_what_an_ended_run_left_behind_is_cleared_away_once_it_is_old(room):
    old, new = room / ("d" * 32), room / ("e" * 32 + ".work")
    old.mkdir()
    (old / "1.png").write_bytes(PNG)
    new.mkdir()
    docpages.turn(str(room), 0.2).close()
    docpages.sweep(str(room), now=time.time() + docpages.STALE - 60)
    assert sorted(os.listdir(room)) == [".turn", "d" * 32, "e" * 32 + ".work"]  # not yet: they may be a run's that is still fetched from
    docpages.sweep(str(room), now=time.time() + docpages.STALE + 60)
    assert os.listdir(room) == [".turn"]


def test_the_limits_keep_a_document_small_and_the_whole_run_shorter_than_the_gateway_waits():
    assert docpages.PAGES == 10 and docpages.MAX_FILE == 50 * 1024**2 and docpages.MAX_PICTURE == 3 * 1024**2
    assert docpages.MAX_ALL <= 24 * 1024**2 and docpages.WIDTH <= 1200 and docpages.HEIGHT <= 1700
    assert docpages.LAY_SECONDS <= docpages.SECONDS < docpages.HARD and docpages.WAIT + docpages.HARD < 45  # komet/hub/engine.py gives it 45
    assert docpages.SAVE_SECONDS < docpages.SAVE_HARD and docpages.WAIT + docpages.SAVE_HARD < 85  # and a PDF 85
    from komet.hub import preview
    assert docpages.SAVED_PAGES == preview.MAX_SAVED_PAGES and docpages.MAX_SAVED == preview.MAX_PDF


def test_every_sentence_the_program_says_is_one_the_gateway_passes_on():
    from komet.hub.preview import PAGER_SAYS
    said = {value for module in (docpages, docsniff) for name, value in vars(module).items()
            if name.isupper() and isinstance(value, str) and value.endswith(".") and value.startswith(("This", "The", "KOMET"))}
    assert len(said) == 12 and said <= set(PAGER_SAYS)


def test_the_image_has_the_program_and_what_was_installed_for_it_is_in_the_list_of_what_komet_ships():
    # Debian's packages are installed by name (the Dockerfile says why they cannot be pinned), so this is what keeps
    # the list honest: each package the image asks for is named there, with the version that was seen installed.
    import re

    import yaml

    from komet.hub.engine import PAGER
    docker = (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8")
    assert PAGER == "python3 /opt/komet/docpages.py"
    assert "COPY --chown=root:root --chmod=0555 services/komet-engine/docpages.py /opt/komet/docpages.py" in docker
    assert "COPY --chown=root:root --chmod=0555 services/komet-engine/docsniff.py /opt/komet/docsniff.py" in docker   # the agent cannot change it
    lock = yaml.safe_load((REPO / "versions.lock").read_text(encoding="utf-8"))
    asked = re.search(r"apt-get install -y --no-install-recommends ([^&]+)&&", docker.replace("\\\n", " ")).group(1).split()
    assert sorted(asked) == ["fonts-crosextra-caladea", "fonts-crosextra-carlito", "fonts-liberation2",
                             "libreoffice-calc-nogui", "libreoffice-impress-nogui", "libreoffice-writer-nogui"]
    office = lock["engine_office"]
    for package in asked:
        assert office["libreoffice" if package.startswith("libreoffice-") else package], package
    assert set(office) == {"libreoffice", "fonts-liberation2", "fonts-crosextra-carlito", "fonts-crosextra-caladea"}
    assert lock["python"]["pypdfium2"] == "5.16.1"
    assert "pypdfium2==5.16.1" in (REPO / "services" / "komet-engine" / "requirements.txt").read_text(encoding="utf-8").splitlines()
