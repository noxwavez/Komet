#!/usr/bin/env python3
"""A live feed of the agent's browser, for the one conversation that holds it.

`browserfeed.py <conversation folder>` is run by KOMET's gateway (komet/hub/engine.py) when a person looks at the
Browser tab. It opens a door of its own, prints {"port", "key"} and goes on by itself in the background. The gateway
comes in with the key within ARRIVE seconds; the door then closes, so a key is good for one visit and what is left of
it in a record is worth nothing. From then on the program sends what the browser shows as it changes, one record
after the other: two lengths (4 bytes each, big-endian), one line of JSON {"open", "url", "title"}, and a JPEG or
nothing. A page that stands still sends no pictures: that is right, not old. Every BEAT seconds something is said
anyway, so that silence means a broken line.

* Which tab: the one the agent is driving, looked up again every LOOK seconds. The browser lists the tab in front
  first, but a page that a link opened in a tab of its own comes to the front while the agent goes on in the old one
  (seen with the real browser). The agent's library gives each tab it drives its own size of page, so a tab that is as
  wide as its window has not been driven.
* How: the browser's own screencast, which sends a picture when the page changes. It sends none of a tab that is not
  in front; the agent can be driving such a tab, and then a picture is asked for a few times a second instead.
  Neither brings a tab to the front, changes its size or is noticed by the page.
* For whom: the holder rule of browsershot.py is asked again before every single picture leaves. When the browser
  goes to another conversation the pictures stop at once, and one not yet sent is thrown away.
* How long: the gateway says a byte now and then. When it leaves, or is silent for LEASE seconds, this ends.

The debugging port is spoken to on 127.0.0.1 only and nothing that comes from the gateway is passed on to it.
Standard library only.
"""
import base64
import hmac
import json
import os
import secrets
import select
import socket
import struct
import sys
import time

import browsershot
from browsershot import FOLDER, Nothing, Socket

WIDTH, QUALITY = 1280, 60  # of a picture: at most this wide, and a JPEG this good
ARRIVE, LEASE, BEAT, LOOK = 10.0, 15.0, 4.0, 0.25
EVERY = 1 / 15     # seconds between two pictures sent; the newest waits, those before it are dropped
ASKED = 0.15       # seconds between two pictures asked of a tab that is not in front
STUCK = 5.0        # a picture asked for that has not come by then is asked for again
MAX_PICTURE = 2 * 1024 * 1024
SLACK = 40         # a tab this much wider or narrower than its window has been given a size of its own


def driven(port: int, tabs: list[dict], known: set[str]) -> dict:
    """The tab the agent drives: of those that were given a size of their own, the one that was in front last."""
    if not tabs:
        raise Nothing("The browser has no page open.")
    if len(tabs) == 1:
        return tabs[0]
    for tab in tabs:
        if tab["id"] in known or sized(port, tab["id"]):
            known.add(tab["id"])
            return tab
    return tabs[0]


def sized(port: int, tab: str) -> bool:
    """Whether this tab was given another width than its window has."""
    page = None
    try:
        page = Socket(port, "/devtools/page/" + tab)
        wide = float((page.ask(1, "Page.getLayoutMetrics").get("cssLayoutViewport") or {})["clientWidth"])
        window = float((page.ask(2, "Browser.getWindowForTarget").get("bounds") or {})["width"])
        return abs(wide - window) > SLACK
    except (Nothing, OSError, KeyError, TypeError, ValueError):
        return False
    finally:
        if page is not None:
            page.close()


class Feed:
    def __init__(self, folder: str, line, *, where: str = browsershot.HOLDER):
        self.folder, self.line, self.where = folder, line, where
        self.port: int | None = None
        self.tab: dict | None = None      # the tab shown
        self.page: Socket | None = None   # the line to it
        self.known: set[str] = set()      # tabs seen to be the agent's
        self.hidden, self.number, self.asked = False, 1, 0.0  # not in front; the last question; when a picture was asked for
        self.waiting = 0                  # the question a picture is to answer, 0 for none; below 0 once the screencast sent one
        self.picture = b""                # the newest one not sent yet
        self.last = b""                   # the last one sent of this tab, so that the same is not sent again
        self.sent, self.looked, self.spoke = 0.0, 0.0, 0.0
        self.said: dict | None = None     # what was said last

    # --- the person's side ---

    def say(self, about: dict, picture: bytes = b"") -> None:
        text = json.dumps(about).encode()
        self.line.sendall(struct.pack(">II", len(text), len(picture)) + text + picture)
        self.said, self.spoke = about, time.monotonic()

    def about(self) -> dict:
        tab = self.tab or {}
        return {"open": True, **{key: "".join(ch for ch in str(tab.get(key, ""))[:2000] if ch >= " ") for key in ("url", "title")}}

    # --- the browser's side ---

    def mine(self) -> bool:
        return browsershot.holder(self.where)[0] == self.folder

    def leave(self) -> None:
        if self.page is not None:
            self.page.close()  # the screencast ends with the line it was asked for on
        self.page, self.tab, self.picture, self.last, self.waiting, self.hidden = None, None, b"", b"", 0, False

    def ask(self, method: str, params: dict | None = None) -> int:
        self.number += 1
        self.page.send(json.dumps({"id": self.number, "method": method, "params": params or {}}))
        return self.number

    def follow(self, tab: dict) -> None:
        """Show this tab from now on."""
        self.leave()
        self.page, self.tab = Socket(self.port, "/devtools/page/" + tab["id"]), tab
        self.ask("Page.startScreencast", {"format": "jpeg", "quality": QUALITY, "maxWidth": WIDTH, "maxHeight": WIDTH})

    def look(self) -> None:
        """Whose the browser is, and which tab the agent is on. Every LOOK seconds."""
        self.looked = time.monotonic()
        try:
            if not self.mine():
                raise Nothing("This conversation does not hold the browser.")
            if self.port is None:
                self.port, self.known = browsershot.port_of(), set()
            tab = driven(self.port, browsershot.tabs(self.port), self.known)
            if self.page is None or self.tab["id"] != tab["id"]:
                self.follow(tab)
            self.tab = tab
        except (Nothing, OSError):
            self.leave()
            self.port = None
            if self.said is None or self.said["open"]:
                self.say({"open": False})
            return
        if self.said is not None and self.said["open"] and not self.picture and self.said != self.about():
            if self.mine():
                self.say(self.about())  # the page has another name or address, and may look the same

    def hear(self) -> None:
        """One message of the browser's."""
        self.page.until = time.monotonic() + browsershot.SECONDS
        try:
            told = json.loads(self.page.message())
        except ValueError:
            return
        if not isinstance(told, dict):
            return
        params = told.get("params") if isinstance(told.get("params"), dict) else {}
        if told.get("method") == "Page.screencastFrame":
            # Answered at once, not when the picture is sent: the browser drops pictures while two are unanswered, and
            # the one it drops may be the last before the page stands still.
            self.ask("Page.screencastFrameAck", {"sessionId": params.get("sessionId")})
            self.keep(params.get("data"))
            self.waiting = -abs(self.waiting)
        elif told.get("method") == "Page.screencastVisibilityChanged":
            self.hidden = params.get("visible") is False
        elif self.waiting and told.get("id") == abs(self.waiting):
            # Taking a picture of a tab that is not in front makes the screencast send one too, smaller and before the
            # answer. That one is shown; the answer's own only if none came.
            came, self.waiting = self.waiting < 0, 0
            if not came:
                self.keep((told.get("result") or {}).get("data"))

    def keep(self, data) -> None:
        try:
            raw = base64.b64decode(data, validate=True) if isinstance(data, str) else b""
        except ValueError:
            return
        if raw.startswith(b"\xff\xd8\xff") and len(raw) <= MAX_PICTURE:
            self.picture = raw if raw != self.last else b""

    def shoot(self) -> None:
        """Ask for a picture of a tab that is not in front."""
        self.asked = time.monotonic()
        self.waiting = self.ask("Page.captureScreenshot", {"format": "jpeg", "quality": QUALITY})

    def run(self) -> None:
        """Until the gateway leaves or falls silent. Raises OSError when its line breaks."""
        heard = time.monotonic()
        while True:
            now = time.monotonic()
            if now - heard > LEASE:
                return
            if now - self.looked >= LOOK:
                self.look()
            try:
                if self.page is not None and self.hidden and now - self.asked >= (STUCK if self.waiting else ASKED):
                    self.shoot()
            except (Nothing, OSError):
                self.leave()
            if self.picture and now - self.sent >= EVERY:
                picture, self.picture = self.picture, b""
                if self.mine():
                    self.say(self.about(), picture)
                    self.sent, self.last = now, picture
                else:
                    self.look()  # the browser has gone to another conversation: said now, and this picture never leaves
            elif self.said is not None and now - self.spoke >= BEAT:
                self.say(self.said)
            ready, _, _ = select.select([self.line] + ([self.page.sock] if self.page is not None else []), [], [], 0.03 if self.picture else 0.1)
            if self.line in ready:
                if not self.line.recv(256):
                    return
                heard = time.monotonic()
            if self.page is not None and self.page.sock in ready:
                try:
                    self.hear()
                except (Nothing, OSError):
                    self.leave()


def visitor(door, key: str, until: float):
    """The gateway's line: the first that comes in with the key. Anyone else is turned away, and the door stays open."""
    while (left := until - time.monotonic()) > 0:
        door.settimeout(left)
        line, _ = door.accept()
        try:
            line.settimeout(min(2.0, max(0.1, left)))
            given = b""
            while len(given) < len(key):
                part = line.recv(len(key) - len(given))
                if not part:
                    break
                given += part
            if hmac.compare_digest(given, key.encode()):
                line.settimeout(LEASE)
                return line
        except OSError:
            pass
        line.close()
    raise TimeoutError


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not FOLDER.fullmatch(argv[1]):
        print("usage: browserfeed.py <conversation folder>")
        return 3
    door = socket.create_server(("", 0), backlog=4)  # the engine's own network: no port of the engine is published
    key = secrets.token_hex(16)
    if os.fork():
        print(json.dumps({"port": door.getsockname()[1], "key": key}))
        return 0
    os.setsid()
    nowhere = os.open(os.devnull, os.O_RDWR)
    for number in (0, 1, 2):
        os.dup2(nowhere, number)
    try:
        line = visitor(door, key, time.monotonic() + ARRIVE)
        door.close()
        feed = Feed(os.path.normpath(argv[1]), line)
        try:
            feed.run()
        finally:
            feed.leave()
            line.close()
    except OSError:
        pass  # nobody came, or the line broke: nothing is left to do
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
