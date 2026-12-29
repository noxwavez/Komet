"""KOMET's specialists: a hand-off is a step the hub recognises, a child conversation the hub starts, and one report.

What is held here: only the hub starts a specialist, in the same folder and under the same guard; KOMET and a
specialist never work at the same time; the report goes to KOMET once, and never again when it is not known whether
it arrived; a specialist's conversation belongs to no account's list and is reached only through the conversation
that asked for it; and the engine's own `task` tool is never offered."""
import asyncio
import json
import shlex
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI
from test_hub_gateway import BROWSER, KEY, ORIGIN, PASSWORD, FakeEngine, Hub

from komet.hub import accounts as accounts_module
from komet.hub import app as app_module
from komet.hub import team
from komet.hub.accounts import AccountStore
from komet.hub.agent import HOOKS, agent_spec, persona
from komet.hub.app import create_hub
from komet.hub.engine import Engine, web_tools
from komet.hub.keep import Keeper
from komet.hub.store import ConversationStore
from komet.hub.view import view

REPO = Path(__file__).resolve().parents[3]
PROGRAM = REPO / "services" / "komet-engine" / "handoff"
STATUS = "ConversationStateUpdateEvent"


class TeamEngine(FakeEngine):
    """FakeEngine with what a hand-off uses of the real engine, as seen with the real engine: a conversation started
    with its first message, a message id that is saved once, a message's sender, the status written among the events,
    the last answer, and the list of running conversations."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        parts = path.strip("/").split("/")
        body = json.loads(request.content) if request.content and request.headers.get("content-type", "") == "application/json" else None
        mine = (method == "GET" and (path == "/api/conversations/search" or parts[3:] == ["agent_final_response"])) \
            or (method == "POST" and (path == "/api/conversations" or parts[3:] in (["events"], ["pause"], ["interrupt"])))
        if not mine:
            return super().__call__(request)
        assert request.headers["x-session-api-key"] == KEY
        self.calls.append((method, path, body))
        failure = self.fail.get((method, path.rsplit("/", 1)[-1]))
        if failure == "timeout":
            if getattr(self, "taken", False) and method == "POST":  # the engine took it, and the answer was lost
                self._take(parts, body)
            raise httpx.ReadTimeout("slow", request=request)
        if failure == "down":
            raise httpx.ConnectError("down", request=request)
        if isinstance(failure, int):
            return httpx.Response(failure, json={"detail": "secret engine detail " + KEY})
        if path == "/api/conversations/search":
            assert request.url.params["status"] == "running"
            return httpx.Response(200, json={"items": [{"id": name} for name, held in self.conversations.items() if held["status"] == "running"]})
        if len(parts) > 2 and parts[2] not in self.conversations and path != "/api/conversations":
            return httpx.Response(404, json={"detail": "nope"})
        if method == "GET":
            return httpx.Response(200, json={"response": self.conversations[parts[2]].get("answer", "")})
        return self._take(parts, body)

    def _take(self, parts, body):
        if parts[2:] == []:  # a new conversation; one that is there already is given back as it is
            name = body["conversation_id"]
            if name not in self.conversations:
                prompt = self._event("SystemPromptEvent", "agent", system_prompt={"text": "SYSTEM " + KEY})
                laid = getattr(self, "laid_down", {}).pop(name, None)  # a copied history lying there is taken up (test_hub_forks.py)
                self.conversations[name] = {"events": laid or [prompt], "status": "idle", "start": body}
                if body.get("initial_message"):
                    self._message(name, body["initial_message"])
            return httpx.Response(201, json={"id": name})
        held = self.conversations.get(parts[2])
        if held is None:
            return httpx.Response(404, json={"detail": "nope"})
        if parts[3:] == ["interrupt"]:
            if held["status"] == "running":
                self.ends(parts[2], "paused")
                held["events"].append(self._event("InterruptEvent", "user"))
            return httpx.Response(200, json={"success": True})
        if parts[3:] == ["pause"]:
            if held["status"] == "running":
                self.ends(parts[2], "paused")
            return httpx.Response(200, json={"success": True})
        self._message(parts[2], body)
        return httpx.Response(200, json={"success": True})

    def _message(self, name, body):
        held = self.conversations[name]
        if any(event["id"] == body.get("message_id") for event in held["events"]):
            return  # an id is saved once
        event = self._event("MessageEvent", "user", llm_message={"role": "user", "content": body["content"]})
        event["id"] = body.get("message_id") or event["id"]
        if body.get("sender_conversation_id"):
            event["sender"] = "conversation:" + body["sender_conversation_id"].replace("-", "")
        held["events"] += [event, self._event(STATUS, "environment", key="execution_status", value="running")]
        held["status"] = "running"

    def says(self, name, text):
        self.conversations[name]["events"].append(self._event("MessageEvent", "agent", llm_message={"role": "assistant", "content": [
            {"type": "text", "text": text}]}))
        self.conversations[name]["answer"] = text

    def ends(self, name, status="finished", answer=None):
        """The turn of a conversation is over: its last answer, if any, and the status among its events."""
        if answer is not None:
            self.says(name, answer)
        held = self.conversations[name]
        held["events"].append(self._event(STATUS, "environment", key="execution_status", value=status))
        held["status"] = status

    def runs(self, name, command, output, code=0):
        """One terminal step of the agent and what it printed; the step's id."""
        step = self._event("ActionEvent", "agent", thought=[], tool_name="terminal", action={"command": command})
        self.conversations[name]["events"] += [step, self._event(
            "ObservationEvent", "environment", tool_name="terminal", action_id=step["id"],
            observation={"content": [{"type": "text", "text": output}], "is_error": False, "exit_code": code})]
        return step["id"]

    def hands(self, name, who="researcher", task="Find the three sources."):
        """The agent runs `handoff` and the program answers as the real one does; the step's id."""
        return self.runs(name, f"handoff {who} {shlex.quote(task)}", f"Handed to KOMET's {who}: {task}\nEnd your turn now. The report comes to you "
                                                                      "as the next message.")

    def sent(self, name):
        """The requests that sent a message into a conversation."""
        return [body for method, path, body in self.calls if method == "POST" and path == f"/api/conversations/{name}/events"]

    def started(self):
        return [body for method, path, body in self.calls if method == "POST" and path == "/api/conversations"]


class TeamHub(Hub):
    """The gateway as komet-core mounts it: it follows the turns it starts. `again()` is komet-core started again over
    the same records and the same engine."""

    def __init__(self, tmp_path, team_on=True, writing=None, keep=False, browser=False, engine=None):
        self.engine = engine or TeamEngine()
        self.accounts = AccountStore(tmp_path / "hub" / "accounts.sqlite")
        self.conversations = ConversationStore(tmp_path / "hub" / "conversations.sqlite")
        if engine is None:
            self.accounts.add("owner@example.org", PASSWORD, admin=True)
            self.accounts.add("guest@example.org", PASSWORD)
        self.engine_client = Engine("http://komet-engine:8000", KEY, transport=httpx.MockTransport(self.engine))
        self.keeper = Keeper(tmp_path / "hub" / "keep", self.engine_client) if keep else None
        self.tmp_path, self.options = tmp_path, {"team_on": team_on, "writing": writing, "keep": keep, "browser": browser}
        self.hub = create_hub(accounts=self.accounts, conversations=self.conversations, origin=ORIGIN + ",http://127.0.0.1:3090",
                              engine=self.engine_client, keeper=self.keeper, model="komet-gemma-32k", model_url="http://komet-ollama:11434/v1",
                              writing=writing, browser=browser, team=team_on, follow=True)
        self.app = FastAPI()
        self.app.mount("/hub", self.hub)

    def again(self, **changed):
        self.accounts.close()
        self.conversations.close()
        return TeamHub(self.tmp_path, **{**self.options, **changed}, engine=self.engine)

    def rows(self, parent):
        return self.conversations.handoffs(parent)

    def close(self):
        self.accounts.close()
        self.conversations.close()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)
    monkeypatch.setattr(app_module, "EVERY", 0.005)  # the follower looks often, so a test does not wait
    monkeypatch.setattr(team, "APART", 0.005)


@pytest.fixture
def hub(tmp_path):
    made = TeamHub(tmp_path)
    yield made
    made.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def until(check, what="it"):
    for _ in range(600):
        if check():
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"waited in vain for {what}")


async def quiet(hub, name):
    """The follower has nothing more to do in this conversation."""
    await until(lambda: name not in hub.hub.state.following, "the follower to end")


async def begin(client, text="Find out and write it up."):
    answer = await client.post("/hub/api/conversations", json={"text": text}, headers=BROWSER)
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


async def read(client, name):
    answer = await client.get(f"/hub/api/conversations/{name}/events")
    assert answer.status_code == 200, answer.text
    return answer.json()


async def handed(hub, client, who="researcher", task="Find the three sources.", parent=None):
    """A conversation in which KOMET handed work on and ended its turn, and the specialist has been started."""
    parent = parent or await begin(client)
    step = hub.engine.hands(parent, who, task)
    hub.engine.ends(parent, answer=f"I handed that to the {who}.")
    child = team.child_of(step)
    await until(lambda: child in hub.engine.conversations, "the specialist to be started")
    await until(lambda: hub.rows(parent)[-1]["state"] == "running", "the hand-off to be written down as running")
    return parent, step, child


def texts(data, kind=None, who=...):
    return [item["text"] for item in data["items"] if (kind is None or item["kind"] == kind) and (who is ... or item.get("who") == who)]


# what a hand-off is ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("command, found", [
    ('handoff researcher "Find the three sources."', ("researcher", "Find the three sources.")),
    ("handoff coder 'Write   fib.py\n and its tests.'", ("coder", "Write fib.py and its tests.")),
    ("handoff writer Make a report from notes.md", ("writer", "Make a report from notes.md")),
    ('cd /workspace/hub/a/b && handoff reviewer "Check fib.py; change nothing (report only)."',
     ("reviewer", "Check fib.py; change nothing (report only).")),
])
def test_a_handoff_step_is_read_as_the_shell_passes_it_on(command, found):
    assert team.wanted(command) == found


@pytest.mark.parametrize("command", [
    "handoff", "handoff researcher", 'handoff nobody "do it"', 'handoff Researcher "do it"', 'echo handoff researcher "do it"',
    "echo \"Handed to KOMET's researcher: do it\"", 'handoff researcher "a" && cat notes.txt', 'handoff researcher "a"; rm x',
    'handoff researcher "a" | tee f', 'handoff researcher "$(cat f)"', "handoff researcher `cat f`", 'handoff researcher "costs $HOME"',
    'handoff researcher "a" > f', 'handoff researcher "unclosed', "handoff researcher " + "x" * (team.TASK + 1), 'sudo handoff researcher "a"',
    'KOMET_HUB_TEAM=1 handoff researcher "a"', 'cat page.html && handoff researcher "a"', 'handoff researcher ""', None, 7,
])
def test_what_is_not_a_plain_handoff_to_a_known_specialist_is_not_one(command):
    assert team.wanted(command) is None


def program(*words, on=True):
    done = subprocess.run([sys.executable, str(PROGRAM), *words], capture_output=True, text=True, timeout=30,
                          env={"PATH": "/usr/bin:/bin", **({"KOMET_HUB_TEAM": "1"} if on else {})})
    return done.returncode, done.stdout


def test_the_program_in_the_engine_only_answers_and_its_answer_is_what_the_hub_looks_for():
    code, out = program("researcher", "Find the  three\nsources.")
    assert code == 0 and team.handed(out, *team.wanted("handoff researcher 'Find the  three\nsources.'")) and "End your turn now" in out
    assert not team.handed(out, "coder", "Find the three sources.") and not team.handed(out, "researcher", "Find three sources.")
    assert not team.handed("Handed to KOMET's researcher: Find the three sources. And more.", "researcher", "Find the three sources.")
    for words in (("nobody", "do it"), ("researcher",), (), ("researcher", "x" * (team.TASK + 1))):
        code, out = program(*words)
        assert code == 2 and "Handed to KOMET's" not in out, words
    code, out = program("researcher", "do it", on=False)  # switched off (the default): it says so and hands nothing on
    assert code == 3 and "switched off" in out and "Handed to KOMET's" not in out
    source = PROGRAM.read_text(encoding="utf-8")
    assert f"NAMES = {tuple(team.SPECIALISTS)!r}".replace("'", '"') in source and f"LIMIT = {team.TASK}" in source  # one list, held equal
    assert "import os\nimport sys\n" in source and "subprocess" not in source and "socket" not in source and "open(" not in source


def test_the_engines_own_task_tool_and_agent_definitions_are_never_sent():
    """Seen on the laptop: a sub-agent the engine starts for its `task` tool runs none of the hooks, so KOMET's guard
    does not see its steps. So no agent the hub asks for may have that tool, and no definitions for it are sent."""
    made = [agent_spec(model="m", model_url="http://o/v1", internet=internet, browser=browser, stream=stream,
                       team=team.told() if on else "")
            for internet in (False, True) for browser in (False, True) for stream in (False, True)
            for on in (False, True)]
    made += [team.spec(name, model="m", model_url="http://o/v1", context=32768, internet=internet, browser=browser, stream=True)
             for name in team.SPECIALISTS for internet in (False, True) for browser in (False, True)]
    for spec in made:
        names = [tool["name"] for tool in spec["tools"]]
        assert set(names) <= {"terminal", "file_editor", "browser_tool_set"} and names[:2] == ["terminal", "file_editor"], names
        whole = json.dumps(spec)
        for banned in ("task_tool_set", "agent_definitions", "TaskToolSet", "delegate", '"name": "task"'):
            assert banned not in whole, banned
        assert set(spec) - {"mcp_config"} == {"kind", "llm", "tools", "persona", "condenser"} and spec["kind"] == "Agent"
        assert spec["mcp_config"] in (web_tools(), web_tools(internet=False))  # KOMET's own tools and no others


def test_komet_is_told_of_its_specialists_only_when_they_are_on_and_a_specialist_is_told_it_has_none():
    assert "handoff" not in persona() and "specialist" not in persona()
    told = persona(team=team.told())
    assert '`handoff <name> "<the task>"`' in told and "end your turn at once" in told and f"at most {team.LIMIT} for one message" in told
    assert "do small things yourself" in told and "what was not checked" in told and team.MARK not in told
    for name in team.SPECIALISTS:
        assert f"`{name}`" in told
        mine = team.persona(name, internet=True, browser=True)
        assert mine.startswith(f"You are the {name} {team.MARK}") and "`handoff` does nothing for you" in mine and "remember" not in mine
        assert "what you did not check" in mine and "each by its name in the current folder" in mine and "{" not in mine
        assert ("browser_navigate" in mine) is (name == "researcher")  # the browser is the researcher's alone
        assert "browser_" not in team.persona(name, internet=True, browser=False)
        tools = [tool["name"] for tool in team.spec(name, model="m", model_url="http://o/v1", context=32768, browser=True)["tools"]]
        assert tools == ["terminal", "file_editor"] + (["browser_tool_set"] if name == "researcher" else [])
    assert "Change nothing unless the task asks you to" in team.persona("reviewer")


def test_a_message_another_conversation_sent_is_not_shown_as_the_persons():
    words = {"content": [{"type": "text", "text": "Report from the coder:"}]}
    event = {"kind": "MessageEvent", "source": "user", "timestamp": "t", "llm_message": words}
    assert view(event)[0]["kind"] == "user" and view({**event, "sender": "conversation:abc"}) == []


def test_a_handoff_is_written_down_once_and_only_one_caller_can_move_it(tmp_path):
    store = ConversationStore(tmp_path / "c.sqlite")
    row = {"step": "s1", "parent": "p", "account": "a", "folder": "/workspace/hub/a/p", "who": "coder", "task": "t", "turn": "m1", "child": "c1"}
    assert store.add_handoff(**row) is True and store.add_handoff(**{**row, "task": "another"}) is False  # the step is its key
    assert [(found["task"], found["state"], found["told"]) for found in store.handoffs("p")] == [("t", "asked", 0)]
    assert store.move_handoff("s1", "asked", "starting") is True and store.move_handoff("s1", "asked", "starting") is False
    assert store.move_handoff("s1", ("starting", "running"), "stopping", "stop") is True and store.handoffs("p")[0]["why"] == "stop"
    assert store.open_handoffs() == [("a", "p")]
    assert store.note_handoff("s1", "2026-12-26T08:00:01") == "2026-12-26T08:00:01" and store.note_handoff("s1", "later") == "2026-12-26T08:00:01"
    assert store.move_handoff("s1", "stopping", "cancelled", "stop") and store.open_handoffs() == []
    store.told_handoffs(["s1"])
    assert store.handoffs("p")[0]["told"] == 1 and store.whose("p") is None
    store.remove("p")
    assert store.handoffs("p") == []
    store.close()


# the whole way --------------------------------------------------------------------------------------------------------------

def test_a_handoff_starts_a_specialist_in_the_same_folder_under_the_guard_and_its_report_goes_to_komet_once(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            folder = hub.engine.conversations[parent]["start"]["workspace"]["working_dir"]
            step = hub.engine.hands(parent, "researcher", "Find the three sources and write notes.md.")
            await asyncio.sleep(0.05)
            assert len(hub.engine.started()) == 1 and hub.rows(parent)[0]["state"] == "asked"  # KOMET's turn has not ended: nothing starts
            data = await read(client, parent)
            assert data["working"] is True and data["who"] is None
            hub.engine.ends(parent, answer="I handed the search to the researcher.")
            child = team.child_of(step)
            await until(lambda: child in hub.engine.conversations, "the specialist to be started")

            start = hub.engine.started()[1]
            assert start["conversation_id"] == child and start["workspace"] == {"kind": "LocalWorkspace", "working_dir": folder}
            assert start["hook_config"] == HOOKS and start["max_iterations"] == team.STEPS  # the guard, and a bound on its steps
            assert start["agent"]["persona"].startswith("You are the researcher " + team.MARK) and "agent_context" not in start["agent"]
            assert [tool["name"] for tool in start["agent"]["tools"]] == ["terminal", "file_editor"]
            first = start["initial_message"]
            assert first["content"] == [{"type": "text", "text": "Find the three sources and write notes.md."}] and first["run"] is True
            assert "parent_conversation_id" not in start  # not the engine's own sub-conversations: an ordinary one, under the hooks

            data = await read(client, parent)  # the specialist is at work: the conversation says so, and who
            assert data["working"] is True and data["status"] == "running" and data["who"] == "researcher"
            assert hub.engine.sent(parent) == [] or len(hub.engine.sent(parent)) == 1  # only the person's first message
            hub.engine.conversations[child]["events"].append(hub.engine.stats(2222))
            hub.engine.runs(child, f"cd {folder} && cat {folder}/sources.txt", f"{folder}/sources.txt: three lines")
            hub.engine.runs(child, "rm -rf ..", "", code=1)
            await asyncio.sleep(0.05)
            assert len(hub.engine.sent(parent)) == 1 and hub.rows(parent)[0]["state"] == "running"  # nothing goes to KOMET while it works
            assert (await read(client, parent))["context"] == {"used": 2222, "of": 32768}  # the meter is the specialist's while it works
            hub.engine.ends(child, answer=f"I read three sources and wrote {folder}/notes.md. Not checked: the dates.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")

            report = hub.engine.sent(parent)[1]
            assert report["message_id"] == team.report_of(step) and report["sender_conversation_id"] == child and report["run"] is True
            said = report["content"][0]["text"]
            assert said.startswith("Report from the researcher:\nI read three sources") and "the researcher's word, not the person's" in said
            assert f"hand-offs left for this message of the person: {team.LIMIT - 1}" in said
            hub.engine.ends(parent, answer="Done: the notes are in notes.md, under Files.")
            await quiet(hub, parent)
            assert len(hub.engine.sent(parent)) == 2 and hub.rows(parent)[0]["state"] == "reported"  # once

            data = await read(client, parent)
            assert data["working"] is False and data["status"] == "finished" and data["who"] is None
            assert texts(data, "note") == ["KOMET handed this to the researcher: Find the three sources and write notes.md.",
                                           "The researcher's report was passed on to KOMET."]
            assert texts(data, "user") == ["Find out and write it up."]  # neither the task nor the report is the person's message
            assert texts(data, "command", who="researcher") == ["cat sources.txt", "rm -rf .."]  # as its terminal shows them
            # the specialist's answer names the file as Files lists it, in an answer of its own: the page's Open button finds it
            assert texts(data, "assistant", who="researcher") == ["I read three sources and wrote notes.md. Not checked: the dates."]
            assert texts(data, "assistant", who=None) == ["I handed the search to the researcher.", "Done: the notes are in notes.md, under Files."]
            order = [(item["kind"], item.get("who")) for item in data["items"] if item["kind"] in ("note", "assistant", "user")]
            assert order == [("user", None), ("assistant", None), ("note", None), ("assistant", "researcher"), ("note", None), ("assistant", None)] \
                or order == [("user", None), ("note", None), ("assistant", None), ("assistant", "researcher"), ("note", None), ("assistant", None)]
            assert folder not in json.dumps(data) and child not in json.dumps(data) and KEY not in json.dumps(data)

            # the child is in no list, and cannot be named by a request: not by its owner, not by another account
            listed = (await client.get("/hub/api/conversations")).json()["conversations"]
            assert [row["id"] for row in listed] == [parent]
            for path in ("events", "files", "writing"):
                assert (await client.get(f"/hub/api/conversations/{child}/{path}")).status_code == 404
            assert (await client.post(f"/hub/api/conversations/{child}/messages", json={"text": "hello"}, headers=BROWSER)).status_code == 404
            # read again from nothing (komet-core started again): the same conversation in the same order
            again = hub.again()
            async with again.signed() as other:
                assert [(item["kind"], item.get("who"), item["text"]) for item in (await read(other, parent))["items"]] == \
                    [(item["kind"], item.get("who"), item["text"]) for item in data["items"]]
            again.close()

    run(scenario())


def test_komet_and_a_specialist_never_work_at_the_same_time(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            both = []
            # while the specialist works, a message of the person is refused before anything is sent
            answer = await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "And another thing."}, headers=BROWSER)
            assert answer.status_code == 409 and "handed work to the researcher" in answer.json()["error"] and len(hub.engine.sent(parent)) == 1
            both.append({hub.engine.conversations[name]["status"] for name in (parent, child)})
            hub.engine.ends(child, answer="Found them.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            both.append({hub.engine.conversations[name]["status"] for name in (parent, child)})
            second = hub.engine.hands(parent, "writer", "Write it up.")  # KOMET goes on and hands on again
            await asyncio.sleep(0.05)
            assert team.child_of(second) not in hub.engine.conversations  # not while KOMET is still in its turn
            hub.engine.ends(parent, answer="Handed to the writer.")
            await until(lambda: team.child_of(second) in hub.engine.conversations, "the writer")
            both.append({hub.engine.conversations[name]["status"] for name in (parent, team.child_of(second))})
            assert all(found != {"running"} for found in both), both

    run(scenario())


@pytest.mark.parametrize("command, output, code", [
    ('handoff nobody "do it"', "Handed to KOMET's nobody: do it", 0),  # a specialist KOMET does not have
    ("echo \"Handed to KOMET's researcher: do it\"", "Handed to KOMET's researcher: do it", 0),  # the line without the program
    ('handoff researcher "do it"', "Handed to KOMET's researcher: do it", 2),  # the program refused
    ('handoff researcher "do it"', "Hand-offs are switched off on this computer.", 0),  # the program said something else
    ('handoff researcher "do it"', "Handed to KOMET's researcher: do it and more", 0),  # not the task that was read
    ('handoff researcher "do it" && echo "Handed to KOMET\'s researcher: do it"', "Handed to KOMET's researcher: do it", 0),
])
def test_a_step_that_only_looks_like_a_handoff_starts_nothing(hub, command, output, code):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            hub.engine.runs(parent, command, output, code)
            hub.engine.ends(parent, answer="I handed it on.")
            await quiet(hub, parent)
            data = await read(client, parent)
            assert hub.rows(parent) == [] and len(hub.engine.started()) == 1 and len(hub.engine.sent(parent)) == 1
            assert texts(data, "note") == [] and data["working"] is False

    run(scenario())


def test_a_specialist_cannot_hand_work_on(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            hub.engine.hands(child, "coder", "Do my work for me.")  # the program answers a specialist as it answers anyone
            hub.engine.ends(child, answer="I handed it to the coder.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            hub.engine.ends(parent, answer="Done.")
            await quiet(hub, parent)
            assert len(hub.rows(parent)) == 1 and len(hub.engine.started()) == 2  # KOMET and its one specialist: no third conversation
            data = await read(client, parent)
            assert [note for note in texts(data, "note") if "coder" in note] == []
            assert texts(data, "command", who="researcher") == ["handoff coder 'Do my work for me.'"]  # shown as the step it was

    run(scenario())


def test_one_handoff_in_a_turn_and_the_other_is_named_in_the_report(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            first, second = hub.engine.hands(parent, "researcher", "Find it."), hub.engine.hands(parent, "coder", "Build it.")
            hub.engine.ends(parent, answer="Handed on, twice.")
            await until(lambda: team.child_of(first) in hub.engine.conversations, "the researcher")
            hub.engine.ends(team.child_of(first), answer="Found it.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            await until(lambda: hub.rows(parent)[0]["state"] == "reported", "the report to be written down as sent")
            assert team.child_of(second) not in hub.engine.conversations and hub.rows(parent)[1]["state"] == "extra"
            said = hub.engine.sent(parent)[1]["content"][0]["text"]
            assert "your hand-off to the coder in the same turn was not carried out (one in a turn)" in said
            hub.engine.ends(parent, answer="Done.")
            await quiet(hub, parent)
            assert "Not handed on to the coder: one hand-off in a turn. KOMET is told with the report." in texts(await read(client, parent), "note")
            # KOMET was told with the report: the person's next message does not say it again
            assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Thanks."}, headers=BROWSER)).status_code == 202
            assert hub.engine.sent(parent)[2]["content"][0]["text"] == "Thanks."

    run(scenario())


def test_a_fourth_handoff_for_one_message_is_refused_once_and_a_new_message_of_the_person_starts_the_count_again(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            for n in range(team.LIMIT):
                step = hub.engine.hands(parent, "coder", f"Part {n}.")
                hub.engine.ends(parent, answer="Handed on.")
                await until(lambda: team.child_of(step) in hub.engine.conversations, "a specialist")
                hub.engine.ends(team.child_of(step), answer=f"Part {n} done.")
                await until(lambda: len(hub.engine.sent(parent)) == n + 2, "its report")
            assert "no hand-offs are left for this message of the person" in hub.engine.sent(parent)[-1]["content"][0]["text"]
            fourth = hub.engine.hands(parent, "coder", "One more.")
            hub.engine.ends(parent, answer="Handed on.")
            await until(lambda: len(hub.engine.sent(parent)) == team.LIMIT + 2, "the refusal")
            refusal = hub.engine.sent(parent)[-1]
            assert "was not carried out" in refusal["content"][0]["text"] and f"At most {team.LIMIT} hand-offs" in refusal["content"][0]["text"]
            assert refusal["message_id"] == team.report_of(fourth) and "sender_conversation_id" not in refusal
            fifth = hub.engine.hands(parent, "coder", "And one more.")  # KOMET tries again: it is not told in a loop
            hub.engine.ends(parent, answer="Handed on.")
            await quiet(hub, parent)
            assert len(hub.engine.sent(parent)) == team.LIMIT + 2 and len(hub.engine.started()) == 1 + team.LIMIT
            assert team.child_of(fourth) not in hub.engine.conversations and team.child_of(fifth) not in hub.engine.conversations
            assert [(row["state"], row["why"]) for row in hub.rows(parent)[-2:]] == [("reported", "limit"), ("cancelled", "limit")]
            data = await read(client, parent)
            assert data["working"] is False
            assert texts(data, "note")[-3:] == [
                f"Not handed on to the coder: KOMET has had its {team.LIMIT} hand-offs for this message. KOMET was told.",
                "KOMET handed this to the coder: And one more.",
                f"Not handed on to the coder: KOMET has had its {team.LIMIT} hand-offs for this message."]
            assert texts(data, "user") == ["Find out and write it up."]  # the refusal is KOMET's to read, not a message of the person

            # the person writes again: KOMET is told what was dropped, and has its hand-offs again
            assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Go on."}, headers=BROWSER)).status_code == 202
            assert hub.engine.sent(parent)[-1]["content"][0]["text"].startswith("Go on.\n\n[KOMET: the hand-off to the coder did not finish (")
            again = hub.engine.hands(parent, "reviewer", "Check it.")
            hub.engine.ends(parent, answer="Handed on.")
            await until(lambda: team.child_of(again) in hub.engine.conversations, "the reviewer")

    run(scenario())


def test_a_handoff_asked_for_in_a_turn_that_was_stopped_or_failed_is_not_carried_out(hub):
    async def scenario():
        async with hub.signed() as client:
            for status in ("paused", "error", "stuck"):
                parent = await begin(client)
                step = hub.engine.hands(parent)
                hub.engine.ends(parent, status)
                await quiet(hub, parent)
                assert team.child_of(step) not in hub.engine.conversations and [row["state"] for row in hub.rows(parent)] == ["cancelled"], status
                assert "Not handed on to the researcher: KOMET's turn did not end as it should." in texts(await read(client, parent), "note")

    run(scenario())


def test_a_message_of_the_person_before_the_specialist_started_drops_the_handoff_and_tells_komet(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            step = hub.engine.hands(parent)  # KOMET is still in its turn
            await until(lambda: len(hub.rows(parent)) == 1, "the hand-off to be written down")
            answer = await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Wait, do it yourself."}, headers=BROWSER)
            assert answer.status_code == 202
            assert hub.engine.sent(parent)[-1]["content"][0]["text"] == (
                "Wait, do it yourself.\n\n[KOMET: the hand-off to the researcher did not finish (the person wrote before it started). "
                "Do not wait for a report.]")
            hub.engine.ends(parent, answer="I did it myself.")
            await quiet(hub, parent)
            assert team.child_of(step) not in hub.engine.conversations
            assert [(row["state"], row["why"]) for row in hub.rows(parent)] == [("cancelled", "message")]

    run(scenario())


# who may reach a specialist ---------------------------------------------------------------------------------------------------

def test_another_account_can_neither_see_nor_stop_a_specialist(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            parent, step, child = await handed(hub, client)
            before = len(hub.engine.calls)
            for name in (parent, child):
                assert (await guest.get(f"/hub/api/conversations/{name}/events")).status_code == 404
                assert (await guest.get(f"/hub/api/conversations/{name}/writing")).status_code == 404
                assert (await guest.post(f"/hub/api/conversations/{name}/stop", json={}, headers=BROWSER)).status_code == 404
                assert (await guest.delete(f"/hub/api/conversations/{name}", headers=BROWSER)).status_code == 404
                assert (await guest.post(f"/hub/api/conversations/{name}/messages", json={"text": "x"}, headers=BROWSER)).status_code == 404
            assert (await guest.get("/hub/api/conversations")).json()["conversations"] == []
            asked = [call for call in hub.engine.calls[before:] if call[0] != "GET"]
            assert asked == [] and hub.engine.conversations[child]["status"] == "running" and hub.rows(parent)[0]["state"] == "running"
            # the owner's own Stop, on the conversation it can name, is what stops it
            assert (await client.post(f"/hub/api/conversations/{child}/stop", json={}, headers=BROWSER)).status_code == 404
            assert hub.engine.conversations[child]["status"] == "running"

    run(scenario())


def test_stop_during_the_specialist_stops_it_and_passes_nothing_on(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            hub.engine.runs(child, "ls", "a.txt")
            assert (await client.post(f"/hub/api/conversations/{parent}/stop", json={}, headers=BROWSER)).status_code == 202
            assert hub.engine.conversations[child]["status"] == "paused"
            await quiet(hub, parent)
            assert [(row["state"], row["why"]) for row in hub.rows(parent)] == [("cancelled", "stop")] and len(hub.engine.sent(parent)) == 1
            data = await read(client, parent)
            assert data["working"] is False and data["who"] is None
            assert texts(data, "note")[-1] == "Stopped. The researcher's work was not passed on to KOMET."
            assert texts(data, "command", who="researcher") == ["ls"]  # what it did until then stays in the conversation
            # the person writes again: KOMET is told, once, that no report is coming
            for text in ("Go on without it.", "And then?"):
                assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": text}, headers=BROWSER)).status_code == 202
                hub.engine.ends(parent, answer="Yes.")
                await quiet(hub, parent)
            assert [body["content"][0]["text"] for body in hub.engine.sent(parent)[1:]] == [
                "Go on without it.\n\n[KOMET: the hand-off to the researcher did not finish (the person stopped it). Do not wait for a report.]",
                "And then?"]
            assert len(hub.engine.started()) == 2

    run(scenario())


def test_stop_before_the_hub_has_read_the_handoff_starts_nothing(hub, monkeypatch):
    """The agent handed work on and its turn ended between two looks of the hub; the person, who still sees KOMET at
    work, presses Stop. The hand-off is read only afterwards, in a turn the engine calls finished."""
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            await until(lambda: hub.engine.conversations[parent]["events"], "the turn")
            monkeypatch.setattr(app_module, "EVERY", 0.2)
            await asyncio.sleep(0.02)
            step = hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            assert hub.rows(parent) == []  # not read yet
            assert (await client.post(f"/hub/api/conversations/{parent}/stop", json={}, headers=BROWSER)).status_code == 202
            await read(client, parent)
            await quiet(hub, parent)
            assert team.child_of(step) not in hub.engine.conversations and [row["state"] for row in hub.rows(parent)] == ["cancelled"]
            # a message of the person ends the Stop: a hand-off in the next turn is carried out
            assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Do hand it on."}, headers=BROWSER)).status_code == 202
            again = hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            await until(lambda: team.child_of(again) in hub.engine.conversations, "the specialist")

    run(scenario())


def test_stop_while_the_report_is_on_its_way_stops_the_turn_the_report_begins(hub, monkeypatch):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            going, go, send = asyncio.Event(), asyncio.Event(), hub.engine_client.send

            async def slow(*words, **named):
                going.set()
                await go.wait()
                await send(*words, **named)
            monkeypatch.setattr(hub.engine_client, "send", slow)
            hub.engine.ends(child, answer="Found them.")
            await asyncio.wait_for(going.wait(), 2)
            assert (await client.post(f"/hub/api/conversations/{parent}/stop", json={}, headers=BROWSER)).status_code == 202
            go.set()
            await quiet(hub, parent)
            assert len(hub.engine.sent(parent)) == 2 and hub.engine.conversations[parent]["status"] == "paused"
            data = await read(client, parent)
            assert data["working"] is False and data["status"] == "paused"

    run(scenario())


def test_stop_while_a_specialist_is_being_started_stops_it_once_it_is_there(hub, monkeypatch):
    """The engine is slow to answer the start; when it does, the specialist says "idle" for a moment before it begins."""
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            going, go, start = asyncio.Event(), asyncio.Event(), hub.engine_client.start

            async def slow(*words, **named):
                going.set()
                await go.wait()
                await start(*words, **named)
                hub.engine.conversations[words[0]]["status"] = "idle"
            monkeypatch.setattr(hub.engine_client, "start", slow)
            step = hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            await asyncio.wait_for(going.wait(), 2)
            assert (await client.post(f"/hub/api/conversations/{parent}/stop", json={}, headers=BROWSER)).status_code == 202
            go.set()
            child = team.child_of(step)
            await until(lambda: child in hub.engine.conversations, "the specialist")
            await asyncio.sleep(0.05)
            assert hub.rows(parent)[0]["state"] == "stopping"  # "idle" is not taken for its end yet
            refused = await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Go on."}, headers=BROWSER)
            assert refused.status_code == 409 and len(hub.engine.sent(parent)) == 1
            hub.engine.conversations[child]["status"] = "running"  # it begins after all
            await quiet(hub, parent)
            assert hub.engine.conversations[child]["status"] == "paused" and hub.rows(parent)[0]["state"] == "cancelled"
            assert len(hub.engine.sent(parent)) == 1

    run(scenario())


def test_a_message_the_engine_refused_does_not_lose_what_komet_must_be_told(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            await client.post(f"/hub/api/conversations/{parent}/stop", json={}, headers=BROWSER)
            await quiet(hub, parent)
            hub.engine.fail[("POST", "events")] = "down"
            assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Go on."}, headers=BROWSER)).status_code == 502
            del hub.engine.fail[("POST", "events")]
            assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Go on."}, headers=BROWSER)).status_code == 202
            assert "the hand-off to the researcher did not finish (the person stopped it)" in hub.engine.sent(parent)[-1]["content"][0]["text"]

    run(scenario())


def test_deleting_the_conversation_deletes_its_specialists_in_the_engine_first(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            hub.engine.ends(child, answer="Found them.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            second = hub.engine.hands(parent, "coder", "Build it.")
            hub.engine.ends(parent, answer="Handed on.")
            await until(lambda: team.child_of(second) in hub.engine.conversations, "the coder")  # one over, one at work
            assert (await client.delete(f"/hub/api/conversations/{parent}?working=stop", headers=BROWSER)).status_code == 200  # one is at work
            deleted = [path.rsplit("/", 1)[-1] for method, path, _ in hub.engine.calls if method == "DELETE" and "/conversations/" in path]
            assert deleted == [child, team.child_of(second), parent] and hub.engine.conversations == {}
            assert hub.rows(parent) == [] and parent not in hub.hub.state.following
            await asyncio.sleep(0.05)
            assert hub.engine.conversations == {}  # and nothing is started for it afterwards

    run(scenario())


def test_a_conversation_whose_specialist_is_at_work_is_deleted_only_when_the_request_says_so(hub):
    """KOMET's own turn is over by then, so the engine alone would say that nothing is at work."""
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            address = f"/hub/api/conversations/{parent}"
            assert hub.engine.conversations[parent]["status"] == "finished"
            for task in list(hub.hub.state.following.values()):
                task.cancel()  # so that the state set here stands still
            await asyncio.sleep(0)
            for state in ("asked", "running"):  # about to be started, and at work
                assert hub.conversations.move_handoff(step, hub.rows(parent)[0]["state"], state)
                answer = await client.delete(address, headers=BROWSER)
                assert answer.status_code == 409 and answer.json()["working"] is True, state
            assert {parent, child} <= set(hub.engine.conversations) and len(hub.rows(parent)) == 1  # nothing was touched
            assert (await client.delete(address + "?working=stop", headers=BROWSER)).json()["removed"] is True
            assert hub.engine.conversations == {} and hub.rows(parent) == []

    run(scenario())


def test_a_conversation_whose_specialist_is_done_is_deleted_without_a_second_question(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            hub.engine.ends(child, answer="Found them.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            hub.engine.ends(parent, answer="Done.")
            await quiet(hub, parent)
            assert (await client.delete(f"/hub/api/conversations/{parent}", headers=BROWSER)).status_code == 200
            assert hub.engine.conversations == {}

    run(scenario())


def test_the_list_marks_a_conversation_as_working_while_its_specialist_is_and_as_new_when_komet_has_answered(hub):
    async def scenario():
        async with hub.signed() as client:
            async def marks():
                return (await client.get("/hub/api/turns")).json()
            parent, _, child = await handed(hub, client)  # KOMET's own turn is over, the specialist's is not
            assert await marks() == {"working": [parent], "new": []}
            assert (await read(client, parent))["working"] is True
            assert await marks() == {"working": [parent], "new": []}  # looking at it does not end the note, and the specialist is not named
            hub.engine.ends(child, answer="Found them.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            assert await marks() == {"working": [parent], "new": []}
            hub.engine.ends(parent, answer="Done.")
            await quiet(hub, parent)
            assert await marks() == {"working": [], "new": [parent]}
            await read(client, parent)
            assert await marks() == {"working": [], "new": []}

    run(scenario())


def test_a_specialists_conversation_is_never_listed_found_pinned_or_renamed(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            assert child in hub.engine.conversations
            title = hub.conversations.list(hub.rows(parent)[0]["account"])[0]["title"]
            for path in ("/hub/api/conversations", "/hub/api/search?q=", "/hub/api/search?q=" + title.split()[0], "/hub/api/search?q=sources"):
                answer = await client.get(path)
                assert answer.status_code == 200 and child not in answer.text, path
            assert [row["id"] for row in (await client.get("/hub/api/conversations")).json()["conversations"]] == [parent]
            for change in ({"title": "Mine"}, {"pinned": True}):
                assert (await client.put(f"/hub/api/conversations/{child}", json=change, headers=BROWSER)).status_code == 404
            assert (await client.delete(f"/hub/api/conversations/{child}?working=stop", headers=BROWSER)).status_code == 404
            assert child in hub.engine.conversations

    run(scenario())


def test_deleting_while_a_specialist_is_being_started_leaves_none_behind(hub, monkeypatch):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            going, go, start = asyncio.Event(), asyncio.Event(), hub.engine_client.start

            async def slow(*words, **named):
                going.set()
                await go.wait()
                await start(*words, **named)
            monkeypatch.setattr(hub.engine_client, "start", slow)
            hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            await asyncio.wait_for(going.wait(), 2)
            deleting = asyncio.create_task(client.delete(f"/hub/api/conversations/{parent}?working=stop", headers=BROWSER))
            await asyncio.sleep(0.05)
            assert not deleting.done()  # it waits for the start to be answered, so that there is something to delete
            go.set()
            assert (await deleting).status_code == 200
            await asyncio.sleep(0.05)
            assert hub.engine.conversations == {} and hub.rows(parent) == [] and parent not in hub.hub.state.following

    run(scenario())


# what is not known is not done twice ----------------------------------------------------------------------------------------

def test_a_report_whose_arrival_is_not_known_is_not_sent_again_and_the_conversation_says_so(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            hub.engine.fail[("POST", "events")] = "timeout"
            hub.engine.ends(child, answer="Found them: in notes.md.")
            await quiet(hub, parent)
            assert [(row["state"], row["why"]) for row in hub.rows(parent)] == [("uncertain", "report")] and len(hub.engine.sent(parent)) == 2
            del hub.engine.fail[("POST", "events")]
            data = await read(client, parent)
            await asyncio.sleep(0.05)
            assert len(hub.engine.sent(parent)) == 2  # not again, however often the conversation is read
            assert data["working"] is False and texts(data, "note")[-1] == (
                "It is not known whether the researcher's report reached KOMET. It was not sent again: read the report above and "
                "tell KOMET how to go on.")
            assert texts(data, "assistant", who="researcher") == ["Found them: in notes.md."]  # the report itself is there to read
            assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Go on."}, headers=BROWSER)).status_code == 202
            told = hub.engine.sent(parent)[-1]["content"][0]["text"]
            assert "the hand-off to the researcher did not finish (its report may not have reached you)" in told

    run(scenario())


def test_a_report_the_engine_refused_is_not_sent_again_either(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            hub.engine.fail[("POST", "events")] = 500
            hub.engine.ends(child, answer="Found them.")
            await quiet(hub, parent)
            assert [(row["state"], row["why"]) for row in hub.rows(parent)] == [("failed", "report")] and len(hub.engine.sent(parent)) == 2
            assert "could not be passed on to KOMET" in texts(await read(client, parent), "note")[-1]

    run(scenario())


@pytest.mark.parametrize("taken, state", [(False, "uncertain"), (True, "running")])
def test_a_specialist_whose_start_is_not_known_is_looked_for_and_never_started_twice(hub, taken, state):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            hub.engine.fail[("POST", "conversations")], hub.engine.taken = "timeout", taken
            step = hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            await until(lambda: hub.rows(parent) and hub.rows(parent)[0]["state"] == state, state)
            del hub.engine.fail[("POST", "conversations")]
            await asyncio.sleep(0.05)
            assert len(hub.engine.started()) == 2  # KOMET's own conversation, and one try for the specialist
            if taken:  # the engine had taken it: it is followed like any other, and reports once
                hub.engine.ends(team.child_of(step), answer="Found them.")
                await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            else:
                await quiet(hub, parent)
                # not "could not be started": the engine did not answer, so the conversation does not claim to know
                assert texts(await read(client, parent), "note")[-1] == "It is not known whether the researcher started. KOMET did not try again."
                # Should the engine have had it after all, it is told to stop before KOMET works again.
                child = team.child_of(step)
                hub.engine._take([], {"conversation_id": child, "initial_message": {"content": [{"type": "text", "text": "x"}], "message_id": "m"}})
                assert hub.engine.conversations[child]["status"] == "running"
                assert (await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Go on."}, headers=BROWSER)).status_code == 202
                assert hub.engine.conversations[child]["status"] == "paused" and len(hub.engine.started()) == 2

    run(scenario())


def test_komet_core_started_again_takes_a_handoff_up_where_it_was_and_sends_the_report_once(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
        for task in list(hub.hub.state.following.values()):  # komet-core stops in the middle of the specialist's work
            task.cancel()
        hub.engine.ends(child, answer="Found them.")
        again = hub.again()
        again.hub.state.resume()
        await until(lambda: len(again.engine.sent(parent)) == 2, "the report after the restart")
        again.engine.ends(parent, answer="Done.")
        await quiet(again, parent)
        assert [row["state"] for row in again.rows(parent)] == ["reported"] and len(again.engine.started()) == 2
        third = again.again()  # and again, with nothing left to do: nothing is sent or started
        third.hub.state.resume()
        await asyncio.sleep(0.05)
        assert len(third.engine.sent(parent)) == 2 and len(third.engine.started()) == 2
        third.close()

    run(scenario())


@pytest.mark.parametrize("there", [True, False])
def test_a_start_that_was_on_its_way_when_komet_core_stopped_leaves_one_specialist(hub, there):
    """The child's id comes from the step's id, so a start repeated after a restart can only ever be the same one."""
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
        for task in list(hub.hub.state.following.values()):
            task.cancel()
        assert hub.conversations.move_handoff(step, "running", "starting")
        hub.engine.conversations[child]["status"] = "idle"  # there, and about to begin
        if not there:
            del hub.engine.conversations[child]
        again = hub.again()
        again.hub.state.resume()
        await until(lambda: again.rows(parent)[0]["state"] == "running", "the hand-off")
        await asyncio.sleep(0.05)
        assert len(again.engine.started()) == (2 if there else 3) and set(again.engine.conversations) == {parent, child}
        assert len(again.engine.sent(parent)) == 1  # "idle" just after a restart is not taken for the specialist's end
        if there:
            again.engine.conversations[child]["status"] = "running"
        again.engine.ends(child, answer="Found them.")
        await until(lambda: len(again.engine.sent(parent)) == 2, "the report")
        assert again.engine.sent(parent)[1]["content"][0]["text"].startswith("Report from the researcher:\nFound them.")

    run(scenario())


@pytest.mark.parametrize("arrived, state", [(True, "reported"), (False, "uncertain")])
def test_a_report_that_was_on_its_way_when_komet_core_stopped_is_looked_for_and_never_sent_again(hub, arrived, state):
    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
        for task in list(hub.hub.state.following.values()):
            task.cancel()
        hub.engine.ends(child, answer="Found them.")
        assert hub.conversations.move_handoff(step, "running", "reporting")  # komet-core stopped between writing this down and the answer
        if arrived:
            hub.engine._message(parent, {"content": [{"type": "text", "text": "Report from the researcher:\nFound them."}],
                                         "message_id": team.report_of(step), "sender_conversation_id": child})
            hub.engine.ends(parent, answer="Done.")
        sent = len(hub.engine.sent(parent))
        again = hub.again()
        again.hub.state.resume()
        await until(lambda: again.rows(parent)[0]["state"] == state, state)
        await quiet(again, parent)
        assert len(again.engine.sent(parent)) == sent and len(again.engine.started()) == 2
        async with again.signed() as client:
            notes = texts(await read(client, parent), "note")
        assert notes[-1] == ("The researcher's report was passed on to KOMET." if arrived else
                             "It is not known whether the researcher's report reached KOMET. It was not sent again: read the report above "
                             "and tell KOMET how to go on.")

    run(scenario())


def test_a_handoff_asked_for_while_no_page_is_open_and_after_a_restart_is_still_carried_out(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
        for task in list(hub.hub.state.following.values()):  # komet-core stops while KOMET is in its turn; nobody reads the page
            task.cancel()
        again = hub.again()
        again.hub.state.resume()  # the engine says which conversations are running: those are followed again
        await until(lambda: parent in again.hub.state.following, "the follower")
        step = again.engine.hands(parent)
        again.engine.ends(parent, answer="Handed on.")
        await until(lambda: team.child_of(step) in again.engine.conversations, "the specialist")
        again.engine.ends(team.child_of(step), answer="Found them.")
        await until(lambda: len(again.engine.sent(parent)) == 2, "the report")

    run(scenario())


# switched off -----------------------------------------------------------------------------------------------------------------

def test_with_the_team_off_komet_is_not_told_and_a_handoff_step_is_a_command_like_any_other(tmp_path):
    hub = TeamHub(tmp_path, team_on=False)

    async def scenario():
        async with hub.signed() as client:
            assert (await client.get("/hub/api/system")).json()["team"] is False
            parent = await begin(client)
            assert "handoff" not in hub.engine.started()[0]["agent"]["persona"]
            hub.engine.hands(parent)  # the program answered all the same (its own switch was set by hand)
            hub.engine.ends(parent, answer="Handed on.")
            await quiet(hub, parent)
            data = await read(client, parent)
            assert hub.rows(parent) == [] and len(hub.engine.started()) == 1 and texts(data, "note") == [] and data["working"] is False
            assert texts(data, "command") == ["handoff researcher 'Find the three sources.'"]

    run(scenario())
    hub.close()


def test_switching_the_team_off_stops_a_specialist_that_was_at_work_and_says_so(hub):
    async def scenario():
        async with hub.signed() as client:
            assert (await client.get("/hub/api/system")).json()["team"] is True
            parent, step, child = await handed(hub, client)
        for task in list(hub.hub.state.following.values()):
            task.cancel()
        off = hub.again(team_on=False)
        off.hub.state.resume()
        await until(lambda: off.rows(parent)[0]["state"] == "cancelled", "the hand-off to be cancelled")
        assert off.engine.conversations[child]["status"] == "paused" and len(off.engine.sent(parent)) == 1
        async with off.signed() as client:
            assert texts(await read(client, parent), "note")[-1] == (  # it had begun (seen with the real engine): "not handed on" was not true
                "The researcher was stopped: hand-offs were switched off. Its work was not passed on to KOMET.")
        off.close()

    run(scenario())


def test_switching_the_team_off_before_a_specialist_began_says_it_was_not_handed_on(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            hub.engine.hands(parent, "researcher", "Find the three sources.")
            await until(lambda: hub.rows(parent), "the hand-off to be written down")
        for task in list(hub.hub.state.following.values()):
            task.cancel()
        off = hub.again(team_on=False)
        off.hub.state.resume()
        await until(lambda: off.rows(parent)[0]["state"] == "cancelled", "the hand-off to be cancelled")
        off.engine.ends(parent, answer="Handed on.")
        await quiet(off, parent)
        async with off.signed() as client:
            assert texts(await read(client, parent), "note")[-1] == "Not handed on to the researcher: hand-offs are switched off."
        assert len(off.engine.started()) == 1
        off.close()

    run(scenario())


# what the page and the command are given ----------------------------------------------------------------------------------------

class Words:
    """Stands in for komet/hub/live.py: which conversations were listened to, and what each is writing."""

    def __init__(self):
        self.followed, self.said, self.last = [], {}, lambda: None

    def follow(self, conversation):
        self.followed.append((conversation, self.last()))  # and what the engine had last been asked by then
        return True

    def now(self, conversation):
        return self.said.get(conversation)


def test_the_words_a_specialist_writes_are_listened_for_and_shown_under_its_name(tmp_path):
    words = Words()
    hub = TeamHub(tmp_path, writing=words)
    words.last = lambda: hub.engine.calls[-1]

    async def scenario():
        async with hub.signed() as client:
            parent, step, child = await handed(hub, client)
            folder = hub.engine.conversations[parent]["start"]["workspace"]["working_dir"]
            heard = [name for name, _ in words.followed]
            assert hub.engine.started()[1]["agent"]["llm"]["stream"] is True and child in heard  # asked to send its words, and heard
            await read(client, parent)
            words.said[parent] = {"text": "KOMET's own, from before", "thinking": ""}
            assert (await client.get(f"/hub/api/conversations/{parent}/writing")).json() == {"writing": None, "who": "researcher"}
            words.said[child] = {"text": f"I am writing {folder}/notes.md now", "thinking": ""}
            assert (await client.get(f"/hub/api/conversations/{parent}/writing")).json() == {
                "writing": {"text": "I am writing notes.md now", "thinking": ""}, "who": "researcher"}
            del words.said[child], words.said[parent]
            hub.engine.ends(child, answer="Done.")
            await until(lambda: len(hub.engine.sent(parent)) == 2, "the report")
            # KOMET is listened to again as soon as the report has gone to it, with nothing asked of the engine in
            # between: seen with the real engine, listening only from the follower's next look lost the first words of its answer.
            assert [last[1] for name, last in words.followed if name == parent and last[2] is hub.engine.sent(parent)[1]] == [
                f"/api/conversations/{parent}/events"]
            await read(client, parent)
            words.said[parent] = {"text": "KOMET again", "thinking": ""}
            assert (await client.get(f"/hub/api/conversations/{parent}/writing")).json() == {"writing": {"text": "KOMET again", "thinking": ""}}

    run(scenario())
    hub.close()


def test_a_picture_a_specialist_took_of_a_page_is_given_through_the_conversation_that_asked(tmp_path):
    hub = TeamHub(tmp_path, browser=True)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32

    async def scenario():
        import base64
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            parent, step, child = await handed(hub, client)
            assert [tool["name"] for tool in hub.engine.started()[1]["agent"]["tools"]] == ["terminal", "file_editor", "browser_tool_set"]
            look = hub.engine._event("ObservationEvent", "environment", tool_name="browser_get_state", observation={
                "content": [{"type": "text", "text": json.dumps({"url": "http://localhost:8000/", "title": "Mine"})}],
                "screenshot_data": base64.b64encode(png).decode()})
            look["id"] = "11111111-2222-4333-8444-555555555555"  # the engine's event ids are of this kind
            hub.engine.conversations[child]["events"].append(look)
            data = await read(client, parent)
            item = next(item for item in data["items"] if item.get("shot"))
            assert item["who"] == "researcher" and item["shot"] == look["id"]
            answer = await client.get(f"/hub/api/conversations/{parent}/shots/{look['id']}")
            assert answer.status_code == 200 and answer.content == png
            assert (await guest.get(f"/hub/api/conversations/{parent}/shots/{look['id']}")).status_code == 404
            assert (await client.get(f"/hub/api/conversations/{child}/shots/{look['id']}")).status_code == 404  # only through the parent

    run(scenario())
    hub.close()


def test_a_copy_of_the_files_is_kept_when_komets_turn_ends_and_when_a_specialist_ends(tmp_path):
    hub = TeamHub(tmp_path, keep=True)

    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            folder = hub.engine.conversations[parent]["start"]["workspace"]["working_dir"]
            hub.engine.files = {f"{folder}/a.txt": b"one"}
            step = hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            child = team.child_of(step)
            await until(lambda: child in hub.engine.conversations, "the specialist")
            await until(lambda: len(hub.keeper.copies(hub.rows(parent)[0]["account"], parent)) == 1, "the copy at the end of KOMET's turn")
            hub.engine.files[f"{folder}/notes.md"] = b"two"
            hub.engine.ends(child, answer="Wrote notes.md.")
            await until(lambda: len(hub.keeper.copies(hub.rows(parent)[0]["account"], parent)) == 2, "the copy at the specialist's end")
            # files are not put back under a specialist's hands, nor while its report is on its way
            copy = hub.keeper.copies(hub.rows(parent)[0]["account"], parent)[0]["id"]
            hub.conversations.move_handoff(step, ("reported", "reporting", "running"), "running")
            answer = await client.post(f"/hub/api/conversations/{parent}/files/restore", json={"copy": copy}, headers=BROWSER)
            assert answer.status_code == 409

    run(scenario())
    hub.close()


# what other parts of komet-core rest on -----------------------------------------------------------------------------------------

def test_follow_gives_one_task_that_ends_with_the_status_and_never_raises_and_tell_refuses_before_it_sends(hub):
    async def scenario():
        async with hub.signed() as client:
            parent = await begin(client)
            account = accounts_module.Account(hub.conversations.whose(parent)["account"], "", "")
            follow, tell = hub.hub.state.follow, hub.hub.state.tell
            task = follow(account, parent)
            assert follow(account, parent) is task and not task.done()  # one follower for a conversation
            hub.engine.ends(parent, answer="Done.")
            assert await asyncio.wait_for(task, 2) == "finished"
            again = follow(account, parent)  # nothing is under way: it ends at its first look
            assert again is not task and await asyncio.wait_for(again, 2) == "finished"
            await tell(account, parent, "A task's run.", message="11111111-2222-4333-8444-555555555555")
            assert hub.engine.sent(parent)[-1]["message_id"] == "11111111-2222-4333-8444-555555555555"
            step = hub.engine.hands(parent)
            hub.engine.ends(parent, answer="Handed on.")
            await until(lambda: team.child_of(step) in hub.engine.conversations, "the specialist")  # a run started so can hand on too
            sent = len(hub.engine.sent(parent))
            with pytest.raises(app_module._Refused) as refused:
                await tell(account, parent, "Another run.")
            assert refused.value.status == 409 and len(hub.engine.sent(parent)) == sent  # refused before anything was sent
            hub.engine.fail[("GET", parent)] = "down"  # the engine stops answering: the task ends with "unknown", it does not raise
            monkey = app_module.LOST
            app_module.LOST = 3
            try:
                assert await asyncio.wait_for(follow(account, parent), 2) == "unknown"
            finally:
                app_module.LOST = monkey

    run(scenario())


def test_a_hub_that_was_not_asked_to_follow_starts_nothing_by_itself(tmp_path):
    """The gateway's other tests build it so: only requests ask the engine anything."""
    hub = Hub(tmp_path)
    hub.hub = next(route.app for route in hub.app.routes if getattr(route, "path", "") == "/hub")

    async def scenario():
        async with hub.signed() as client:
            parent = (await client.post("/hub/api/conversations", json={"text": "Hello."}, headers=BROWSER)).json()["id"]
            before = len(hub.engine.calls)
            await asyncio.sleep(0.05)
            assert len(hub.engine.calls) == before and hub.hub.state.following == {}
            assert (await client.get("/hub/api/system")).json()["team"] is False
            return parent

    run(scenario())
    hub.accounts.close()
    hub.conversations.close()


def test_what_the_programs_wrote_before_the_name_was_in_capitals_is_still_read():
    from komet.hub import memory, tasks
    old = "KOMET's".capitalize()
    assert team.handed(f"Handed to {old} coder: fix it", "coder", "fix it") and not team.handed(f"Handed to {old} coder: fix", "coder", "fix it")
    assert memory.PASSED == "Passed to KOMET's memory: " and tasks.PASSED == "Passed to KOMET's tasks: "


# how it is switched on ----------------------------------------------------------------------------------------------------------

def test_the_team_is_on_unless_turned_off_and_both_the_engine_and_the_gateway_are_told():
    stack = yaml.safe_load((REPO / "compose/docker-compose.hub.yml").read_text(encoding="utf-8"))["services"]
    assert stack["komet-core"]["environment"]["KOMET_HUB_TEAM"] == "${KOMET_HUB_TEAM:-1}"
    assert stack["komet-engine"]["environment"]["KOMET_HUB_TEAM"] == "${KOMET_HUB_TEAM:-1}"
    script = (REPO / "scripts/hub/komet-hub.sh").read_text(encoding="utf-8")
    assert "team)" in script and "KOMET_HUB_TEAM=%s" in script and 'die "team on | off"' in script


def test_komet_cores_own_hub_follows_and_reads_the_switch_from_its_environment(tmp_path, monkeypatch):
    from komet.hub import mount
    seen = {}
    monkeypatch.setattr(mount, "create_hub", lambda **options: seen.update(options) or FastAPI())
    for value, on in (("1", True), ("0", False), (None, False), ("yes", False)):
        env = {"KOMET_ENGINE_KEY": KEY, **({"KOMET_HUB_TEAM": value} if value is not None else {})}
        mount.build_hub(enabled=True, env=env, data=tmp_path)
        assert seen["team"] is on and seen["follow"] is True, value


# the terminal command -----------------------------------------------------------------------------------------------------------

def _cli():
    import importlib.util
    spec = importlib.util.spec_from_file_location("komet_cli_team", REPO / "cli" / "komet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Canned:
    """Stands in for the hub the command asks: gives the answers put into it, in order."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def call(self, method, path, body=None, timeout=None):
        self.asked.append((method, path))
        if path.endswith("/writing"):
            return {"writing": None}
        return self.answers.pop(0) if self.answers else {"items": [], "status": "finished", "working": False, "next": 99}


def test_the_terminal_command_labels_a_specialists_steps_and_takes_only_komets_answer_as_the_answer():
    import io
    cli = _cli()
    look = cli.Look(io.StringIO(), color=False, width=100)
    assert cli.step_lines({"kind": "command", "text": "cat notes.md", "who": "researcher"}, look, 1) == ["● Ran      researcher: cat notes.md"]
    assert cli.step_lines({"kind": "command", "text": "cat notes.md"}, look, 1) == ["● Ran      cat notes.md"]
    assert cli.step_lines({"kind": "file", "text": "create notes.md", "who": "writer"}, look, 1) == ["● Wrote    writer: notes.md"]
    assert cli.step_lines({"kind": "assistant", "text": "Found three.", "who": "researcher"}, look, 0)[1] == "Researcher · specialist's report to KOMET"
    assert cli.step_lines({"kind": "assistant", "text": "Done."}, look, 0)[1] == "KOMET"
    # a name that is not one plain word is nobody's: the item is shown as KOMET's own, and nothing of it is printed as a label
    for odd in ("Researcher", "a b", "\x1b[31mx", "", 7, None, "x" * 21):
        assert cli.specialist({"who": odd}) == "" and cli.step_lines({"kind": "command", "text": "ls", "who": odd}, look, 1) == ["● Ran      ls"]
    assert "KOMET's specialists are on" in "\n".join(cli.system_lines({"engine": True, "ollama": True, "team": True}, look))
    assert "specialists" not in "\n".join(cli.system_lines({"engine": True, "ollama": True, "team": False}, look))
    items = [{"kind": "assistant", "text": "Found.", "who": "researcher"}, {"kind": "assistant", "text": "Done."}]
    text = cli.as_markdown({"title": "T", "items": items})
    assert "## KOMET's researcher\n\nFound." in text and "## KOMET\n\nDone." in text

    out = io.StringIO()
    hub = Canned(
        {"items": [{"kind": "assistant", "text": "I handed it to the researcher."},
                   {"kind": "note", "text": "KOMET handed this to the researcher: Find."},
                   {"kind": "command", "text": "ls", "who": "researcher"}], "status": "running", "working": True, "who": "researcher", "next": 3},
        {"items": [{"kind": "assistant", "text": "Found three. Not checked: dates.", "who": "researcher"},
                   {"kind": "note", "text": "The researcher's report was passed on to KOMET."}], "status": "running", "working": True, "next": 5},
        {"items": [{"kind": "assistant", "text": "Done: see notes.md."}], "status": "finished", "working": False, "next": 6})
    result = cli.follow(hub, "c1", cli.Look(out, color=False, width=100), verbose=1, sleep=lambda _: None, show_answer=False)
    assert result["answer"] == "Done: see notes.md." and result["steps"] == 1 and result["status"] == "finished"
    shown = out.getvalue()
    assert "● Ran      researcher: ls" in shown and "Researcher · specialist's report to KOMET" in shown and "Found three." in shown
    assert "Done: see notes.md." not in shown and "I handed it" not in shown  # KOMET's own answers are the caller's to print
    # with the steps not shown, a specialist's report is not printed either; the answer is still KOMET's alone
    quiet_out, again = io.StringIO(), Canned({"items": [{"kind": "assistant", "text": "Found.", "who": "coder"}], "status": "finished",
                                              "working": False, "next": 1})
    result = cli.follow(again, "c1", cli.Look(quiet_out, color=False, width=100), verbose=0, sleep=lambda _: None, show_answer=False)
    assert result["answer"] == "" and "Found." not in quiet_out.getvalue()


# the page -----------------------------------------------------------------------------------------------------------------------

def test_the_page_names_a_specialist_from_one_plain_word_and_colours_its_part_from_the_look_alone():
    import re
    static = REPO / "services" / "komet-core" / "komet" / "hub" / "static"
    script, style, page = ((static / name).read_text(encoding="utf-8") for name in ("hub.js", "hub.css", "index.html"))
    # the name the hub gives is used only when it is one short lower-case word, and only as text
    assert 'function specialist(name){return typeof name==="string"&&/^[a-z]{1,20}$/.test(name)?name:""}' in script
    assert "komet(by)" in script and "komet(data.who)" in script and "setNow(data.status,data.working===true,data.who)" in script
    assert 'isWorking?(specialist(by)?titled(by)+" working":"Working")' in script
    # wherever the terminal is emptied for another conversation, so is whose step was last: otherwise a new
    # conversation after a specialist's begins with a line saying "KOMET:"
    # (each step is a card that says whose it is, so there is no such line; what is kept of the last
    # conversation's steps is emptied with them)
    emptied = [line for line in script.splitlines() if "terminalClear();" in line and "next=0" in line]
    assert len(emptied) == 2 and 'function terminalClear(){terminal.textContent="";cards=[];' in script
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script
    assert '<dt>Specialists</dt><dd id="sys-team">' in page and '$("sys-team").textContent=data.team===true?' in script
    rules = [line for line in style.splitlines() if ".by" in line and not line.lstrip().startswith("/*")]
    assert len(rules) >= 3 and any(line.startswith("#transcript>.by:not(.who)") for line in rules)
    for line in rules:  # no colour of its own: every look and both themes carry it
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", line), line


# in a project with settings of its own (komet/hub/projects.py) -------------------------------------------------------------------

async def of_project(client, settings):
    mine = (await client.post("/hub/api/projects", json={"name": "House"}, headers=BROWSER)).json()["id"]
    assert (await client.put(f"/hub/api/projects/{mine}", json={"settings": settings}, headers=BROWSER)).status_code == 200
    return (await client.post("/hub/api/conversations", json={"text": "Find out.", "project": mine}, headers=BROWSER)).json()["id"], mine


def test_a_specialist_in_a_project_works_under_its_rules_and_without_what_the_project_does_without(tmp_path):
    hub = TeamHub(tmp_path, browser=True)

    async def scenario():
        async with hub.signed() as client:
            parent, mine = await of_project(client, {"rules": ["Never use red."], "browser": False})
            await client.put(f"/hub/api/projects/{mine}", json={"settings": {"browser": True, "internet": True}}, headers=BROWSER)
            _, _, child = await handed(hub, client, parent=parent)
            start = hub.engine.conversations[child]["start"]
            assert start["agent"]["agent_context"]["system_message_suffix"].endswith("1. Never use red.")
            # it was switched on again since, but this conversation began without: a specialist is no way round that
            assert [tool["name"] for tool in start["agent"]["tools"]] == ["terminal", "file_editor"]
            assert all(entry["hooks"][0]["command"].endswith(" --without browser") for entry in start["hook_config"]["pre_tool_use"])

    run(scenario())
    hub.close()


def test_a_handoff_in_a_project_without_specialists_is_a_command_like_any_other(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, _ = await of_project(client, {"team": False})
            assert "handoff" not in hub.engine.conversations[parent]["start"]["agent"]["persona"]
            hub.engine.hands(parent, "researcher", "Find the three sources.")
            hub.engine.ends(parent, answer="I handed it on.")
            await quiet(hub, parent)
            assert hub.rows(parent) == [] and len(hub.engine.started()) == 1

    run(scenario())


def test_a_message_sent_right_after_stop_waits_until_the_specialist_is_over_and_shows_no_words_of_komets(hub):
    async def scenario():
        async with hub.signed() as client:
            parent, _, child = await handed(hub, client)
            assert (await client.post(f"/hub/api/conversations/{parent}/stop", json={}, headers=BROWSER)).status_code == 202
            answer = await client.post(f"/hub/api/conversations/{parent}/messages", json={"text": "Do it yourself."}, headers=BROWSER)
            assert answer.status_code == 202 and hub.engine.conversations[child]["status"] == "paused"
            assert "Do not wait for a report.]" in hub.engine.sent(parent)[-1]["content"][0]["text"]
            data = await read(client, parent)
            assert texts(data, "user")[-1] == "Do it yourself."
            assert "KOMET was told not to wait for the specialist's report." in texts(data, "note")

    run(scenario())
