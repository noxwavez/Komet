#!/usr/bin/env python3
"""KOMET in a window of its own: the hub page without a browser around it.

    komet_window.py [address]        default: the hub on this computer, http://localhost:3090/hub/
    komet_window.py --check          say whether this computer can show the window (PyQt6 with WebEngine), and leave
    komet_window.py --screenshot F   save a picture of the window once the page has loaded, and leave

The window shows the hub and nothing else: only an address on this computer is opened in it, any other link
goes to the browser. It keeps its own sign-in (a profile named KOMET), saves a plain download to the Downloads folder
and tells the page where it went, and lets the hub page use the microphone (dictation); no other page is ever in it to ask. A second start
brings the first window forward. When the hub does not answer, the window starts KOMET's stack once
(scripts/hub/komet-hub.sh up) and waits for it.

Files. The agent's files are inside the engine, where no file manager finds them. When the person presses Open
or Save in the page, the file comes as a download from the hub whose address names the folder the hub chose for
the conversation (`into`, komet/hub/place.py): the window saves it under Outputs in the KOMET home, as the
person's own user, and for Open starts the program this computer uses for that kind of file. Only documents,
tables, slides, PDFs, plain texts and still pictures are ever started (STARTS): anything else the agent wrote is
saved and its folder shown, never run.

The window and the page talk in two narrow ways, and the page's policy is not touched for either. The window
tells the page what it did (a file was saved, and where) with an event sent from the window's own script world.
The page asks the window to open a saved file again, or to show its folder, by a request to an address under
`window/` that the window stops before it leaves and acts on only for a token the window itself gave out for a
file it saved in this run. The page can also ask, right after a click or a key, to show KOMET's folder or Outputs (two
fixed words), or the folder under Outputs that carries a conversation's name as the hub makes it. The page can name no
path and no program, and a folder that is a link to another place is not opened.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

DEFAULT = "http://localhost:3090/hub/"
LOCAL_HOSTS = ("localhost", "127.0.0.1")
REPO = Path(__file__).resolve().parents[1]
ICON = REPO / "overlay" / "komet-icon.svg"
STARTER = REPO / "scripts" / "hub" / "komet-hub.sh"
APP_ID = "komet"
# What Open may start with this computer's program for it. Not here: anything that is, or can carry, a program
# (scripts, web pages, SVG, menu entries, office files with macros), and anything unknown.
STARTS = ("docx", "xlsx", "pptx", "odt", "ods", "odp", "pdf", "rtf", "txt", "md", "csv", "tsv", "json", "log",
          "png", "jpg", "jpeg", "gif", "webp", "bmp")
CONVERSATION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{20,64}")
INCOMING, SAVED = ".incoming", ".komet-saved.json"  # in Outputs: downloads under way, and what the window itself saved there
PLACED = re.compile(r".+ \([0-9a-f]{6}\)")  # how the hub names a conversation's folder (komet/hub/place.py)
CLICKED = 5.0  # seconds after a click or a key in which the page may have a folder shown
ROOM = 1024 ** 3  # a file is not saved when the disk would be left with less than this
REMEMBERED = 200  # saved files the page may still ask to open or show, newest kept

WAITING = """<!doctype html><meta charset="utf-8"><title>KOMET</title>
<style>html,body{height:100%;margin:0}body{background:#171818;color:#e7e6e2;font:15px/1.5 "Segoe UI",Inter,system-ui,sans-serif;
display:grid;place-items:center}main{max-width:36rem;padding:1rem;text-align:center}h1{letter-spacing:.35em;font-weight:600;
font-size:1.2rem}p{color:#a3a5a0}pre{text-align:left;white-space:pre-wrap;color:#e2a95c;font-size:12.5px}</style>
<main><h1>KOMET</h1><p>__LINE__</p><pre>__DETAIL__</pre></main>"""


class Refused(ValueError):
    pass


def home_of(address: str | None) -> str:
    """The hub's address when it is one on this computer; Refused otherwise. The window never opens anything else."""
    text = (address or DEFAULT).strip()
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        raise Refused("That is not an address.") from None
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS or parts.username or parts.password or parts.query or parts.fragment:
        raise Refused("KOMET's window opens the hub on this computer only, such as http://localhost:3090/hub/.")
    path = parts.path if parts.path.endswith("/") else parts.path + "/"
    return f"http://{parts.hostname}{':' + str(port) if port else ''}{path}"


def inside(home: str, address: str) -> bool:
    """Whether an address belongs in the window: the hub's own pages, and what the page itself makes (blob, data, about)."""
    target, own = urlsplit(address), urlsplit(home)
    if target.scheme in ("blob", "data", "about"):
        return True
    return (target.scheme, target.netloc) == (own.scheme, own.netloc) and target.path.startswith(own.path)


def from_hub(home: str, origin: str) -> bool:
    """Whether a request for the microphone comes from the hub's own address (scheme, host and port; an origin has no path)."""
    asking, own = urlsplit(origin), urlsplit(home)
    return bool(asking.netloc) and (asking.scheme, asking.netloc) == (own.scheme, own.netloc) and asking.path in ("", "/")


def free_name(folder: Path, name: str) -> str:
    """A file name in the folder that replaces nothing: report.pdf, then report (2).pdf, and so on."""
    name = Path(name).name.strip() or "download"
    stem, suffix = Path(name).stem, Path(name).suffix
    candidate, n = name, 1
    while (folder / candidate).exists():
        n += 1
        candidate = f"{stem} ({n}){suffix}"
    return candidate


def outputs_of(env=None) -> Path:
    """The folder a conversation's files are saved under: Outputs in the KOMET home (KOMET_HOME, by default ~/Komet)."""
    env = os.environ if env is None else env
    return Path(env.get("KOMET_HOME") or Path.home() / "Komet") / "Outputs"


def folder_to_show(outputs: Path, what: str, name: str | None) -> Path:
    """The folder a request means: KOMET's home, Outputs in it, or one conversation's folder in Outputs. Refused when it is
    not there, or when it is a link: only the home itself may be one, because the person chose where that is."""
    home = outputs.parent.resolve()
    parts = {"home": (), "outputs": (outputs.name,), "place": (outputs.name, name or "")}[what]
    folder = home.joinpath(*parts)
    if folder.resolve() != folder:
        raise Refused("That folder leads somewhere else, so KOMET did not open it.")
    if not folder.is_dir():
        raise Refused("The folder is not there." if what == "home" else "The folder is not there yet. It is made when you open or save a file.")
    return folder


def _plain(text, limit: int) -> bool:
    return isinstance(text, str) and 0 < len(text) <= limit and "\\" not in text and not any(ch < " " or ch == "\x7f" for ch in text)


def _folder(into) -> bool:
    """One plain folder name: no slash, no leading dot, nothing around it."""
    return _plain(into, 120) and "/" not in into and not into.startswith(".") and into == into.strip()


def wanted(home: str, address: str) -> dict | None:
    """What a download is for, when it is a file of a conversation or a project that the person asked to have saved in its folder:
    {"into": the folder's name, "path": the file's path in the conversation, "open": whether to start it}. None for
    any other download, which goes to the Downloads folder as before. For a document's PDF ("Save as PDF") the path is
    the PDF's: beside the document, under the name the hub gives it too (pdf_name in komet/hub/preview.py).

    The hub refuses such a download unless `into` is the name it made itself, so a download that succeeded carries
    a name of the hub's. The name and the path are still checked here: one plain name, and a path that stays inside."""
    target, own = urlsplit(address), urlsplit(home)
    if (target.scheme, target.netloc) != (own.scheme, own.netloc) or not target.path.startswith(own.path):
        return None
    parts = target.path[len(own.path):].split("/")
    # A project's own files are downloaded by the project's address: the hub checks `into` there in the same way.
    if len(parts) != 5 or parts[0] != "api" or parts[1] not in ("conversations", "projects") or not CONVERSATION.fullmatch(parts[2]) \
            or parts[3:] not in (["files", "content"], ["files", "pdf"]):
        return None
    query = parse_qs(target.query, keep_blank_values=True)
    if any(len(values) != 1 for values in query.values()):  # named twice: the hub checked one, this would read the other
        return None
    into, path = query.get("into", [None])[0], query.get("path", [None])[0]
    if not _folder(into) or not _plain(path, 400):
        return None
    if path.startswith("/") or any(part in ("", ".", "..") for part in path.split("/")):
        return None
    if parts[4] == "pdf":
        before, _, name = path.rpartition("/")
        stem, _, end = name.rpartition(".")
        if not stem.strip(".") or not end:
            return None
        path = f"{before}/{stem} ({end.lower()}).pdf" if before else f"{stem} ({end.lower()}).pdf"
    return {"into": into, "path": path, "open": query.get("open") == ["1"]}


def target_of(root: Path, into: str, path: str) -> Path:
    """Where a conversation's file goes under Outputs. Refused when a link on the way would lead out of the folder."""
    folder, target = root / into, root / into / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != root.resolve() / into or not target.parent.resolve().is_relative_to(folder.resolve()):
        raise Refused("That folder leads somewhere else; nothing was saved.")
    return target


def starts(name: str) -> bool:
    """Whether a file of this name is one Open starts a program for (by its ending; see STARTS)."""
    name = Path(name).name
    return "." in name.strip(".") and name.rsplit(".", 1)[-1].lower() in STARTS


def has_room(folder: Path, size: int) -> bool:
    """Whether the disk keeps ROOM free after a file of this size (a size the hub did not say counts as nothing)."""
    try:
        return shutil.disk_usage(folder).free - max(0, size) >= ROOM
    except OSError:
        return True  # the save itself says what is wrong


def _mark(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def read_saved(root: Path) -> dict:
    """What the window saved under Outputs before: {path under Outputs: the content's mark}. Anything unreadable is nothing."""
    try:
        data = json.loads((root / SAVED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if isinstance(key, str) and isinstance(value, str)} if isinstance(data, dict) else {}


def write_saved(root: Path, saved: dict) -> None:
    try:
        (root / SAVED).write_text(json.dumps(dict(list(saved.items())[-5000:])), encoding="utf-8")
    except OSError:
        pass  # without the list a later copy is kept beside the earlier one instead of replacing it: nothing is lost


def settle(staged: Path, target: Path, root: Path, saved: dict) -> tuple[Path, str]:
    """Put a finished download in its place and say how: "new"; "same" (the file there already is this one);
    "replaced" (the file there was an earlier copy the window saved and nobody changed); "beside" (the file there
    was changed by the person, or is not KOMET's: it stays, and this one gets a name of its own beside it).

    A copy beside goes by the same rules, so saving again never piles up copies: report (2).docx is used again
    while it is this file or KOMET's own unchanged copy, and only otherwise is there a report (3).docx."""
    mark, first, n = _mark(staged), target, 1
    while True:
        key = target.relative_to(root).as_posix()
        if not target.is_symlink() and not target.exists():
            how = "new" if target == first else "beside"
            break
        have = _mark(target) if target.is_file() and not target.is_symlink() else None  # a link is never written through
        if have == mark:
            how = "same"
            break
        if have is not None and saved.get(key) == have:
            how = "replaced" if target == first else "beside"
            break
        n += 1
        target = first.with_name(f"{first.stem} ({n}){first.suffix}")
    if how == "same":
        staged.unlink()
    else:
        os.replace(staged, target)
    saved.pop(key, None)
    saved[key] = mark
    return target, how


def asks(home: str, address: str) -> tuple[bool, str | None, str | None]:
    """(whether an address is one of the page's requests to the window, what is asked, and of which).
    Every address under `window/` is the window's and never leaves. Only these mean something: "open" or "show" with a
    well-formed token; "home" or "outputs"; "place" (show it) or "has" (say whether it is there) with a conversation's folder name."""
    target, own = urlsplit(address), urlsplit(home)
    if (target.scheme, target.netloc) != (own.scheme, own.netloc) or not target.path.startswith(own.path + "window/"):
        return False, None, None
    what, query = target.path[len(own.path) + len("window/"):], parse_qs(target.query, keep_blank_values=True)
    if what == "folder" and query in ({"of": ["home"]}, {"of": ["outputs"]}):
        return True, query["of"][0], None
    if what in ("folder", "has"):
        into = query["into"][0] if set(query) == {"into"} and len(query["into"]) == 1 else ""
        return (True, "place" if what == "folder" else "has", into) if _folder(into) and PLACED.fullmatch(into) else (True, None, None)
    token = query.get("saved", [""])
    if what not in ("open", "show") or len(token) != 1 or not TOKEN.fullmatch(token[0]):
        return True, None, None
    return True, what, token[0]


def waiting_page(line: str, detail: str = "") -> str:
    def plain(text: str) -> str:
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return WAITING.replace("__LINE__", plain(line)).replace("__DETAIL__", plain(detail))


def desktop_entry(python: str = "python3") -> str:
    """The menu entry `komet-hub.sh desktop` writes; its name is the window's app id, so the panel shows KOMET's icon."""
    return "\n".join([
        "[Desktop Entry]", "Type=Application", "Name=KOMET", "Comment=Your private assistant, on this computer",
        f'Exec={python} "{Path(__file__).resolve()}"', f"Icon={APP_ID}", "Terminal=false", "Categories=Utility;",
        f"StartupWMClass={APP_ID}", ""])


def available() -> bool:
    try:
        import PyQt6.QtWebEngineWidgets  # noqa: F401
    except ImportError:
        return False
    return True


def show(home: str, screenshot: str | None = None, *, starter=None, drive=None) -> int:
    """Show the window. `starter` (a path or folder is handed to it instead of to this computer's own program for it) and
    `drive` (called once with the window) are for looking at the window without a screen; KOMET itself gives neither."""
    from PyQt6.QtCore import QEvent, QObject, QProcess, QSettings, QStandardPaths, Qt, QTimer, QUrl
    from PyQt6.QtGui import QColor, QDesktopServices, QIcon, QKeySequence, QShortcut
    from PyQt6.QtNetwork import QLocalServer, QLocalSocket, QNetworkAccessManager, QNetworkRequest
    from PyQt6.QtWebEngineCore import (
        QWebEngineDownloadRequest,
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineScript,
        QWebEngineSettings,
        QWebEngineUrlRequestInterceptor,
    )
    from PyQt6.QtWebEngineWidgets import QWebEngineView
    from PyQt6.QtWidgets import QApplication, QMainWindow

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Komet")
    app.setOrganizationName("Komet")
    app.setDesktopFileName(APP_ID)
    if ICON.is_file():
        app.setWindowIcon(QIcon(str(ICON)))

    channel = f"komet-window-{os.getuid() if hasattr(os, 'getuid') else 'user'}"
    if not screenshot:
        knock = QLocalSocket()
        knock.connectToServer(channel)
        if knock.waitForConnected(300):  # a window is open already: it comes forward, this one leaves
            knock.write(b"show")
            knock.waitForBytesWritten(300)
            return 0
        QLocalServer.removeServer(channel)

    States = QWebEngineDownloadRequest.DownloadState
    ENDED = (States.DownloadCompleted, States.DownloadCancelled, States.DownloadInterrupted)

    class Page(QWebEnginePage):
        turned_away = 0.0  # when a link to one of the window's own addresses was last refused

        def acceptNavigationRequest(self, url, kind, main_frame):
            if asks(home, url.toString())[0]:  # the window's addresses are asked by request, never gone to: the page stays
                self.turned_away = time.monotonic()
                return False
            if inside(home, url.toString()):
                return True
            if url.scheme() in ("http", "https", "mailto"):
                QDesktopServices.openUrl(url)
            return False

        def createWindow(self, kind):  # a link that asks for a new window goes to the browser
            passing = QWebEnginePage(self.profile(), self)
            passing.urlChanged.connect(lambda url: (QDesktopServices.openUrl(url) if url.scheme() in ("http", "https") else None,
                                                    passing.deleteLater()))
            return passing

    class Door(QWebEngineUrlRequestInterceptor):
        """Stops every request to an address under `window/` before it leaves, and hands the page's requests to
        the window: only when the hub's own page made them, and only by POST (a link or a picture cannot)."""

        def __init__(self, parent, act):
            super().__init__(parent)
            self.act = act

        def interceptRequest(self, info):
            mine, what, token = asks(home, info.requestUrl().toString())
            if not mine:
                return
            info.block(True)
            if what and bytes(info.requestMethod()) == b"POST" and from_hub(home, info.initiator().toString()):
                QTimer.singleShot(0, lambda: self.act(what, token))

    class Touched(QObject):
        """When the person last clicked or pressed a key in KOMET. A page can make a request by itself, but not this."""
        at = -CLICKED

        def eventFilter(self, _thing, event):
            kind = QEvent.Type
            if event.spontaneous() and event.type() in (kind.MouseButtonPress, kind.MouseButtonRelease, kind.KeyPress, kind.TouchEnd):
                self.at = time.monotonic()
            return False

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("KOMET")
            self.kept = QSettings()
            self.profile = QWebEngineProfile("Komet", self)
            self.profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
            self.profile.downloadRequested.connect(self.download)
            self.outputs = outputs_of()
            self.saved: OrderedDict[str, Path] = OrderedDict()  # token -> a file this window saved in this run
            self.door = Door(self, self.asked)
            self.touched = Touched(self)
            app.installEventFilter(self.touched)
            self.profile.setUrlRequestInterceptor(self.door)
            self.page = Page(self.profile, self)
            self.page.setBackgroundColor(QColor("#171818"))
            self.page.settings().setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
            if hasattr(self.page, "permissionRequested"):
                self.page.permissionRequested.connect(self.permit)
            else:
                self.page.featurePermissionRequested.connect(self.permit_feature)
            self.view = QWebEngineView(self)
            self.view.setPage(self.page)
            self.setCentralWidget(self.view)
            self.view.loadFinished.connect(self.loaded)
            self.net = QNetworkAccessManager(self)
            self.waiting, self.started, self.starter, self.tries = False, False, None, 0
            self.probe = QTimer(self)
            self.probe.setInterval(2000)
            self.probe.timeout.connect(self.knock)
            geometry = self.kept.value("geometry")
            if geometry is not None:
                self.restoreGeometry(geometry)
            else:
                self.resize(1360, 860)
            zoom = self.kept.value("zoom")
            if zoom is not None:
                self.view.setZoomFactor(max(0.5, min(3.0, float(zoom))))
            for keys, step in (("Ctrl++", 0.1), ("Ctrl+=", 0.1), ("Ctrl+-", -0.1)):
                QShortcut(QKeySequence(keys), self, activated=lambda step=step: self.zoom(self.view.zoomFactor() + step))
            QShortcut(QKeySequence("Ctrl+0"), self, activated=lambda: self.zoom(1.0))
            QShortcut(QKeySequence("F5"), self, activated=lambda: self.view.load(QUrl(home)))
            QShortcut(QKeySequence("Ctrl+Q"), self, activated=self.close)
            self.view.load(QUrl(home))

        def zoom(self, factor):
            self.view.setZoomFactor(max(0.5, min(3.0, factor)))
            self.kept.setValue("zoom", self.view.zoomFactor())

        # the hub page may use the microphone; nothing else is asked for, and no other page is ever here to ask
        def permit(self, permission):
            from PyQt6.QtWebEngineCore import QWebEnginePermission
            wanted = permission.permissionType() == QWebEnginePermission.PermissionType.MediaAudioCapture
            permission.grant() if wanted and from_hub(home, permission.origin().toString()) else permission.deny()

        def permit_feature(self, origin, feature):
            wanted = feature == QWebEnginePage.Feature.MediaAudioCapture and from_hub(home, origin.toString())
            policy = QWebEnginePage.PermissionPolicy.PermissionGrantedByUser if wanted else QWebEnginePage.PermissionPolicy.PermissionDeniedByUser
            self.page.setFeaturePermission(origin, feature, policy)

        def tell(self, what: dict):
            """Tell the page what the window did. The words go as data inside an event, from the window's own script
            world; the page puts them on the screen as text."""
            detail = json.dumps(json.dumps(what))
            self.page.runJavaScript(f"document.dispatchEvent(new CustomEvent('komet-window',{{detail:{detail}}}))",
                                    QWebEngineScript.ScriptWorldId.ApplicationWorld.value)

        def remember(self, path: Path) -> str:
            token = secrets.token_urlsafe(24)
            self.saved[token] = path
            while len(self.saved) > REMEMBERED:
                self.saved.popitem(last=False)
            return token

        def start(self, path: Path) -> bool:
            """Hand a file or a folder to this computer's own program for it."""
            if starter is not None:
                return bool(starter(path))
            return QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

        def asked(self, what: str, token: str):
            """The page asks to open a file the window saved, or to show its folder. Anything but such a token is nothing.
            Or it asks for a folder: see folder_to_show."""
            if what in ("home", "outputs", "place", "has"):
                self.folder(what, token)
                return
            path = self.saved.get(token)
            if path is None:
                return
            if not path.is_file():
                self.tell({"failed": path.name, "why": f"It is no longer in {path.parent}.", "kind": "open"})
            elif what == "open" and starts(path.name):
                self.tell({"saved": path.name, "folder": str(path.parent), "token": token, "starts": True, "opened": bool(self.start(path)),
                           "asked": True})
            else:
                self.start(path.parent)

        def folder(self, what: str, name: str | None):
            try:
                folder = folder_to_show(self.outputs, "place" if what == "has" else what, name)
            except (OSError, Refused) as exc:
                why = str(exc) if isinstance(exc, Refused) else "KOMET could not look at that folder."
                self.tell({"showed": what, "name": name, "there": False, "why": why})
                return
            if what == "has":
                self.tell({"showed": what, "name": name, "there": True})
            elif time.monotonic() - self.touched.at < CLICKED:
                self.touched.at = -CLICKED  # one click, one folder
                self.tell({"showed": what, "why": "" if self.start(folder) else "This computer has no program set for folders."})

        def download(self, request):
            asked_for = wanted(home, request.url().toString())
            if asked_for is None:  # any other download: to the Downloads folder, replacing nothing
                folder = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation) or Path.home())
                folder.mkdir(parents=True, exist_ok=True)
                name = free_name(folder, request.downloadFileName())
                request.setDownloadDirectory(str(folder))
                request.setDownloadFileName(name)
                request.stateChanged.connect(lambda state: self.downloaded(state, folder / name))
                request.accept()
                self.tell({"fetching": name})
                return
            name = asked_for["path"].rsplit("/", 1)[-1]
            staging = self.outputs / INCOMING
            try:
                self.outputs.mkdir(parents=True, exist_ok=True, mode=0o700)  # the person's files: for their own user
                staging.mkdir(exist_ok=True, mode=0o700)
            except OSError:
                request.cancel()
                self.tell({"failed": name, "why": f"KOMET could not make the folder {self.outputs}."})
                return
            if not has_room(self.outputs, request.totalBytes()):
                request.cancel()
                self.tell({"failed": name, "why": "There is too little room left on the disk to save it."})
                return
            staged = staging / secrets.token_hex(16)
            request.setDownloadDirectory(str(staging))
            request.setDownloadFileName(staged.name)
            request.stateChanged.connect(lambda state: self.placed(state, staged, asked_for))
            request.accept()
            self.tell({"fetching": name})  # the page knows the window has it; the end is told when it is there

        def downloaded(self, state, path: Path):
            """A download to the Downloads folder ended. (A download the hub refused ends as interrupted, which Qt does not
            count as finished: the state is what says it is over.)"""
            if state not in ENDED:
                return
            if state != QWebEngineDownloadRequest.DownloadState.DownloadCompleted or not path.is_file():
                self.tell({"failed": path.name, "why": "The download did not finish."})
                return
            self.tell({"saved": path.name, "folder": str(path.parent), "token": self.remember(path), "starts": starts(path.name), "opened": False})

        def placed(self, state, staged: Path, asked_for: dict):
            """A file for the conversation's folder under Outputs has arrived, or has not. The folder is made only now:
            the hub gives a file only for the folder name it made itself, so a name it refused never becomes a folder."""
            if state not in ENDED:
                return
            name, opening = asked_for["path"].rsplit("/", 1)[-1], asked_for["open"]
            if state != QWebEngineDownloadRequest.DownloadState.DownloadCompleted or not staged.is_file():
                for left in staged.parent.glob(staged.name + "*"):  # what there is of it, under any name Qt gave it meanwhile
                    left.unlink(missing_ok=True)
                self.tell({"failed": name, "kind": "fetch", "why": "The hub did not give it; the list of files has been read again. Try once more."})
                return
            try:
                saved = read_saved(self.outputs)
                path, how = settle(staged, target_of(self.outputs, asked_for["into"], asked_for["path"]), self.outputs, saved)
                write_saved(self.outputs, saved)
            except (OSError, Refused) as exc:
                staged.unlink(missing_ok=True)
                why = str(exc) if isinstance(exc, Refused) else f"KOMET could not save it under {self.outputs}."
                self.tell({"failed": name, "why": why})
                return
            may = starts(path.name)
            opened = opening and may and self.start(path)
            if opening and not may:
                self.start(path.parent)  # not a kind KOMET starts: its folder is shown instead
            self.tell({"saved": path.name, "folder": str(path.parent), "token": self.remember(path), "starts": may, "opened": bool(opened),
                       "asked": opening, "how": how})

        def loaded(self, ok):
            if self.waiting:
                return
            if not ok and time.monotonic() - self.page.turned_away < 3:  # a refused link, not a hub that does not answer
                self.page.turned_away = 0.0
                return
            if ok:
                # the page then says where Open puts a file, and names the button by whether the file is one that is started
                self.tell({"window": True, "home": str(self.outputs.parent), "outputs": str(self.outputs), "sep": os.sep, "starts": list(STARTS)})
                if screenshot:
                    QTimer.singleShot(2500, self.picture)
                return
            self.wait("KOMET is not answering yet.")
            self.start_stack()

        def wait(self, line, detail=""):
            self.waiting = True
            self.page.setHtml(waiting_page(line, detail), QUrl("about:blank"))
            self.probe.start()

        def knock(self):
            self.tries += 1
            if screenshot and self.tries > 3:
                self.picture()
                return
            answer = self.net.get(QNetworkRequest(QUrl(home)))
            answer.finished.connect(lambda: self.answered(answer))

        def answered(self, answer):
            fine = answer.error() == answer.NetworkError.NoError
            answer.deleteLater()
            if fine and self.waiting:
                self.probe.stop()
                self.waiting = False
                self.view.load(QUrl(home))

        def start_stack(self):
            if self.started or screenshot or os.environ.get("KOMET_WINDOW_START") == "0" or not STARTER.is_file():
                return
            self.started = True
            self.wait("Starting KOMET. The first start after the computer was switched on takes a moment.")
            self.starter = QProcess(self)
            self.starter.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
            self.starter.finished.connect(self.stack_done)
            self.starter.start("bash", [str(STARTER), "up"])

        def stack_done(self, code, _status):
            if code != 0 and self.waiting:
                tail = bytes(self.starter.readAll()).decode("utf-8", "replace").strip().splitlines()[-6:]
                self.wait("KOMET did not start. The window keeps trying; this is what the start said:", "\n".join(tail))

        def picture(self):
            self.grab().save(screenshot)
            QApplication.quit()

        def closeEvent(self, event):
            self.kept.setValue("geometry", self.saveGeometry())
            super().closeEvent(event)

    window = Window()
    if not screenshot:
        door = QLocalServer(window)
        door.listen(channel)

        def forward():
            caller = door.nextPendingConnection()
            if caller is not None:
                caller.deleteLater()
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
            window.show()
            window.raise_()
            window.activateWindow()
        door.newConnection.connect(forward)
    window.show()
    if drive is not None:
        drive(window)
    return app.exec()


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--check"]:
        print("KOMET's window can be shown." if available() else "KOMET's window needs PyQt6 with WebEngine (python-pyqt6-webengine).")
        return 0 if available() else 1
    if args[:1] == ["--entry"]:
        sys.stdout.write(desktop_entry())
        return 0
    screenshot = None
    if args[:1] == ["--screenshot"]:
        if len(args) < 2:
            sys.stderr.write("komet_window: --screenshot <file>\n")
            return 2
        screenshot, args = args[1], args[2:]
    try:
        home = home_of(args[0] if args else os.environ.get("KOMET_HUB"))
    except Refused as exc:
        sys.stderr.write(f"komet_window: {exc}\n")
        return 2
    if not available():
        sys.stderr.write("komet_window: PyQt6 with WebEngine is not installed (python-pyqt6-webengine). Open " + home + " in a browser instead.\n")
        return 1
    return show(home, screenshot)


if __name__ == "__main__":
    sys.exit(main())
