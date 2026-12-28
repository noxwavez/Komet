"""Tasks beside hand-offs: a task's run and a specialist never work at the same time, wherever each of them began.

The engine's own count of running conversations is held at nought in most of these tests. That is the moment between
KOMET's turn, a specialist's and the report's, when nothing runs in the engine and the work is not over: the scheduler
must know of it from what the hub follows."""
import httpx
import pytest
from fastapi import FastAPI
from test_hub_gateway import BROWSER, KEY, ORIGIN, PASSWORD
from test_hub_tasks_routes import add, auto, tasks_of
from test_hub_tasks_runner import Clock
from test_hub_team import TeamEngine, TeamHub, handed, quick, quiet, read, run, until  # noqa: F401  (`quick` is a fixture)

from komet.hub.app import create_hub
from komet.hub.engine import Engine
from komet.hub.tasks import RUN_LINE, TaskStore


class CountingEngine(TeamEngine):
    """The stand-in engine of the hand-offs, with the count the scheduler asks for. `count` None counts truly."""

    count = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/conversations/count":
            true = sum(1 for held in self.conversations.values() if held["status"] == "running")
            return httpx.Response(200, json=true if self.count is None else self.count)
        return super().__call__(request)


class Both(TeamHub):
    """The gateway with specialists and tasks on. `again()` is komet-core started again over the same records."""

    def __init__(self, tmp_path, engine=None, clock=None, **options):
        super().__init__(tmp_path, engine=engine or CountingEngine())
        if engine is None:
            self.accounts.add("owner@example.org", PASSWORD, admin=True)
            self.accounts.add("guest@example.org", PASSWORD)
        self.clock = clock or Clock()
        self.tasks = TaskStore(tmp_path / "hub" / "tasks.sqlite", clock=self.clock)
        self.engine_client = Engine("http://komet-engine:8000", KEY, transport=httpx.MockTransport(self.engine))
        self.hub = create_hub(accounts=self.accounts, conversations=self.conversations, origin=ORIGIN + ",http://127.0.0.1:3090",
                              engine=self.engine_client, model="komet-gemma-32k", model_url="http://komet-ollama:11434/v1",
                              team=True, follow=True, tasks=self.tasks, tasks_on=True)
        self.runner = self.hub.state.tasks
        self.app = FastAPI()
        self.app.mount("/hub", self.hub)

    def again(self):
        self.close()
        return Both(self.tmp_path, engine=self.engine, clock=self.clock)

    def close(self):
        super().close()
        self.tasks.close()

    def by_task(self):
        """The conversations a task's words reached."""
        return [path.split("/")[3] for method, path, body in self.engine.calls
                if method == "POST" and path.endswith("/events") and RUN_LINE in body["content"][0]["text"]]


@pytest.fixture
def hub(tmp_path):
    made = Both(tmp_path)
    yield made
    made.close()


async def state(client, n=0):
    return ((await tasks_of(client))[n]["last"] or {}).get("state")


@pytest.mark.parametrize("place", ["new", "conversation"])
def test_a_task_that_comes_due_while_a_specialist_is_at_work_waits_until_the_report_is_answered(hub, place):
    async def scenario():
        async with hub.signed() as owner:
            await auto(owner)
            parent, _, child = await handed(hub, owner)
            await add(owner, **({"place": "conversation", "target": parent} if place == "conversation" else {}))
            hub.clock.to("2026-12-27 07:31")
            await hub.runner.tick()
            assert hub.by_task() == [] and await state(owner) == "recorded"  # the specialist is at work
            hub.engine.ends(child, answer="Three sources.")
            await until(lambda: hub.engine.conversations[parent]["status"] == "running", "the report")
            await hub.runner.tick()
            assert hub.by_task() == []  # KOMET is answering the report
            hub.engine.ends(parent, answer="Here is what was found.")
            await quiet(hub, parent)
            await hub.runner.tick()
            assert len(hub.by_task()) == 1 and (place == "new" or hub.by_task() == [parent])

    run(scenario())


def test_a_run_that_hands_work_on_is_over_when_the_report_is_answered_and_the_next_task_waits_for_that(hub):
    async def scenario():
        async with hub.signed() as owner:
            for text in ("First.", "Second."):
                await add(owner, text)
            await auto(owner)
            hub.clock.to("2026-12-27 07:31")
            await hub.runner.tick()
            first, = hub.by_task()
            hub.engine.hands(first)
            hub.engine.ends(first)  # KOMET's own turn is over; the hand-off it asked for is not
            await until(lambda: [row for row in hub.rows(first) if row["state"] == "running"], "the specialist")
            hub.clock.to("2026-12-27 07:35")
            await hub.runner.tick()
            assert hub.by_task() == [first] and [await state(owner, n) for n in (0, 1)] == ["started", "recorded"]
            hub.engine.ends(hub.rows(first)[0]["child"], answer="Three sources.")
            await until(lambda: hub.engine.conversations[first]["status"] == "running", "the report")
            hub.engine.ends(first, answer="Done.")
            await quiet(hub, first)
            await hub.runner.tick()
            assert len(hub.by_task()) == 2 and await state(owner, 0) == "finished"

    run(scenario())


def test_after_a_restart_no_task_starts_before_the_hand_offs_left_behind_are_taken_up(tmp_path):
    hub = Both(tmp_path)

    async def before():
        async with hub.signed() as owner:
            await add(owner)
            await auto(owner)
            return await handed(hub, owner)

    parent, _, child = run(before())
    after = hub.again()

    async def scenario():
        async with after.signed():
            after.clock.to("2026-12-27 07:31")
            after.hub.state.resume()  # as komet/app.py does, just before it starts the scheduler
            await after.runner.tick()
            assert after.by_task() == []  # nothing is followed yet, and still nothing starts
            await after.hub.state.resuming
            await after.runner.tick()
            assert after.by_task() == []
            after.engine.ends(child, answer="Three sources.")
            await until(lambda: after.engine.conversations[parent]["status"] == "running", "the report")
            after.engine.ends(parent, answer="Done.")
            await quiet(after, parent)
            await after.runner.tick()
            assert len(after.by_task()) == 1

    run(scenario())
    after.close()


def test_a_specialist_that_runs_task_add_makes_no_task(hub):
    async def scenario():
        async with hub.signed() as owner:
            parent, _, child = await handed(hub, owner)
            hub.engine.runs(child, 'task-add "every day at 7:30" "Send it."', "Passed to KOMET's tasks: every day at 7:30 | Send it.")
            await read(owner, parent)
            assert await tasks_of(owner) == []
            hub.engine.runs(parent, 'task-add "every day at 7:30" "Say it."', "Passed to KOMET's tasks: every day at 7:30 | Say it.")
            await read(owner, parent)
            assert [(task["text"], task["paused"]) for task in await tasks_of(owner)] == [("Say it.", True)]  # KOMET's own does, switched off

    run(scenario())


def test_the_persons_own_press_waits_for_a_specialist_too(hub):
    async def scenario():
        async with hub.signed() as owner:
            task = await add(owner)
            await handed(hub, owner)
            assert (await owner.post(f"/hub/api/tasks/{task['id']}/run", json={}, headers=BROWSER)).status_code == 202
            await hub.runner.tick()
            assert hub.by_task() == [] and await state(owner) == "recorded"

    run(scenario())
