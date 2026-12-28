"""`komet task` (cli/komet.py) against the hub's own gateway: the same tasks as the page's, for the signed-in account only.

Exit statuses are komet 0.7.0's: 2 for what cannot be done as typed, 1 for what the hub refused, 3 for no sign-in."""
import asyncio
import importlib.util
import io
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_hub_gateway import PASSWORD
from test_hub_tasks_routes import Hub
from test_hub_tasks_runner import at

from komet.hub.tasks import RUN_LINE

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_cli_tasks", REPO / "cli" / "komet.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

ADDRESS = "http://localhost:3090"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


class Bench:
    def __init__(self, tmp_path, on=True):
        self.hub = Hub(tmp_path, on=on)
        self.client = TestClient(self.hub.app, base_url=ADDRESS)
        self.root, self.env, self.sent = tmp_path, {"KOMET_CLI_STATE": str(tmp_path / "state" / "cli.json"), "TZ": "Europe/Berlin"}, []

    def transport(self, method, url, headers, body, timeout):
        self.sent.append((method, url, json.loads(body) if body else None))
        answer = self.client.request(method, url, headers=headers, content=body)
        return answer.status_code, answer.content

    def run(self, *argv, stdin="", env=None):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), stdin=io.StringIO(stdin), stdout=out, stderr=err, transport=self.transport, env=env or self.env)
        return code, out.getvalue(), err.getvalue()

    def login(self, name="owner@example.org", env=None):
        code, _, err = self.run("login", "--name", name, stdin=PASSWORD + "\n", env=env)
        assert code == 0, err

    def tick(self):
        asyncio.run(self.hub.runner.tick())


@pytest.fixture
def bench(tmp_path):
    made = Bench(tmp_path)
    made.login()
    return made


def test_a_task_is_added_listed_paused_resumed_and_deleted(bench):
    code, out, err = bench.run("task", "add", "every weekday at 7:30", "What is in my calendar today?")
    assert code == 0, err
    assert "Task added: What is in my calendar today? (every weekday at 07:30, Europe/Berlin)." in out
    assert "KOMET does not run your tasks by itself" in out  # the account's switch is off: said at once, not found out later
    assert bench.sent[-2] == ("POST", ADDRESS + "/hub/api/tasks", {"when": "every weekday at 7:30", "text": "What is in my calendar today?",
                                                                   "zone": "Europe/Berlin"})
    code, out, _ = bench.run("task")
    assert code == 0 and "  1  What is in my calendar today?" in out and "every weekday at 07:30 · in a new conversation · on · next " in out
    assert "has not run yet" in out and "Times are in Europe/Berlin." in out
    assert bench.run("task", "pause", "1")[1] == "Paused: What is in my calendar today?\n"
    assert "in a new conversation · off\n" in bench.run("task", "list")[1]
    assert bench.run("task", "resume", "1")[1] == "Turned on: What is in my calendar today?\n"
    assert bench.run("task", "delete", "1")[1] == "Deleted: What is in my calendar today?\n"
    assert "No tasks yet." in bench.run("task")[1]


def test_the_accounts_switch_is_turned_on_and_off_and_the_list_says_which_switch_is_off(bench, tmp_path):
    assert "KOMET does not run your tasks by itself" in bench.run("task")[1]
    code, out, _ = bench.run("task", "auto", "on")
    assert code == 0 and "KOMET runs your tasks at their times." in out and bench.hub.tasks.switch(bench.hub.account("owner@example.org").id)["auto"]
    assert "KOMET does not run your tasks by itself" in bench.run("task", "auto", "off")[1]
    code, _, err = bench.run("task", "auto", "maybe")
    assert code == 2 and "komet task auto on, or komet task auto off." in err
    off = Bench(tmp_path / "off", on=False)
    off.login()
    assert "Tasks are switched off on this KOMET" in off.run("task")[1]
    off.run("task", "add", "every day at 9", "Say hello.")
    code, _, err = off.run("task", "run", "1")
    assert code == 1 and "switched off on this KOMET" in err and off.hub.engine.calls == []


def test_run_now_starts_a_run_whose_message_is_shown_with_a_task_label(bench):
    bench.run("task", "add", "every day at 7:30", "Say good morning.")
    code, out, err = bench.run("task", "run", "1")
    assert code == 0 and out == "KOMET runs it as soon as no other turn is running: Say good morning.\n", err
    assert "waiting to run" in bench.run("task")[1]
    bench.tick()
    (conversation, text, _), = bench.hub.sent()
    assert text == "Say good morning.\n\n" + RUN_LINE and "running now" in bench.run("task")[1]
    code, _, err = bench.run("task", "run", "1")
    assert code == 1 and "already waiting to run, or running" in err
    bench.hub.engine.agent_works(conversation)
    bench.hub.clock.now += 30
    bench.tick()
    assert "ran Dec 26" in bench.run("task")[1]
    code, out, _ = bench.run("session", "show", "1")
    assert code == 0 and "Task  Say good morning.\n      \n      " + RUN_LINE in out and "› Say good morning." not in out
    assert "Done: three files." in out
    typed = bench.client.post("/hub/api/conversations", json={"text": "Hello."}, headers={"authorization": "Bearer " + json.loads(
        Path(bench.env["KOMET_CLI_STATE"]).read_text())["token"], "x-komet-client": "cli"}).json()["id"]
    code, out, _ = bench.run("session", "show", typed)
    assert "› Hello." in out and "Task" not in out  # what the person typed has no label


def test_a_task_komet_made_is_listed_as_off_with_where_it_was_made_and_one_command_turns_it_on(bench):
    token = json.loads(Path(bench.env["KOMET_CLI_STATE"]).read_text())["token"]
    headers = {"authorization": "Bearer " + token, "x-komet-client": "cli"}
    conversation = bench.client.post("/hub/api/conversations", json={"text": "Remind me every morning."}, headers=headers).json()["id"]
    bench.hub.engine.agent_adds_a_task(conversation, 'task-add "every day at 7:30" "Say good morning."')
    code, out, _ = bench.run("session", "show", "1")
    assert "KOMET made a task: Say good morning. (every day at 07:30). It is off until you turn it on" in out  # a note is cut at the window's width
    listed = bench.run("task")[1]
    # The title's own full stop is left out, so the line does not read "morning.; turn it on".
    assert "off: made by KOMET in Remind me every morning; turn it on with `komet task resume 1`" in listed
    assert bench.run("task", "resume", "1")[0] == 0 and " · on · next " in bench.run("task")[1]


def test_a_task_can_be_placed_in_a_project_or_a_conversation_of_ones_own(bench):
    assert bench.run("project", "new", "House")[0] == 0
    code, out, err = bench.run("task", "add", "every day at 9", "Check the heating.", "--project", "House")
    assert code == 0 and "in the project House" in bench.run("task")[1], err
    code, _, err = bench.run("task", "add", "every day at 9", "x", "--project", "Garden")
    assert code == 2 and "No one project matches that" in err
    code, _, err = bench.run("task", "add", "every day at 9", "x", "--project", "House", "--session", "last")
    assert code == 2 and "not both" in err and len(json.loads(bench.run("task", "--json")[1])["tasks"]) == 1


@pytest.mark.parametrize("words,said", [
    (("add", "every day at 9"), 'komet task add "<when>" "<what>"'), (("add", "whenever", "Do it."), "Say when in one of these forms"),
    (("add", "today at 11:00", "Too late."), "That time has passed."), (("pause", "7"), "Which task?"), (("run",), "Which task?"),
    (("delete", "first"), "Which task?"), (("resume", "0"), "Which task?")])
def test_a_mistake_is_answered_in_plain_words_and_changes_nothing(bench, words, said):
    bench.run("task", "add", "every day at 9", "Say hello.")
    code, _, err = bench.run("task", *words)
    listed = json.loads(bench.run("task", "--json")[1])["tasks"]
    assert code == (1 if said.startswith(("Say when", "That time")) else 2) and said in err
    assert [(task["text"], task["paused"]) for task in listed] == [("Say hello.", False)]


def test_another_accounts_tasks_are_not_listed_and_cannot_be_reached_by_number(bench):
    bench.run("task", "add", "every day at 9", "The owner's errand.")
    guest = {"KOMET_CLI_STATE": str(bench.root / "state" / "guest.json")}
    bench.login("guest@example.org", env=guest)
    code, out, _ = bench.run("task", env=guest)
    assert code == 0 and "errand" not in out and "No tasks yet." in out
    code, _, err = bench.run("task", "delete", "1", env=guest)
    assert code == 2 and "Which task?" in err and "The owner's errand." in bench.run("task")[1]


def test_signed_out_it_says_to_sign_in(bench):
    bench.run("logout")
    code, _, err = bench.run("task")
    assert code == 3 and "komet login" in err


def test_the_computers_time_zone_is_read_from_its_own_settings_and_left_out_when_it_cannot_be_told(monkeypatch):
    assert cli.local_zone({"TZ": "America/Chicago"}) == "America/Chicago" and cli.local_zone({"TZ": ":Europe/Berlin"}) == "Europe/Berlin"
    monkeypatch.setattr(cli.os.path, "realpath", lambda path: "/usr/share/zoneinfo/posix/Asia/Tokyo")
    assert cli.local_zone({}) == "Asia/Tokyo" and cli.local_zone({"TZ": "CET-1CEST"}) == "Asia/Tokyo"  # a rule, not a name: not sent
    monkeypatch.setattr(cli.os.path, "realpath", lambda path: "/etc/localtime")
    assert cli.local_zone({}) is None


def test_a_late_run_says_how_late_and_why():
    task = {"last": {"state": "finished", "at": at("2026-12-27 08:00"), "late": 1800.0, "held": "busy", "why": ""}}
    assert ", 30m late (KOMET was busy)" in cli.task_state(task) or "late (KOMET was busy)" in cli.task_state(task)
    missed = {"last": {"state": "missed", "at": at("2026-12-27 14:00"), "late": None, "held": "down",
                       "why": "KOMET was not running at its time, and it was more than 6 hours late."}}
    assert cli.task_state(missed).startswith("missed ") and cli.task_state(missed).endswith("more than 6 hours late.")
    assert cli.task_state({"last": None}) == "has not run yet"


def test_times_are_shown_in_the_tasks_own_zone_whatever_zone_the_terminal_is_in(bench):
    bench.run("task", "add", "every day at 7:30", "Say good morning.")  # from a terminal in Berlin; this test runs in another zone
    for argv in (("task",), ("task", "add", "every day at 7:30", "Say good night.")):
        assert "Dec 27 07:30" in bench.run(*argv)[1]
    assert cli.task_time(at("2026-12-27 06:30"), "Europe/Berlin") == "Dec 27 07:30"
    assert cli.task_time(at("2026-12-27 06:30"), "Nowhere/Else").startswith("Dec 2")  # a zone Python has no list for: this computer's time


def test_the_help_lists_task_with_the_work(bench):
    out = cli.parser().format_help()
    assert "task" in dict(cli.LAYOUT)["Work"] and out.index("Work:") < out.index("\n  task ") < out.index("Account:")
