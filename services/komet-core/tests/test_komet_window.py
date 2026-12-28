"""KOMET's own window (desktop/komet_window.py): what it will open, where a download goes, its menu entry.

The window itself needs a display and PyQt6 with WebEngine; that part is tried on the laptop. Nothing here imports Qt.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_window", REPO / "desktop" / "komet_window.py")
window = importlib.util.module_from_spec(spec)
spec.loader.exec_module(window)


@pytest.mark.parametrize("given, home", [
    (None, "http://localhost:3090/hub/"), ("", "http://localhost:3090/hub/"), ("http://localhost:3090/hub", "http://localhost:3090/hub/"),
    ("http://127.0.0.1:3190/hub/", "http://127.0.0.1:3190/hub/"), (" http://localhost/hub/ ", "http://localhost/hub/"),
])
def test_the_window_opens_the_hub_on_this_computer(given, home):
    assert window.home_of(given) == home


@pytest.mark.parametrize("given", [
    "https://localhost:3090/hub/", "http://example.com/hub/", "http://192.168.0.10:3090/hub/", "http://localhost.example.com/hub/",
    "http://user:pw@localhost:3090/hub/", "http://localhost:3090/hub/?next=http://example.com", "http://localhost:3090/hub/#x",
    "file:///etc/passwd", "javascript:alert(1)", "http://localhost:99999/hub/", "localhost:3090/hub/",
])
def test_the_window_opens_nothing_else(given):
    with pytest.raises(window.Refused):
        window.home_of(given)


def test_only_the_hubs_own_pages_stay_in_the_window():
    home = "http://localhost:3090/hub/"
    for address in (home, home + "hub.js", home + "api/conversations/x/files/content?path=a.png", "blob:http://localhost:3090/1-2", "about:blank",
                    "data:text/html,x"):
        assert window.inside(home, address), address
    for address in ("https://example.com/", "http://localhost:3090/", "http://localhost:3090/api/health", "http://localhost:8080/hub/",
                    "http://127.0.0.1:3090/hub/", "http://localhost:3090.example.com/hub/", "file:///etc/passwd", "javascript:alert(1)"):
        assert not window.inside(home, address), address


def test_only_the_hubs_own_address_may_ask_for_the_microphone():
    home = "http://localhost:3090/hub/"
    assert window.from_hub(home, "http://localhost:3090/") and window.from_hub(home, "http://localhost:3090")
    for origin in ("http://localhost:3091/", "https://localhost:3090/", "http://127.0.0.1:3090/", "http://example.com/", "null", "",
                   "http://localhost:3090/elsewhere", "http://localhost:3090.example.com/"):
        assert not window.from_hub(home, origin), origin


def test_a_download_replaces_nothing_and_never_leaves_the_folder(tmp_path):
    assert window.free_name(tmp_path, "report.pdf") == "report.pdf"
    (tmp_path / "report.pdf").write_bytes(b"1")
    (tmp_path / "report (2).pdf").write_bytes(b"2")
    assert window.free_name(tmp_path, "report.pdf") == "report (3).pdf"
    assert window.free_name(tmp_path, "../../etc/passwd") == "passwd" and window.free_name(tmp_path, "") == "download"


def test_the_waiting_page_shows_text_as_text():
    page = window.waiting_page("Starting <KOMET>", "docker: <b>not</b> found & more")
    assert "Starting &lt;KOMET&gt;" in page and "&lt;b&gt;not&lt;/b&gt; found &amp; more" in page and "<script" not in page and "http" not in page


def test_the_menu_entry_is_named_as_the_window_and_starts_this_file():
    entry = window.desktop_entry("/usr/bin/python3")
    assert entry.startswith("[Desktop Entry]\n") and "Name=KOMET\n" in entry and "Terminal=false\n" in entry
    assert f'Exec=/usr/bin/python3 "{REPO / "desktop" / "komet_window.py"}"\n' in entry
    assert f"Icon={window.APP_ID}\n" in entry and f"StartupWMClass={window.APP_ID}\n" in entry
    assert window.ICON.is_file() and window.STARTER.is_file()


def test_asking_whether_the_window_can_be_shown_never_needs_qt(capsys):
    code = window.main(["--check"])
    assert code == (0 if window.available() else 1) and "KOMET's window" in capsys.readouterr().out
    assert window.main(["http://example.com/"]) == 2 and "this computer only" in capsys.readouterr().err
    assert window.main(["--screenshot"]) == 2
    assert "PyQt6" not in sys.modules or window.available()


@pytest.mark.skipif(sys.platform == "win32", reason="the Linux launcher is a bash script")
def test_the_launcher_puts_komet_in_the_menu_and_opens_it_through_the_stack_script(tmp_path):
    import os
    import subprocess
    script = REPO / "scripts" / "hub" / "komet-hub.sh"
    done = subprocess.run(["bash", str(script), "desktop"], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "XDG_DATA_HOME": str(tmp_path), "KOMET_HOME": str(tmp_path / "home")})
    assert done.returncode == 0, done.stderr
    entry = (tmp_path / "applications" / "komet.desktop").read_text(encoding="utf-8")
    assert f'Exec=bash "{script}" open\n' in entry and "Name=KOMET\n" in entry and f"Icon={window.APP_ID}\n" in entry
    assert (tmp_path / "icons" / "hicolor" / "scalable" / "apps" / "komet.svg").read_bytes() == window.ICON.read_bytes()
    assert not (tmp_path / "home").exists()  # putting KOMET in the menu starts nothing and makes no KOMET home
    text = script.read_text(encoding="utf-8")
    assert 'exec python3 "$REPO/desktop/komet_window.py" "$address/hub/"' in text and 'exec xdg-open "$address/hub/"' in text


# Files saved on the person's computer (Outputs), and the two narrow ways the window and the page talk.

HOME = "http://localhost:3090/hub/"
CONV = "00ebd214-0eb3-44d6-9a0c-4c79f9d81f76"
CONTENT = f"{HOME}api/conversations/{CONV}/files/content"
TOKEN = "t" * 32


def test_outputs_is_in_the_komet_home_and_moves_with_it(tmp_path):
    assert window.outputs_of({"KOMET_HOME": str(tmp_path)}) == tmp_path / "Outputs"
    assert window.outputs_of({}) == Path.home() / "Komet" / "Outputs" and window.outputs_of({"KOMET_HOME": ""}) == Path.home() / "Komet" / "Outputs"


def test_a_download_that_names_the_conversations_folder_is_saved_there():
    assert window.wanted(HOME, CONTENT + "?path=out/report%20v2.docx&into=Trip%20budget%20(00ebd2)&open=1") == {
        "into": "Trip budget (00ebd2)", "path": "out/report v2.docx", "open": True}
    assert window.wanted(HOME, CONTENT + "?path=a.txt&into=Trip%20(00ebd2)")["open"] is False
    assert window.wanted(HOME, CONTENT + "?path=a.txt&into=Trip%20(00ebd2)&open=yes")["open"] is False


def test_a_download_of_a_projects_own_file_that_names_its_folder_is_saved_there_too():
    # A project has files before it has a conversation, and the page then asks for them by the project's address.
    address = f"{HOME}api/projects/{CONV}/files/content"
    wanted = window.wanted(HOME, address + "?path=budget.csv&into=Trip%20(00ebd2)&open=1")
    assert wanted == {"into": "Trip (00ebd2)", "path": "budget.csv", "open": True}
    assert window.wanted(HOME, address + "?path=budget.csv") is None  # no folder named: a plain download
    for other in (f"{HOME}api/projects/not-an-id/files/content", f"{HOME}api/projects/{CONV}/files/view", f"{HOME}api/memory/{CONV}/files/content",
                  f"{HOME}api/projects/{CONV}/files/content/more"):
        assert window.wanted(HOME, other + "?path=budget.csv&into=Trip%20(00ebd2)") is None, other
    assert window.wanted(HOME, address + "?path=../budget.csv&into=Trip%20(00ebd2)") is None
    assert window.wanted(HOME, address + "?path=budget.csv&into=..") is None


def test_a_documents_pdf_is_saved_beside_it_under_the_name_the_hub_gives_it():
    from komet.hub.preview import pdf_name
    for kind in ("conversations", "projects"):
        address = f"{HOME}api/{kind}/{CONV}/files/pdf"
        for path in ("report.docx", "out/v1.2 plan.ODT"):
            wanted = window.wanted(HOME, f"{address}?path={path.replace(' ', '%20')}&into=Trip%20(00ebd2)&stamp=a-1")
            assert wanted == {"into": "Trip (00ebd2)", "path": path[:path.rfind("/") + 1] + pdf_name(path), "open": False}
        for bad in ("noending", ".docx", "a.", "../a.docx", "/a.docx", "out/.docx", "..docx"):
            assert window.wanted(HOME, f"{address}?path={bad}&into=Trip%20(00ebd2)") is None, bad
        assert window.wanted(HOME, f"{address}?path=a.docx") is None             # no folder named: a plain download
        assert window.wanted(HOME, f"{address}/ready?path=a.docx&into=Trip") is None


@pytest.mark.parametrize("address", [
    CONTENT + "?path=a.txt",                                             # no folder named: a plain download
    "http://localhost:3091/hub/api/conversations/" + CONV + "/files/content?path=a.txt&into=X",   # another port
    "http://example.com/hub/api/conversations/" + CONV + "/files/content?path=a.txt&into=X",      # another computer
    "https://localhost:3090/hub/api/conversations/" + CONV + "/files/content?path=a.txt&into=X",
    HOME + "api/conversations/" + CONV + "/files/view?path=a.txt&into=X",                         # not the download
    HOME + "api/conversations/not-an-id/files/content?path=a.txt&into=X",
    HOME + "api/conversations/" + CONV + "/files/content/more?path=a.txt&into=X",
    HOME + "elsewhere/api/conversations/" + CONV + "/files/content?path=a.txt&into=X",
    "blob:http://localhost:3090/1-2", "data:text/plain,x", "",
    CONTENT + "?path=a.txt&into=X&into=Y", CONTENT + "?path=a.txt&path=b.txt&into=X",  # named twice: which did the hub check?
    CONTENT + "?path=a.txt&into=", CONTENT + "?path=&into=X",
    CONTENT + "?path=a.txt&into=..", CONTENT + "?path=a.txt&into=.", CONTENT + "?path=a.txt&into=.config",
    CONTENT + "?path=a.txt&into=a/b", CONTENT + "?path=a.txt&into=../X", CONTENT + "?path=a.txt&into=%2Fhome", CONTENT + "?path=a.txt&into=a%5Cb",
    CONTENT + "?path=a.txt&into=X%20", CONTENT + "?path=a.txt&into=%20X", CONTENT + "?path=a.txt&into=a%0Ab", CONTENT + "?path=a.txt&into=a%00b",
    CONTENT + "?path=a.txt&into=" + "x" * 121,
    CONTENT + "?path=../a.txt&into=X", CONTENT + "?path=a/../../b.txt&into=X", CONTENT + "?path=/etc/passwd&into=X", CONTENT + "?path=a//b&into=X",
    CONTENT + "?path=./a&into=X", CONTENT + "?path=a/.&into=X", CONTENT + "?path=a/&into=X", CONTENT + "?path=a%5C..%5Cb&into=X",
    CONTENT + "?path=a%0Ab&into=X", CONTENT + "?path=" + "x" * 401 + "&into=X",
])
def test_any_other_download_is_not_for_the_conversations_folder(address):
    assert window.wanted(HOME, address) is None


def test_a_file_goes_under_its_conversations_folder_and_a_link_on_the_way_out_is_refused(tmp_path):
    root, elsewhere = tmp_path / "Outputs", tmp_path / "elsewhere"
    root.mkdir()
    elsewhere.mkdir()
    assert window.target_of(root, "Trip (00ebd2)", "notes/drafts/plan.md") == root / "Trip (00ebd2)" / "notes" / "drafts" / "plan.md"
    assert (root / "Trip (00ebd2)" / "notes" / "drafts").is_dir()
    (root / "Trip (00ebd2)" / "out").symlink_to(elsewhere)        # a folder inside that leads out
    with pytest.raises(window.Refused):
        window.target_of(root, "Trip (00ebd2)", "out/report.docx")
    (root / "Linked (111111)").symlink_to(elsewhere)               # the conversation's folder itself leads out
    with pytest.raises(window.Refused):
        window.target_of(root, "Linked (111111)", "report.docx")
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("name", ["report.docx", "Budget.XLSX", "slides.pptx", "summary.pdf", "plan.md", "notes.txt", "data.csv", "chart.png",
                                  "a.b.jpeg"])
def test_documents_tables_slides_texts_and_pictures_are_started(name):
    assert window.starts(name)


@pytest.mark.parametrize("name", [
    "run.sh", "page.html", "page.htm", "icon.svg", "KOMET.desktop", "tool.py", "setup.exe", "macro.docm", "sheet.xlsm", "old.doc", "a.jar",
    "app.AppImage", "script.js", "data.bin", "archive.zip", "report.docx.sh", "report.pdf.desktop", "noending", ".docx", "docx", "pdf.", "", "a.url",
    "link.lnk", "x.bat", "x.ps1", "x.xml", "x.xhtml", "x.mht",
])
def test_anything_that_is_or_can_carry_a_program_is_never_started(name):
    assert not window.starts(name)


def test_a_huge_file_is_not_saved_when_the_disk_would_be_left_too_full(tmp_path, monkeypatch):
    from collections import namedtuple
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(window.shutil, "disk_usage", lambda _folder: usage(100 * window.ROOM, 95 * window.ROOM, 5 * window.ROOM))
    assert window.has_room(tmp_path, 1024) and window.has_room(tmp_path, 4 * window.ROOM)
    assert not window.has_room(tmp_path, 4 * window.ROOM + 1) and not window.has_room(tmp_path, 50 * window.ROOM)
    assert window.has_room(tmp_path, -1)  # the size was not said: the disk's own room decides
    monkeypatch.setattr(window.shutil, "disk_usage", lambda _folder: usage(100 * window.ROOM, 100 * window.ROOM, window.ROOM - 1))
    assert not window.has_room(tmp_path, 0)


def _arrive(root: Path, content: bytes) -> Path:
    (root / window.INCOMING).mkdir(parents=True, exist_ok=True)
    staged = root / window.INCOMING / f"in-{len(list((root / window.INCOMING).iterdir()))}"
    staged.write_bytes(content)
    return staged


def test_a_file_with_the_same_name_replaces_only_an_unchanged_copy_komet_saved(tmp_path):
    root, saved = tmp_path, {}
    target = window.target_of(root, "Trip (00ebd2)", "report.docx")
    assert window.settle(_arrive(root, b"one"), target, root, saved) == (target, "new") and target.read_bytes() == b"one"
    assert window.settle(_arrive(root, b"one"), target, root, saved) == (target, "same")          # the same file again: one copy
    assert window.settle(_arrive(root, b"two"), target, root, saved) == (target, "replaced")      # KOMET's own earlier copy, untouched
    assert target.read_bytes() == b"two" and sorted(p.name for p in target.parent.iterdir()) == ["report.docx"]
    target.write_bytes(b"two, and the person's own changes")                                      # the person edited it
    beside, how = window.settle(_arrive(root, b"three"), target, root, saved)
    assert how == "beside" and beside.name == "report (2).docx" and beside.read_bytes() == b"three"
    assert target.read_bytes() == b"two, and the person's own changes"
    # saving again does not pile up copies: the copy beside is this file, or KOMET's own unchanged one
    assert window.settle(_arrive(root, b"three"), target, root, saved) == (beside, "same")
    assert window.settle(_arrive(root, b"four"), target, root, saved) == (beside, "beside") and beside.read_bytes() == b"four"
    assert sorted(p.name for p in target.parent.iterdir()) == ["report (2).docx", "report.docx"]
    beside.write_bytes(b"four, changed by the person too")
    third, how = window.settle(_arrive(root, b"five"), target, root, saved)
    assert how == "beside" and third.name == "report (3).docx" and beside.read_bytes() == b"four, changed by the person too"
    assert list((root / window.INCOMING).iterdir()) == []                                         # nothing is left half-way


def test_a_file_that_is_not_komets_is_never_replaced(tmp_path):
    root = tmp_path
    target = window.target_of(root, "Trip (00ebd2)", "notes.txt")
    target.write_bytes(b"the person's own notes")
    beside, how = window.settle(_arrive(root, b"KOMET's notes"), target, root, {})
    assert how == "beside" and beside.name == "notes (2).txt" and target.read_bytes() == b"the person's own notes"
    outside = tmp_path.parent / "outside.txt"
    outside.write_bytes(b"outside")
    link = target.with_name("link.txt")
    link.symlink_to(outside)                                                                       # a link is not written through
    beside, how = window.settle(_arrive(root, b"new"), link, root, {"Trip (00ebd2)/link.txt": window._mark(outside)})
    assert how == "beside" and beside.name == "link (2).txt" and outside.read_bytes() == b"outside" and link.is_symlink()
    outside.unlink()


def test_what_the_window_saved_is_remembered_and_a_broken_list_is_nothing(tmp_path):
    saved = {}
    target = window.target_of(tmp_path, "Trip (00ebd2)", "a/b.txt")
    window.settle(_arrive(tmp_path, b"x"), target, tmp_path, saved)
    window.write_saved(tmp_path, saved)
    assert window.read_saved(tmp_path) == {"Trip (00ebd2)/a/b.txt": window._mark(target)}
    for broken in ("not json", "[1, 2]", '{"a": 5, "b": "kept"}'):
        (tmp_path / window.SAVED).write_text(broken, encoding="utf-8")
        assert window.read_saved(tmp_path) == ({"b": "kept"} if broken.startswith("{") else {})
    (tmp_path / window.SAVED).unlink()
    assert window.read_saved(tmp_path) == {}


def test_the_page_asks_the_window_only_with_a_token_and_only_to_open_or_show():
    assert window.asks(HOME, HOME + "window/open?saved=" + TOKEN) == (True, "open", TOKEN)
    assert window.asks(HOME, HOME + "window/show?saved=" + TOKEN) == (True, "show", TOKEN)
    # under window/ but meaning nothing: stopped all the same, and nothing is done
    for address in (HOME + "window/run?saved=" + TOKEN, HOME + "window/open", HOME + "window/open?saved=short", HOME + "window/open?saved=" + "x" * 65,
                    HOME + "window/open?saved=../../etc/passwd", HOME + "window/open?saved=/srv/files/report.docx", HOME + "window/open?path=/bin/sh",
                    HOME + "window/open?saved=" + TOKEN + "&saved=" + TOKEN, HOME + "window/open/x?saved=" + TOKEN, HOME + "window/",
                    HOME + "window/open?saved="):
        assert window.asks(HOME, address) == (True, None, None), address
    # not the window's at all: goes on to the hub as any request
    for address in (HOME + "api/window/open?saved=" + TOKEN, HOME + "windows/open?saved=" + TOKEN, HOME,
                    "http://localhost:3091/hub/window/open?saved=" + TOKEN,
                    "http://example.com/hub/window/open?saved=" + TOKEN, "https://localhost:3090/hub/window/open?saved=" + TOKEN,
                    "http://localhost:3090/window/open?saved=" + TOKEN):
        assert window.asks(HOME, address) == (False, None, None), address


def test_the_window_gives_the_page_no_way_to_name_a_path_or_a_program():
    code = (REPO / "desktop" / "komet_window.py").read_text(encoding="utf-8")
    # the only things ever started: a file the window saved (by its token), the folder it is in, or a folder of folder_to_show
    assert code.count("QDesktopServices.openUrl(QUrl.fromLocalFile(") == 1 and "self.saved.get(token)" in code
    for banned in ("QWebChannel", "setWebChannel", "subprocess", "os.system", "os.startfile", "xdg-open", "QProcess.startDetached", "shell=True"):
        assert banned not in code, banned
    assert 'bytes(info.requestMethod()) == b"POST"' in code and "from_hub(home, info.initiator().toString())" in code and "info.block(True)" in code


def test_the_page_asks_for_a_folder_with_two_fixed_words_or_a_conversations_folder_name():
    assert window.asks(HOME, HOME + "window/folder?of=home") == (True, "home", None)
    assert window.asks(HOME, HOME + "window/folder?of=outputs") == (True, "outputs", None)
    assert window.asks(HOME, HOME + "window/folder?into=Trip%20budget%20(00ebd2)") == (True, "place", "Trip budget (00ebd2)")
    assert window.asks(HOME, HOME + "window/has?into=Trip%20budget%20(00ebd2)") == (True, "has", "Trip budget (00ebd2)")
    for query in ("", "of=", "of=data", "of=/etc", "of=..", "of=home&of=outputs", "of=home&into=Trip%20(00ebd2)", "path=/etc", "of=home&path=/etc",
                  "into=", "into=..", "into=/etc%20(00ebd2)", "into=../x%20(00ebd2)", "into=.x%20(00ebd2)", "into=%20x%20(00ebd2)",
                  "into=a%5Cb%0A(00ebd2)",
                  "into=x%20(00ebd2)&into=y%20(00ebd2)", "into=Holiday%20photos", "into=" + "x" * 120 + "%20(00ebd2)"):
        assert window.asks(HOME, HOME + "window/folder?" + query) == (True, None, None), query
    assert window.asks(HOME, HOME + "window/has?of=home") == (True, None, None)
    assert window.asks(HOME, "http://example.com/hub/window/folder?of=home") == (False, None, None)


def test_the_name_the_hub_gives_a_conversations_folder_is_one_the_window_takes():
    from urllib.parse import quote

    from komet.hub.place import folder_name
    for title in ("Trip budget", "", "../../etc", "Überblick & Plan, v2", "x" * 300):
        name = folder_name(title, CONV)
        assert window.asks(HOME, HOME + "window/folder?into=" + quote(name)) == (True, "place", name), name


def test_only_komets_own_folders_are_shown_and_a_link_is_not_followed(tmp_path):
    outputs, name = tmp_path / "home" / "Outputs", "Trip (00ebd2)"
    with pytest.raises(window.Refused, match="not there"):
        window.folder_to_show(outputs, "home", None)
    outputs.parent.mkdir()
    for what in ("outputs", "place"):
        with pytest.raises(window.Refused, match="not there yet"):
            window.folder_to_show(outputs, what, name)
    assert not outputs.exists()  # looking makes nothing
    (outputs / name).mkdir(parents=True)
    assert window.folder_to_show(outputs, "home", None) == outputs.parent.resolve()
    assert window.folder_to_show(outputs, "outputs", None) == outputs.resolve()
    assert window.folder_to_show(outputs, "place", name) == (outputs / name).resolve()
    (outputs / "File (00ebd2)").write_text("x")
    with pytest.raises(window.Refused):
        window.folder_to_show(outputs, "place", "File (00ebd2)")  # a file is not a folder to show


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a right there")
def test_a_linked_outputs_or_conversation_folder_is_refused_and_a_linked_home_is_the_persons_choice(tmp_path):
    away, home, name = tmp_path / "away", tmp_path / "home", "Trip (00ebd2)"
    (away / name).mkdir(parents=True)
    (home / "Outputs").mkdir(parents=True)
    (home / "Outputs" / name).symlink_to(away / name)
    with pytest.raises(window.Refused, match="somewhere else"):
        window.folder_to_show(home / "Outputs", "place", name)
    (home / "Outputs" / name).unlink()
    (home / "Outputs").rmdir()
    (home / "Outputs").symlink_to(away)
    for what in ("outputs", "place"):
        with pytest.raises(window.Refused, match="somewhere else"):
            window.folder_to_show(home / "Outputs", what, name)
    (tmp_path / "linked").symlink_to(home)
    assert window.folder_to_show(tmp_path / "linked" / "Outputs", "home", None) == home.resolve()


def test_a_folder_is_opened_only_right_after_the_person_clicked_or_pressed_a_key():
    code = (REPO / "desktop" / "komet_window.py").read_text(encoding="utf-8")
    assert "elif time.monotonic() - self.touched.at < CLICKED:" in code and "event.spontaneous()" in code and window.CLICKED <= 5
