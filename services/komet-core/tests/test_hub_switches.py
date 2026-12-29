"""The switches in Settings: who may ask, what the computer's side takes and refuses, and the command that turns them on."""
import json
import os
import stat
import subprocess
import sys

import pytest
import yaml
from test_hub_gateway import BROWSER, PASSWORD, Hub, cheap_hash, run  # noqa: F401  (cheap_hash is a fixture)
from test_hub_install import REPO, Bench
from test_hub_remote import NAME, REMOTE

from komet.hub.accounts import AccountStore
from komet.hub.app import create_hub
from komet.hub.door import RemoteDoor
from komet.hub.switches import CHOICES, RELEASE, REMOVAL, WIDER, Switches

sys.path.insert(0, str(REPO / "scripts" / "hub"))
import komet_switch as computer  # noqa: E402

ID = "ab" * 16


# ---- the computer's side ------------------------------------------------------------------------------------------
class Computer:
    def __init__(self, home):
        self.home, self.now, self.ran, self.told, self.code, self.wrote, self.back = home, 1000.0, [], [], 0, "", True
        self.answer, self.asked = "allow", []
        for name in ("ask", "said"):
            (home / "switch" / name).mkdir(parents=True)
        self.env = home / "komet-hub.env"
        self.env.write_text("KOMET_ENGINE_KEY=secret\nKOMET_HUB_INTERNET=0\nKOMET_HUB_TEAM=0\nKOMET_HUB_CONTEXT=262144\n")
        self.switcher = computer.Switcher(home, run=self.run, answers=lambda: self.back, notify=self.told.append,
                                          question=self.question, clock=lambda: self.now)

    def question(self, text, beat):
        self.asked.append((text, self.last()["state"], list(self.ran)))
        beat()
        return self.answer(beat) if callable(self.answer) else self.answer

    def run(self, words):
        self.ran.append(words)
        if self.code == 0:
            line = computer.LINES[words[0]]
            value = str(int(words[1][:-1]) * 1024) if words[0] == "context" else "1" if words[1] == "on" else "0"
            if words[0] == "model":
                value = words[2] if words[1] == "use" else computer.OWN_MODEL
            if words[0] == "loaded":
                value = "-1" if words[1] == "always" else words[1]
            kept = [one for one in self.env.read_text().splitlines() if not one.startswith(line + "=")]
            self.env.write_text("\n".join([*kept, f"{line}={value}", ""]))
        return self.code, self.wrote

    def put(self, data):
        path = self.home / "switch" / "ask" / "request.json"
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        os.utime(path, (self.now, self.now))
        return path

    def want(self, word, value, stop=False):
        self.put({"id": ID, "word": word, "value": value, "stop": stop})
        assert self.switcher.once() is True
        return self.last()

    def last(self):
        return json.loads((self.home / "switch" / "said" / "status.json").read_text())["last"]


@pytest.fixture
def pc(tmp_path):
    return Computer(tmp_path)


def test_a_request_becomes_the_commands_own_words_and_is_taken_away(pc):
    said = pc.want("internet", "on")
    assert pc.ran == [["internet", "on"]] and said["state"] == "done" and said["id"] == ID and pc.told
    assert not list((pc.home / "switch" / "ask").iterdir()) and pc.switcher.once() is False  # never carried out twice
    assert "secret" not in (pc.home / "switch" / "said" / "status.json").read_text()
    assert pc.want("context", "64k")["state"] == "done" and pc.ran[-1] == ["context", "64k"]
    assert pc.want("context", "64k")["text"].endswith("already.") and len(pc.ran) == 2  # nothing to restart for


@pytest.mark.parametrize("data", [
    b"", b"{", b"[]", b"null", b"x" * 5000, b"[" * 190,
    {"id": ID, "word": "remote", "value": "on", "stop": False}, {"id": ID, "word": "update", "value": "on", "stop": False},
    {"id": ID, "word": "down", "value": "", "stop": False}, {"id": ID, "word": "internet", "value": "on; rm -rf ~", "stop": False},
    {"id": ID, "word": "internet", "value": "--now", "stop": False}, {"id": ID, "word": "context", "value": "512k", "stop": False},
    {"id": ID, "word": ["internet"], "value": "on", "stop": False}, {"id": ID, "word": "internet", "value": True, "stop": False},
    {"id": ID, "word": "internet", "value": "on", "stop": 1}, {"id": ID, "word": "internet", "value": "on"},
    {"id": ID, "word": "internet", "value": "on", "stop": False, "more": 1}, {"id": "../x", "word": "internet", "value": "on", "stop": False},
    {"id": ID + "\n", "word": "internet", "value": "on", "stop": False},
])
def test_anything_that_is_not_on_the_list_runs_nothing(pc, data):
    path = pc.put(data)
    assert pc.switcher.once() is False and pc.ran == [] and not path.exists()


def test_a_model_is_handed_over_as_one_word_and_put_back_as_it_was(pc):
    assert pc.want("model", "hf.co/User/Some-Repo_GGUF:Q4_K_M 32k")["state"] == "done"
    assert pc.ran == [["model", "use", "hf.co/User/Some-Repo_GGUF:Q4_K_M", "32k"]]
    assert pc.want("model", "own 256k")["state"] == "done" and pc.ran[-1] == ["model", "own", "256k"]
    assert pc.want("loaded", "1h")["state"] == "done" and pc.ran[-1] == ["loaded", "1h"]
    pc.want("model", "gpt-oss:20b 32k")
    # what it goes back to when a change does not come up: the model and the context as the file has them
    assert computer.present(pc.env, "model") == "gpt-oss:20b 256k" and computer.command("model", "gpt-oss:20b 256k") == \
        ["model", "use", "gpt-oss:20b", "256k"]


@pytest.mark.parametrize("value", ["gpt-oss:20b", "gpt-oss:20b 48k", "--now 32k", "a b 32k", "$(id) 32k", "../x 32k",
                                   "a..b 32k", "komet-gemma-128k 32k",
                                   "host.example/a/b 32k", "hf.co/a 32k", "http://hf.co/a/b 32k", "a;b 32k", "own 32k\n",
                                   "x" * 200 + " 32k", 5, ["own", "32k"]])
def test_what_is_not_a_models_name_runs_nothing(pc, value):
    pc.put({"id": ID, "word": "model", "value": value, "stop": False})
    pc.switcher.once()
    assert pc.ran == []


def test_links_folders_pipes_and_old_requests_run_nothing(pc, tmp_path):
    good = {"id": ID, "word": "internet", "value": "on", "stop": False}
    ask = pc.home / "switch" / "ask"
    other = tmp_path / "other.json"
    other.write_text(json.dumps(good))
    (ask / "request.json").symlink_to(other)
    assert pc.switcher.once() is False and other.exists() and not (ask / "request.json").is_symlink()
    (ask / "request.json").mkdir()
    assert pc.switcher.once() is False
    os.mkfifo(ask / "request.json")
    assert pc.switcher.once() is False  # and does not wait for a writer
    pc.put(good)
    pc.now += 61
    assert pc.switcher.once() is False
    for name in ("request2.json", "x"):
        (ask / name).write_text(json.dumps(good))
    assert pc.switcher.once() is False and pc.ran == []


def test_no_more_than_six_changes_in_ten_minutes(pc):
    for turn in range(6):
        assert pc.want("team", "on" if turn % 2 == 0 else "off")["state"] == "done"
    assert pc.want("team", "on")["state"] == "refused" and len(pc.ran) == 6
    pc.now += 601
    assert pc.want("team", "on")["state"] == "done"


def test_a_turn_is_not_cut_off_unless_the_person_said_so(pc):
    pc.code, pc.wrote = 1, "komet-hub: KOMET is working in 1 conversation(s), and this restarts it. Nothing was changed."
    assert pc.want("team", "on")["state"] == "busy" and pc.ran == [["team", "on"]] and not pc.told
    pc.code = 0
    assert pc.want("team", "on", stop=True)["state"] == "done" and pc.ran[-1] == ["team", "on", "--now"]


def test_a_change_that_does_not_come_up_is_put_back(pc):
    pc.back = False
    said = pc.want("internet", "on")
    assert pc.ran == [["internet", "on"], ["internet", "off", "--now"]] and said["state"] == "failed" and "komet-hub.sh internet off" in said["text"]
    assert computer.present(pc.env, "internet") == "off"
    pc.env.write_text("")  # no line of it at all: the specialists are on until turned off, everything else is off
    assert [computer.present(pc.env, word) for word in ("internet", "browser", "tasks", "team")] == ["off", "off", "off", "on"]


def test_a_cut_off_change_is_said(pc):
    pc.switcher.say(id=ID, word="team", value="on", state="working", text="")
    again = computer.Switcher(pc.home, run=pc.run, answers=lambda: True, notify=pc.told.append, question=pc.question,
                              clock=lambda: pc.now)
    again.say()
    assert pc.last()["state"] == "failed" and pc.ran == []


# ---- the question on the desktop ----------------------------------------------------------------------------------
@pytest.mark.parametrize("word", ["internet", "browser"])
def test_what_widens_the_agents_reach_is_asked_on_the_desktop_before_anything_is_changed(pc, word):
    assert pc.want(word, "on")["state"] == "done" and pc.ran == [[word, "on"]]
    text, state, ran = pc.asked[0]
    assert state == "asking" and ran == [] and text == computer.QUESTIONS[word] + computer.NOT_YOU  # its own fixed words
    assert pc.want(word, "off")["state"] == "done" and len(pc.asked) == 1  # taking it away is not asked


@pytest.mark.parametrize("answer, says", [
    ("no", "Not allowed"), ("silent", "Nobody answered"), ("nowhere", "no desktop"), (None, "Not allowed")])
def test_anything_but_allow_changes_nothing_and_the_page_is_told_why(pc, answer, says):
    pc.answer = answer
    said = pc.want("internet", "on")
    assert said["state"] == "refused" and says in said["text"] and pc.ran == [] and "INTERNET=0" in pc.env.read_text()


def test_only_the_two_are_asked_and_they_are_the_ones_the_page_takes_the_password_for(pc):
    for word, value in (("team", "on"), ("tasks", "on"), ("context", "64k"), ("internet", "off")):
        pc.want(word, value)
    assert pc.asked == [] and {(word, "on") for word in computer.QUESTIONS} == set(WIDER)


def test_a_change_that_cuts_an_answer_off_says_so_in_the_question_and_is_asked_each_time(pc):
    pc.code, pc.wrote = 1, "komet-hub: KOMET is working in 1 conversation(s), and this restarts it. Nothing was changed."
    assert pc.want("internet", "on")["state"] == "busy"
    pc.code, pc.answer = 0, "no"  # the first Allow was for a change that cuts nobody off: it is not carried over
    assert pc.want("internet", "on", stop=True)["state"] == "refused" and len(pc.ran) == 1
    assert computer.CUTS_OFF not in pc.asked[0][0] and computer.CUTS_OFF in pc.asked[1][0]


def test_while_a_question_is_open_the_service_says_it_is_alive_and_takes_no_second_one(pc):
    def wait(beat):
        for _ in range(3):
            pc.now += 25
            beat()
            read = Switches(pc.home / "switch", clock=lambda: pc.now + 5).state()
            assert read["here"] and read["last"]["state"] == "asking"
        pc.put({"id": "cd" * 16, "word": "browser", "value": "on", "stop": False})
        return "no"
    pc.answer = wait
    assert pc.want("internet", "on")["state"] == "refused"
    assert pc.switcher.once() is False and len(pc.asked) == 1 and pc.ran == []


def test_nobody_can_keep_putting_the_question_on_the_screen(pc):
    pc.answer = "no"
    for _ in range(6):
        pc.want("internet", "on")
    assert "Too many" in pc.want("internet", "on")["text"] and len(pc.asked) == 6 and pc.ran == []


def test_a_question_that_was_cut_off_is_a_no(pc):
    pc.switcher.say(id=ID, word="internet", value="on", state="asking", text="")
    again = computer.Switcher(pc.home, run=pc.run, answers=lambda: True, notify=pc.told.append, question=pc.question, clock=lambda: pc.now)
    again.say()
    assert pc.last()["state"] == "refused" and "Nothing was changed" in pc.last()["text"] and pc.ran == []


class Screen:
    """Stand-ins for the programs that put a dialog up; no real one is ever started here."""
    def __init__(self, folder):
        self.folder = folder
        self.env = {"PATH": f"{folder}", "WAYLAND_DISPLAY": "stand-in", "XDG_CURRENT_DESKTOP": "KDE", "SCREEN": str(folder)}

    def program(self, name, body):
        path = self.folder / name
        path.write_text(f'#!/bin/bash\nprintf "%s\\n" "${{0##*/}}" "$@" > "$SCREEN/shown"\n{body}\n')
        path.chmod(0o700)

    def ask(self, seconds=20.0, beat=lambda: None):
        return computer.ask_desktop("the text; $(touch x) <b>", beat, environment=lambda: self.env, seconds=seconds)

    def shown(self):
        return (self.folder / "shown").read_text().splitlines()


@pytest.fixture
def screen(tmp_path, monkeypatch):
    monkeypatch.setattr(computer, "TOO_QUICK", 0.0)
    return Screen(tmp_path)


SHOWN = "echo winId: 94039679236944; "


@pytest.mark.parametrize("body, answer", [
    (SHOWN + "exit 1", "allow"),  # its second button; the first one, which Return presses, is "Not now"
    (SHOWN + "exit 0", "no"), (SHOWN + "exit 2", "no"), (SHOWN + "kill -9 $$", "no"),
    ("exit 1", "no"),  # it did not start: the same exit code, and no window
    ("echo winId: x; exit 1", "no"), ("exit 134", "no")])
def test_under_kde_only_the_allow_button_of_a_dialog_that_was_there_allows(screen, body, answer):
    screen.program("kdialog", body)
    screen.program("notify-send", "echo allow")
    assert screen.ask() == answer
    shown = screen.shown()
    assert shown[0] == "kdialog" and shown[shown.index("--yes-label") + 1] == "Not now" and shown[shown.index("--no-label") + 1] == "Allow"
    assert shown[-1] == "the text; $(touch x) <b>"


@pytest.mark.parametrize("name, body, answer", [
    ("zenity", "exit 0", "allow"), ("zenity", "exit 1", "no"), ("zenity", "exit 5", "no"), ("zenity", "exit 255", "no"),
    ("notify-send", "echo allow", "allow"), ("notify-send", "echo no", "no"), ("notify-send", "exit 0", "no"),
    ("notify-send", "echo allow; exit 1", "no")])
def test_the_other_desktops_programs_are_read_the_same_way(screen, name, body, answer):
    screen.env["XDG_CURRENT_DESKTOP"] = "GNOME"
    screen.program(name, body)
    assert screen.ask() == answer and screen.shown()[0] == name
    assert name != "zenity" or "--default-cancel" in screen.shown()


def test_no_answer_takes_the_dialog_away_and_means_no(screen, monkeypatch):
    monkeypatch.setattr(computer, "BEAT", 0.1)
    screen.program("kdialog", SHOWN + 'echo $$ > "$SCREEN/pid"; trap "exit 1" TERM; while :; do read -t 0.05 < <(:); done')
    beats = []
    assert screen.ask(seconds=1.5, beat=lambda: beats.append(1)) == "silent" and len(beats) >= 3
    with pytest.raises(ProcessLookupError):
        os.kill(int((screen.folder / "pid").read_text()), 0)


def test_an_answer_nobody_can_have_read_and_a_computer_without_a_desktop_are_no(screen, monkeypatch):
    screen.program("kdialog", SHOWN + "exit 1")
    monkeypatch.setattr(computer, "TOO_QUICK", 5.0)
    assert screen.ask() == "no"
    (screen.folder / "shown").unlink()
    screen.env.pop("WAYLAND_DISPLAY")
    assert screen.ask() == "nowhere" and not (screen.folder / "shown").exists()
    screen.env["DISPLAY"] = ":0"
    (screen.folder / "kdialog").unlink()
    assert screen.ask() == "nowhere"  # a desktop, and nothing on it that can ask


def test_where_the_desktop_is_comes_from_systemd_at_the_moment_of_the_question(tmp_path, monkeypatch):
    control = tmp_path / "systemctl"
    control.write_text("#!/bin/sh\nprintf '%s\\n' WAYLAND_DISPLAY=wayland-1 PATH=/evil LD_PRELOAD=/evil.so \"DISPLAY=\\$'a b'\"\n")
    control.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.delenv("DISPLAY", raising=False)
    found = computer.desktop_environment()
    assert found["WAYLAND_DISPLAY"] == "wayland-1" and "/evil" not in found["PATH"] and "LD_PRELOAD" not in found and "DISPLAY" not in found


def test_both_sides_have_the_same_list():
    # `model` is not in the list of either: its values are models, each checked as a name there and against what is here in the gateway
    assert computer.WORDS == CHOICES and set(computer.LINES) == set(computer.NAMES) == {*CHOICES, "model"}
    assert computer.RELEASE == RELEASE and computer.REMOVAL == REMOVAL
    assert not {"remote", "update", "back", "install", "backup", "restore", "down", "account", "switches"} & set(computer.WORDS)


# ---- "Update KOMET" -----------------------------------------------------------------------------------------------
class Shop:
    def __init__(self, newer=True):
        self.newer, self.why = newer, ""

    def look(self):
        return (None, self.why) if self.why else ({"now": "1.0.2", "latest": "1.1.0", "newer": self.newer, "title": "KOMET 1.1.0",
                                                   "notes": "**New**", "page": ""}, "")


def released(pc):
    return json.loads((pc.home / "switch" / "said" / "release.json").read_text())


def test_the_page_can_have_a_newer_release_looked_up_and_fetched_and_nothing_else(pc):
    assert pc.want("release", "look")["state"] == "refused"  # a computer's side that has nowhere to look
    pc.switcher._releases = shop = Shop()
    assert pc.want("release", "look")["state"] == "done" and pc.ran == [] and released(pc)["latest"] == "1.1.0"
    ran = []
    pc.switcher._run = lambda words: (ran.append(words), (pc.code, pc.wrote))[1]
    last = pc.want("release", "go")
    assert last["state"] == "done" and "1.1.0" in last["text"] and ran == [["update", "release"]] and released(pc)["newer"] is False
    pc.code, pc.wrote = 1, "komet-hub: KOMET is working in 1 conversation(s), and this restarts it. Nothing was changed."
    assert pc.want("release", "go")["state"] == "busy"
    pc.wrote = "The new version did not start."
    last = pc.want("release", "go", stop=True)
    assert last["state"] == "failed" and "one from before is running" in last["text"] and ran[-1] == ["update", "release", "--now"]
    shop.newer, count = False, len(ran)
    assert pc.want("release", "go")["text"] == "KOMET is up to date." and len(ran) == count
    pc.now += 700
    shop.why = "The place could not be reached."
    assert pc.want("release", "look")["text"] == shop.why
    for value in ("v1.0.0", "back", "", None):
        pc.put({"id": ID, "word": "release", "value": value, "stop": False})
        assert pc.switcher.once() is False


def test_the_newest_release_is_found_by_its_number_where_komet_came_from(tmp_path):
    source, app = tmp_path / "source", tmp_path / "app"

    def git(folder, *words):
        return subprocess.run(["git", "-C", str(folder), "-c", "user.name=a", "-c", "user.email=a@b", *words], check=True, capture_output=True,
                              text=True).stdout.strip()
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    git(source, "commit", "-q", "--allow-empty", "-m", "one")
    git(source, "tag", "v1.9.0")
    subprocess.run(["git", "clone", "-q", str(source), str(app)], check=True)
    look = computer.Releases(app, fetch=lambda address: pytest.fail("not GitHub")).look
    assert look()[0]["newer"] is False and look()[0]["now"] == "1.9.0"
    git(source, "commit", "-q", "--allow-empty", "-m", "two")
    for tag in ("v1.10.0", "v2-try", "v9.0"):
        git(source, "tag", tag)
    found = look()[0]
    assert (found["now"], found["latest"], found["newer"]) == ("1.9.0", "1.10.0", True)
    git(app, "checkout", "-q", "v1.10.0")
    git(app, "commit", "-q", "--allow-empty", "-m", "of its own")
    assert look()[0]["newer"] is False  # a later state is not taken back to the release
    asked = []
    here = computer.Releases(app, fetch=lambda address: (asked.append(address), {"name": "KOMET 1.10", "body": "x" * 9000})[1])
    real = here._git
    here._git = lambda *words: "https://github.com/a/b.git" if words[0] == "remote" else "" if words[0] == "fetch" else real(*words)
    found = here.look()[0]
    assert asked == ["https://api.github.com/repos/a/b/releases/tags/v1.10.0"]
    assert found["title"] == "KOMET 1.10" and len(found["notes"]) == computer.NOTES
    assert found["page"] == "https://github.com/a/b/releases/tag/v1.10.0"
    git(app, "remote", "remove", "origin")
    assert computer.Releases(app).look()[0] is None


# ---- komet-core's side --------------------------------------------------------------------------------------------
class Page(Hub):
    def __init__(self, tmp_path, on=True):
        super().__init__(tmp_path)
        self.pc = Computer(tmp_path)
        self.pc.now = 5000.0
        self.pc.switcher.say()
        self.switches = Switches(tmp_path / "switch", clock=lambda: self.pc.now)
        hub = create_hub(accounts=self.accounts, conversations=self.conversations, engine=self.engine_client, origin=BROWSER["origin"], context=65536,
                         model="m", model_url="http://komet-ollama:11434/v1", remote=REMOTE, switches=self.switches if on else None, team=True)
        self.app.router.routes.clear()
        self.app.mount("/hub", hub)


@pytest.fixture
def page(tmp_path):
    made = Page(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def asked(page):
    path = page.pc.home / "switch" / "ask" / "request.json"
    return json.loads(path.read_text()) if path.exists() else None


def test_an_administrator_asks_and_reads_what_became_of_it(page):
    async def scenario():
        async with page.signed() as client:
            told = (await client.get("/hub/api/switches")).json()
            assert told["may"] and told["on"] and told["here"] and told["values"]["team"] == "on" and told["values"]["context"] == "64k"
            answer = await client.post("/hub/api/switches", json={"word": "team", "value": "off"}, headers=BROWSER)
            assert answer.status_code == 202 and asked(page) == {"id": answer.json()["id"], "word": "team", "value": "off", "stop": False}
            path = page.pc.home / "switch" / "ask" / "request.json"
            assert stat.S_IMODE(path.stat().st_mode) == 0o644 and len(path.read_bytes()) <= computer.MAX_BYTES
            assert (await client.post("/hub/api/switches", json={"word": "tasks", "value": "on"}, headers=BROWSER)).status_code == 409
            os.utime(path, (page.pc.now, page.pc.now))
            page.pc.env.write_text("KOMET_HUB_TEAM=1\n")
            assert page.pc.switcher.once() and page.pc.ran == [["team", "off"]]
            last = (await client.get("/hub/api/switches")).json()["last"]
            assert last["id"] == answer.json()["id"] and last["state"] == "done"

    run(scenario())


def test_the_page_reads_that_the_computer_is_asking_and_cannot_ask_for_more_meanwhile(page):
    async def scenario():
        async with page.signed() as client:
            page.pc.switcher.say(id=ID, word="internet", value="on", state="asking", text="")
            told = (await client.get("/hub/api/switches")).json()
            assert told["here"] and told["last"]["state"] == "asking"
            refused = await client.post("/hub/api/switches", json={"word": "team", "value": "off"}, headers=BROWSER)
            assert refused.status_code == 409 and "computer's screen" in refused.text and asked(page) is None

    run(scenario())


def test_an_administrator_here_updates_from_the_page_and_nobody_else(page):
    async def scenario():
        async with page.signed("guest@example.org") as guest:
            assert (await guest.get("/hub/api/release")).json()["may"] is False
            assert (await guest.post("/hub/api/release", json={"do": "go"}, headers=BROWSER)).status_code == 403
        async with page.signed() as client:
            told = (await client.get("/hub/api/release")).json()
            assert told["may"] and told["here"] and told["release"] is None
            assert (await client.post("/hub/api/release", json={"do": "v1"}, headers=BROWSER)).status_code == 400
            answer = await client.post("/hub/api/release", json={"do": "look"}, headers=BROWSER)
            assert answer.status_code == 202 and asked(page) == {"id": answer.json()["id"], "word": "release", "value": "look", "stop": False}
            assert (await client.post("/hub/api/release", json={"do": "go"}, headers=BROWSER)).status_code == 409
            path = page.pc.home / "switch" / "ask" / "request.json"
            os.utime(path, (page.pc.now, page.pc.now))
            page.pc.switcher._releases = Shop()
            assert page.pc.switcher.once()
            told = (await client.get("/hub/api/release")).json()
            assert told["last"]["state"] == "done" and told["release"]["latest"] == "1.1.0" and told["release"]["newer"] is True
            assert (await client.get("/hub/api/switches")).json()["last"] is None  # not one of the switches

    run(scenario())


def test_what_widens_the_agents_reach_takes_the_password_counted_like_a_sign_in(page):
    async def scenario():
        async with page.signed() as client:
            sessions = len(page.accounts.sessions())
            for word in ("internet", "browser"):
                for more in ({}, {"password": "wrong password"}, {"password": 5}):
                    assert (await client.post("/hub/api/switches", json={"word": word, "value": "on", **more}, headers=BROWSER)).status_code == 403
            assert asked(page) is None
            page.accounts._db.execute("DELETE FROM failures")
            right = {"word": "internet", "value": "on", "password": PASSWORD}
            assert (await client.post("/hub/api/switches", json=right, headers=BROWSER)).status_code == 202
            assert PASSWORD not in json.dumps(asked(page)) and len(page.accounts.sessions()) == sessions
            (page.pc.home / "switch" / "ask" / "request.json").unlink()
            assert (await client.post("/hub/api/switches", json={"word": "internet", "value": "off"}, headers=BROWSER)).status_code == 202

    run(scenario())


def test_nobody_else_and_no_other_device_changes_anything(page, tmp_path):
    want = {"word": "team", "value": "off"}

    async def scenario():
        async with page.client() as nobody:
            assert (await nobody.get("/hub/api/switches")).status_code == 401
            assert (await nobody.post("/hub/api/switches", json=want, headers=BROWSER)).status_code == 401
        async with page.signed("guest@example.org") as guest:
            told = (await guest.get("/hub/api/switches")).json()
            assert told["may"] is False and told["last"] is None
            assert (await guest.post("/hub/api/switches", json=want, headers=BROWSER)).status_code == 403
        async with page.signed() as client:
            assert (await client.post("/hub/api/switches", json=want, headers={**BROWSER, "origin": "http://evil.example"})).status_code == 403
            for bad in ({"word": "remote", "value": "on"}, {"word": "team", "value": "maybe"}, {"word": ["team"], "value": "on"},
                        {"word": "team", "value": ["on"]}, {**want, "stop": "yes"}, {}):
                assert (await client.post("/hub/api/switches", json=bad, headers=BROWSER)).status_code == 400
            page.pc.now += 31  # the service has not written for a while
            assert (await client.get("/hub/api/switches")).json()["here"] is False
            assert (await client.post("/hub/api/switches", json=want, headers=BROWSER)).status_code == 503
            page.pc.switcher.say()
        import httpx
        far_browser = {**BROWSER, "origin": REMOTE}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=RemoteDoor(page.app)), base_url="https://" + NAME) as far:
            assert (await far.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=far_browser)).status_code == 200
            assert (await far.get("/hub/api/switches")).json()["may"] is False
            assert (await far.post("/hub/api/switches", json=want, headers=far_browser)).status_code == 403

    run(scenario())
    assert asked(page) is None


def test_turned_off_the_page_shows_the_state_and_changes_nothing(tmp_path):
    made = Page(tmp_path, on=False)

    async def scenario():
        async with made.signed() as client:
            told = (await client.get("/hub/api/switches")).json()
            assert told["on"] is False and told["here"] is False and told["values"]["internet"] == "off"
            assert (await client.post("/hub/api/switches", json={"word": "team", "value": "off"}, headers=BROWSER)).status_code == 404

    run(scenario())
    made.accounts.close()
    made.conversations.close()


def test_a_password_can_be_looked_at_without_a_sign_in(tmp_path):
    store = AccountStore(tmp_path / "a.sqlite")
    store.add("owner@example.org", PASSWORD)
    assert store.sign_in("owner@example.org", PASSWORD, keep=False)[1] == "" and store.sessions() == []
    assert store.sign_in("owner@example.org", "wrong password", keep=False) is None
    store.close()


# ---- the command --------------------------------------------------------------------------------------------------
def test_the_command_turns_them_on_for_the_installed_komet_alone_and_takes_them_away_whole(tmp_path):
    bench = Bench(tmp_path)
    for part in ("scripts/hub/komet_switch.py", "compose/docker-compose.hub.switches.yml"):
        (bench.source / part).write_bytes((REPO / part).read_bytes())
    bench.commit("switches")
    control = bench.stub / "systemctl"
    control.write_text('#!/usr/bin/env bash\nprintf \'%s\\n\' "$*" >> "$STUB/systemctl.log"\n[ ! -f "$STUB/no-systemd" ]\n')
    control.chmod(0o700)
    bench.env.pop("XDG_CONFIG_HOME", None)
    assert bench.run("install")[0] == 0 and "hub.switches.yml" not in "\n".join(bench.asked())  # off unless turned on
    env, unit = bench.komet / "komet-hub.env", bench.home / ".config/systemd/user/komet-switch.service"
    assert "are off" in bench.installed("switches")[1]
    assert bench.run("switches", "on")[0] == 1 and not unit.exists()  # from a checkout: refused
    (bench.stub / "no-systemd").touch()
    assert bench.installed("switches", "on")[0] == 1 and not unit.exists() and "SWITCHES" not in env.read_text()
    (bench.stub / "no-systemd").unlink()
    code, _, err = bench.installed("switches", "on")
    assert code == 0, err
    assert f'"{bench.app}/scripts/hub/komet_switch.py"' in unit.read_text() and "KOMET_HUB_SWITCHES=1" in env.read_text()
    assert "hub.switches.yml up -d --build" in bench.asked()[-1]
    assert [stat.S_IMODE((bench.komet / "switch" / name).stat().st_mode) for name in ("", "ask", "said")] == [0o700, 0o777, 0o755]
    assert bench.installed("up")[0] == 0 and any("hub.switches.yml up -d" in line for line in bench.asked()[-6:])  # a later start keeps them
    (bench.stub / "turns").write_text("1")
    assert bench.installed("switches", "off")[0] == 1 and unit.exists()
    (bench.stub / "turns").unlink()
    assert bench.installed("switches", "off")[0] == 0 and not unit.exists() and not (bench.komet / "switch").exists()
    assert "KOMET_HUB_SWITCHES=0" in env.read_text() and "disable -q --now komet-switch.service" in (bench.stub / "systemctl.log").read_text()


def test_komet_core_is_given_two_folders_and_can_write_one():
    extra = yaml.safe_load((REPO / "compose" / "docker-compose.hub.switches.yml").read_text(encoding="utf-8"))
    assert list(extra["services"]) == ["komet-core"] and set(extra["services"]["komet-core"]) == {"environment", "volumes"}
    assert extra["services"]["komet-core"]["volumes"] == ["${KOMET_HOME:?}/switch/ask:/switch/ask", "${KOMET_HOME:?}/switch/said:/switch/said:ro"]
    base = (REPO / "compose" / "docker-compose.hub.yml").read_text(encoding="utf-8")
    assert "/switch" not in base
