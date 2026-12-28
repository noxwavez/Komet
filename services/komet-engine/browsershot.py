#!/usr/bin/env python3
"""KOMET's own hand on the agent's browser: who holds it. What it shows is browserfeed.py's, which asks here whose it is.

The engine has ONE browser for all conversations (its library shares it on purpose). Left alone, a second
conversation would drive the first one's tab and could read its pages and cookies. So the browser is held by one
conversation at a time:

* `take(folder)` is called by KOMET's guard (guard.py) before every browser step. The conversation that holds the
  browser goes on. Another one is refused while the holder used it within the last HOLD seconds; after that it takes
  the browser over, and the browser is cleared first: every tab but one closed, that one emptied, cookies and what
  pages stored removed. A conversation never finds another's pages or sign-ins.
* `browsershot.py --rest <conversation folder>` is run by the gateway when a turn has ended: the conversation stays the
  holder (its tabs and sign-ins wait for its next turn) but no longer keeps anyone else out.

The browser is asked over its own debugging port, which listens inside this container only. Standard library only;
this speaks to 127.0.0.1 and never through a proxy.
"""
import base64
import fcntl
import json
import os
import re
import shutil
import socket
import struct
import sys
import time
import urllib.parse
import urllib.request

PROFILE = "/tmp/komet-browser/profile"  # noqa: S108  the one browser's own folder, named to it by the gateway (komet/hub/agent.py)
HOLDER = "/tmp/komet-browser/holder"    # noqa: S108  which conversation's folder holds the browser, and since when
FOLDER = re.compile(r"/workspace/[A-Za-z0-9/_-]{1,300}")
HOLD = 90.0  # seconds after its last browser step during which the holder is not pushed aside (its turn may be thinking)
BUSY = "Another conversation is using KOMET's browser right now. Try again in a minute or two, or go on without the browser."
UNCLEAR = "KOMET could not clear its browser for this conversation, so the step was not run. Go on without the browser."
SECONDS, MAX_MESSAGE = 6.0, 24 * 1024 * 1024
TRIES, PAUSE = 12, 0.15  # how often, and how far apart, a cleared tab is asked to forget where it has been
OWN = ("chrome://", "chrome-extension://", "devtools://", "chrome-untrusted://")  # the browser's own pages, never the tab in front


class Nothing(Exception):
    """The browser cannot be had; the text says why."""


def port_of(profile: str = PROFILE, proc: str = "/proc") -> int:
    """The debugging port of the browser started with this profile folder."""
    wanted = "--user-data-dir=" + profile
    for name in os.listdir(proc):
        if not name.isdigit():
            continue
        try:
            with open(f"{proc}/{name}/cmdline", "rb") as file:
                words = file.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if wanted not in words or any(word.startswith("--type=") for word in words):
            continue
        for word in words:
            if word.startswith("--remote-debugging-port="):
                number = word.partition("=")[2]
                if number.isdigit() and 0 < int(number) < 65536:
                    return int(number)
    raise Nothing("No browser is open in this conversation.")


def told(port: int, what: str):
    """What the browser says about itself at /json/<what>."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/json/{what}", timeout=SECONDS) as answer:
            return json.loads(answer.read(2 * 1024 * 1024))
    except (OSError, ValueError):
        raise Nothing("The browser did not answer.") from None


def tabs(port: int) -> list[dict]:
    """The pages the browser has open that are not its own, the one in front first."""
    found = told(port, "list")
    return [tab for tab in found if isinstance(tab, dict) and tab.get("type") == "page" and isinstance(tab.get("id"), str)
            and re.fullmatch(r"[0-9A-Fa-f-]{8,64}", tab["id"]) and not str(tab.get("url", "")).startswith(OWN)] if isinstance(found, list) else []


class Socket:
    """Just enough of a WebSocket client to ask the browser something and read what it says."""

    def __init__(self, port: int, path: str):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=SECONDS)
        self.until = time.monotonic() + SECONDS
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self._some(1)
            if len(head) > 8192:
                raise Nothing("The browser did not answer.")
        if not head.startswith(b"HTTP/1.1 101"):
            raise Nothing("The browser did not answer.")

    def _some(self, count: int) -> bytes:
        if time.monotonic() > self.until:
            raise Nothing("The browser took too long.")
        data = self.sock.recv(count)
        if not data:
            raise Nothing("The browser closed the connection.")
        return data

    def _exactly(self, count: int) -> bytes:
        data = bytearray()
        while len(data) < count:
            data += self._some(min(65536, count - len(data)))
        return bytes(data)

    def send(self, text: str, opcode: int = 1) -> None:
        data, mask = text.encode(), os.urandom(4)
        size = len(data)
        head = bytes([0x80 | opcode]) + (bytes([0x80 | size]) if size < 126 else bytes([0x80 | 126]) + struct.pack(">H", size)
                                         if size < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", size))
        self.sock.sendall(head + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(data)))

    def message(self) -> str:
        """The next whole text message; pings are answered, and a close ends it."""
        whole = bytearray()
        while True:
            first, second = self._exactly(2)
            opcode, size = first & 0x0F, second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._exactly(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._exactly(8))[0]
            if size + len(whole) > MAX_MESSAGE:
                raise Nothing("The browser's answer was too large.")
            data = self._exactly(size) if size else b""
            if opcode == 8:
                raise Nothing("The browser closed the connection.")
            if opcode == 9:
                self.send(data.decode("utf-8", "replace"), 10)
                continue
            if opcode in (0, 1):
                whole += data
                if first & 0x80:
                    return whole.decode("utf-8", "replace")

    def ask(self, number: int, method: str, params: dict | None = None) -> dict:
        self.send(json.dumps({"id": number, "method": method, "params": params or {}}))
        while True:
            try:
                answer = json.loads(self.message())
            except ValueError:
                continue
            if isinstance(answer, dict) and answer.get("id") == number:
                if not isinstance(answer.get("result"), dict):
                    raise Nothing("The browser refused what it was asked.")
                return answer["result"]

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def clear(port: int) -> None:
    """The browser as nobody left it: one empty tab, no cookies, nothing pages stored. Nothing() when that cannot be had."""
    path = urllib.parse.urlsplit(str((told(port, "version") or {}).get("webSocketDebuggerUrl", ""))).path
    if not path.startswith("/devtools/browser/"):
        raise Nothing("The browser did not answer.")
    open_tabs = tabs(port)
    whole = Socket(port, path)
    try:
        for number, tab in enumerate(open_tabs[1:], start=10):  # every tab but the one in front
            whole.ask(number, "Target.closeTarget", {"targetId": tab["id"]})
        whole.ask(2, "Storage.clearCookies")
    finally:
        whole.close()
    for tab in open_tabs[:1]:
        page = Socket(port, "/devtools/page/" + tab["id"])
        try:
            page.ask(1, "Page.navigate", {"url": "about:blank"})
            for number in range(20, 20 + TRIES):  # the browser refuses to forget where the tab has been until the empty page is in
                try:
                    page.ask(number, "Page.resetNavigationHistory")
                    been = page.ask(number + TRIES, "Page.getNavigationHistory").get("entries")
                    if isinstance(been, list) and [entry.get("url") for entry in been if isinstance(entry, dict)] == ["about:blank"]:
                        break
                except Nothing:
                    pass
                time.sleep(PAUSE)
                page.until = time.monotonic() + SECONDS
            else:
                raise Nothing("The browser kept where the tab had been.")
            page.ask(3, "Storage.clearDataForOrigin", {"origin": "*", "storageTypes": "all"})
            page.ask(4, "Network.clearBrowserCache")
        finally:
            page.close()


def holder(where: str = HOLDER) -> tuple[str, float]:
    """The folder of the conversation that holds the browser and when it last used it; ("", 0.0) when nobody does."""
    try:
        with open(where, encoding="utf-8") as file:
            said = json.load(file)
        return str(said["folder"]), float(said["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return "", 0.0


def hold(folder: str, now: float, where: str = HOLDER) -> None:
    os.makedirs(os.path.dirname(where), mode=0o700, exist_ok=True)
    part = f"{where}.{os.getpid()}.part"
    with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump({"folder": folder, "at": now}, file)
    os.replace(part, where)


def take(folder: str, *, now: float | None = None, where: str = HOLDER, profile: str = PROFILE, proc: str = "/proc", wipe=clear) -> str | None:
    """Before a browser step of the conversation in `folder`: None when the step may run, else the sentence that refuses it.

    The holder goes on. Anyone else waits while the holder is at work, then takes over a cleared browser; when the
    browser cannot be cleared the step is refused, because a browser that still holds another conversation's pages
    must not be handed on."""
    now = time.time() if now is None else now
    os.makedirs(os.path.dirname(where), mode=0o700, exist_ok=True)
    with open(where + ".lock", "a", encoding="utf-8") as lock:  # two conversations asking at once are answered one after the other
        fcntl.flock(lock, fcntl.LOCK_EX)
        held, since = holder(where)
        if held != folder:
            if held and 0 <= now - since < HOLD:
                return BUSY
            try:
                port = port_of(profile, proc)
            except Nothing:  # no browser is running: what a browser left on disk goes, and the next one starts empty
                shutil.rmtree(profile, ignore_errors=True)
                if os.path.lexists(profile):
                    return UNCLEAR
            else:
                try:
                    wipe(port)
                except (Nothing, OSError):
                    return UNCLEAR
        hold(folder, now, where)
    return None


def rest(folder: str, where: str = HOLDER) -> bool:
    """The turn of the conversation in `folder` has ended: it still holds the browser, and anyone may take it over."""
    os.makedirs(os.path.dirname(where), mode=0o700, exist_ok=True)
    with open(where + ".lock", "a", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if holder(where)[0] != folder:
            return False
        hold(folder, 0.0, where)
    return True


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[1] == "--rest" and FOLDER.fullmatch(argv[2]):
        try:
            rest(os.path.normpath(argv[2]), HOLDER)
        except OSError:
            return 3
        return 0
    print("usage: browsershot.py --rest <conversation folder>")
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
