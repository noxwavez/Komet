"""Tasks are off unless the owner turns them on: the switch of the stack script, what komet-core is given, and what it starts."""
import asyncio
import stat
from pathlib import Path

import yaml
from fastapi import FastAPI
from test_hub_install import bench  # noqa: F401  (the stack script run against a stand-in docker)
from test_hub_mount import ENV

from komet.hub.mount import mount_hub
from komet.hub.tasks import Runner

REPO = Path(__file__).resolve().parents[3]


def test_tasks_are_switched_on_and_off_and_remembered(bench):  # noqa: F811
    env = bench.komet / "komet-hub.env"
    assert bench.run("up")[0] == 0 and "KOMET_HUB_TASKS" not in env.read_text()  # off unless turned on
    assert "Tasks are off." in bench.run("tasks")[1]
    ups = len([line for line in bench.asked() if " up -d --build" in line])
    code, out, _ = bench.run("tasks", "on")
    assert code == 0 and "may run tasks at their times now" in out and "KOMET_HUB_TASKS=1" in env.read_text()
    assert len([line for line in bench.asked() if " up -d --build" in line]) == ups + 1  # the gateway is made again and told
    assert "Tasks are on." in bench.run("tasks")[1]
    assert bench.run("up")[0] == 0 and "KOMET_HUB_TASKS=1" in env.read_text()  # a later start, and so an update, keeps it
    code, out, _ = bench.run("tasks", "off")
    assert code == 0 and "runs no tasks now" in out and "KOMET_HUB_TASKS=0" in env.read_text() and "KOMET_HUB_TASKS=1" not in env.read_text()
    assert bench.run("tasks", "maybe")[0] == 1 and env.read_text().count("KOMET_HUB_TASKS=") == 1
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    assert "KOMET_HUB_TZ" not in env.read_text()  # the computer's zone is asked at every start, not kept


def test_the_gateway_is_given_the_switch_and_the_computers_time_zone_and_off_is_the_default():
    core = yaml.safe_load((REPO / "compose" / "docker-compose.hub.yml").read_text(encoding="utf-8"))["services"]["komet-core"]["environment"]
    assert core["KOMET_HUB_TASKS"] == "${KOMET_HUB_TASKS:-0}" and core["KOMET_HUB_TZ"] == "${KOMET_HUB_TZ:-UTC}"
    script = (REPO / "scripts" / "hub" / "komet-hub.sh").read_text(encoding="utf-8")
    assert "tasks)" in script and "KOMET_HUB_TASKS=%s" in script and 'die "tasks on | off"' in script and "komet-hub.sh tasks on|off" in script


def scheduler_of(tmp_path, **more):
    application = FastAPI()
    assert mount_hub(application, enabled=True, env={**ENV, **more}, data=tmp_path) is True
    return application.state.hub_tasks


def test_komet_core_makes_one_scheduler_that_is_off_unless_the_switch_says_one(tmp_path):
    off, on = scheduler_of(tmp_path / "a"), scheduler_of(tmp_path / "b", KOMET_HUB_TASKS="1", KOMET_HUB_TZ="Europe/Berlin")
    assert isinstance(off, Runner) and off.on is False and off.store.zone == "UTC"
    assert on.on is True and on.store.zone == "Europe/Berlin"
    for value in ("0", "", "true", "on", "yes", "2"):  # only "1" is on
        assert scheduler_of(tmp_path / f"c{value}", KOMET_HUB_TASKS=value).on is False
    assert (tmp_path / "a" / "hub" / "tasks.sqlite").exists()  # kept beside the accounts, in the folder for KOMET's own user


def test_the_scheduler_is_started_once_and_stopped_with_komet_core(tmp_path):
    runner = scheduler_of(tmp_path)

    async def scenario():
        runner.start()
        first = runner._loop
        runner.start()
        assert runner._loop is first and not first.done()
        runner.poke()
        await asyncio.sleep(0)  # one turn of the loop, not a wait
        await runner.stop()
        assert first.done() and runner._loop is None

    asyncio.run(scenario())
    lifespan = (REPO / "services" / "komet-core" / "komet" / "app.py").read_text(encoding="utf-8")
    assert "tasks.start()" in lifespan and "await tasks.stop()" in lifespan
