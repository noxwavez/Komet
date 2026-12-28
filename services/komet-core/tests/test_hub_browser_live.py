"""The engine has one browser for all conversations: who holds it, how it is handed on (services/komet-engine/
browsershot.py, asked by guard.py before every browser step). What it shows live is in test_hub_browser_feed.py."""
import asyncio
import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, Hub

REPO = Path(__file__).resolve().parents[3]


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, REPO / "services" / "komet-engine" / file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shot = load("komet_browsershot", "browsershot.py")
guard = load("komet_guard_browser", "guard.py")
A = "/workspace/hub/acct1/11111111-1111-4111-8111-111111111111"
B = "/workspace/hub/acct2/22222222-2222-4222-8222-222222222222"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


def run(coroutine):
    return asyncio.run(coroutine)


class Place:
    """A holder file, a profile folder and a /proc of its own, with or without a browser running."""

    def __init__(self, tmp_path, running=True):
        self.where, self.profile, self.proc = str(tmp_path / "b" / "holder"), str(tmp_path / "b" / "profile"), str(tmp_path / "proc")
        self.wiped, self.fails = [], False
        Path(self.profile).mkdir(parents=True)
        (Path(self.profile) / "Cookies").write_text("another conversation's sign-in", encoding="utf-8")
        Path(self.proc, "77").mkdir(parents=True)
        Path(self.proc, "self").mkdir()
        if running:
            words = ["/usr/lib/chromium/chromium", "--headless=new", "--remote-debugging-port=40151", "--user-data-dir=" + self.profile]
            Path(self.proc, "77", "cmdline").write_bytes("\0".join(words).encode() + b"\0")
            Path(self.proc, "78").mkdir()  # one of the browser's own helpers: never taken for the browser
            Path(self.proc, "78", "cmdline").write_bytes("\0".join([*words, "--type=renderer", "--remote-debugging-port=1"]).encode())

    def wipe(self, port):
        if self.fails:
            raise shot.Nothing("The browser did not answer.")
        self.wiped.append(port)

    def take(self, folder, now):
        return shot.take(folder, now=now, where=self.where, profile=self.profile, proc=self.proc, wipe=self.wipe)


def test_the_first_conversation_takes_a_cleared_browser_and_then_goes_on_without_it_being_cleared_again(tmp_path):
    place = Place(tmp_path)
    assert place.take(A, 1000.0) is None and place.wiped == [40151]  # whatever was there before is not this one's
    assert place.take(A, 1010.0) is None and place.take(A, 5000.0) is None and place.wiped == [40151]
    assert shot.holder(place.where) == (A, 5000.0)
    assert Path(place.where).stat().st_mode & 0o077 == 0  # the engine's user alone


def test_another_conversation_is_refused_while_the_holder_is_at_work_and_nothing_is_cleared(tmp_path):
    place = Place(tmp_path)
    place.take(A, 1000.0)
    for later in (1000.5, 1000.0 + shot.HOLD - 0.1):
        assert place.take(B, later) == shot.BUSY
    assert shot.holder(place.where) == (A, 1000.0) and place.wiped == [40151]
    assert "Another conversation" in shot.BUSY and "/workspace" not in shot.BUSY  # says nothing of whose it is


def test_after_the_hold_the_other_takes_over_a_browser_that_was_cleared_first(tmp_path):
    place = Place(tmp_path)
    place.take(A, 1000.0)
    assert place.take(B, 1000.0 + shot.HOLD) is None
    assert place.wiped == [40151, 40151] and shot.holder(place.where) == (B, 1000.0 + shot.HOLD)
    assert place.take(A, 1000.0 + shot.HOLD + 1) == shot.BUSY  # and the first one now waits its turn


def test_a_browser_that_cannot_be_cleared_is_not_handed_on(tmp_path):
    place = Place(tmp_path)
    place.take(A, 1000.0)
    place.fails = True
    assert place.take(B, 9000.0) == shot.UNCLEAR
    assert shot.holder(place.where) == (A, 1000.0)  # still the first one's, which goes on
    assert place.take(A, 9001.0) is None


def test_with_no_browser_running_what_the_last_one_left_on_disk_goes(tmp_path):
    place = Place(tmp_path, running=False)
    assert place.take(A, 1000.0) is None and place.wiped == []
    assert not Path(place.profile).exists()
    Path(place.profile).mkdir()
    (Path(place.profile) / "Cookies").write_text("A's own", encoding="utf-8")
    assert place.take(A, 1001.0) is None and (Path(place.profile) / "Cookies").exists()  # the holder keeps its own


def test_a_conversation_whose_turn_ended_keeps_its_tabs_but_keeps_nobody_out(tmp_path):
    place = Place(tmp_path)
    place.take(A, 1000.0)
    assert shot.rest(B, place.where) is False and shot.holder(place.where) == (A, 1000.0)  # only the holder can let go
    assert shot.rest(A, place.where) is True and shot.holder(place.where) == (A, 0.0)
    assert place.take(A, 1001.0) is None and place.wiped == [40151]  # back in its own browser, nothing cleared
    shot.rest(A, place.where)
    assert place.take(B, 1002.0) is None and place.wiped == [40151, 40151]  # another one at once, after clearing
    assert place.take(A, 1003.0) == shot.BUSY


def test_a_holder_file_that_cannot_be_read_holds_nothing(tmp_path):
    place = Place(tmp_path)
    Path(place.where).parent.mkdir(exist_ok=True)
    for text in ("", "not json", "[]", '{"folder": 3}', '{"folder": "/workspace/x", "at": "soon"}'):
        Path(place.where).write_text(text, encoding="utf-8")
        assert shot.holder(place.where)[1] == 0.0
    assert place.take(B, 1000.0) is None and place.wiped == [40151]


def test_the_browser_is_found_by_its_profile_folder_and_only_the_browser_itself(tmp_path):
    place = Place(tmp_path)
    assert shot.port_of(place.profile, place.proc) == 40151
    with pytest.raises(shot.Nothing):
        shot.port_of(place.profile + "-other", place.proc)
    with pytest.raises(shot.Nothing):
        shot.port_of(place.profile, str(tmp_path / "b"))


# This program no longer takes pictures (browserfeed.py shows the browser), so letting go is all it can be asked to do.
@pytest.mark.parametrize("argv", [
    ["browsershot.py"], ["browsershot.py", A], ["browsershot.py", A, "/tmp/komet-live/0a1b2c3d-1111-4222-8333-444455556666.jpg"],
    ["browsershot.py", "--rest", "/etc/passwd"], ["browsershot.py", "--rest", A + "; id"], ["browsershot.py", "--rest"],
])
def test_the_program_only_lets_go_for_a_conversation_folder(argv, capsys):
    assert shot.main(argv) == 3
    assert "usage" in capsys.readouterr().out


def test_only_a_page_that_is_not_the_browsers_own_counts_as_a_tab(monkeypatch):
    listed = [{"type": "page", "id": "AAAA1111", "url": "chrome://newtab/"}, {"type": "service_worker", "id": "BBBB2222", "url": "https://a.example/"},
              {"type": "page", "id": "../../x", "url": "https://b.example/"}, {"type": "page", "id": "CCCC3333", "url": "https://c.example/"}, "odd"]
    monkeypatch.setattr(shot, "told", lambda port, what: listed)
    assert [tab["id"] for tab in shot.tabs(1)] == ["CCCC3333"]
    monkeypatch.setattr(shot, "told", lambda port, what: {"not": "a list"})
    assert shot.tabs(1) == []


class Line:
    """The browser's side of a clearing, as far as clear() asks."""

    asked: list = []
    history = [["https://a.example/", "about:blank"], ["about:blank"]]  # what the tab says it has been to, ask after ask

    def __init__(self, port, path):
        self.path, self.until = path, 0.0

    def ask(self, number, method, params=None):
        Line.asked.append((self.path.rsplit("/", 2)[-2], method, (params or {}).get("targetId") or (params or {}).get("url")))
        if method == "Page.getNavigationHistory":
            been = Line.history.pop(0) if len(Line.history) > 1 else Line.history[0]
            return {"entries": [{"url": url} for url in been]}
        return {}

    def close(self):
        pass


def test_clearing_closes_the_other_tabs_empties_the_last_and_forgets_cookies_storage_and_where_it_has_been(monkeypatch):
    Line.asked, Line.history = [], [["https://a.example/", "about:blank"], ["about:blank"]]
    monkeypatch.setattr(shot, "told", lambda port, what: {"webSocketDebuggerUrl": "ws://127.0.0.1:40151/devtools/browser/abc"} if what == "version" else
                        [{"type": "page", "id": "AAAA1111", "url": "https://a.example/"}, {"type": "page", "id": "BBBB2222", "url": "https://b.example/"}])
    monkeypatch.setattr(shot, "Socket", Line)
    monkeypatch.setattr(shot, "PAUSE", 0.0)
    shot.clear(40151)
    methods = [(where, method) for where, method, _ in Line.asked]
    assert ("browser", "Target.closeTarget", "BBBB2222") in Line.asked and ("browser", "Storage.clearCookies") in methods
    assert ("page", "Page.navigate", "about:blank") in Line.asked
    assert methods.count(("page", "Page.resetNavigationHistory")) == 2  # asked again until the tab has nothing behind it
    assert ("page", "Storage.clearDataForOrigin") in methods and ("page", "Network.clearBrowserCache") in methods
    assert not any(target == "AAAA1111" for _, method, target in Line.asked if method == "Target.closeTarget")  # one tab stays


def test_a_tab_that_keeps_where_it_has_been_is_not_called_cleared(monkeypatch):
    Line.asked, Line.history = [], [["https://a.example/", "about:blank"]]
    monkeypatch.setattr(shot, "told", lambda port, what: {"webSocketDebuggerUrl": "ws://127.0.0.1:40151/devtools/browser/abc"} if what == "version" else
                        [{"type": "page", "id": "AAAA1111", "url": "https://a.example/"}])
    monkeypatch.setattr(shot, "Socket", Line)
    monkeypatch.setattr(shot, "PAUSE", 0.0)
    with pytest.raises(shot.Nothing):
        shot.clear(40151)
    monkeypatch.setattr(shot, "told", lambda port, what: {"webSocketDebuggerUrl": "ws://elsewhere/x"})
    with pytest.raises(shot.Nothing):
        shot.clear(40151)


# --- the guard asks before every browser step ---

def step(tool="browser_navigate", folder=A, **given):
    return {"working_dir": folder, "tool_name": tool, "tool_input": given}


def test_every_browser_step_is_asked_of_the_one_who_holds_the_browser(monkeypatch):
    asked = []
    monkeypatch.setattr(guard, "browser_turn", lambda own: asked.append(own) or None)
    for tool in ("browser_navigate", "browser_click", "browser_get_state", "browser_get_storage", "browser_something_new"):
        assert guard.decide(step(tool, url="https://example.org/")) is None
    assert asked == [A] * 5
    monkeypatch.setattr(guard, "browser_turn", lambda own: shot.BUSY)
    assert guard.decide(step()) == shot.BUSY
    assert guard.decide(step("terminal", command="ls")) is None and guard.decide(step("file_editor", path=A + "/notes.txt")) is None


@pytest.mark.parametrize("folder", [None, "", "relative/folder", "/workspace", "/home/openhands", 7])
def test_a_browser_step_that_names_no_conversation_of_the_hub_is_refused(folder, monkeypatch):
    monkeypatch.setattr(guard, "browser_turn", lambda own: pytest.fail("the browser is not handed to an unknown"))
    assert guard.decide(step(folder=folder)) == guard.NOBODY
    assert guard.decide(step("terminal", folder=folder, command="rm -rf ..")) is None  # as before: not the guard's to judge


def test_whatever_goes_wrong_a_browser_step_is_refused_and_any_other_step_still_runs(monkeypatch, capsys):
    def broken(own):
        raise RuntimeError("no such thing")
    monkeypatch.setitem(sys.modules, "browsershot", type("Broken", (), {"take": staticmethod(broken)}))
    assert guard.browser_turn(A) == guard.UNSURE
    monkeypatch.setattr(guard, "decide", lambda given: 1 / 0)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(step())))
    assert guard.main() == 2 and capsys.readouterr().err.strip() == guard.UNSURE
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(step("terminal", command="ls"))))
    assert guard.main() == 0
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert guard.main() == 0


def test_the_guard_finds_the_program_beside_itself_in_the_image():
    dockerfile = (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8")
    assert "guard.py /opt/komet/guard.py" in dockerfile and "browsershot.py /opt/komet/browsershot.py" in dockerfile
    source = (REPO / "services" / "komet-engine" / "guard.py").read_text(encoding="utf-8")
    assert "os.path.dirname(os.path.abspath(__file__))" in source and "import browsershot" in source


# --- letting go when a turn has ended ---

@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, browser=True)
    yield made
    made.accounts.close()
    made.conversations.close()


async def start(client):
    return (await client.post("/hub/api/conversations", json={"text": "Open the page."}, headers=BROWSER)).json()["id"]


def folder_of(hub, conversation):
    return hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]


def test_when_a_turn_that_used_the_browser_ends_the_browser_is_no_longer_kept_from_others_and_only_then(hub):
    async def scenario():
        async with hub.signed() as owner:
            conversation = await start(owner)
            held, folder = hub.engine.conversations[conversation], folder_of(hub, conversation)
            await owner.get(f"/hub/api/conversations/{conversation}/events")
            held["status"] = "finished"
            await owner.get(f"/hub/api/conversations/{conversation}/events")
            assert getattr(hub.engine, "rested", []) == []  # a turn without the browser: nothing to let go of
            held["events"].append(hub.engine._event("ActionEvent", "agent", thought=[], tool_name="browser_navigate", action={"url": "https://example.org/"}))
            held["status"] = "running"
            await owner.get(f"/hub/api/conversations/{conversation}/events")
            assert getattr(hub.engine, "rested", []) == []  # still at work
            held["status"] = "finished"
            await owner.get(f"/hub/api/conversations/{conversation}/events")
            await owner.get(f"/hub/api/conversations/{conversation}/events")
            assert hub.engine.rested == [folder]  # once

    run(scenario())


def test_the_agent_is_started_with_the_guard_on_every_browser_step_and_the_image_holds_the_program():
    from komet.hub.agent import BROWSER as TOOL
    from komet.hub.agent import BROWSER_STEPS, GUARD, HOOKS
    from komet.hub.engine import BROWSER_PROFILE, HAND
    assert TOOL["params"]["user_data_dir"] == BROWSER_PROFILE == shot.PROFILE
    assert {"matcher": BROWSER_STEPS, "hooks": [{"command": GUARD, "timeout": 10}]} in HOOKS["pre_tool_use"] and BROWSER_STEPS == "browser_.*"
    dockerfile = (REPO / "services" / "komet-engine" / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chown=root:root --chmod=0555 services/komet-engine/browsershot.py /opt/komet/browsershot.py" in dockerfile
    assert HAND == "python3 /opt/komet/browsershot.py"
    source = (REPO / "services" / "komet-engine" / "browsershot.py").read_text(encoding="utf-8")
    imported = {line.split()[1].split(".")[0] for line in source.splitlines() if line.startswith(("import ", "from "))}
    assert imported <= {"base64", "fcntl", "json", "os", "re", "shutil", "socket", "struct", "sys", "time", "urllib"}  # the standard library alone
