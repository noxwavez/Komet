"""When a task is due (komet/hub/when.py): the shapes of a schedule, the phrases that name them, zones and clock changes."""
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from komet.hub import when

REPO = Path(__file__).resolve().parents[3]
NOON = datetime(2026, 12, 26, 12, 0)  # a Saturday


def at(text, zone="UTC"):
    return datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp()


def said(stamp, zone="UTC"):
    return datetime.fromtimestamp(stamp, ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")


@pytest.mark.parametrize("phrase,schedule", [
    ("tomorrow at 9", {"kind": "once", "date": "2026-12-27", "time": "09:00"}),
    ("today at 17:30", {"kind": "once", "date": "2026-12-26", "time": "17:30"}),
    ("2026-12-28 at 09:00", {"kind": "once", "date": "2026-12-28", "time": "09:00"}),
    ("on 2026-12-28 at 9pm", {"kind": "once", "date": "2026-12-28", "time": "21:00"}),
    ("in 2 hours", {"kind": "once", "date": "2026-12-26", "time": "14:00"}),
    ("in an hour", {"kind": "once", "date": "2026-12-26", "time": "13:00"}),
    ("In 15 Minutes", {"kind": "once", "date": "2026-12-26", "time": "12:15"}),
    ("every day at 7:30", {"kind": "daily", "time": "07:30"}),
    ("daily at noon", {"kind": "daily", "time": "12:00"}),
    ("every weekday at 7:30", {"kind": "weekdays", "time": "07:30"}),
    ("every monday and thursday at 9", {"kind": "weekly", "days": [0, 3], "time": "09:00"}),
    ("every Friday, Monday at 12am", {"kind": "weekly", "days": [0, 4], "time": "00:00"}),
    ("every 4 hours from 8:00", {"kind": "hours", "every": 4, "time": "08:00"}),
    ("every hour", {"kind": "hours", "every": 1, "time": "00:00"}),
])
def test_a_phrase_of_a_listed_form_names_one_schedule(phrase, schedule):
    assert when.read(phrase, NOON) == schedule


def test_in_some_minutes_is_counted_from_the_next_whole_minute_so_it_is_never_early():
    assert when.read("in 1 minute", datetime(2026, 12, 26, 23, 59, 30)) == {"kind": "once", "date": "2026-12-27", "time": "00:01"}


@pytest.mark.parametrize("phrase", [
    "", "   ", "soon", "later today", "next week", "every 5 hours", "every 0 hours", "every day", "every blursday at 9", "tomorrow at 25",
    "tomorrow at 9:75", "2026-02-30 at 9", "in 0 minutes", "every day at 9; rm -rf /", "every day at 13pm", "x" * 121, None, 7,
    "every monday at", "at 9", "every day at 7:30 and 9"])
def test_what_is_not_one_of_the_listed_forms_is_refused_with_the_forms_that_are_read(phrase):
    with pytest.raises(when.WhenRefused) as refused:
        when.read(phrase, NOON)
    assert "every weekday at 7:30" in str(refused.value)


@pytest.mark.parametrize("schedule", [
    None, "daily", {}, {"kind": "yearly", "time": "09:00"}, {"kind": "daily"}, {"kind": "daily", "time": "24:00"}, {"kind": "daily", "time": 9},
    {"kind": "once", "time": "09:00"}, {"kind": "once", "date": "28.12.2026", "time": "09:00"}, {"kind": "once", "date": "2026-13-01", "time": "09:00"},
    {"kind": "weekly", "time": "09:00"}, {"kind": "weekly", "days": [], "time": "09:00"}, {"kind": "weekly", "days": [7], "time": "09:00"},
    {"kind": "weekly", "days": ["monday"], "time": "09:00"}, {"kind": "weekly", "days": [True], "time": "09:00"},
    {"kind": "hours", "time": "08:00"}, {"kind": "hours", "every": 5, "time": "08:00"}, {"kind": "hours", "every": "4", "time": "08:00"},
    {"kind": "hours", "every": 0.5, "time": "08:00"}])
def test_a_schedule_that_is_not_one_of_the_five_shapes_is_refused(schedule):
    with pytest.raises(when.WhenRefused):
        when.check(schedule)


def test_a_checked_schedule_keeps_only_its_own_fields_in_one_form():
    assert when.check({"kind": "weekly", "days": [3, 0, 3], "time": "9", "command": "rm"}) == {"kind": "weekly", "days": [0, 3], "time": "09:00"}
    assert when.check({"kind": "daily", "time": "7:05 pm", "date": "2026-01-01"}) == {"kind": "daily", "time": "19:05"}


@pytest.mark.parametrize("name", ["Mars/Olympus", "", "../../etc/passwd", "Europe/Berlin; x", "/etc/localtime", None, 5, "a" * 200, "Europe/../Berlin"])
def test_a_time_zone_komet_does_not_know_is_refused(name):
    with pytest.raises(when.WhenRefused):
        when.zone(name)


def test_times_are_wall_clock_times_in_the_tasks_own_zone():
    daily = {"kind": "daily", "time": "07:30"}
    assert said(when.next_due(daily, "Europe/Berlin", at("2026-12-26 12:00")), "Europe/Berlin") == "2026-12-27 07:30"
    assert said(when.next_due(daily, "America/Chicago", at("2026-12-26 12:00")), "America/Chicago") == "2026-12-26 07:30"  # 13:30 UTC, still ahead
    assert when.next_due(daily, "UTC", at("2026-12-26 07:30")) == at("2026-12-27 07:30")  # later than, never the same moment again


def test_a_single_time_is_due_once_and_then_never():
    once = {"kind": "once", "date": "2026-12-28", "time": "09:00"}
    assert when.next_due(once, "UTC", at("2026-12-26 12:00")) == at("2026-12-28 09:00")
    assert when.next_due(once, "UTC", at("2026-12-28 09:00")) is None and when.next_due(once, "UTC", at("2027-01-01 00:00")) is None


def test_weekdays_skip_the_weekend_and_weekly_keeps_to_its_days():
    saturday = at("2026-12-26 12:00")
    assert said(when.next_due({"kind": "weekdays", "time": "07:30"}, "UTC", saturday)) == "2026-12-28 07:30"  # Monday
    weekly = {"kind": "weekly", "days": [0, 3], "time": "09:00"}
    first = when.next_due(weekly, "UTC", saturday)
    assert said(first) == "2026-12-28 09:00" and said(when.next_due(weekly, "UTC", first)) == "2026-12-31 09:00"  # Monday, then Thursday


def test_every_few_hours_is_at_the_same_times_every_day():
    hours = {"kind": "hours", "every": 4, "time": "08:00"}
    seen, moment = [], at("2026-12-26 12:00")
    for _ in range(7):
        moment = when.next_due(hours, "UTC", moment)
        seen.append(said(moment)[-5:])
    assert seen == ["16:00", "20:00", "00:00", "04:00", "08:00", "12:00", "16:00"]
    assert when.interval(hours) == 4 * 3600 and when.interval({"kind": "daily", "time": "07:30"}) == 86400


def test_a_time_the_clocks_skip_is_due_at_the_first_minute_after_the_gap():
    # Berlin, 28 March 2027: 02:00 becomes 03:00. A task for 02:30 that day runs at 03:00, once.
    daily = {"kind": "daily", "time": "02:30"}
    due = when.next_due(daily, "Europe/Berlin", at("2027-03-27 12:00", "Europe/Berlin"))
    assert said(due, "Europe/Berlin") == "2027-03-28 03:00"
    assert said(when.next_due(daily, "Europe/Berlin", due), "Europe/Berlin") == "2027-03-29 02:30"


def test_a_time_that_happens_twice_is_due_the_first_time_only():
    # Berlin, 31 October 2027: 03:00 becomes 02:00 again. A task for 02:30 runs at the first 02:30 (still summer time).
    daily = {"kind": "daily", "time": "02:30"}
    due = when.next_due(daily, "Europe/Berlin", at("2027-10-30 12:00", "Europe/Berlin"))
    assert datetime.fromtimestamp(due, UTC).strftime("%Y-%m-%d %H:%M") == "2027-10-31 00:30"  # 02:30 at UTC+2
    assert said(when.next_due(daily, "Europe/Berlin", due), "Europe/Berlin") == "2027-11-01 02:30"  # not the second 02:30 an hour later


def test_a_schedule_is_said_in_a_few_plain_words():
    assert when.describe({"kind": "once", "date": "2026-12-28", "time": "09:00"}) == "once, on 2026-12-28 at 09:00"
    assert when.describe({"kind": "weekly", "days": [0, 3, 5], "time": "09:00"}) == "every Monday, Thursday and Saturday at 09:00"
    assert when.describe({"kind": "hours", "every": 1, "time": "00:00"}) == "every hour from 00:00"
    assert when.describe({"kind": "weekdays", "time": "07:30"}) == "every weekday at 07:30"


# The engine's `task-add` (services/komet-engine/task-add): the same reader, and one marked line.
def task_add(*words):
    env = {"PYTHONPATH": str(REPO / "services" / "komet-core" / "komet" / "hub"), "PATH": "/usr/bin:/bin"}  # when.py as the image has it
    done = subprocess.run([sys.executable, str(REPO / "services" / "komet-engine" / "task-add"), *words], capture_output=True, text=True, env=env)
    return done.returncode, done.stdout


def test_task_add_prints_one_marked_line_saying_what_it_was_given():
    assert task_add("every  day at 7:30", "Say   good\nmorning") == (0, "Passed to KOMET's tasks: every day at 7:30 | Say good morning\n")


@pytest.mark.parametrize("words", [(), ("tomorrow at 9",), ("--help",), ("sometime", "Do it"), ("tomorrow at 9", " "), ("tomorrow at 9", "x" * 2001),
                                   ("tomorrow at 9", "Do it", "more"), ("every day at 9 | x", "Do it")])
def test_task_add_passes_nothing_on_when_it_is_not_given_a_when_it_reads_and_a_what(words):
    code, out = task_add(*words)
    assert code == 2 and "Passed to KOMET's tasks" not in out and out.strip()
