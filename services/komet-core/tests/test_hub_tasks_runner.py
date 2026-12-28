"""Tasks (komet/hub/tasks.py): what is kept, and the one scheduler, driven by a clock the test sets. Nothing here sleeps."""
import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from komet.hub.engine import EngineError
from komet.hub.tasks import FOLLOW, INSTALL_PER_HOUR, PER_HOUR, TASKS, UNCONFIRMED, Runner, TaskFailed, TaskRefused, TaskStore, asked, passed

ANNA, BEN = "account-anna", "account-ben"
DAILY = {"kind": "daily", "time": "07:30"}


def at(text, zone="UTC"):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


class Clock:
    def __init__(self, text="2026-12-26 12:00"):
        self.now = at(text)

    def __call__(self):
        return self.now

    def to(self, text):
        self.now = at(text)


class Bench:
    """A store, a clock, and a scheduler whose engine is four small stand-ins the test can set."""

    def __init__(self, tmp_path, on=True):
        self.clock, self.path = Clock(), tmp_path / "tasks.sqlite"
        self.store = TaskStore(self.path, clock=self.clock)
        self.began, self.status, self.others, self.gone, self.fail, self.down = [], {}, 0, set(), None, False
        self.runner = self.scheduler(on)

    def scheduler(self, on=True):
        """A scheduler as komet-core makes one when it comes up."""
        return Runner(self.store, on=on, begin=self.begin, alive=lambda account: account not in self.gone, running=self.running, status=self.state)

    async def begin(self, task, message, placed):
        if self.fail is not None:
            raise self.fail
        conversation = f"conversation-{len(self.began) + 1}"
        placed(conversation)
        self.began.append((task["text"], conversation, message))
        self.status[conversation] = "running"

    async def running(self):
        if self.down:
            raise EngineError("The agent engine is not reachable.")
        return self.others + sum(1 for value in self.status.values() if value == "running")

    async def state(self, conversation):
        if self.down:
            raise EngineError("The agent engine is not reachable.")
        return self.status[conversation]

    def tick(self, runner=None):
        return asyncio.run((runner or self.runner).tick())

    def on_for(self, account=ANNA):
        self.store.set_switch(account, auto=True)

    def last(self, task, account=ANNA):
        return self.store.get(account, task["id"])["last"]

    def restart(self, on=True):
        self.store.close()
        self.store = TaskStore(self.path, clock=self.clock)
        self.runner = self.scheduler(on)


@pytest.fixture
def bench(tmp_path):
    made = Bench(tmp_path)
    yield made
    made.store.close()


# what is kept ------------------------------------------------------------------------------------------------
def test_a_task_is_kept_with_its_text_its_schedule_its_zone_and_its_next_due_time(bench):
    task = bench.store.add(ANNA, "  Say good morning.\x07 ", {"kind": "daily", "time": "7:30"}, zone="Europe/Berlin")
    assert task["text"] == "Say good morning." and task["when"] == "every day at 07:30" and task["zone"] == "Europe/Berlin"
    assert task["next"] == at("2026-12-27 07:30", "Europe/Berlin") and not task["paused"] and task["source"] == "person" and task["last"] is None
    assert [each["id"] for each in bench.store.list(ANNA)] == [task["id"]] and bench.store.list(BEN) == []


@pytest.mark.parametrize("text", ["", "   ", "x" * 2001, None, 5, ["Do it"]])
def test_a_task_without_a_text_of_the_right_length_is_refused(bench, text):
    with pytest.raises(TaskRefused):
        bench.store.add(ANNA, text, DAILY)
    assert bench.store.list(ANNA) == []


@pytest.mark.parametrize("schedule,zone", [({"kind": "yearly", "time": "09:00"}, None), ({"kind": "daily", "time": "25:00"}, None),
                                           ({"kind": "hours", "every": 5, "time": "08:00"}, None), (None, None), ("every day at 9", None),
                                           (DAILY, "Mars/Olympus"), (DAILY, "../etc/passwd"), (DAILY, 5)])
def test_a_bad_schedule_or_a_time_zone_komet_does_not_know_is_refused_and_nothing_is_kept(bench, schedule, zone):
    with pytest.raises(TaskRefused):
        bench.store.add(ANNA, "Do it.", schedule, zone=zone)
    assert bench.store.list(ANNA) == []


def test_a_single_time_that_has_passed_is_refused(bench):
    with pytest.raises(TaskRefused, match="has passed"):
        bench.store.add(ANNA, "Do it.", {"kind": "once", "date": "2026-12-26", "time": "11:59"})


def test_where_a_task_runs_is_one_of_three_places_and_a_project_or_conversation_must_be_named(bench):
    assert bench.store.add(ANNA, "Do it.", DAILY, place="project", target="p1")["target"] == "p1"
    assert bench.store.add(ANNA, "Do it.", DAILY, place="new", target="ignored")["target"] is None
    for place, target in (("project", None), ("conversation", ""), ("everywhere", "x"), ("conversation", 7)):
        with pytest.raises(TaskRefused):
            bench.store.add(ANNA, "Do it.", DAILY, place=place, target=target)


def test_an_account_has_at_most_twenty_tasks(bench):
    for n in range(TASKS):
        bench.store.add(ANNA, f"Task {n}.", DAILY)
    with pytest.raises(TaskRefused, match="up to 20 tasks"):
        bench.store.add(ANNA, "One more.", DAILY)
    assert len(bench.store.list(ANNA)) == TASKS and bench.store.add(BEN, "Mine.", DAILY)["text"] == "Mine."  # another account's count is its own


def test_another_account_cannot_see_change_run_or_delete_a_task(bench):
    task = bench.store.add(ANNA, "Mine.", DAILY)
    assert bench.store.get(BEN, task["id"]) is None and bench.store.change(BEN, task["id"], text="Yours.") is None
    assert bench.store.run_now(BEN, task["id"]) is None and bench.store.remove(BEN, task["id"]) is False
    assert bench.store.get(ANNA, task["id"])["text"] == "Mine." and bench.store.runs("recorded") == []
    assert bench.store.news(BEN, 0) == []


def test_the_accounts_switch_is_off_until_turned_on_and_its_zone_is_the_hubs_until_it_names_one(tmp_path):
    store = TaskStore(tmp_path / "t.sqlite", zone="Europe/Berlin")
    assert store.switch(ANNA) == {"auto": False, "zone": "Europe/Berlin"}
    assert store.set_switch(ANNA, auto=True) == {"auto": True, "zone": "Europe/Berlin"} and store.switch(BEN)["auto"] is False
    assert store.set_switch(ANNA, zone="America/Chicago") == {"auto": True, "zone": "America/Chicago"}
    for bad in ({"auto": "yes"}, {"auto": 1}, {"zone": "Nowhere/None"}):
        with pytest.raises(TaskRefused):
            store.set_switch(ANNA, **bad)
    assert store.switch(ANNA) == {"auto": True, "zone": "America/Chicago"}
    assert TaskStore(tmp_path / "u.sqlite", zone="Not/AZone").zone == "UTC"  # a computer whose zone cannot be named


def test_editing_keeps_what_is_not_named_and_a_new_time_counts_from_now(bench):
    task = bench.store.add(ANNA, "Do it.", DAILY)
    changed = bench.store.change(ANNA, task["id"], text="Do it well.")
    assert changed["text"] == "Do it well." and changed["schedule"] == DAILY and changed["next"] == task["next"]
    changed = bench.store.change(ANNA, task["id"], schedule={"kind": "daily", "time": "13:00"})
    assert changed["next"] == at("2026-12-26 13:00") and changed["text"] == "Do it well."
    with pytest.raises(TaskRefused):
        bench.store.change(ANNA, task["id"], schedule={"kind": "daily", "time": "99:00"})
    with pytest.raises(TaskRefused):
        bench.store.change(ANNA, task["id"], paused="no")
    assert bench.store.get(ANNA, task["id"])["schedule"] == {"kind": "daily", "time": "13:00"}


# running at its time -----------------------------------------------------------------------------------------
def test_a_task_runs_at_its_time_once_and_its_record_says_how_it_went(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:29")
    bench.tick()
    assert bench.began == [] and bench.last(task) is None  # not yet
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert [(text, where) for text, where, _ in bench.began] == [("Say good morning.", "conversation-1")]
    run = bench.last(task)
    assert run["state"] == "started" and run["due"] == at("2026-12-27 07:30") and run["late"] == 0 and run["conversation"] == "conversation-1"
    assert bench.store.marked("conversation-1", bench.began[0][2])  # the message the hub sent is known as a task's
    assert bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")
    bench.tick()
    bench.tick()
    assert len(bench.began) == 1  # the same due time is never started twice
    bench.status["conversation-1"] = "finished"
    bench.clock.now += 60
    bench.tick()
    assert bench.last(task)["state"] == "finished" and len(bench.began) == 1
    assert [(n["state"], n["conversation"], n["text"]) for n in bench.store.news(ANNA, at("2026-12-27 07:30"))] == \
        [("finished", "conversation-1", "Say good morning.")]


def test_nothing_runs_while_both_switches_are_off_and_the_due_time_is_moved_on(tmp_path):
    bench = Bench(tmp_path, on=False)
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:31")
    bench.tick()
    assert bench.began == [] and bench.last(task) is None and bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")
    assert bench.store.list(ANNA)[0]["text"] == "Say good morning."  # kept and listed all the same


def test_nothing_runs_while_only_the_install_switch_is_off(tmp_path):
    bench = Bench(tmp_path, on=False)
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:31")
    bench.tick()
    assert bench.began == [] and bench.last(task) is None and bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")


def test_nothing_runs_while_only_the_accounts_own_switch_is_off(bench):
    bench.on_for(BEN)
    mine, theirs = bench.store.add(ANNA, "Mine.", DAILY), bench.store.add(BEN, "Theirs.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert [text for text, _, _ in bench.began] == ["Theirs."] and bench.last(mine) is None and bench.last(theirs, BEN)["state"] == "started"


def test_a_paused_task_does_not_run_and_taking_the_pause_off_does_not_bring_back_what_passed(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.store.change(ANNA, task["id"], paused=True)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert bench.began == [] and bench.last(task) is None
    bench.clock.to("2026-12-27 08:00")
    assert bench.store.change(ANNA, task["id"], paused=False)["next"] == at("2026-12-28 07:30")
    bench.tick()
    assert bench.began == []


def test_turning_the_switch_on_does_not_run_what_passed_while_it_was_off(bench):
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 08:00")  # its time passed with the account's switch off, and no pass was made in between
    bench.on_for()
    bench.tick()
    assert bench.began == [] and bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")


def test_a_single_time_that_passed_while_switched_off_is_said_so_and_the_task_is_done(bench):
    task = bench.store.add(ANNA, "Call the bank.", {"kind": "once", "date": "2026-12-26", "time": "15:00"})
    bench.clock.to("2026-12-26 15:00")
    bench.tick()
    found = bench.store.get(ANNA, task["id"])
    assert bench.began == [] and found["done"] and found["next"] is None
    assert found["last"]["state"] == "skipped" and found["last"]["why"] == "Its time passed. Your tasks are switched off."


def test_a_single_time_runs_once_and_the_task_is_then_done(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Call the bank.", {"kind": "once", "date": "2026-12-26", "time": "15:00"})
    bench.clock.to("2026-12-26 15:00")
    bench.tick()
    bench.status["conversation-1"] = "finished"
    bench.clock.to("2026-12-29 15:00")
    bench.tick()
    found = bench.store.get(ANNA, task["id"])
    assert len(bench.began) == 1 and found["done"] and found["next"] is None and found["last"]["state"] == "finished"


# down at the time ----------------------------------------------------------------------------------------------
def test_a_time_that_passed_while_komet_was_down_runs_once_at_the_next_start_when_it_is_inside_the_window(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 12:30")  # five hours late: komet-core comes up
    bench.restart()
    bench.tick()
    run = bench.last(task)
    assert len(bench.began) == 1 and run["state"] == "started" and run["late"] == 5 * 3600 and run["held"] == "down" and run["passed"] == 0


def test_a_time_that_passed_while_komet_was_down_is_marked_missed_when_it_is_outside_the_window(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 13:31")  # six hours and a minute
    bench.restart()
    bench.tick()
    run = bench.last(task)
    assert bench.began == [] and run["state"] == "missed" and run["why"] == "KOMET was not running at its time, and it was more than 6 hours late."
    assert bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")


def test_a_backlog_is_never_run_only_the_newest_due_time_counts_and_the_ones_before_are_counted_on_it(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Check the post.", {"kind": "hours", "every": 1, "time": "00:00"})
    bench.clock.to("2026-12-27 09:20")  # down since noon the day before: 21 due times passed
    bench.restart()
    bench.tick()
    run = bench.last(task)
    assert len(bench.began) == 1 and run["due"] == at("2026-12-27 09:00") and run["passed"] == 20 and run["state"] == "started"
    assert bench.store.get(ANNA, task["id"])["next"] == at("2026-12-27 10:00")


def test_a_task_every_hour_is_missed_after_an_hour_not_after_six(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Check the post.", {"kind": "hours", "every": 12, "time": "08:00"})
    weekly = bench.store.add(ANNA, "Weekly.", {"kind": "hours", "every": 1, "time": "00:00"})
    bench.store.change(ANNA, weekly["id"], paused=True)
    bench.clock.to("2026-12-26 20:00")
    bench.others = 1  # someone's turn runs for a long time
    bench.tick()
    bench.clock.to("2026-12-27 02:01")
    bench.tick()
    run = bench.last(task)
    assert bench.began == [] and run["state"] == "missed" and run["why"] == "KOMET was busy, and it would have been more than 6 hours late."


def test_long_downtime_is_counted_without_walking_through_every_due_time(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Check the post.", {"kind": "hours", "every": 1, "time": "00:00"})
    bench.clock.to("2027-06-01 09:10")
    bench.restart()
    bench.tick()
    run = bench.last(task)
    assert len(bench.began) == 1 and run["due"] == at("2027-06-01 09:00") and run["passed"] == 999


# once and no more, also across a restart ------------------------------------------------------------------------
def test_a_due_time_is_written_down_only_once(bench):
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    due = task["next"]
    assert bench.store.claim(task["id"], due, due + 86400) is True
    assert bench.store.claim(task["id"], due, due + 86400) is False
    assert len(bench.store.runs("recorded")) == 1


def test_a_restart_between_due_recorded_and_started_starts_it_once(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.others = 1  # a turn is running, so the due time is written down and waits
    bench.tick()
    assert bench.last(task)["state"] == "recorded" and bench.began == []
    bench.restart()  # komet-core stops and comes up again
    bench.others = 0
    bench.clock.now += 120
    bench.tick()
    bench.tick()
    assert len(bench.began) == 1 and bench.last(task)["state"] == "started" and len(bench.store.runs("started")) == 1


def test_a_restart_while_a_run_was_being_started_marks_it_not_known_and_never_starts_it_again(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")

    async def stopped_here(task, message, placed):
        raise KeyboardInterrupt  # komet-core goes down inside the call to the engine

    bench.runner = Runner(bench.store, on=True, begin=stopped_here, alive=lambda account: True, running=bench.running, status=bench.state)
    with pytest.raises(KeyboardInterrupt):
        bench.tick()
    assert bench.last(task)["state"] == "starting"
    bench.restart()
    for _ in range(3):
        bench.tick()
        bench.clock.now += 60
    run = bench.last(task)
    assert bench.began == [] and run["state"] == "not known" and run["why"] == "KOMET was restarted while this was starting. It was not started again."
    assert bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")  # the next day's run is its own


def test_a_start_whose_outcome_is_not_known_is_shown_and_not_repeated(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.fail = EngineError("The agent engine did not answer in time.", uncertain=True)
    bench.tick()
    bench.fail = None
    for _ in range(3):
        bench.clock.now += 60
        bench.tick()
    run = bench.last(task)
    assert bench.began == [] and run["state"] == "not known"
    assert run["why"] == "The agent engine did not say whether it took this. It was not sent again."


def test_a_start_the_engine_certainly_refused_is_failed_and_not_repeated(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.fail = EngineError("The agent engine refused the request.")
    bench.tick()
    bench.fail = None
    bench.clock.now += 60
    bench.tick()
    run = bench.last(task)
    assert bench.began == [] and run["state"] == "failed" and run["why"] == "Not started: The agent engine refused the request."


def test_anything_else_going_wrong_at_the_start_leaves_it_not_known(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.fail = RuntimeError("secret detail")
    bench.tick()
    bench.fail = None
    bench.tick()
    run = bench.last(task)
    assert bench.began == [] and run["state"] == "not known" and "secret" not in run["why"]


def test_a_task_whose_place_is_gone_fails_and_is_paused(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY, place="conversation", target="c-gone")
    bench.clock.to("2026-12-27 07:30")
    bench.fail = TaskFailed("Its conversation no longer exists. Choose where the task runs, then turn it on again.", pause=True)
    bench.tick()
    found = bench.store.get(ANNA, task["id"])
    assert found["paused"] and found["last"]["state"] == "failed" and found["last"]["why"].startswith("Its conversation no longer exists.")


# waiting its turn ------------------------------------------------------------------------------------------------
def test_a_task_waits_while_anyones_turn_is_running_and_its_record_says_how_late_it_ran(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.others = 1  # a turn of some account's is running
    for _ in range(3):
        bench.tick()
        bench.clock.now += 300
    assert bench.began == [] and bench.last(task)["state"] == "recorded" and bench.last(task)["held"] == "busy"
    bench.others = 0
    bench.tick()
    run = bench.last(task)
    assert len(bench.began) == 1 and run["state"] == "started" and run["late"] == 900 and run["held"] == "busy"


def test_tasks_run_one_after_another(bench):
    bench.on_for()
    bench.on_for(BEN)
    first, second = bench.store.add(ANNA, "First.", DAILY), bench.store.add(BEN, "Second.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.clock.now += 30
    bench.tick()
    assert [text for text, _, _ in bench.began] == ["First."] and bench.last(second, BEN)["state"] == "recorded"
    bench.status["conversation-1"] = "finished"
    bench.clock.now += 30
    bench.tick()
    assert [text for text, _, _ in bench.began] == ["First.", "Second."] and bench.last(first)["state"] == "finished"
    assert bench.last(second, BEN)["late"] == 60 and bench.last(second, BEN)["held"] == "busy"


def test_a_task_waits_while_the_engine_cannot_be_asked(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.down = True
    bench.tick()
    assert bench.began == [] and bench.last(task)["state"] == "recorded"
    bench.down = False
    bench.clock.now += 600
    bench.tick()
    assert len(bench.began) == 1 and bench.last(task)["held"] == "down" and bench.last(task)["late"] == 600


def test_an_engine_that_says_idle_right_after_the_start_has_not_ended_the_run(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.status["conversation-1"] = "idle"
    bench.clock.now += 3
    bench.tick()
    assert bench.last(task)["state"] == "started"
    bench.clock.now += 10
    bench.tick()
    assert bench.last(task)["state"] == "finished"


@pytest.mark.parametrize("status,state,why", [("paused", "stopped", "It was stopped."), ("error", "failed", "It ended on an error."),
                                               ("stuck", "failed", "KOMET was going in circles and was stopped.")])
def test_a_run_that_did_not_finish_says_how_it_ended(bench, status, state, why):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.status["conversation-1"] = status
    bench.clock.now += 60
    bench.tick()
    assert (bench.last(task)["state"], bench.last(task)["why"]) == (state, why)


def test_a_run_whose_engine_cannot_be_read_is_looked_at_again_and_given_up_after_two_hours(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.status["conversation-1"] = "unknown"
    bench.clock.now += 600
    bench.tick()
    assert bench.last(task)["state"] == "started"
    bench.clock.now += FOLLOW
    bench.tick()
    assert bench.last(task)["state"] == "not known" and "not followed further" in bench.last(task)["why"]


def test_a_run_whose_conversation_was_deleted_meanwhile_is_stopped(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()

    async def missing(conversation):
        raise EngineError("No such conversation.", missing=True)

    bench.runner._status = missing
    bench.clock.now += 60
    bench.tick()
    assert bench.last(task)["state"] == "stopped" and bench.last(task)["why"] == "Its conversation was deleted while it ran."


# bounds ----------------------------------------------------------------------------------------------------------
def test_an_account_gets_six_starts_an_hour_and_what_is_over_is_skipped_not_queued(bench):
    bench.on_for()
    tasks = [bench.store.add(ANNA, f"Task {n}.", DAILY) for n in range(PER_HOUR + 1)]
    bench.clock.to("2026-12-27 07:30")
    for _ in range(40):
        bench.tick()
        for conversation in bench.status:
            bench.status[conversation] = "finished"
        bench.clock.now += 20
    assert len(bench.began) == PER_HOUR
    over = bench.last(tasks[-1])
    assert over["state"] == "skipped" and over["why"] == "Not run: too many tasks were started within an hour."


def test_everyone_together_gets_twelve_starts_an_hour(bench):
    accounts = [f"account-{n}" for n in range(5)]
    for account in accounts:
        bench.on_for(account)
        for n in range(3):
            bench.store.add(account, f"Task {n}.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    for _ in range(60):
        bench.tick()
        for conversation in bench.status:
            bench.status[conversation] = "finished"
        bench.clock.now += 20
    assert len(bench.began) == INSTALL_PER_HOUR and bench.store.runs("recorded") == [] and bench.store.runs("started") == []


# Run now ---------------------------------------------------------------------------------------------------------
def test_run_now_needs_neither_the_accounts_switch_nor_an_unpaused_task_and_waits_its_turn(bench):
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.store.change(ANNA, task["id"], paused=True)
    bench.others = 1
    assert bench.store.run_now(ANNA, task["id"]) == "waiting" and bench.store.run_now(ANNA, task["id"]) == "busy"
    bench.tick()
    assert bench.began == [] and bench.last(task)["kind"] == "now"
    bench.others = 0
    bench.tick()
    assert len(bench.began) == 1 and bench.last(task)["state"] == "started" and bench.store.run_now(ANNA, task["id"]) == "busy"
    assert bench.store.get(ANNA, task["id"])["next"] == task["next"]  # its own times are untouched


def test_run_now_starts_nothing_while_tasks_are_off_for_this_komet(tmp_path):
    bench = Bench(tmp_path, on=False)
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.store.run_now(ANNA, task["id"])  # the gateway refuses the press; even written down, it does not start
    bench.tick()
    # Were it to stay "recorded", it would start when tasks were turned on again within its window.
    assert bench.began == [] and bench.last(task)["state"] == "skipped"


def test_a_run_that_waited_when_tasks_were_switched_off_ends_there_and_is_not_brought_back(bench):
    bench.on_for()
    bench.others = 1
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert bench.last(task)["state"] == "recorded"
    bench.restart(on=False)  # komet-hub.sh tasks off: komet-core is made again
    bench.others = 0
    bench.tick()
    assert bench.last(task)["state"] == "skipped" and "switched off" in bench.last(task)["why"]
    bench.restart(on=True)  # back on a minute later, well inside the window
    bench.clock.now += 60
    bench.tick()
    assert bench.began == []


def test_a_run_under_way_when_tasks_are_switched_off_is_followed_to_its_end(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.restart(on=False)
    assert bench.tick() == 5.0 and bench.last(task)["state"] == "started"
    bench.status["conversation-1"] = "finished"
    bench.clock.now += 60
    assert bench.tick() == 30.0 and bench.last(task)["state"] == "finished"


# the computer's clock --------------------------------------------------------------------------------------------
def test_a_clock_that_was_far_ahead_and_is_set_right_does_not_leave_a_task_waiting_for_that_day(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2027-06-01 20:00")  # a wrong clock at the start of the computer
    bench.tick()
    assert bench.store.get(ANNA, task["id"])["next"] == at("2027-06-02 07:30") and bench.last(task)["state"] == "missed"
    bench.clock.to("2026-12-26 12:01")
    bench.restart()  # also when komet-core was started again in between
    bench.tick()
    assert bench.store.get(ANNA, task["id"])["next"] == at("2026-12-27 07:30") and bench.began == []
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert len(bench.began) == 1


def test_a_clock_set_back_an_hour_after_a_run_does_not_run_the_same_time_again(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:35")
    bench.tick()
    bench.status["conversation-1"] = "finished"
    bench.clock.to("2026-12-27 06:39")
    bench.tick()
    bench.clock.to("2026-12-27 07:31")  # the same time of day comes round a second time
    bench.tick()
    assert len(bench.began) == 1 and bench.store.get(ANNA, task["id"])["next"] == at("2026-12-28 07:30")


def test_a_clock_set_back_during_a_run_does_not_hold_the_other_tasks_up(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.status["conversation-1"] = "idle"
    bench.clock.to("2026-12-27 06:34")
    bench.tick()
    assert bench.last(task)["state"] == "finished"


def test_the_ending_of_the_turn_before_is_not_taken_for_the_runs_own(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY, place="conversation", target="conversation-1")
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    bench.status["conversation-1"] = "finished"  # what the engine still says of the turn before, a moment after the start
    bench.clock.now += 2
    bench.tick()
    assert bench.last(task)["state"] == "started"
    bench.clock.now += 60
    bench.tick()
    assert bench.last(task)["state"] == "finished"


# accounts --------------------------------------------------------------------------------------------------------
def test_a_task_of_a_disabled_or_removed_account_never_runs_and_is_marked_so(bench):
    bench.on_for()
    task = bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.gone.add(ANNA)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert bench.began == [] and bench.last(task)["state"] == "skipped"
    assert bench.last(task)["why"] == "Not run: its account is disabled or no longer exists."


def test_a_waiting_run_does_not_start_once_its_account_is_disabled_or_its_task_is_deleted_or_switched_off(bench):
    bench.on_for()
    bench.others = 1
    disabled, deleted, paused = (bench.store.add(ANNA, text, DAILY) for text in ("One.", "Two.", "Three."))
    ben = bench.store.add(BEN, "Ben's.", DAILY)
    bench.on_for(BEN)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert len(bench.store.runs("recorded")) == 4
    bench.store.remove(ANNA, deleted["id"])
    bench.store.change(ANNA, paused["id"], paused=True)
    bench.store.set_switch(BEN, auto=False)
    bench.others = 0
    bench.tick()
    assert [text for text, _, _ in bench.began] == ["One."]
    bench.status["conversation-1"] = "finished"
    bench.clock.now += 60
    bench.tick()
    assert bench.last(paused)["why"] == "It was switched off before it could start." and bench.last(ben, BEN)["state"] == "skipped"
    assert bench.store.runs("recorded") == [] and bench.last(disabled)["state"] == "finished"
    bench.gone.add(ANNA)
    assert bench.store.run_now(ANNA, paused["id"]) == "waiting"
    bench.tick()
    assert len(bench.began) == 1 and bench.last(paused)["why"] == "Not run: its account is disabled or no longer exists."


# tasks KOMET made ------------------------------------------------------------------------------------------------
def test_a_task_komet_made_is_paused_until_the_person_turns_it_on(bench):
    bench.on_for()
    answer, task = bench.store.take(ANNA, "every day at 7:30", "Say good morning.", "event-1", on=True, made_in="conversation-9")
    assert answer == "made" and task["paused"] and task["source"] == "komet" and not task["confirmed"] and task["made_in"] == "conversation-9"
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert bench.began == []
    turned_on = bench.store.change(ANNA, task["id"], paused=False)
    assert not turned_on["paused"] and turned_on["confirmed"] and turned_on["next"] == at("2026-12-28 07:30")
    bench.clock.to("2026-12-28 07:30")
    bench.tick()
    assert [text for text, _, _ in bench.began] == ["Say good morning."]


def test_the_same_step_is_dealt_with_once_also_after_the_task_was_deleted_or_refused(bench):
    _, task = bench.store.take(ANNA, "every day at 7:30", "Say good morning.", "event-1", on=True)
    assert bench.store.take(ANNA, "every day at 7:30", "Say good morning.", "event-1", on=True) == ("seen", None)
    assert bench.store.remove(ANNA, task["id"]) and bench.store.list(ANNA) == []
    assert bench.store.take(ANNA, "every day at 7:30", "Say good morning.", "event-1", on=True) == ("seen", None)
    assert bench.store.take(ANNA, "every day at 7:30", "Say good morning.", "event-2", on=False) == ("off", None)
    # turning tasks on does not bring it back
    assert bench.store.take(ANNA, "every day at 7:30", "Say good morning.", "event-2", on=True) == ("seen", None)
    assert bench.store.list(ANNA) == []


def test_komet_cannot_make_a_task_for_a_time_that_passed_or_from_a_phrase_that_is_not_read(bench):
    assert bench.store.take(ANNA, "today at 11:00", "Too late.", "event-1", on=True) == ("past", None)
    assert bench.store.take(ANNA, "whenever", "Do it.", "event-2", on=True) == ("unread", None)
    assert bench.store.take(ANNA, "every day at 9", " ", "event-3", on=True) == ("unread", None)
    assert bench.store.list(ANNA) == []


def test_komet_can_leave_at_most_five_tasks_nobody_has_turned_on(bench):
    made = [bench.store.take(ANNA, "every day at 9", f"Task {n}.", f"event-{n}", on=True) for n in range(UNCONFIRMED)]
    assert all(answer == "made" for answer, _ in made)
    assert bench.store.take(ANNA, "every day at 9", "One more.", "event-x", on=True) == ("many", None)
    bench.store.change(ANNA, made[0][1]["id"], paused=False)  # the person turns one on: it is theirs now
    assert bench.store.take(ANNA, "every day at 9", "One more.", "event-y", on=True)[0] == "made"
    bench.store.change(ANNA, made[0][1]["id"], paused=True)  # pausing it again does not make it unconfirmed
    assert bench.store.get(ANNA, made[0][1]["id"])["confirmed"]


def test_komet_cannot_go_past_the_accounts_twenty_tasks(bench):
    for n in range(TASKS):
        bench.store.add(ANNA, f"Task {n}.", DAILY)
    assert bench.store.take(ANNA, "every day at 9", "One more.", "event-1", on=True) == ("full", None)


@pytest.mark.parametrize("command,wanted", [
    ('task-add "every day at 7:30" "Say good morning."', ("every day at 7:30", "Say good morning.")),
    ("cd /workspace/hub/a/c && task-add 'tomorrow at 9' 'Remind me to call the bank.'", ("tomorrow at 9", "Remind me to call the bank.")),
    ('task-add "every day at 7:30"', None), ('task-add "every day at 7:30" "a" "b"', None), ('echo task-add "tomorrow at 9" "x"', None),
    ('task-add "tomorrow at 9" "x" && rm -rf .', None), ('task-add "tomorrow at 9" "x" | cat', None),
    ('task-add "tomorrow at 9" "$(cat secret)"', None),
    ('task-add "tomorrow at 9" "`id`"', None), ('task-add "tomorrow at 9" "x" > out', None), ('task-add "tomorrow | at 9" "x"', None),
    ('task-add "tomorrow at 9" "unclosed', None), ("task-add " + '"x" ' * 2 + "#" + "y" * 5000, None), (None, None), (7, None)])
def test_only_the_command_alone_with_a_when_and_a_what_counts_as_asking_for_a_task(command, wanted):
    assert asked(command) == wanted


def test_the_marked_line_must_say_this_very_task():
    assert passed("Passed to KOMET's tasks: tomorrow at 9 | Call the bank.\n", "tomorrow at 9", "Call the bank.")
    assert not passed("Passed to KOMET's tasks: tomorrow at 9 | Call the tax office.", "tomorrow at 9", "Call the bank.")
    assert not passed("tomorrow at 9 | Call the bank.", "tomorrow at 9", "Call the bank.") and not passed(None, "a", "b")


# what the page and the administrator are given ------------------------------------------------------------------------
def test_a_message_is_a_tasks_only_in_the_conversation_it_was_sent_to_and_the_record_goes_with_the_conversation(bench):
    bench.on_for()
    bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    _, conversation, message = bench.began[0]
    assert bench.store.marked(conversation, message) and not bench.store.marked("another", message) and not bench.store.marked(conversation, "x")
    assert not bench.store.marked(conversation, None)
    bench.store.forget_conversation(conversation)
    assert not bench.store.marked(conversation, message)


def test_the_administrator_gets_numbers_only(bench):
    bench.on_for()
    bench.store.add(ANNA, "A secret errand.", DAILY)
    bench.store.add(BEN, "Another.", DAILY)
    bench.clock.to("2026-12-27 07:30")
    bench.tick()
    assert bench.store.counts() == {"tasks": 2, "accounts_on": 1, "runs_in_a_day": 1}


def test_the_scheduler_says_how_long_it_may_wait_and_never_past_the_next_due_time(bench):
    bench.on_for()
    bench.store.add(ANNA, "Say good morning.", DAILY)
    bench.clock.to("2026-12-27 07:00")
    assert bench.tick() == 30.0
    bench.clock.to("2026-12-27 07:29")
    bench.clock.now += 48
    assert bench.tick() == 12.0
    bench.clock.to("2026-12-27 07:30")
    assert bench.tick() == 2.0  # a run was started: look soon whether it ended


def test_only_the_newest_runs_of_a_task_are_kept(bench):
    task = bench.store.add(ANNA, "Check.", {"kind": "hours", "every": 1, "time": "00:00"})
    for n in range(40):
        bench.store.claim(task["id"], task["next"] + n * 3600, task["next"] + (n + 1) * 3600, state="missed")
    assert len(bench.store.runs("missed")) == 30
