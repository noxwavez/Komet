"""When a task of KOMET's is due: the few shapes a schedule can have, the phrases that name them, and the next due time.

Nothing here reads a clock or keeps anything: every function is given the time it reasons about, so the scheduler
(komet/hub/tasks.py) can be tested with a clock of its own. The phrases are a fixed grammar read by this program,
never by the model: what is not one of the listed forms is refused, not guessed at.

This file is also copied into the agent engine's image (services/komet-engine/Dockerfile), where `task-add` uses
`read` to refuse a phrase the hub would refuse. It therefore imports nothing of KOMET's and nothing outside Python.

A schedule is one of:
  {"kind": "once", "date": "2026-12-28", "time": "09:00"}
  {"kind": "daily", "time": "07:30"}
  {"kind": "weekdays", "time": "07:30"}                  Monday to Friday
  {"kind": "weekly", "days": [0, 3], "time": "09:00"}    0 is Monday
  {"kind": "hours", "every": 4, "time": "08:00"}         at 08:00 and every 4 hours from there, the same every day
Times are wall-clock times in the task's time zone. A time that a clock change skips is due at the first minute
after the gap; a time that happens twice is due the first time.
"""
from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta

KINDS = ("once", "daily", "weekdays", "weekly", "hours")
EVERY = (1, 2, 3, 4, 6, 8, 12)  # divisors of a day, so the times of day are the same every day
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
PHRASE = 120
FORMS = ('"tomorrow at 9", "today at 17:30", "2026-12-28 at 09:00", "in 2 hours", "every day at 7:30", "every weekday at 7:30", '
         '"every monday and thursday at 9", "every 4 hours from 8:00"')
_ZONE = re.compile(r"[A-Za-z0-9_+\-]{1,32}(?:/[A-Za-z0-9_+\-]{1,32}){0,2}")
_TIME = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


class WhenRefused(ValueError):
    """A fixed, plain reason why something is not a schedule, a time zone or a phrase KOMET reads."""


def zone(name):
    """The time zone of that name (as in "Europe/Berlin"), or WhenRefused."""
    from zoneinfo import ZoneInfo  # here, not at the top: the engine's `task-add` reads phrases and needs no zones

    if not isinstance(name, str) or not _ZONE.fullmatch(name):
        raise WhenRefused("That is not a time zone KOMET knows.")
    try:
        return ZoneInfo(name)
    except Exception:  # not found, or a name that is no zone file: one answer for all
        raise WhenRefused("That is not a time zone KOMET knows.") from None


def _clock(text) -> str:
    """A time of day as HH:MM, from "9", "9:05", "17:30", "9am", "9:30 pm", "noon" or "midnight"."""
    if not isinstance(text, str):
        raise WhenRefused("A time of day looks like 9:00 or 17:30.")
    text = text.strip().lower()
    if text in ("noon", "midnight"):
        return "12:00" if text == "noon" else "00:00"
    found = _TIME.fullmatch(text)
    if not found:
        raise WhenRefused("A time of day looks like 9:00 or 17:30.")
    hour, minute, half = int(found.group(1)), int(found.group(2) or 0), found.group(3)
    if half:
        if not 1 <= hour <= 12:
            raise WhenRefused("A time of day looks like 9:00 or 17:30.")
        hour = hour % 12 + (12 if half == "pm" else 0)
    if hour > 23 or minute > 59:
        raise WhenRefused("A time of day looks like 9:00 or 17:30.")
    return f"{hour:02d}:{minute:02d}"


def _day(text) -> str:
    if not isinstance(text, str) or not _DATE.fullmatch(text):
        raise WhenRefused("A date looks like 2026-12-28.")
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise WhenRefused("A date looks like 2026-12-28.") from None


def check(schedule) -> dict:
    """The schedule in its one stored form, or WhenRefused. Nothing but the named fields is kept."""
    if not isinstance(schedule, dict) or schedule.get("kind") not in KINDS:
        raise WhenRefused("A task runs once, every day, on weekdays, weekly, or every few hours.")
    kind, time_of_day = schedule["kind"], _clock(schedule.get("time"))
    if kind == "once":
        return {"kind": kind, "date": _day(schedule.get("date")), "time": time_of_day}
    if kind == "weekly":
        days = schedule.get("days")
        if (not isinstance(days, list) or not days or len(days) > 7
                or any(not isinstance(day, int) or isinstance(day, bool) or not 0 <= day <= 6 for day in days)):
            raise WhenRefused("A weekly task names one or more days of the week.")
        return {"kind": kind, "days": sorted(set(days)), "time": time_of_day}
    if kind == "hours":
        every = schedule.get("every")
        if not isinstance(every, int) or isinstance(every, bool) or every not in EVERY:
            raise WhenRefused("A task can run every " + ", ".join(str(n) for n in EVERY[:-1]) + f" or {EVERY[-1]} hours.")
        return {"kind": kind, "every": every, "time": time_of_day}
    return {"kind": kind, "time": time_of_day}


def read(phrase, now: datetime) -> dict:
    """The schedule a phrase names, or WhenRefused. `now` is the wall-clock time where the task will run: "today",
    "tomorrow" and "in 2 hours" are counted from it. Whether a single time has already passed is not judged here."""
    if not isinstance(phrase, str) or not phrase.strip() or len(phrase) > PHRASE:
        raise WhenRefused("Say when in one of these forms: " + FORMS + ".")
    words = " ".join(phrase.lower().replace(",", " , ").split())
    try:
        found = re.fullmatch(r"in (\d{1,3}|an?|one) (minute|hour)s?", words)
        if found:
            count = 1 if found.group(1) in ("a", "an", "one") else int(found.group(1))
            if count < 1:
                raise WhenRefused("")
            at = now + (timedelta(minutes=count) if found.group(2) == "minute" else timedelta(hours=count))
            at = at.replace(second=0, microsecond=0) + (timedelta(minutes=1) if at.second or at.microsecond else timedelta(0))
            return check({"kind": "once", "date": at.date().isoformat(), "time": f"{at.hour:02d}:{at.minute:02d}"})
        found = re.fullmatch(r"(?:on )?(today|tomorrow|\d{4}-\d{2}-\d{2})(?: at)? (.+)", words)
        if found:
            day = {"today": now.date(), "tomorrow": now.date() + timedelta(days=1)}.get(found.group(1))
            return check({"kind": "once", "date": day.isoformat() if day else found.group(1), "time": found.group(2)})
        found = re.fullmatch(r"(?:every day|daily)(?: at)? (.+)", words)
        if found:
            return check({"kind": "daily", "time": found.group(1)})
        found = re.fullmatch(r"(?:every weekday|weekdays|on weekdays)(?: at)? (.+)", words)
        if found:
            return check({"kind": "weekdays", "time": found.group(1)})
        found = re.fullmatch(r"every (?:(\d{1,2}) hours|hour)(?: from (.+))?", words)
        if found:
            return check({"kind": "hours", "every": int(found.group(1) or 1), "time": found.group(2) or "00:00"})
        found = re.fullmatch(r"(?:every|weekly on) ([a-z ,]+?) at (.+)", words)
        if found:
            names = [name for name in re.split(r" , | and | ", found.group(1)) if name and name != ","]
            names = [name if name in DAYS else name.removesuffix("s") for name in names]  # "every monday", "mondays"
            days = [DAYS.index(name) for name in names if name in DAYS]
            if names and len(days) == len(names):
                return check({"kind": "weekly", "days": days, "time": found.group(2)})
    except WhenRefused:
        pass  # one answer for every phrase that is not read, with the forms that are
    raise WhenRefused("Say when in one of these forms: " + FORMS + ".")


def describe(schedule: dict) -> str:
    """A checked schedule in a few plain words, for a list."""
    kind, at = schedule["kind"], schedule["time"]
    if kind == "once":
        return f"once, on {schedule['date']} at {at}"
    if kind == "daily":
        return f"every day at {at}"
    if kind == "weekdays":
        return f"every weekday at {at}"
    if kind == "weekly":
        names = [DAYS[day].capitalize() for day in schedule["days"]]
        return "every " + (names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]) + f" at {at}"
    return ("every hour" if schedule["every"] == 1 else f"every {schedule['every']} hours") + f" from {at}"


def interval(schedule: dict) -> float:
    """The shortest time between two due times of a checked schedule, in seconds (a day for everything but hours)."""
    return schedule["every"] * 3600.0 if schedule["kind"] == "hours" else 86400.0


def _instant(day: date, minutes: int, tz) -> float:
    """The moment a wall-clock minute of a day happens in a zone. A minute the clocks skip is moved to the first one
    after the gap; a minute that happens twice is the first of the two."""
    local = datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)
    for _ in range(240):  # a gap is an hour almost everywhere, never more than a few
        aware = local.replace(tzinfo=tz)
        back = aware.astimezone(UTC).astimezone(tz)
        if back.replace(tzinfo=None) == local:
            return aware.timestamp()
        local += timedelta(minutes=1)
    return local.replace(tzinfo=tz).timestamp()


def next_due(schedule: dict, zone_name: str, after: float) -> float | None:
    """The first due time later than `after` (seconds since 1970), or None when a single time has passed."""
    tz, kind = zone(zone_name), schedule["kind"]
    hour, minute = (int(part) for part in schedule["time"].split(":"))
    first = hour * 60 + minute
    if kind == "once":
        at = _instant(date.fromisoformat(schedule["date"]), first, tz)
        return at if at > after else None
    minutes = [first] if kind != "hours" else sorted({(first + n * schedule["every"] * 60) % 1440 for n in range(24 // schedule["every"])})
    start = datetime.fromtimestamp(after, tz).date() - timedelta(days=1)
    for offset in range(10):  # yesterday (a zone's day can begin before `after`) to a week ahead and a day to spare
        day = start + timedelta(days=offset)
        if (kind == "weekdays" and day.weekday() > 4) or (kind == "weekly" and day.weekday() not in schedule["days"]):
            continue
        later = [at for at in (_instant(day, each, tz) for each in minutes) if at > after]
        if later:
            return min(later)
    return None
