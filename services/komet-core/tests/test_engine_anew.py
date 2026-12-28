"""A file KOMET wrote is written anew with `create` (services/komet-engine/anew.py): only its own, only as it left it, and never lost."""
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from komet.hub.app import _Events
from komet.hub.engine import LIST
from komet.hub.view import replaces, view, with_replaced

REPO = Path(__file__).resolve().parents[3]
ENGINE = REPO / "services" / "komet-engine"
ME, OTHER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def load(name, monkeypatch):
    spec = importlib.util.spec_from_file_location(name, ENGINE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setitem(sys.modules, name, module)
    return module


class Work:
    """A workspace on the disk with the engine's record of its conversations, and an engine that asks the guard."""

    def __init__(self, root, monkeypatch, capsys):
        self.root, self.capsys, self.count = str(root), capsys, 0
        self.own = f"{root}/hub/acct/{ME}"
        os.makedirs(self.own)
        self.guard, self.anew = load("guard", monkeypatch), load("anew", monkeypatch)
        monkeypatch.setattr(self.guard, "ROOT", self.root)
        for module in (self.guard, self.anew):
            monkeypatch.setattr(module, "ASIDE", f"{root}/.komet-aside")
        monkeypatch.setattr(self.anew, "RECORDS", f"{root}/conversations")
        monkeypatch.setattr(self.anew, "watch", lambda session: None)  # its own test below
        self.monkeypatch = monkeypatch

    def path(self, name):
        return name if name.startswith("/") else f"{self.own}/{name}"

    def record(self, event, who=ME):
        folder = Path(self.root, "conversations", who.replace("-", ""), "events")
        folder.mkdir(parents=True, exist_ok=True)
        self.count += 1
        (folder / f"event-{self.count:05d}-{self.count:08x}.json").write_text(json.dumps(event, ensure_ascii=False), encoding="utf-8")

    def ask(self, name, text, who=ME, command="create", own=None):
        """(exit code, what the agent is told, what is said to the page) of the guard, run as the engine runs it."""
        step = {"tool_name": "file_editor", "tool_input": {"command": command, "path": self.path(name), "file_text": text},
                "working_dir": own or self.own, "session_id": who}
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(step)))
        self.monkeypatch.setattr(sys, "argv", ["guard.py"])
        code, said = self.guard.main(), self.capsys.readouterr()
        return code, said.err.strip(), said.out.strip()

    def asked(self, name, text="", call="c", tool="file_editor", who=ME, command="create"):
        action = {"command": command, "path": self.path(name), "file_text": text}
        self.record({"kind": "ActionEvent", "tool_name": tool, "tool_call_id": call, "action": action}, who)

    def answered(self, name, new, call="c", command="create", old=None, who=ME, failed=False):
        self.record({"kind": "ObservationEvent", "tool_name": "file_editor", "tool_call_id": call,
                     "observation": {"command": command, "path": self.path(name), "old_content": old, "new_content": new, "is_error": failed}}, who)

    def create(self, name, text, who=ME, own=None):
        """The step as the engine carries it out: the guard, then its own `create`, which refuses a file that is there."""
        code, why, said = self.ask(name, text, who, own=own)
        self.count += 1
        call = f"call{self.count}"
        self.asked(name, text, call, who=who)
        if code or os.path.exists(self.path(name)):
            self.record({"kind": "UserRejectObservation" if code else "AgentErrorEvent", "tool_call_id": call}, who)
            return why or "the engine refused"
        Path(self.path(name)).parent.mkdir(parents=True, exist_ok=True)
        Path(self.path(name)).write_text(text, encoding="utf-8", newline="")
        os.chmod(self.path(name), 0o600)
        self.answered(name, text, call, who=who)
        return said

    def edit(self, name, old, new):
        before = Path(self.path(name)).read_text(encoding="utf-8")
        Path(self.path(name)).write_text(before.replace(old, new), encoding="utf-8")
        self.answered(name, before.replace(old, new), command="str_replace", old=before)

    def holds(self, name):
        return Path(self.path(name)).read_text(encoding="utf-8")

    def aside(self):
        return os.listdir(self.anew.ASIDE) if os.path.isdir(self.anew.ASIDE) else []


@pytest.fixture
def work(tmp_path, monkeypatch, capsys):
    return Work(os.path.realpath(tmp_path), monkeypatch, capsys)


def test_a_file_this_conversation_made_is_replaced_and_the_page_is_told_what_was_there(work):
    assert work.create("a.py", "first\n") == ""  # a new file: nothing is said
    assert json.loads(work.create("a.py", "secönd\n")) == {"komet": "replaces", "was": "first\n"} and work.holds("a.py") == "secönd\n"
    assert json.loads(work.create("a.py", "third\n"))["was"] == "secönd\n" and work.holds("a.py") == "third\n"
    work.ask("b.py", "x")
    assert work.aside() == []  # the step after it cleared up


def test_its_own_edits_in_between_do_not_make_it_somebody_elses(work):
    work.create("a.py", "one two\n")
    work.edit("a.py", "two", "three")
    assert json.loads(work.create("a.py", "new\n"))["was"] == "one three\n"


def test_a_script_that_could_be_run_still_can(work):
    work.create("run.sh", "echo 1\n")
    os.chmod(work.path("run.sh"), 0o755)
    work.create("run.sh", "echo 2\n")
    work.anew.settle(ME)
    assert stat.S_IMODE(os.stat(work.path("run.sh")).st_mode) == 0o755 and work.aside() == []


def test_a_file_it_did_not_make_is_refused_with_what_to_do_instead(work):
    Path(work.path("mine.txt")).write_text("the person's")
    work.record({"kind": "MessageEvent"})
    told = work.create("mine.txt", "x")
    assert "did not make" in told and "`view`" in told and "`str_replace`" in told and "another name" in told
    assert work.holds("mine.txt") == "the person's" and work.aside() == []


def test_a_file_changed_by_anybody_else_is_refused(work):
    work.create("a.txt", "draft\n")
    Path(work.path("a.txt")).write_text("draft\nand the person's line\n")
    assert "was changed since you wrote it" in work.create("a.txt", "x") and "person's line" in work.holds("a.txt")
    work.edit("a.txt", "draft", "DRAFT")  # an edit of what the person made of it does not make it KOMET's again
    assert "was changed since" in work.create("a.txt", "x") and "person's line" in work.holds("a.txt")


def test_two_conversations_in_one_project_folder_do_not_replace_each_others_files(work):
    work.create("shared.md", "one's\n")
    work.record({"kind": "MessageEvent"}, OTHER)
    assert "did not make" in work.create("shared.md", "two's\n", who=OTHER) and work.holds("shared.md") == "one's\n"
    assert "one's" in work.create("shared.md", "again\n")


def test_a_create_that_failed_makes_no_file_ours(work):
    Path(work.path("a")).write_text("x")
    work.answered("a", "x", failed=True)
    assert "did not make" in work.create("a", "y")


def test_no_link_is_followed_and_nothing_outside_the_folder_is_touched(work):
    outside = Path(work.root, "hub", "acct", "far.txt")
    outside.write_text("far")
    os.symlink(outside, work.path("link.txt"))
    work.answered("link.txt", "far")
    assert "not replaced" in work.create("link.txt", "x")
    os.makedirs(work.path("real"))
    os.symlink(work.path("real"), work.path("way"))
    work.create("real/a", "1")
    work.answered("way/a", "1")
    assert "not replaced" in work.create("way/a", "2") and work.holds("real/a") == "1"
    assert work.create(f"{work.own}/../far.txt", "x") == work.guard.OTHER and outside.read_text() == "far"
    assert work.create(f"{work.own}/real/../real/a", "2") != "" and work.holds("real/a") == "2"  # inside it, however it is written


def test_a_folder_a_new_file_and_another_command_are_left_to_the_engine(work):
    os.makedirs(work.path("d"))
    assert work.ask("d", "x") == (0, "", "") and work.ask("new", "x") == (0, "", "")
    work.create("a", "1")
    assert work.ask("a", "x", command="view") == (0, "", "") and work.holds("a") == "1"
    assert work.ask("a", None) == (0, "", "") and work.holds("a") == "1"  # the engine will refuse it: no text


def test_the_file_comes_back_when_the_create_does_not_come(work):
    work.create("a", "old")
    os.chmod(work.path("a"), 0o640)
    assert work.ask("a", "new")[0] == 0 and not os.path.exists(work.path("a"))
    work.asked("a", "new", "gone")
    work.anew.settle(ME)
    assert not os.path.exists(work.path("a"))  # the engine is still at it: the guard is asked about every step of an answer first
    work.record({"kind": "AgentErrorEvent", "tool_call_id": "gone"})
    work.anew.settle(ME)
    assert work.holds("a") == "old" and stat.S_IMODE(os.stat(work.path("a")).st_mode) == 0o640 and work.aside() == []
    assert "old" in work.create("a", "newer")  # and it is still KOMET's own


def test_after_the_engine_was_stopped_in_between_any_later_step_or_look_brings_it_back(work, monkeypatch):
    work.create("a", "old")
    work.ask("a", "new")
    work.anew.settle(OTHER)
    assert not os.path.exists(work.path("a"))
    now = time.time()
    monkeypatch.setattr(work.anew.time, "time", lambda: now + work.anew.WAIT + 1)
    work.anew.settle()
    assert work.holds("a") == "old" and work.aside() == []


def test_a_file_put_there_meanwhile_is_not_written_over(work, monkeypatch):
    work.create("a", "old")
    work.ask("a", "new")
    Path(work.path("a")).write_text("the person's")
    os.chmod(work.path("a"), 0o644)
    work.anew.settle(ME)
    assert work.holds("a") == "the person's" and stat.S_IMODE(os.stat(work.path("a")).st_mode) == 0o644 and work.aside() == []


def test_a_file_changed_between_the_look_and_the_move_is_put_back(work, monkeypatch):
    work.create("a", "old")
    looks = iter([b"old", b"changed"])
    monkeypatch.setattr(work.anew, "held", lambda path: next(looks))
    assert "was changed" in work.ask("a", "new")[1] and work.holds("a") == "old" and work.aside() == []


def test_a_step_before_it_that_may_need_the_file_is_not_robbed_of_it(work):
    work.create("a.py", "1")
    work.asked("", call="run", tool="terminal", command="python3 a.py")
    assert "still needed by a step" in work.ask("a.py", "2")[1] and work.holds("a.py") == "1"
    work.record({"kind": "ObservationEvent", "tool_name": "terminal", "tool_call_id": "run", "observation": {}})
    work.asked("b.py", "x", "beside")  # another file of the same answer: in nobody's way
    assert work.ask("a.py", "2")[0] == 0 and not os.path.exists(work.path("a.py"))


def test_the_step_goes_to_the_engine_when_anything_in_here_breaks(work, monkeypatch):
    work.create("a", "1")
    monkeypatch.setattr(work.anew, "events", lambda record: 1 / 0)
    assert work.ask("a", "2") == (0, "", "") and work.holds("a") == "1"


def test_a_look_between_the_note_and_the_move_does_not_lose_the_file(work, monkeypatch):
    work.create("a", "old")
    rename = os.rename

    def slow(old, new):
        if new.endswith(".file"):
            work.anew.settle(OTHER)  # another conversation's step, just now
        rename(old, new)
    monkeypatch.setattr(work.anew.os, "rename", slow)
    assert work.ask("a", "new")[0] == 0 and len(work.aside()) == 2


def test_the_process_that_waits_puts_the_file_back_and_the_engine_does_not_wait_for_it(work):
    work.create("a", "old")
    program = (f"import sys; sys.path.insert(0, {str(ENGINE)!r}); import anew; anew.ASIDE = {work.anew.ASIDE!r}; anew.RECORDS = {work.anew.RECORDS!r}; "
               f"anew.WAIT = 1.5; print(anew.ask({{'path': {work.path('a')!r}, 'file_text': 'new'}}, {work.own!r}, {ME!r})[0]); anew.watch({ME!r})")
    began = time.monotonic()
    ran = subprocess.run([sys.executable, "-B", "-c", program], capture_output=True, text=True, timeout=20)  # to the end of its output
    assert (ran.stdout, ran.stderr) == ("None\n", "") and time.monotonic() - began < 1.4 and not os.path.exists(work.path("a"))
    until = time.monotonic() + 10
    while time.monotonic() < until and work.aside():
        time.sleep(0.05)
    assert work.holds("a") == "old" and work.aside() == []


def test_a_long_conversation_does_not_slow_the_step(work):
    work.create("a", "1")
    for _ in range(3000):
        work.record({"kind": "ObservationEvent", "tool_name": "terminal", "observation": {"content": "x" * 2000}})
    began = time.monotonic()
    assert work.ask("a", "2")[0] == 0 and time.monotonic() - began < 3  # the engine gives the guard ten seconds


def test_the_page_shows_a_file_written_anew_as_a_change():
    hook = {"kind": "HookExecutionEvent", "tool_name": "file_editor", "action_id": "s1", "blocked": False,
            "stdout": '{"komet": "replaces", "was": "x = 1"}\n'}
    assert replaces(hook) == ("s1", "x = 1")
    for broken in ({"stdout": ""}, {"stdout": None}, {"stdout": "[]"}, {"stdout": '{"komet": "replaces"}'},
                   {"blocked": True}, {"tool_name": "terminal"}, {"action_id": None}):
        assert replaces({**hook, **broken}) is None
    step = view({"kind": "ActionEvent", "source": "agent", "thought": [], "tool_name": "file_editor",
                 "action": {"command": "create", "path": "/w/a.py", "file_text": "x = 2"}})
    shown = with_replaced(step, "x = 1")[0]
    assert (shown["text"], shown["was"], shown["now"], "made" in shown) == ("replace /w/a.py", "x = 1", "x = 2", False)
    assert with_replaced(step, None) == step


def test_the_hub_joins_what_the_guard_said_to_the_step_it_was_said_before():
    reader = _Events.__new__(_Events)
    reader.replaced = {"s1": "x = 1"}
    step = {"kind": "ActionEvent", "source": "agent", "thought": [], "tool_name": "file_editor", "id": "s1",
            "action": {"command": "create", "path": "/w/a.py", "file_text": "x = 2"}}
    assert reader._seen_as(step, None)[0]["was"] == "x = 1" and reader.replaced == {}
    assert reader._seen_as({**step, "id": "s2"}, None)[0]["made"] == "x = 2"


def test_a_look_at_the_files_brings_a_waiting_file_back_first_and_says_nothing_about_it():
    first, _, rest = LIST.partition("; ")
    assert "anew.py --settle >/dev/null 2>&1" in first and first.startswith("[ ! -d /workspace/.komet-aside ] ||") and rest.startswith("find . ")


def test_the_image_has_the_program_beside_the_guard():
    assert "--chmod=0555 services/komet-engine/anew.py /opt/komet/anew.py" in (ENGINE / "Dockerfile").read_text(encoding="utf-8")
