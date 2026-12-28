"""Tasks: what a person asked KOMET to do later or regularly, and the one scheduler that does it. Held by komet-core.

A task is an account's own: a text (what to say to KOMET), a schedule and a time zone (komet/hub/when.py), where it
runs (a new conversation each time, a new conversation in a project each time, or one conversation), and a pause.
A run is an ordinary turn: the gateway sends the task's text for the owning account, with the same agent, guard
and switches as a message the person typed (komet/hub/app.py `run_task`). Nothing runs unless the install-wide
switch (`komet-hub.sh tasks on`) and the account's own switch are both on and the task is not paused; Run now, a
person's own press, needs the install-wide switch alone.

Once and no more. A due time is written down as a run (`recorded`) in the same step that moves the task on, so it
is never taken twice, also when komet-core stops in between. A run is marked `starting` immediately before the
engine is asked. If the engine's answer is not known, or komet-core finds a run still `starting` when it comes
up, the run is `not known`: shown, and never started again. A `recorded` run was never sent and may still start.

Late and missed. One model serves this computer, so a task waits while any turn runs and tasks run one after
another; the run says how late it started and why. A due time older than WINDOW (or than the task's own interval,
if that is shorter) is `missed`, not run: a morning task still runs when the computer is opened by early
afternoon, and a task due in the night does not run the next afternoon. Only the newest due time is taken; the
ones before it are counted on it, never run as a backlog. Due times that pass while a switch is off or the task
is paused are moved on without a run: turning something on never brings back what passed while it was off. A run
that was waiting when tasks were switched off ends as `skipped` for the same reason; one under way is followed to its end.

The clock. Next times are worked out again when the computer's clock turns out to have been ahead (`recount`), so a
clock set right never leaves a task waiting for a day that is not coming; a due time already written down stays taken.

A task made by KOMET (the agent ran `task-add`, services/komet-engine/task-add) is always made paused and says
where it was made: what reaches the agent can come from a file or a web page, and a task is a standing
instruction that runs with nobody watching, so the person's one press of Turn on is the confirmation. The hub
does not try to tell from the words of a chat whether the person "really asked".
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shlex
import sqlite3
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import when
from .engine import EngineError

log = logging.getLogger(__name__)
TEXT, TASKS, UNCONFIRMED = 2000, 20, 5  # characters of a task's text; tasks an account; tasks KOMET made that nobody turned on yet
WINDOW = 6 * 3600.0  # how late a run may start, at most (see above)
PER_HOUR, INSTALL_PER_HOUR = 6, 12  # starts in any hour: an account's, and everyone's together (Run now counts)
KEPT_RUNS = 30  # runs kept per task, the newest
FOLLOW = 2 * 3600.0  # a run still working after this long is no longer waited for
SETTLE = 10.0  # seconds after a start in which an engine that says the turn is over may not have begun it yet
COMMAND = "task-add"
PASSED = "Passed to KOMET's tasks: "  # what services/komet-engine/task-add prints, followed by "<when> | <what>"
# Added to a task's text when it is sent, as the names of added files are: a run has nobody to answer a question.
RUN_LINE = "[Run by KOMET as a scheduled task. The person may be away: finish without asking.]"
WAITING, ENDED = ("recorded", "starting", "started"), ("finished", "stopped", "failed", "missed", "skipped", "not known")
PLACES = ("new", "project", "conversation")
_OPERATORS = set("();<>|&")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, text TEXT NOT NULL, schedule TEXT NOT NULL, zone TEXT NOT NULL,
  place TEXT NOT NULL CHECK (place IN ('new', 'project', 'conversation')), target TEXT,
  paused INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL CHECK (source IN ('person', 'komet')), origin TEXT UNIQUE, made_in TEXT,
  confirmed INTEGER NOT NULL DEFAULT 1, created REAL NOT NULL, next REAL, done INTEGER NOT NULL DEFAULT 0, gone INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS tasks_account ON tasks(account, gone, created);
CREATE INDEX IF NOT EXISTS tasks_next ON tasks(gone, done, next);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task TEXT NOT NULL, account TEXT NOT NULL, due REAL NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('time', 'now')), state TEXT NOT NULL, at REAL NOT NULL, tried REAL, started REAL,
  conversation TEXT, message TEXT, passed INTEGER NOT NULL DEFAULT 0, held TEXT NOT NULL DEFAULT '', why TEXT NOT NULL DEFAULT '',
  UNIQUE (task, due, kind));
CREATE INDEX IF NOT EXISTS runs_state ON runs(state, due);
CREATE INDEX IF NOT EXISTS runs_account ON runs(account, at);
CREATE TABLE IF NOT EXISTS marks (message TEXT PRIMARY KEY, conversation TEXT NOT NULL, account TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS switches (account TEXT PRIMARY KEY, auto INTEGER NOT NULL DEFAULT 0, zone TEXT);
"""
_TASK = "id, account, text, schedule, zone, place, target, paused, source, made_in, confirmed, created, next, done"
_RUN = "id, task, account, due, kind, state, at, tried, started, conversation, message, passed, held, why"


class TaskRefused(ValueError):
    """A fixed, plain reason why a task was not made or changed."""


class TaskFailed(Exception):
    """A run that certainly did not start, and why, in plain words. `pause`: the task cannot run again as it is."""

    def __init__(self, text: str, *, pause: bool = False):
        super().__init__(text)
        self.pause = pause


def clean(text) -> str:
    """A task's text as it is kept: what the person wrote, without control characters, or TaskRefused."""
    if not isinstance(text, str):
        raise TaskRefused(f"A task says what KOMET should do, in 1 to {TEXT} characters.")
    kept = "".join(ch for ch in text if ch in "\n\t" or ch >= " ").strip()
    if not kept or len(kept) > TEXT:
        raise TaskRefused(f"A task says what KOMET should do, in 1 to {TEXT} characters.")
    return kept


def asked(command) -> tuple[str, str] | None:
    """(when, what) when a terminal command is `task-add "<when>" "<what>"` and nothing else, as the shell passes it on.

    As with `remember` (komet/hub/memory.py): anything the shell would expand or chain makes it not a task, so that
    what is kept is what the agent wrote, not what a command produced.
    """
    if not isinstance(command, str) or len(command) > 2 * TEXT:
        return None
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return None
    if len(words) >= 3 and words[0] == "cd" and words[2] == "&&":  # the agent goes to its folder before a command
        words = words[3:]
    if len(words) != 3 or words[0] != COMMAND:
        return None
    if any(set(word) <= _OPERATORS for word in words[1:]) or any(mark in word for word in words[1:] for mark in "$`"):
        return None
    phrase, what = " ".join(words[1].split()), " ".join("".join(ch if ch >= " " else " " for ch in words[2]).split())
    if not phrase or not what or len(phrase) > when.PHRASE or len(what) > TEXT or "|" in phrase:
        return None
    return phrase, what


def passed(output, phrase: str, what: str) -> bool:
    """Whether the command's output says that this very task was passed on (the shell did not change it)."""
    # (an old conversation may have the name with one capital; it is still read)
    return isinstance(output, str) and any(line.strip().replace("KOMET's".capitalize(), "KOMET's", 1) == f"{PASSED}{phrase} | {what}"
                                           for line in output.splitlines())


def window_of(schedule: dict) -> float:
    """How late a run of this schedule may start: WINDOW, or its own interval when that is shorter."""
    return min(WINDOW, when.interval(schedule))


class TaskStore:
    """One SQLite file. Calls are short and serialised; safe to call from worker threads."""

    def __init__(self, path, *, clock=time.time, zone: str = "UTC"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock, self._lock = clock, threading.Lock()
        try:
            when.zone(zone)
        except when.WhenRefused:
            zone = "UTC"  # a computer whose zone KOMET cannot name: times are then written in UTC, and the page says so
        self.zone = zone  # the hub's own zone: what a task gets when its account has named none
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def now(self) -> float:
        """The time by the store's clock: the one clock of everything about tasks, so that a test can set it."""
        return self._clock()

    # the account's switch and zone -------------------------------------------------------------------
    def _switch(self, account: str) -> dict:
        row = self._db.execute("SELECT auto, zone FROM switches WHERE account=?", (account,)).fetchone()
        return {"auto": bool(row[0]), "zone": row[1] or self.zone} if row else {"auto": False, "zone": self.zone}

    def switch(self, account: str) -> dict:
        """{"auto": KOMET may run this account's tasks by itself (off until switched on), "zone": its time zone}."""
        with self._lock:
            return self._switch(account)

    def set_switch(self, account: str, *, auto=None, zone=None) -> dict:
        """Turning the switch on counts every task of the account from now: what passed while it was off stays passed."""
        if auto is not None and not isinstance(auto, bool):
            raise TaskRefused("A switch is on or off.")
        if zone is not None:
            self._zone(zone)
        with self._lock:
            now = self._switch(account)
            turned_on = auto is True and not now["auto"]
            now = {"auto": now["auto"] if auto is None else auto, "zone": now["zone"] if zone is None else zone}
            self._db.execute("INSERT INTO switches (account, auto, zone) VALUES (?,?,?) "
                             "ON CONFLICT(account) DO UPDATE SET auto=excluded.auto, zone=excluded.zone", (account, int(now["auto"]), now["zone"]))
            if turned_on:
                for row in self._db.execute("SELECT id, schedule, zone FROM tasks WHERE account=? AND gone=0 AND done=0", (account,)).fetchall():
                    self._renew(row[0], json.loads(row[1]), row[2])
        return now

    @staticmethod
    def _zone(name) -> str:
        try:
            when.zone(name)
        except when.WhenRefused as exc:
            raise TaskRefused(str(exc)) from None
        return name

    def _renew(self, task: str, schedule: dict, zone: str) -> float | None:
        """Count the task from now: its next due time, or done when it has none left."""
        nxt = when.next_due(schedule, zone, self._clock())
        self._db.execute("UPDATE tasks SET next=?, done=? WHERE id=?", (nxt, 0 if nxt is not None else 1, task))
        return nxt

    # tasks -------------------------------------------------------------------------------------------
    def _shape(self, row) -> dict:
        schedule = json.loads(row[3])
        task = {"id": row[0], "account": row[1], "text": row[2], "schedule": schedule, "when": when.describe(schedule), "zone": row[4],
                "place": row[5], "target": row[6], "paused": bool(row[7]), "source": row[8], "made_in": row[9], "confirmed": bool(row[10]),
                "created": row[11], "next": row[12], "done": bool(row[13])}
        last = self._db.execute(f"SELECT {_RUN} FROM runs WHERE task=? ORDER BY id DESC LIMIT 1", (row[0],)).fetchone()  # noqa: S608  this file's own column names; every value is bound
        task["last"] = self._run(last) if last else None
        return task

    @staticmethod
    def _run(row) -> dict:
        return {"id": row[0], "task": row[1], "account": row[2], "due": row[3], "kind": row[4], "state": row[5], "at": row[6],
                "tried": row[7], "started": row[8], "conversation": row[9], "message": row[10], "passed": row[11], "held": row[12],
                "why": row[13], "late": max(0.0, row[7] - row[3]) if row[7] is not None else None}

    def list(self, account: str) -> list[dict]:
        """The account's tasks, oldest first."""
        with self._lock:
            rows = self._db.execute(f"SELECT {_TASK} FROM tasks WHERE account=? AND gone=0 ORDER BY created, rowid", (account,)).fetchall()  # noqa: S608  as above
            return [self._shape(row) for row in rows]

    def get(self, account: str, task) -> dict | None:
        """The task when it belongs to the account, else None (the same answer as for one that does not exist)."""
        if not isinstance(task, str):
            return None
        with self._lock:
            row = self._db.execute(f"SELECT {_TASK} FROM tasks WHERE id=? AND account=? AND gone=0", (task, account)).fetchone()  # noqa: S608  as above
            return self._shape(row) if row else None

    def _count(self, account: str) -> int:
        return self._db.execute("SELECT count(*) FROM tasks WHERE account=? AND gone=0", (account,)).fetchone()[0]

    @staticmethod
    def _checked(schedule) -> dict:
        try:
            return when.check(schedule)
        except when.WhenRefused as exc:
            raise TaskRefused(str(exc)) from None

    def read(self, phrase, zone: str) -> dict:
        """The schedule a phrase names for someone in that zone, at this moment; TaskRefused when it names none."""
        try:
            return when.read(phrase, datetime.fromtimestamp(self._clock(), when.zone(zone)).replace(tzinfo=None))
        except when.WhenRefused as exc:
            raise TaskRefused(str(exc)) from None

    @staticmethod
    def _place(place, target) -> tuple[str, str | None]:
        if place not in PLACES or (place != "new" and (not isinstance(target, str) or not 0 < len(target) <= 64)):
            raise TaskRefused("A task runs in a new conversation, in a project, or in one conversation.")
        return place, target if place != "new" else None

    def add(self, account: str, text, schedule, *, zone=None, place="new", target=None) -> dict:
        """A task the person made. It is on at once; whether it runs is up to the two switches."""
        text, schedule = clean(text), self._checked(schedule)
        place, target = self._place(place, target)
        zone = self._zone(zone) if zone is not None else None
        task = str(uuid.uuid4())
        with self._lock:
            zone = zone or self._switch(account)["zone"]
            nxt = when.next_due(schedule, zone, self._clock())
            if nxt is None:
                raise TaskRefused("That time has passed.")
            if self._count(account) >= TASKS:
                raise TaskRefused(f"An account has up to {TASKS} tasks. Delete one first.")
            self._db.execute("INSERT INTO tasks (id, account, text, schedule, zone, place, target, source, created, next) "
                             "VALUES (?,?,?,?,?,?,?, 'person', ?, ?)",
                             (task, account, text, json.dumps(schedule, sort_keys=True), zone, place, target, self._clock(), nxt))
        return self.get(account, task)

    def take(self, account: str, phrase: str, what: str, origin: str, *, on: bool, place: str = "new", target: str | None = None,
             made_in: str | None = None) -> tuple[str, dict | None]:
        """A task KOMET asked for with the event `origin`: ("made", the task), or ("off" | "full" | "many" | "past" |
        "unread" | "seen", None). Every event is dealt with once, also when the answer was no, so that reading a
        conversation again never brings back a task that was refused or deleted. Always made paused (see above)."""
        with self._lock:
            before = self._db.execute("SELECT gone FROM tasks WHERE origin=?", (origin,)).fetchone()
            if before:
                return "seen", None
            zone, answer, schedule, nxt = self._switch(account)["zone"], "made", None, None
            try:
                schedule = when.read(phrase, datetime.fromtimestamp(self._clock(), when.zone(zone)).replace(tzinfo=None))
                text = clean(what)
                nxt = when.next_due(schedule, zone, self._clock())
            except (when.WhenRefused, TaskRefused):
                answer = "unread"
            waiting = self._db.execute("SELECT count(*) FROM tasks WHERE account=? AND gone=0 AND source='komet' AND confirmed=0",
                                       (account,)).fetchone()[0]
            if not on:
                answer = "off"
            elif answer == "made" and nxt is None:
                answer = "past"
            elif answer == "made" and self._count(account) >= TASKS:
                answer = "full"
            elif answer == "made" and waiting >= UNCONFIRMED:
                answer = "many"
            task, made = str(uuid.uuid4()), answer == "made"
            self._db.execute(
                "INSERT INTO tasks (id, account, text, schedule, zone, place, target, paused, source, origin, made_in, confirmed, created, next, gone) "
                "VALUES (?,?,?,?,?,?,?, 1, 'komet', ?, ?, 0, ?, ?, ?)",
                (task, account, text if made else "", json.dumps(schedule, sort_keys=True) if made else "{}", zone, place if made else "new",
                 target if made else None, origin, made_in, self._clock(), nxt if made else None, 0 if made else 1))
        return (answer, self.get(account, task)) if made else (answer, None)

    def change(self, account: str, task: str, *, text=None, schedule=None, zone=None, place=None, target=None, paused=None) -> dict | None:
        """New text, schedule, zone, place or pause for a task of the account; None when it is not the account's.
        A new schedule, and taking the pause off, count the task from now."""
        found = self.get(account, task)
        if found is None:
            return None
        if paused is not None and not isinstance(paused, bool):
            raise TaskRefused("A task is paused or it is not.")
        new_text = found["text"] if text is None else clean(text)
        new_schedule = found["schedule"] if schedule is None else self._checked(schedule)
        new_zone = found["zone"] if zone is None else self._zone(zone)
        new_place, new_target = (found["place"], found["target"]) if place is None else self._place(place, target)
        new_paused = found["paused"] if paused is None else paused
        again = schedule is not None or zone is not None or (found["paused"] and not new_paused)
        with self._lock:
            if again and when.next_due(new_schedule, new_zone, self._clock()) is None and not new_paused:
                raise TaskRefused("That time has passed. Give the task a new time first.")
            self._db.execute("UPDATE tasks SET text=?, schedule=?, zone=?, place=?, target=?, paused=?, confirmed=? WHERE id=? AND account=?",
                             (new_text, json.dumps(new_schedule, sort_keys=True), new_zone, new_place, new_target, int(new_paused),
                              1 if not new_paused else int(found["confirmed"]), task, account))
            if again:
                self._renew(task, new_schedule, new_zone)
        return self.get(account, task)

    def remove(self, account: str, task) -> bool:
        """Delete a task of the account and its runs. One KOMET made keeps an empty row, so its event is never taken again."""
        if not isinstance(task, str):
            return False
        with self._lock:
            changed = self._db.execute("UPDATE tasks SET text='', gone=1, next=NULL WHERE id=? AND account=? AND gone=0", (task, account)).rowcount
            if changed:
                self._db.execute("DELETE FROM runs WHERE task=?", (task,))
                self._db.execute("DELETE FROM tasks WHERE gone=1 AND origin IS NULL")
        return changed > 0

    def pause(self, task: str) -> None:
        with self._lock:
            self._db.execute("UPDATE tasks SET paused=1 WHERE id=?", (task,))

    # the label on a task's message, and what a deleted conversation takes with it ------------------------
    def marked(self, conversation: str, message) -> bool:
        """Whether this message of this conversation was sent by a task: read from the hub's own record, never from its words."""
        if not isinstance(message, str):
            return False
        with self._lock:
            return self._db.execute("SELECT 1 FROM marks WHERE message=? AND conversation=?", (message, conversation)).fetchone() is not None

    def forget_conversation(self, conversation: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM marks WHERE conversation=?", (conversation,))

    # runs: what the scheduler writes -------------------------------------------------------------------
    def due(self) -> list[dict]:
        """Every task whose next due time has come, whoever's it is and whether or not it may run: the scheduler decides."""
        with self._lock:
            rows = self._db.execute(
                "SELECT t.id, t.account, t.schedule, t.zone, t.paused, t.next, coalesce(s.auto, 0) FROM tasks t LEFT JOIN switches s "
                "ON s.account=t.account WHERE t.gone=0 AND t.done=0 AND t.next IS NOT NULL AND t.next<=? ORDER BY t.next, t.rowid",
                (self._clock(),)).fetchall()
        return [{"id": r[0], "account": r[1], "schedule": json.loads(r[2]), "zone": r[3], "paused": bool(r[4]), "next": r[5], "auto": bool(r[6])}
                for r in rows]

    def soonest(self) -> float | None:
        """The next due time of any task, or None when nothing is due any more: how long the scheduler may wait."""
        with self._lock:
            return self._db.execute("SELECT min(next) FROM tasks WHERE gone=0 AND done=0 AND next IS NOT NULL").fetchone()[0]

    def recount(self) -> int:
        """Bring back a next due time that lies later than the clock says it should: the clock was ahead when it was
        worked out and has been set back since. How many were. A time that was taken before that is not taken again:
        `claim` finds its run."""
        now, changed = self._clock(), 0
        with self._lock:
            for task, schedule, zone, stored in self._db.execute(
                    "SELECT id, schedule, zone, next FROM tasks WHERE gone=0 AND done=0 AND next>?", (now,)).fetchall():
                right = when.next_due(json.loads(schedule), zone, now)
                if right is not None and right < stored:
                    self._db.execute("UPDATE tasks SET next=? WHERE id=?", (right, task))
                    changed += 1
        return changed

    def claim(self, task: str, due: float | None, nxt: float | None, *, state: str = "recorded", passed: int = 0, held: str = "",
              why: str = "") -> bool:
        """Write a due time down as a run (none when `due` is None) and move the task on, in one step. False when that
        due time was written down before: it is then only moved on, never taken twice."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                new = True
                if due is not None:
                    account = self._db.execute("SELECT account FROM tasks WHERE id=?", (task,)).fetchone()[0]
                    new = self._db.execute(
                        "INSERT OR IGNORE INTO runs (task, account, due, kind, state, at, passed, held, why) VALUES (?,?,?, 'time', ?,?,?,?,?)",
                        (task, account, due, state, self._clock(), passed, held, why)).rowcount > 0
                self._db.execute("UPDATE tasks SET next=?, done=? WHERE id=?", (nxt, 0 if nxt is not None else 1, task))
                self._db.execute("DELETE FROM runs WHERE task=? AND id NOT IN (SELECT id FROM runs WHERE task=? ORDER BY id DESC LIMIT ?)",
                                 (task, task, KEPT_RUNS))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return new

    def run_now(self, account: str, task) -> str | None:
        """The person pressed Run now: "waiting", or "busy" when a run of this task is waiting or under way; None when
        the task is not the account's."""
        if self.get(account, task) is None:
            return None
        with self._lock:
            if self._db.execute(f"SELECT 1 FROM runs WHERE task=? AND state IN ({','.join('?' * len(WAITING))})", (task, *WAITING)).fetchone():  # noqa: S608  as above
                return "busy"
            now = self._clock()
            self._db.execute("INSERT OR IGNORE INTO runs (task, account, due, kind, state, at) VALUES (?,?,?, 'now', 'recorded', ?)",
                             (task, account, now, now))
        return "waiting"

    def runs(self, state: str) -> list[dict]:
        """The runs in one state, the one due first at the head, each with its task (None when the task is gone)."""
        with self._lock:
            rows = self._db.execute(f"SELECT {_RUN} FROM runs WHERE state=? ORDER BY due, id", (state,)).fetchall()  # noqa: S608  as above
            out = []
            for row in rows:
                run = self._run(row)
                task = self._db.execute(f"SELECT {_TASK} FROM tasks WHERE id=? AND gone=0", (run["task"],)).fetchone()  # noqa: S608  as above
                run["of"] = self._shape(task) if task else None
                run["auto"] = self._switch(run["account"])["auto"]
                out.append(run)
        return out

    def set_run(self, run: int, state: str, *, why: str | None = None, held: str | None = None, message: str | None = None,
                tried: float | None = None, started: float | None = None) -> None:
        with self._lock:
            self._db.execute("UPDATE runs SET state=?, at=?, why=coalesce(?, why), held=coalesce(?, held), message=coalesce(?, message), "
                             "tried=coalesce(?, tried), started=coalesce(?, started) WHERE id=?",
                             (state, self._clock(), why, held, message, tried, started, run))

    def hold(self, run: int, held: str) -> None:
        """Why a run is waiting; the first reason stays (a run late because KOMET was down stays so when a turn is then in its way)."""
        with self._lock:
            self._db.execute("UPDATE runs SET held=? WHERE id=? AND held=''", (held, run))

    def hold_all(self, held: str) -> None:
        """Every run that waits and has no reason yet waits for this one."""
        with self._lock:
            self._db.execute("UPDATE runs SET held=? WHERE state='recorded' AND held=''", (held,))

    def placed(self, run: int, conversation: str, message: str, account: str) -> None:
        """Before the message is sent: which conversation the run is in, and that this message there is a task's."""
        with self._lock:
            self._db.execute("UPDATE runs SET conversation=? WHERE id=?", (conversation, run))
            self._db.execute("INSERT OR IGNORE INTO marks (message, conversation, account) VALUES (?,?,?)", (message, conversation, account))

    def interrupted(self) -> int:
        """komet-core has just come up: a run that was being started when it went down is not known, and stays so."""
        with self._lock:
            return self._db.execute("UPDATE runs SET state='not known', at=?, why=? WHERE state='starting'",
                                    (self._clock(), "KOMET was restarted while this was starting. It was not started again.")).rowcount

    def starts(self, since: float, account: str | None = None) -> int:
        """How many runs were started (or tried) since then, an account's or everyone's."""
        with self._lock:
            return self._db.execute("SELECT count(*) FROM runs WHERE tried>=? AND (? IS NULL OR account=?)", (since, account, account)).fetchone()[0]

    def news(self, account: str, after: float) -> list[dict]:
        """The account's runs that ended after that moment, oldest first, for the page's quiet notice."""
        with self._lock:
            rows = self._db.execute(
                f"SELECT r.id, r.state, r.at, r.conversation, t.id, t.text FROM runs r JOIN tasks t ON t.id=r.task WHERE r.account=? AND r.at>? "  # noqa: S608  as above
                f"AND t.gone=0 AND r.state IN ({','.join('?' * len(ENDED))}) ORDER BY r.at, r.id LIMIT 10", (account, after, *ENDED)).fetchall()
        return [{"run": r[0], "state": r[1], "at": r[2], "conversation": r[3], "task": r[4], "text": r[5][:200]} for r in rows]

    def counts(self) -> dict:
        """For the administrator's System panel: numbers only, nobody's tasks."""
        with self._lock:
            tasks = self._db.execute("SELECT count(*) FROM tasks WHERE gone=0").fetchone()[0]
            accounts = self._db.execute("SELECT count(*) FROM switches WHERE auto=1").fetchone()[0]
            runs = self._db.execute("SELECT count(*) FROM runs WHERE tried>=?", (self._clock() - 86400,)).fetchone()[0]
        return {"tasks": tasks, "accounts_on": accounts, "runs_in_a_day": runs}


def _span(seconds: float) -> str:
    return f"{round(seconds / 3600)} hours" if seconds >= 7200 else f"{max(1, round(seconds / 60))} minutes"


class Runner:
    """The one scheduler. `tick` is all of it: a pass over what is due, what waits and what is under way, given the
    time by the store's clock. The loop around it only waits; tests call `tick` and never sleep.

    `begin(task, message, placed)` starts a run as an ordinary turn and returns when the engine has taken the message;
    it calls `placed(conversation)` before it sends. It raises TaskFailed for a run that certainly did not start and
    lets the engine's own error through otherwise. `alive(account)` is whether the account exists and is not
    disabled; `running()` how many turns run in the engine, anyone's; `status(conversation)` one conversation's.
    """

    def __init__(self, store: TaskStore, *, on: bool, begin, alive, running, status):
        self.store, self.on, self._clock = store, on, store.now
        self._begin, self._alive, self._running, self._status = begin, alive, running, status
        self._fresh, self._loop, self._wake = True, None, None

    # the pass ----------------------------------------------------------------------------------------
    async def tick(self) -> float:
        """One pass. Returns how many seconds it can wait before the next."""
        store = self.store
        if self._fresh:  # the first pass since komet-core came up
            self._fresh = False
            await asyncio.to_thread(store.interrupted)
        await asyncio.to_thread(store.recount)
        for task in await asyncio.to_thread(store.due):
            await self._take(task)
        if not self.on:  # komet-core was made again with tasks off: what waited does not start later, what runs is followed to its end
            for run in await asyncio.to_thread(store.runs, "recorded"):
                await asyncio.to_thread(store.set_run, run["id"], "skipped", why="Not run: tasks were switched off before it could start.")
            following = [run for run in await asyncio.to_thread(store.runs, "started") if not await self._ended(run)]
            return 5.0 if following else 30.0
        for run in await asyncio.to_thread(store.runs, "started"):
            if not await self._ended(run):
                await asyncio.to_thread(store.hold_all, "busy")
                return 5.0  # its turn is still running: nothing else starts
        for run in await asyncio.to_thread(store.runs, "recorded"):
            if not await self._start(run):
                return 5.0  # it waits (a turn is running, or the engine cannot be asked): so does everything behind it
            if await asyncio.to_thread(store.runs, "started"):
                await asyncio.to_thread(store.hold_all, "busy")
                return 2.0  # one at a time: the next waits for this one's turn to end
        soonest = await asyncio.to_thread(store.soonest)
        return 30.0 if soonest is None else min(30.0, max(0.0, soonest - self._clock()))

    async def _take(self, task: dict) -> None:
        """A due time has come: write it down and move the task on. Only the newest due time counts."""
        store, now = self.store, self._clock()
        due, passed_over = task["next"], 0
        if now - due > 8 * 86400:  # long ago: count from a week back, and say "many"
            due, passed_over = when.next_due(task["schedule"], task["zone"], now - 8 * 86400) or due, 999
        while True:
            later = when.next_due(task["schedule"], task["zone"], due)
            if later is None or later > now:
                break
            due, passed_over = later, min(999, passed_over + 1)
        nxt, once = when.next_due(task["schedule"], task["zone"], now), task["schedule"]["kind"] == "once"
        if not self.on or not task["auto"] or task["paused"]:
            # Off or paused: moved on with no run. A single time that passed this way is said so, or the task would show nothing.
            why = "It is paused." if task["paused"] else "Tasks are switched off." if not self.on else "Your tasks are switched off."
            await asyncio.to_thread(lambda: store.claim(task["id"], due if once else None, nxt, state="skipped", why="Its time passed. " + why))
            return
        if not await asyncio.to_thread(self._alive, task["account"]):
            await asyncio.to_thread(lambda: store.claim(task["id"], due, nxt, state="skipped", passed=passed_over,
                                                        why="Not run: its account is disabled or no longer exists."))
            return
        late, window = now - due, window_of(task["schedule"])
        if late > window:
            await asyncio.to_thread(lambda: store.claim(
                task["id"], due, nxt, state="missed", passed=passed_over,
                why=f"KOMET was not running at its time, and it was more than {_span(window)} late."))
            return
        await asyncio.to_thread(lambda: store.claim(task["id"], due, nxt, passed=passed_over, held="down" if late > 90 else ""))

    async def _start(self, run: dict) -> bool:
        """Start a waiting run, or end it without starting. False: it must wait, and so must the runs behind it."""
        store, now, task = self.store, self._clock(), run["of"]
        if task is None:  # deleted while it waited
            await asyncio.to_thread(store.set_run, run["id"], "skipped", why="The task was deleted.")
            return True
        if not await asyncio.to_thread(self._alive, run["account"]):
            await asyncio.to_thread(store.set_run, run["id"], "skipped", why="Not run: its account is disabled or no longer exists.")
            return True
        if run["kind"] == "time" and (not run["auto"] or task["paused"]):
            await asyncio.to_thread(store.set_run, run["id"], "skipped", why="It was switched off before it could start.")
            return True
        window = window_of(task["schedule"])
        if now - run["due"] > window:
            why = "KOMET was not running" if run["held"] == "down" else "KOMET was busy" if run["held"] == "busy" else "It could not be started"
            await asyncio.to_thread(store.set_run, run["id"], "missed", why=f"{why}, and it would have been more than {_span(window)} late.")
            return True
        hour = now - 3600
        if await asyncio.to_thread(store.starts, hour, run["account"]) >= PER_HOUR or await asyncio.to_thread(store.starts, hour) >= INSTALL_PER_HOUR:
            await asyncio.to_thread(store.set_run, run["id"], "skipped", why="Not run: too many tasks were started within an hour.")
            return True
        try:
            busy = await self._running() > 0
        except EngineError:
            await asyncio.to_thread(store.hold, run["id"], "down")
            return False
        if busy:
            await asyncio.to_thread(store.hold, run["id"], "busy")
            return False
        message = str(uuid.uuid4())  # the engine gives the message's event this very id: how the hub knows it again
        await asyncio.to_thread(lambda: store.set_run(run["id"], "starting", message=message, tried=now))
        try:
            await self._begin(task, message, lambda conversation: store.placed(run["id"], conversation, message, run["account"]))
        except TaskFailed as exc:
            await asyncio.to_thread(store.set_run, run["id"], "failed", why=str(exc))
            if exc.pause:
                await asyncio.to_thread(store.pause, task["id"])
        except EngineError as exc:
            if exc.uncertain:
                await asyncio.to_thread(store.set_run, run["id"], "not known",
                                        why="The agent engine did not say whether it took this. It was not sent again.")
            else:
                await asyncio.to_thread(store.set_run, run["id"], "failed", why="Not started: " + str(exc))
        except Exception as exc:  # anything else leaves the outcome open: shown, and never tried again
            log.warning("a task's run could not be followed: %s", type(exc).__name__)
            await asyncio.to_thread(store.set_run, run["id"], "not known", why="KOMET could not tell whether this started. It was not started again.")
        else:
            await asyncio.to_thread(lambda: store.set_run(run["id"], "started", started=now))
        return True

    async def _ended(self, run: dict) -> bool:
        """Whether a started run's turn is over; its outcome is written down when it is."""
        store, now = self.store, self._clock()
        if not run["conversation"]:  # cannot be: a run is placed before it is sent. Shown rather than followed blindly.
            await asyncio.to_thread(store.set_run, run["id"], "not known", why="KOMET could not tell where this ran.")
            return True
        try:
            status = await self._status(run["conversation"])
            status = None if status == "unknown" else status  # an answer that could not be read: look again
        except EngineError as exc:
            if exc.missing:
                await asyncio.to_thread(store.set_run, run["id"], "stopped", why="Its conversation was deleted while it ran.")
                return True
            status = None  # the engine cannot be asked right now: look again
        # Just after the start an engine that says "idle" has not begun, and in a conversation that was there before, any
        # ending it names may be the turn before's. Below zero the clock was set back meanwhile: that is not "just after".
        fresh = 0 <= now - (run["started"] or now) < SETTLE and (status == "idle" or (run["of"] or {}).get("place") == "conversation")
        if status in ("running", "waiting_for_confirmation") or status is None or fresh:
            if now - (run["started"] or now) > FOLLOW:
                await asyncio.to_thread(store.set_run, run["id"], "not known",
                                        why=f"It was still working after {_span(FOLLOW)} and was not followed further.")
                return True
            return False
        state, why = {"finished": ("finished", ""), "idle": ("finished", ""), "paused": ("stopped", "It was stopped."),
                      "stuck": ("failed", "KOMET was going in circles and was stopped.")}.get(status, ("failed", "It ended on an error."))
        await asyncio.to_thread(store.set_run, run["id"], state, why=why)
        return True

    # the loop ----------------------------------------------------------------------------------------
    def poke(self) -> None:
        """Something changed (Run now, a new task): look now instead of at the next pass."""
        if self._wake is not None:
            self._wake.set()

    async def _forever(self) -> None:
        while True:
            self._wake.clear()  # before the pass, not after: a press of Run now during a pass is then not lost
            try:
                wait = await self.tick()
            except Exception as exc:  # the scheduler must outlive one bad pass; the next one tries again
                log.warning("a pass over the tasks failed: %s", type(exc).__name__)
                wait = 30.0
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=min(30.0, max(0.5, wait)))

    def start(self) -> None:
        """Begin the passes, on the running event loop. Once."""
        if self._loop is None:
            self._wake = asyncio.Event()
            self._loop = asyncio.get_running_loop().create_task(self._forever())

    async def stop(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop
            self._loop = None
