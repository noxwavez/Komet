"""The live feed of the engine's one browser: KOMET's program in the engine that sends it (services/komet-engine/
browserfeed.py), the way through the gateway (komet/hub/engine.py, feed.py, app.py), and what the page does with it."""
import asyncio
import base64
import json
import re
import socket
import struct
import sys
import threading
import time

import pytest
from test_hub_browser_live import REPO, A, B, cheap_hash, folder_of, load, run, start  # noqa: F401  cheap_hash is a fixture
from test_hub_gateway import BROWSER, Hub

shot = load("browsershot", "browsershot.py")
sys.modules["browsershot"] = shot  # as in the image, where it lies beside the feed
feed = load("komet_browserfeed", "browserfeed.py")
del sys.modules["browsershot"]  # the guard's own tests put another in its place
STATIC = REPO / "services" / "komet-core" / "komet" / "hub" / "static"
KEY = "0a" * 16


def jpeg(text):
    return b"\xff\xd8\xff\xe0" + text.encode()


# --- the program in the engine ---

class Page:
    """The line to one tab: what the browser says is put in with `tells`."""

    def __init__(self, port, path):
        self.tab, self.asked, self.closed, self.until = path.rsplit("/", 1)[-1], [], False, 0.0
        self.sock, self.far = socket.socketpair()
        self.queue = []

    def send(self, text):
        self.asked.append(json.loads(text))

    def tells(self, method, **params):
        self.queue.append(json.dumps({"method": method, "params": params}))
        self.far.send(b"x")

    def frame(self, raw):
        self.tells("Page.screencastFrame", sessionId=7, data=base64.b64encode(raw).decode())

    def message(self):
        self.sock.recv(1)
        return self.queue.pop(0)

    def close(self):
        self.closed = True


class Watch:
    """A feed that runs in a thread, and the gateway's end of its line."""

    def __init__(self, tmp_path, monkeypatch):
        self.where, self.pages, self.listed = str(tmp_path / "holder"), [], [{"id": "T1", "url": "https://a.example/", "title": "A"}]
        monkeypatch.setattr(feed, "Socket", self.page)
        monkeypatch.setattr(feed.browsershot, "port_of", self.port)
        monkeypatch.setattr(feed.browsershot, "tabs", lambda port: list(self.listed))
        monkeypatch.setattr(feed, "sized", lambda port, tab: tab.startswith("T"))
        monkeypatch.setattr(feed, "LOOK", 0.02)
        self.line, self.far = socket.socketpair()
        self.far.settimeout(3)
        self.open = True
        shot.hold(A, time.time(), self.where)
        self.feed = feed.Feed(A, self.line, where=self.where)
        self.thread = threading.Thread(target=self.go, daemon=True)

    def go(self):
        try:
            self.feed.run()
        except OSError:
            pass
        finally:
            self.feed.leave()
            self.line.close()

    def port(self):
        if not self.open:
            raise feed.Nothing("No browser is open.")
        return 40151

    def page(self, port, path):
        self.pages.append(Page(port, path))
        return self.pages[-1]

    def begin(self):
        self.thread.start()
        self.until(lambda: self.pages or not self.open)
        return self

    def until(self, true):
        end = time.monotonic() + 3
        while not true():
            assert time.monotonic() < end, "it did not come to that"
            time.sleep(0.005)

    def some(self, count):
        out = b""
        while len(out) < count:
            part = self.far.recv(count - len(out))
            if not part:
                raise EOFError
            out += part
        return out

    def record(self):
        words, size = struct.unpack(">II", self.some(8))
        return json.loads(self.some(words)), self.some(size)

    def rest(self, seconds=0.3):
        """Everything that still comes within this time."""
        self.far.settimeout(seconds)
        out = []
        try:
            while True:
                out.append(self.record())
        except (TimeoutError, EOFError):
            return out
        finally:
            self.far.settimeout(3)


@pytest.fixture
def watch(tmp_path, monkeypatch):
    made = Watch(tmp_path, monkeypatch)
    yield made
    made.far.close()
    if made.thread.ident:
        made.thread.join(3)
        assert not made.thread.is_alive()  # it ends when the gateway has left


def test_a_picture_is_sent_when_the_page_changes_and_every_one_is_answered(watch):
    page = watch.begin().pages[0]
    assert page.asked[0]["method"] == "Page.startScreencast"
    page.frame(jpeg("one"))
    assert watch.record() == ({"open": True, "url": "https://a.example/", "title": "A"}, jpeg("one"))
    assert page.asked[1]["method"] == "Page.screencastFrameAck" and page.asked[1]["params"] == {"sessionId": 7}
    page.frame(jpeg("one"))
    assert watch.rest() == []  # the same picture again is no change
    # nothing is ever asked that could move the page, bring a tab to the front or change its size
    assert {asked["method"] for asked in page.asked} == {"Page.startScreencast", "Page.screencastFrameAck"}


def test_of_a_burst_the_last_picture_always_arrives(watch):
    page = watch.begin().pages[0]
    for number in range(40):
        page.frame(jpeg(str(number)))
    got = [picture for _, picture in watch.rest()]
    assert got[-1] == jpeg("39") and len(got) < 40


def test_when_the_browser_goes_to_another_conversation_in_mid_stream_not_one_more_picture_leaves(watch, monkeypatch):
    monkeypatch.setattr(feed, "LOOK", 60.0)  # even between two looks at whose it is
    page = watch.begin().pages[0]
    page.frame(jpeg("mine"))
    assert watch.record()[1] == jpeg("mine")
    shot.hold(B, time.time(), watch.where)
    page.frame(jpeg("another account's page"))
    assert watch.rest() == [({"open": False}, b"")]
    assert page.closed and len(watch.pages) == 1  # and the tab is let go of


def test_the_feed_comes_back_by_itself_when_the_conversation_has_the_browser_again(watch):
    shot.hold(B, time.time(), watch.where)
    watch.thread.start()
    assert watch.record() == ({"open": False}, b"")
    assert watch.pages == []  # another's tab is not even spoken to
    shot.hold(A, time.time(), watch.where)
    watch.until(lambda: watch.pages)
    watch.pages[0].frame(jpeg("back"))
    assert watch.record()[1] == jpeg("back")


def test_without_a_browser_it_says_so_once_and_shows_the_browser_when_it_opens(watch):
    watch.open = False
    watch.begin()
    assert watch.record() == ({"open": False}, b"") and watch.rest(0.2) == []
    watch.open = True
    watch.until(lambda: watch.pages)
    watch.pages[0].frame(jpeg("open"))
    assert watch.record()[0]["open"] is True


def test_it_follows_the_agent_to_another_tab_and_lets_go_of_the_old_one(watch):
    first = watch.begin().pages[0]
    watch.listed.insert(0, {"id": "T2", "url": "https://b.example/", "title": "B"})
    watch.until(lambda: len(watch.pages) == 2)
    assert first.closed and watch.pages[1].tab == "T2"
    watch.pages[1].frame(jpeg("two"))
    said, picture = watch.record()
    assert said["url"] == "https://b.example/" and picture == jpeg("two")


def test_a_tab_that_a_link_opened_in_front_is_not_taken_for_the_agents(monkeypatch):
    asked = []
    monkeypatch.setattr(feed, "sized", lambda port, tab: asked.append(tab) or tab == "OLD")
    front, old = {"id": "NEW"}, {"id": "OLD"}
    known = set()
    assert feed.driven(1, [front, old], known) is old and known == {"OLD"}
    assert feed.driven(1, [old, front], known) is old and asked == ["NEW", "OLD"]  # known ones are not measured again
    assert feed.driven(1, [front], known) is front  # the only one there is
    assert feed.driven(1, [front, {"id": "OTHER"}], known) is front  # none was given a size: the one in front
    with pytest.raises(feed.Nothing):
        feed.driven(1, [], known)


def test_of_a_tab_that_is_not_in_front_a_picture_is_asked_for_and_shown_once(watch):
    page = watch.begin().pages[0]
    page.tells("Page.screencastVisibilityChanged", visible=False)

    def shots():
        return [asked["id"] for asked in page.asked if asked["method"] == "Page.captureScreenshot"]

    def answer(raw):
        page.queue.append(json.dumps({"id": shots()[-1], "result": {"data": base64.b64encode(raw).decode()}}))
        page.far.send(b"x")

    watch.until(shots)
    page.frame(jpeg("small"))  # the browser sends both; the first is enough
    answer(jpeg("large"))
    watch.until(lambda: len(shots()) == 2)
    answer(jpeg("only the answer"))
    assert [picture for _, picture in watch.rest()] == [jpeg("small"), jpeg("only the answer")]


@pytest.mark.parametrize("raw", [b"\x89PNG not a jpeg", b"<html>", b"", b"\xff\xd8\xff" + b"x" * (2 * 1024 * 1024)])
def test_what_is_no_jpeg_or_too_large_is_never_sent(watch, raw):
    page = watch.begin().pages[0]
    page.frame(raw)
    page.tells("Page.screencastFrame", sessionId=1, data="not base64!")
    page.tells("Page.screencastFrame", sessionId=1, data={"odd": 1})
    page.queue.append("not json")
    page.far.send(b"x")
    page.frame(jpeg("good"))
    assert [picture for _, picture in watch.rest()] == [jpeg("good")]


def test_it_ends_by_itself_when_the_gateway_falls_silent_and_not_while_it_is_heard(watch, monkeypatch):
    monkeypatch.setattr(feed, "LEASE", 0.4)
    watch.begin()
    for _ in range(8):
        watch.far.send(b".")
        time.sleep(0.1)
    assert watch.thread.is_alive()
    watch.thread.join(2)
    assert not watch.thread.is_alive() and watch.pages[0].closed


def test_a_still_page_sends_a_sign_of_life_and_no_picture(watch, monkeypatch):
    monkeypatch.setattr(feed, "BEAT", 0.1)
    watch.begin().pages[0].frame(jpeg("still"))
    first, *others = watch.rest(0.5)
    assert first[1] == jpeg("still") and others and all(said["open"] and picture == b"" for said, picture in others[:5])


def test_the_door_opens_to_the_key_alone_and_closes_when_nobody_comes():
    door = socket.create_server(("127.0.0.1", 0))
    wrong, right = socket.create_connection(door.getsockname()), socket.create_connection(door.getsockname())
    wrong.sendall(b"f" * 32)
    right.sendall(KEY.encode())
    line = feed.visitor(door, KEY, time.monotonic() + 3)
    assert line.getpeername() == right.getsockname()
    assert wrong.recv(1) == b""  # turned away without a word
    with pytest.raises(OSError):
        feed.visitor(door, KEY, time.monotonic() + 0.1)
    for each in (door, wrong, right, line):
        each.close()


@pytest.mark.parametrize("argv", [["browserfeed.py"], ["browserfeed.py", "/etc"], ["browserfeed.py", A + "; id"], ["browserfeed.py", A, "more"]])
def test_the_program_takes_only_a_conversation_folder(argv, capsys):
    assert feed.main(argv) == 3 and "usage" in capsys.readouterr().out


def test_the_program_is_in_the_image_uses_the_standard_library_alone_and_reaches_only_this_containers_browser():
    dockerfile = (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chown=root:root --chmod=0555 services/komet-engine/browserfeed.py /opt/komet/browserfeed.py" in dockerfile
    source = (REPO / "services" / "komet-engine" / "browserfeed.py").read_text(encoding="utf-8")
    imported = set(re.findall(r"^(?:import|from) (\w+)", source, re.M))
    assert imported - {"browsershot"} <= set(sys.stdlib_module_names)
    assert "Input." not in source and "Page.bringToFront" not in source and "Runtime." not in source and "Page.navigate" not in source


# --- the way through the gateway ---

def told(about, picture=b""):
    words = json.dumps(about).encode()
    return struct.pack(">II", len(words), len(picture)) + words + picture


def records(raw):
    out = []
    while raw:
        words, size = struct.unpack(">II", raw[:8])
        out.append((json.loads(raw[8:8 + words]), raw[8 + words:8 + words + size]))
        raw = raw[8 + words + size:]
    return out


class Door:
    """The engine's end of the line: what it sends, and what it was told."""

    def __init__(self, *sent, ends=True):
        self.sent, self.ends, self.came, self.heard, self.closed = sent, ends, [], b"", False

    async def __call__(self, host, port):
        self.came.append((host, port))
        self.reader = asyncio.StreamReader()
        for part in self.sent:
            self.reader.feed_data(part)
        if self.ends:
            self.reader.feed_eof()
        return self.reader, self

    def write(self, data):
        self.heard += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


OPEN = {"open": True, "url": "https://example.org/", "title": "Example"}


@pytest.fixture
def made(tmp_path):
    hubs = []

    def make(door=None, browser=True):
        hubs.append(Hub(tmp_path / str(len(hubs)), browser=browser, door=door))
        hubs[-1].engine.feed_says = json.dumps({"port": 45678, "key": KEY})
        return hubs[-1]

    yield make
    for hub in hubs:
        hub.accounts.close()
        hub.conversations.close()


def feeds_asked(hub):
    return [body["command"] for _, path, body in hub.engine.calls if path == "/api/bash/execute_bash_command" and "browserfeed.py" in body["command"]]


def test_the_owner_gets_the_feed_and_nobody_else_does(made):
    door = Door(told(OPEN, jpeg("one")))
    hub = made(door)

    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest, hub.client() as nobody:
            conversation = await start(owner)
            address = f"/hub/api/conversations/{conversation}/browser"
            assert (await guest.get(address)).status_code == 404 and (await nobody.get(address)).status_code == 401
            assert door.came == [] and feeds_asked(hub) == []  # not theirs: the engine is not even asked
            answer = await owner.get(address)
            assert answer.status_code == 200 and records(answer.content) == [(OPEN, jpeg("one"))]
            assert answer.headers["content-type"] == "application/octet-stream" and answer.headers["x-content-type-options"] == "nosniff"
            assert answer.headers["cache-control"] == "no-store"
            assert feeds_asked(hub)[0].startswith(f"python3 /opt/komet/browserfeed.py {folder_of(hub, conversation)}")
            assert door.came == [("komet-engine", 45678)] and door.heard.startswith(KEY.encode()) and door.closed
            assert KEY not in answer.text and "45678" not in str(answer.headers)

    run(scenario())


def test_where_the_browser_is_off_there_is_no_feed_and_the_engine_is_not_asked(made):
    hub = made(Door(), browser=False)

    async def scenario():
        async with hub.signed() as owner:
            assert (await owner.get(f"/hub/api/conversations/{await start(owner)}/browser")).status_code == 404
            assert feeds_asked(hub) == []

    run(scenario())


@pytest.mark.parametrize("sent", [
    told(OPEN, jpeg("x" * (2 * 1024 * 1024))), told({**OPEN, "title": "x" * 40000}), told(OPEN, b"\x89PNG"), told(OPEN, b"<script>"), told(["odd"]),
    b"\0\0\0\2\0\0\0\0{x", b"\xff" * 64, b"\0\0",
])
def test_what_is_too_large_or_no_picture_ends_the_feed_and_is_not_passed_on(made, sent):
    door = Door(told(OPEN, jpeg("good")), sent)
    hub = made(door)

    async def scenario():
        async with hub.signed() as owner:
            answer = await owner.get(f"/hub/api/conversations/{await start(owner)}/browser")
            assert records(answer.content) in ([], [(OPEN, jpeg("good"))])  # whole records of what was good, and nothing after
            assert door.closed

    run(scenario())


@pytest.mark.parametrize("says", [
    "", "[]", "{}", '{"port": 0, "key": "' + KEY + '"}', '{"port": true, "key": "' + KEY + '"}', '{"port": 80, "key": "short"}',
])
def test_an_engine_that_names_no_door_gives_an_empty_feed_and_nothing_is_called(made, says):
    door = Door()
    hub = made(door)
    hub.engine.feed_says = says

    async def scenario():
        async with hub.signed() as owner:
            assert (await owner.get(f"/hub/api/conversations/{await start(owner)}/browser")).content == b"" and door.came == []

    run(scenario())


def test_a_picture_that_came_with_a_browser_that_is_not_this_conversations_is_dropped(made):
    hub = made(Door(told({"open": False, "url": "https://another.example/"}, jpeg("another's"))))

    async def scenario():
        async with hub.signed() as owner:
            answer = await owner.get(f"/hub/api/conversations/{await start(owner)}/browser")
            assert records(answer.content) == [({"open": False, "url": "", "title": ""}, b"")]

    run(scenario())


def test_signing_out_ends_a_feed_that_is_running(made, monkeypatch):
    from komet.hub import app
    from komet.hub import feed as gateway
    monkeypatch.setattr(app, "FEED_CHECK", 0.0)
    monkeypatch.setattr(gateway, "WAKE", 0.02)
    door = Door(told(OPEN, jpeg("one")), ends=False)
    hub = made(door)

    async def scenario():
        async with hub.signed() as owner:
            conversation = await start(owner)
            running = asyncio.create_task(owner.get(f"/hub/api/conversations/{conversation}/browser"))
            await asyncio.sleep(0.3)
            assert not running.done()  # it goes on for as long as it may
            await owner.post("/hub/api/logout", json={}, headers=BROWSER)
            door.reader.feed_data(told(OPEN, jpeg("after")))
            answer = await asyncio.wait_for(running, 3)
            assert [picture for _, picture in records(answer.content)] == [jpeg("one")] and door.closed

    run(scenario())


def test_only_so_many_watch_at_once_and_a_place_is_given_back(made, monkeypatch):
    from komet.hub import feed as gateway
    monkeypatch.setattr(gateway, "PER_CONVERSATION", 1)
    door = Door(ends=False)
    hub = made(door)

    async def scenario():
        async with hub.signed() as owner:
            address = f"/hub/api/conversations/{await start(owner)}/browser"
            first = asyncio.create_task(owner.get(address))
            await asyncio.sleep(0.2)
            assert (await owner.get(address)).status_code == 429
            door.reader.feed_eof()
            assert (await asyncio.wait_for(first, 3)).status_code == 200
            door.ends = True
            assert (await owner.get(address)).status_code == 200

    run(scenario())
    feeds = gateway.Feeds()
    assert all(feeds.take(f"c{number}") for number in range(gateway.AT_ONCE)) and not feeds.take("one more")
    feeds.give_back("c0")
    assert feeds.take("one more")


def test_a_reader_that_is_slow_gets_the_newest_picture_and_not_those_it_missed():
    from komet.hub.feed import newest

    async def scenario():
        async def source():
            for number in range(50):
                yield OPEN, jpeg(str(number))
                await asyncio.sleep(0)
            yield {**OPEN, "title": "Later"}, b""  # words alone do not push out the picture that waits

        async def always():
            return True

        out = []
        async for one in newest(source(), always):
            out += records(one)
            await asyncio.sleep(0.05)
        assert len(out) < 5 and out[-1] == ({**OPEN, "title": "Later"}, jpeg("49"))

    run(scenario())


def test_komet_core_does_not_wait_for_an_open_feed_when_it_stops(monkeypatch):
    from komet.main import GRACE, listeners
    monkeypatch.setenv("KOMET_HUB_REMOTE_ORIGIN", "https://komet.example-net.ts.net")
    both = listeners(None)
    assert len(both) == 2 and all(config.timeout_graceful_shutdown == GRACE <= 5 for config in both)


# --- the page ---

def test_the_page_draws_the_feed_and_only_while_the_browser_tab_is_looked_at():
    script, page = (STATIC / "hub.js").read_text(encoding="utf-8"), (STATIC / "index.html").read_text(encoding="utf-8")
    assert '<canvas id="browser-canvas"' in page and 'id="browser-back"' in page and "KOMET has not opened its browser in this conversation." in page
    wanted = script[script.index("function feedWanted()"):script.index("function browserLive()")]
    assert all(part in wanted for part in ("document.hidden", '$("workspace").hidden', '$("browser-panel").hidden', "working"))
    block = script[script.index("let browserLast=null"):script.index("function render(items){")]
    assert "createImageBitmap(new Blob([raw],{type:\"image/jpeg\"}))" in block and "data:" not in block and "createObjectURL" not in block


def test_a_picture_komet_took_earlier_never_takes_the_place_of_the_feed_by_itself():
    script = (STATIC / "hub.js").read_text(encoding="utf-8")
    assert re.findall(r"browse\.picked=(?!null)\w+", script) == ["browse.picked=picture"]  # in one place
    assert "function browserPick(picture){browse.picked=picture" in script
    assert all("click" in line for line in script.splitlines() if "browserPick(picture)" in line and "function browserPick" not in line)


def test_the_agent_is_told_to_read_the_web_in_its_browser_and_to_leave_curl_for_downloads():
    from komet.hub.agent import BROWSING
    assert "whenever you look something up or read a web page" in BROWSING and "`curl` and `pip` are for downloads and APIs" in BROWSING
    assert "`curl` is quicker" not in BROWSING
