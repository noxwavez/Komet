"""Which hub conversation belongs to which account, and to which project. The answer is only ever read here, on the server.

A conversation id is made by komet-core, never taken from the page. A conversation whose start the
engine did not confirm is kept as `uncertain` and is never started again.

A project is an account's own: a name, a few lines about it, its settings (komet/hub/projects.py), and one folder in the engine that all its
conversations work in, so that what one conversation made is there for the next. A conversation is put into a
project when it is made; moving it later means that the engine takes it up again in another folder (komet/hub/moves.py).

A conversation's title starts as the first words of its first message. The person can give it another, and can
pin it so that it stays at the top of their list. Finding one by its title looks only at the asking account's rows.
"""
from __future__ import annotations

import sqlite3
import threading
import time
import unicodedata
import uuid
from pathlib import Path

from . import projects as setting
from .projects import ProjectRefused

_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, title TEXT NOT NULL, created REAL NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('starting', 'ready', 'uncertain')));
CREATE INDEX IF NOT EXISTS conversations_account ON conversations(account, created);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, account TEXT NOT NULL, name TEXT NOT NULL, about TEXT NOT NULL, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS projects_account ON projects(account, created);
CREATE TABLE IF NOT EXISTS given (
  conversation TEXT PRIMARY KEY, project TEXT NOT NULL, stamp TEXT NOT NULL, without TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS handoffs (
  step TEXT PRIMARY KEY, parent TEXT NOT NULL, account TEXT NOT NULL, folder TEXT NOT NULL, who TEXT NOT NULL, task TEXT NOT NULL,
  turn TEXT NOT NULL, child TEXT NOT NULL, state TEXT NOT NULL, why TEXT NOT NULL DEFAULT '', noted TEXT NOT NULL DEFAULT '',
  told INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
CREATE INDEX IF NOT EXISTS handoffs_parent ON handoffs(parent, created);
CREATE TABLE IF NOT EXISTS moves (
  conversation TEXT PRIMARY KEY, account TEXT NOT NULL, was TEXT, goes TEXT, stage TEXT NOT NULL, files TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS forks (
  conversation TEXT PRIMARY KEY, source TEXT NOT NULL, title TEXT NOT NULL, event TEXT, last TEXT NOT NULL DEFAULT '',
  kept TEXT NOT NULL DEFAULT '{}', tell INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS cuts (
  conversation TEXT NOT NULL, event TEXT NOT NULL, text TEXT NOT NULL, told TEXT NOT NULL DEFAULT '', PRIMARY KEY (conversation, event));
CREATE TABLE IF NOT EXISTS looks (
  conversation TEXT NOT NULL, id TEXT NOT NULL, turn TEXT NOT NULL, state TEXT NOT NULL, noted TEXT NOT NULL DEFAULT '',
  said TEXT NOT NULL DEFAULT '-', PRIMARY KEY (conversation, id));
CREATE TABLE IF NOT EXISTS chosen (
  conversation TEXT PRIMARY KEY, tools TEXT NOT NULL, tell INTEGER NOT NULL DEFAULT 0);
"""
_HANDOFF = ("step", "parent", "account", "folder", "who", "task", "turn", "child", "state", "why", "noted", "told")
TITLE = 80
NAME, ABOUT, PROJECTS = 60, 2000, 50
TURNS = 99  # conversations with a turn under way or an answer not looked at that are told of; the engine takes 99 at once
PINNED = 20  # so many of an account's conversations can be pinned: the list always gives them, however old they are
ASKED, WORDS, FOUND = 100, 8, 50  # a search: so many characters and words are read, and at most so many rows of a kind come back
TURNING = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class ConversationRefused(ValueError):
    pass


def _title(text) -> str:
    """A title the person typed: one line of 1 to TITLE characters, with nothing a list cannot show. Left out are control
    characters, halves of characters (which cannot be kept) and the marks that turn the direction of the text after them."""
    kept = "".join(" " if unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp") or ch in TURNING else ch for ch in text) if isinstance(text, str) else ""
    line = " ".join(kept.split())
    if len(line) > TITLE or not any(ch.isprintable() and not ch.isspace() for ch in line):
        raise ConversationRefused(f"A conversation's name is 1 to {TITLE} characters.")
    return line


def _fold(text) -> str:
    if not isinstance(text, str):
        return ""
    # accents are put aside, as in the search of what was said: "cafe" finds "café" in both
    return "".join(sign for sign in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(sign))


def words_of(text) -> list[str]:
    """What a search looks for: the first few words of what was typed, without regard to capitals."""
    return _fold(text[:ASKED]).split()[:WORDS] if isinstance(text, str) else []


def _name(text) -> str:
    line = " ".join("".join(ch if ch >= " " else " " for ch in text).split()) if isinstance(text, str) else ""
    if not line or len(line) > NAME:
        raise ProjectRefused(f"A project needs a name of up to {NAME} characters.")
    return line


def _about(text) -> str:
    if text is None:
        return ""
    if not isinstance(text, str) or len(text) > ABOUT:
        raise ProjectRefused(f"What a project is about may take up to {ABOUT} characters.")
    return "".join(ch for ch in text if ch in "\n\t" or ch >= " ").strip()


def title_of(text: str) -> str:
    line = " ".join(text.split())
    return line if len(line) <= TITLE else line[: TITLE - 1].rstrip() + "…"


def _holds(text, words) -> int:
    """For SQLite: whether a title or a name holds every one of the words (`words_of`, joined by spaces), without regard to
    capitals. SQLite's own lower() knows only A to Z."""
    return int(all(word in _fold(text) for word in words.split()))


def _row(row) -> dict:
    """A row of `id, title, created, state, project, pinned`, as the hub gives it."""
    return {"id": row[0], "title": row[1], "created": row[2], "state": row[3], "project": row[4], "pinned": row[5] is not None}


class ConversationStore:
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock, self._lock = clock, threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        before = self._db.execute("SELECT count(*) FROM sqlite_master WHERE name='given'").fetchone()[0] > 0
        self._db.executescript(_SCHEMA)
        columns = [row[1] for row in self._db.execute("PRAGMA table_info(conversations)")]
        if "project" not in columns:  # a store from before projects
            self._db.execute("ALTER TABLE conversations ADD COLUMN project TEXT")
        # a store from before names, pins and turns: when it was pinned, the title it began with, and its last turn (see `turns`)
        for column, kind in (("pinned", "REAL"), ("first", "TEXT"), ("turn", "TEXT"), ("turned", "REAL")):
            if column not in columns:  # each by itself: a start that was cut off between them is finished by the next
                self._db.execute(f"ALTER TABLE conversations ADD COLUMN {column} {kind}")
        if "settings" not in [row[1] for row in self._db.execute("PRAGMA table_info(projects)")]:
            self._db.execute("ALTER TABLE projects ADD COLUMN settings TEXT")
        if "said" not in [row[1] for row in self._db.execute("PRAGMA table_info(looks)")]:  # those from before are over: '-'
            self._db.execute("ALTER TABLE looks ADD COLUMN said TEXT NOT NULL DEFAULT '-'")
        if "at" not in [row[1] for row in self._db.execute("PRAGMA table_info(moves)")]:
            self._db.execute("ALTER TABLE moves ADD COLUMN at REAL NOT NULL DEFAULT 0")
        if not before:  # a store from before a project's settings: its conversations were told what there was, the description
            for project, about in self._db.execute("SELECT id, about FROM projects").fetchall():
                self._db.execute("INSERT OR IGNORE INTO given (conversation, project, stamp, without) SELECT id, project, ?, '' FROM conversations "
                                 "WHERE project=?", (setting.stamp({"about": about, "settings": setting.FIRST}), project))
        self._db.create_function("holds", 2, _holds, deterministic=True)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def create(self, account: str, first_text: str, project: str | None = None) -> str:
        """`project` is one `self.project(account, ...)` gave: whose it is was checked there."""
        conversation = str(uuid.uuid4())
        with self._lock:
            self._db.execute("INSERT INTO conversations (id, account, title, created, state, project) VALUES (?,?,?,?, 'starting', ?)",
                             (conversation, account, title_of(first_text), self._clock(), project))
        return conversation

    def mark(self, conversation: str, state: str) -> None:
        with self._lock:
            self._db.execute("UPDATE conversations SET state=? WHERE id=?", (state, conversation))

    def owned(self, account: str, conversation) -> dict | None:
        """The conversation when it belongs to the account, else None (the same answer as for one that does not exist)."""
        if not isinstance(conversation, str):
            return None
        with self._lock:
            row = self._db.execute("SELECT id, title, created, state, project, pinned, first FROM conversations WHERE id=? AND account=?",
                                   (conversation, account)).fetchone()
        return {**_row(row), "first": row[6] or row[1]} if row else None  # `first`: the title it began with (komet/hub/place.py)

    def list(self, account: str, limit: int = 100, project: str | None = None) -> list[dict]:
        """The account's conversations, newest first; those of one project when `project` is given, those of none when it is "". The pinned ones are
        always among them, however old: the page shows them first. The order stays by age, as the komet command reads it."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, title, created, state, project, pinned FROM conversations WHERE account=? AND (? IS NULL OR COALESCE(project, '')=?) "
                "AND (pinned IS NOT NULL OR id IN (SELECT id FROM conversations WHERE account=? AND (? IS NULL OR COALESCE(project, '')=?) "
                "ORDER BY created DESC LIMIT ?)) ORDER BY created DESC",
                (account, project, project, account, project, project, limit)).fetchall()
        return [_row(r) for r in rows]

    def rename(self, account: str, conversation, title) -> dict | None:
        """Another title for a conversation of the account; None when it is not the account's. The title it began with is
        kept beside it, since the folder its files are saved into on the person's computer is named after that one."""
        title = _title(title)
        with self._lock:
            done = self._db.execute("UPDATE conversations SET first=COALESCE(first, title), title=? WHERE id=? AND account=?",
                                    (title, conversation if isinstance(conversation, str) else "", account)).rowcount
        return self.owned(account, conversation) if done else None

    def pin(self, account: str, conversation, on: bool) -> dict | None:
        """Pins a conversation of the account to the top of its list, or lets it go; None when it is not the account's."""
        found = self.owned(account, conversation)
        if found is None:
            return None
        with self._lock:
            if on and not found["pinned"]:
                if self._db.execute("SELECT count(*) FROM conversations WHERE account=? AND pinned IS NOT NULL", (account,)).fetchone()[0] >= PINNED:
                    raise ConversationRefused(f"Up to {PINNED} conversations can be pinned. Unpin one first.")
                self._db.execute("UPDATE conversations SET pinned=? WHERE id=? AND account=?", (self._clock(), conversation, account))
            elif not on:
                self._db.execute("UPDATE conversations SET pinned=NULL WHERE id=? AND account=?", (conversation, account))
        return {**found, "pinned": bool(on)}

    def find(self, account: str, text, limit: int = 20) -> dict:
        """The account's conversations whose title, and projects whose name, hold every word of `text`, newest first and by
        name; with no word, the newest conversations and no project. `more` says that conversations were left out."""
        words, limit = " ".join(words_of(text)), max(1, min(int(limit), FOUND))
        with self._lock:
            rows = self._db.execute("SELECT id, title, created, state, project, pinned FROM conversations WHERE account=? AND holds(title, ?) "
                                    "ORDER BY created DESC LIMIT ?", (account, words, limit + 1)).fetchall()
            named = self._db.execute("SELECT id, name FROM projects WHERE account=? AND holds(name, ?) ORDER BY lower(name), created LIMIT ?",
                                     (account, words, limit)).fetchall() if words else []
        return {"conversations": [_row(r) for r in rows[:limit]], "projects": [{"id": r[0], "name": r[1]} for r in named], "more": len(rows) > limit}

    # turns: a note about each conversation KOMET was given something to do in, so the list can show it. "working" from
    # the message on; "new" when the turn has ended and nobody has looked since; nothing once it was looked at. Kept here
    # and not in memory: a turn that ends while komet-core restarts, or with no page open, is still told of.
    def turn_begins(self, conversation: str) -> None:
        with self._lock:
            self._db.execute("UPDATE conversations SET turn='working', turned=? WHERE id=?", (self._clock(), conversation))

    def turn(self, conversation: str) -> tuple[str | None, float | None]:
        with self._lock:
            row = self._db.execute("SELECT turn, turned FROM conversations WHERE id=?", (conversation,)).fetchone()
        return (row[0], row[1]) if row else (None, None)

    def turns(self, account: str, limit: int = TURNS) -> dict[str, tuple[str, float]]:
        """The account's conversations with a note, the latest first, no more than the engine is asked about at once."""
        with self._lock:
            rows = self._db.execute("SELECT id, turn, turned FROM conversations WHERE account=? AND turn IS NOT NULL ORDER BY turned DESC LIMIT ?",
                                    (account, limit)).fetchall()
        return {row[0]: (row[1], row[2]) for row in rows}

    def turned(self) -> dict[str, float | None]:
        """Every conversation that started, whoever's, the newest first, with when its last turn began: what the search
        index (komet/hub/words.py) compares itself with when komet-core starts. For komet-core alone, never for a request."""
        with self._lock:
            return dict(self._db.execute("SELECT id, turned FROM conversations WHERE state<>'starting' ORDER BY created DESC").fetchall())

    def turn_ends(self, conversation: str, turned: float | None, *, seen: bool) -> None:
        """`turned` is what the caller read before it asked the engine: a turn that began since then is left alone. And what
        was looked at in the meantime does not become new again."""
        with self._lock:
            self._db.execute("UPDATE conversations SET turn=? WHERE id=? AND turned IS ? AND (? OR turn='working')",
                             (None if seen else "new", conversation, turned, seen))

    def remove(self, conversation: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM conversations WHERE id=?", (conversation,))
            self._db.execute("DELETE FROM handoffs WHERE parent=?", (conversation,))
            self._db.execute("DELETE FROM given WHERE conversation=?", (conversation,))
            self._db.execute("DELETE FROM forks WHERE conversation=?", (conversation,))
            self._db.execute("DELETE FROM moves WHERE conversation=?", (conversation,))
            self._db.execute("DELETE FROM cuts WHERE conversation=?", (conversation,))
            self._db.execute("DELETE FROM looks WHERE conversation=?", (conversation,))
            self._db.execute("DELETE FROM chosen WHERE conversation=?", (conversation,))

    # the tools of a conversation (komet/hub/tools.py). `tell`: KOMET is told with the next message that they changed.
    def choose(self, conversation: str, tools, *, tell: bool = False) -> None:
        with self._lock:
            self._db.execute("INSERT INTO chosen (conversation, tools, tell) SELECT id, ?, ? FROM conversations WHERE id=? "
                             "ON CONFLICT(conversation) DO UPDATE SET tools=excluded.tools, tell=excluded.tell", (",".join(tools), int(tell),
                                                                                                                  conversation))

    def chosen(self, conversation: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT tools, tell FROM chosen WHERE conversation=?", (conversation,)).fetchone()
        return {"tools": [one for one in row[0].split(",") if one], "tell": bool(row[1])} if row else None

    def choice_told(self, conversation: str) -> None:
        with self._lock:
            self._db.execute("UPDATE chosen SET tell=0 WHERE conversation=?", (conversation,))

    # second looks (komet/hub/second.py): `id` is the id of the request for one, `turn` the person's message it is about.
    # "watch": to be decided when that turn ends; "sending", then "sent", "failed" or "uncertain". One that is not to be is dropped.
    # `said`: what was still not right when one was over, for the person ('' until that was measured, '-' for nothing).
    def watch_look(self, conversation: str, turn: str, look: str) -> None:
        """The person writes: this turn is watched from now on, and the one before it no longer."""
        with self._lock:
            self._db.execute("DELETE FROM looks WHERE conversation=? AND state='watch'", (conversation,))
            self._db.execute("INSERT OR IGNORE INTO looks (conversation, id, turn, state, said) SELECT id, ?, ?, 'watch', '' "
                             "FROM conversations WHERE id=?",
                             (look, turn, conversation))

    def drop_look(self, conversation: str, look: str | None = None) -> None:
        """The one that was watched for is not to be; or, by its id, one the engine did not take."""
        with self._lock:
            self._db.execute("DELETE FROM looks WHERE conversation=? AND (id=? OR (? IS NULL AND state='watch'))", (conversation, look, look))

    def add_look(self, conversation: str, turn: str, look: str) -> None:
        with self._lock:
            self._db.execute("INSERT INTO looks (conversation, id, turn, state, said) SELECT id, ?, ?, 'sending', '' FROM conversations WHERE id=?",
                             (look, turn, conversation))

    def open_look(self, conversation: str) -> dict | None:
        return next((row for row in self.looks(conversation) if row["state"] in ("watch", "sending")), None)

    def looks(self, conversation: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT id, turn, state, noted, said FROM looks WHERE conversation=? ORDER BY state='watch', rowid",
                                    (conversation,)).fetchall()
        return [dict(zip(("id", "turn", "state", "noted", "said"), row, strict=True)) for row in rows]

    def move_look(self, conversation: str, look: str, was: str, state: str) -> bool:
        """Compare and set: of two that want to move it from `was`, one does."""
        with self._lock:
            return self._db.execute("UPDATE looks SET state=? WHERE conversation=? AND id=? AND state=?",
                                    (state, conversation, look, was)).rowcount == 1

    def say_look(self, conversation: str, look: str, said: str) -> None:
        with self._lock:
            self._db.execute("UPDATE looks SET said=? WHERE conversation=? AND id=? AND said=''", (said, conversation, look))

    def note_look(self, conversation: str, look: str, at: str) -> None:
        """Where in the conversation it was first said that it did not go."""
        with self._lock:
            self._db.execute("UPDATE looks SET noted=? WHERE conversation=? AND id=? AND noted=''", (at, conversation, look))

    def open_looks(self) -> list[tuple[str, str]]:
        """(account, conversation) of every one that is watched for or was being sent: what komet-core takes up at its start."""
        with self._lock:
            return self._db.execute("SELECT DISTINCT c.account, c.id FROM looks l JOIN conversations c ON c.id=l.conversation "
                                    "WHERE l.state IN ('watch', 'sending')").fetchall()

    def looks_too(self, source: str, fresh: str, seen: set[str]) -> None:
        """A fork knows those of its copied part, so that they are not taken for the person's words there either."""
        with self._lock:
            rows = self._db.execute("SELECT id, turn FROM looks WHERE conversation=? AND state<>'watch' ORDER BY rowid", (source,)).fetchall()
            self._db.executemany("INSERT OR IGNORE INTO looks (conversation, id, turn, state) VALUES (?,?,?,'sent')",
                                 [(fresh, *row) for row in rows if row[0] in seen])

    # answers that Stop cut off (komet/hub/halt.py): the engine's mark of the stop, the words, and the message KOMET was
    # told of them with ('' until then; '-' for a specialist's, of which it is not told).
    def keep_cut(self, conversation: str, event: str, text: str, *, told: bool = False) -> None:
        with self._lock:  # only while the conversation is there: one that is being deleted leaves nothing behind
            self._db.execute("INSERT OR IGNORE INTO cuts (conversation, event, text, told) SELECT id, ?, ?, ? FROM conversations WHERE id=?",
                             (event, text, "-" if told else "", conversation))

    def cuts(self, conversation: str) -> dict[str, str]:
        with self._lock:
            return dict(self._db.execute("SELECT event, text FROM cuts WHERE conversation=? ORDER BY rowid", (conversation,)).fetchall())

    def untold_cuts(self, conversation: str) -> dict[str, str]:
        with self._lock:
            return dict(self._db.execute("SELECT event, text FROM cuts WHERE conversation=? AND told='' ORDER BY rowid", (conversation,)).fetchall())

    def cuts_told(self, conversation: str, events, message: str) -> None:
        with self._lock:
            self._db.executemany("UPDATE cuts SET told=? WHERE conversation=? AND event=?", [(message, conversation, event) for event in events])

    def cuts_too(self, source: str, fresh: str, seen: set[str]) -> None:
        """A fork keeps those of its copied part. Cut before the message KOMET was told with, it is told there anew."""
        with self._lock:
            rows = self._db.execute("SELECT event, text, told FROM cuts WHERE conversation=? ORDER BY rowid", (source,)).fetchall()
            self._db.executemany("INSERT OR IGNORE INTO cuts (conversation, event, text, told) VALUES (?,?,?,?)",
                                 [(fresh, event, text, told if told == "-" or told in seen else "") for event, text, told in rows if event in seen])

    # forks (komet/hub/forks.py): what a conversation was copied from. `event` is the answer it was cut at, `last` the
    # last copied event (empty until the copy is whole), `kept` what the page shows at copied events, `tell` whether
    # KOMET is still to be told that the files may be newer than the talk.
    def add_fork(self, conversation: str, source: str, title: str, event: str | None) -> None:
        with self._lock:
            self._db.execute("INSERT INTO forks (conversation, source, title, event, tell) VALUES (?,?,?,?,?)",
                             (conversation, source, title, event, 1 if event else 0))

    def fork_whole(self, conversation: str, last: str, kept: str) -> None:
        """The copy is there: from now on it is a conversation like any other. Both rows or neither."""
        with self._lock:
            self._db.execute("BEGIN")
            try:
                self._db.execute("UPDATE forks SET last=?, kept=? WHERE conversation=?", (last, kept, conversation))
                self._db.execute("UPDATE conversations SET state='ready' WHERE id=?", (conversation,))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def fork(self, conversation: str) -> dict | None:
        """The fork's row, with the original's title as it is now, or as it was (`there` False) when that one is deleted."""
        with self._lock:
            row = self._db.execute("SELECT f.source, COALESCE(c.title, f.title), f.event, f.last, f.kept, f.tell, c.id IS NOT NULL FROM forks f "
                                   "LEFT JOIN conversations c ON c.id=f.source WHERE f.conversation=?", (conversation,)).fetchone()
        return dict(zip(("source", "title", "event", "last", "kept", "tell", "there"), row, strict=True)) if row else None

    def fork_told(self, conversation: str) -> None:
        with self._lock:
            self._db.execute("UPDATE forks SET tell=0 WHERE conversation=?", (conversation,))

    def half_forks(self) -> list[tuple[str, str, str | None]]:
        """(conversation, account, project) of the forks komet-core was making when it stopped: they never became whole."""
        with self._lock:
            return self._db.execute("SELECT c.id, c.account, c.project FROM forks f JOIN conversations c ON c.id=f.conversation "
                                    "WHERE f.last='' AND c.state='starting'").fetchall()

    # moves into a project, out of one, or from one to another (komet/hub/moves.py, which names the stages): one row for a
    # conversation, from the first step until KOMET was told of it.
    def move_begins(self, conversation: str, account: str, was: str | None, goes: str | None) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO moves (conversation, account, was, goes, stage, at) VALUES (?,?,?,?,'ready',?)",
                             (conversation, account, was, goes, time.time()))

    def move_stage(self, conversation: str, stage: str, files: str) -> None:
        with self._lock:
            self._db.execute("UPDATE moves SET stage=?, files=?, at=? WHERE conversation=?", (stage, files, time.time(), conversation))

    def moved(self, conversation: str, account: str, goes: str | None) -> bool:
        """The conversation belongs there from now on. False, with nothing changed, when that project is not there any more."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                done = self._db.execute("UPDATE conversations SET project=? WHERE id=? AND account=? AND (? IS NULL OR EXISTS "
                                        "(SELECT 1 FROM projects WHERE id=? AND account=?))",
                                        (goes, conversation, account, goes, goes, account)).rowcount
                if done:
                    self._db.execute("UPDATE moves SET stage='moved', at=? WHERE conversation=?", (time.time(), conversation))
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
        return done == 1

    def move(self, conversation: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT account, was, goes, stage, files FROM moves WHERE conversation=?", (conversation,)).fetchone()
        return dict(zip(("account", "was", "goes", "stage", "files"), row, strict=True)) if row else None

    def move_over(self, conversation: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM moves WHERE conversation=?", (conversation,))

    def move_news_too(self, source: str, fresh: str) -> None:
        """A fork of a conversation that KOMET was not yet told the move of: it is told there as well."""
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO moves (conversation, account, was, goes, stage, files, at) "
                             "SELECT ?, account, was, goes, stage, files, at FROM moves WHERE conversation=? AND stage='tell'", (fresh, source))

    def half_moves(self) -> list[str]:
        """The conversations komet-core was moving when it stopped."""
        with self._lock:
            return [row[0] for row in self._db.execute("SELECT conversation FROM moves WHERE stage<>'tell'").fetchall()]

    def whose(self, conversation) -> dict | None:
        """Whose a conversation is and where it is placed, for komet-core's own follower (never for a request: `owned` is)."""
        if not isinstance(conversation, str):
            return None
        with self._lock:
            row = self._db.execute("SELECT account, project, state FROM conversations WHERE id=?", (conversation,)).fetchone()
        return {"account": row[0], "project": row[1], "state": row[2]} if row else None

    # hand-offs (komet/hub/team.py) --------------------------------------------------------------------
    # A part of the work KOMET handed to a specialist. The key is the id of the step that asked for it, so reading
    # a conversation again writes nothing twice. Its child conversation is named here and nowhere else: it is not
    # in `conversations`, so no account's list holds it and no request can name it.
    def add_handoff(self, *, step: str, parent: str, account: str, folder: str, who: str, task: str, turn: str, child: str) -> bool:
        """Write a hand-off down as `asked`; False when this step was written down before."""
        with self._lock:
            done = self._db.execute("INSERT OR IGNORE INTO handoffs (step, parent, account, folder, who, task, turn, child, state, created) "
                                    "VALUES (?,?,?,?,?,?,?,?, 'asked', ?)", (step, parent, account, folder, who, task, turn, child, self._clock()))
        return done.rowcount == 1

    def move_handoff(self, step: str, was, state: str, why: str = "") -> bool:
        """Change a hand-off's state only if it is still in `was` (one state or several); whether it was. This is what
        lets one caller, and only one, start a child or send a report."""
        was = (was,) if isinstance(was, str) else tuple(was)
        with self._lock:
            done = self._db.execute(f"UPDATE handoffs SET state=?, why=? WHERE step=? AND state IN ({','.join('?' * len(was))})",  # noqa: S608
                                    (state, why, step, *was))
        return done.rowcount == 1

    def handoffs(self, parent: str) -> list[dict]:
        """A conversation's hand-offs in the order they were asked for."""
        with self._lock:
            rows = self._db.execute(f"SELECT {', '.join(_HANDOFF)} FROM handoffs WHERE parent=? ORDER BY created, rowid", (parent,)).fetchall()  # noqa: S608
        return [dict(zip(_HANDOFF, row, strict=True)) for row in rows]

    def open_handoffs(self) -> list[tuple[str, str]]:
        """(account, parent) of every conversation with a hand-off that is not over: what komet-core takes up again when it starts."""
        with self._lock:
            return self._db.execute("SELECT DISTINCT account, parent FROM handoffs WHERE state NOT IN "
                                    "('reported', 'cancelled', 'uncertain', 'failed', 'extra')").fetchall()

    def note_handoff(self, step: str, at: str) -> str:
        """Where in the conversation the note about a hand-off's end stands: `at` when none was written down yet, else
        what was (so the note stands where it first stood when the conversation is read again)."""
        with self._lock:
            self._db.execute("UPDATE handoffs SET noted=? WHERE step=? AND noted=''", (at, step))
            row = self._db.execute("SELECT noted FROM handoffs WHERE step=?", (step,)).fetchone()
        return row[0] if row else at

    def told_handoffs(self, steps) -> None:
        """KOMET (the coordinator) has been told about these hand-offs' end."""
        with self._lock:
            self._db.executemany("UPDATE handoffs SET told=1 WHERE step=?", [(step,) for step in steps])

    # projects ---------------------------------------------------------------------------------------
    # What a person can set for one is in komet/hub/projects.py: the store keeps it as one text and never looks inside.
    def give(self, conversation: str, project: str, stamp: str, without=None) -> None:
        """Write down which of the project's words a conversation was told and, at its start, what it began without."""
        with self._lock:
            self._db.execute("INSERT INTO given (conversation, project, stamp, without) VALUES (?,?,?,?) ON CONFLICT(conversation) DO UPDATE "  # noqa: S608
                             "SET project=excluded.project, stamp=excluded.stamp" + (", without=excluded.without" if without is not None else ""),
                             (conversation, project, stamp, ",".join(without or ())))

    def given(self, conversation: str) -> dict | None:
        """That row; None for a conversation that was told nothing of a project yet (it began outside one, or was moved)."""
        with self._lock:
            row = self._db.execute("SELECT project, stamp, without FROM given WHERE conversation=?", (conversation,)).fetchone()
        return {"project": row[0], "stamp": row[1], "without": tuple(part for part in row[2].split(",") if part)} if row else None

    def project(self, account: str, project) -> dict | None:
        """The project when it belongs to the account, else None (the same answer as for one that does not exist)."""
        if not isinstance(project, str):
            return None
        with self._lock:
            row = self._db.execute("SELECT id, name, about, created, settings FROM projects WHERE id=? AND account=?", (project, account)).fetchone()
        if row is None:
            return None
        settings = setting.read(row[4])
        return {"id": row[0], "name": row[1], "about": row[2], "created": row[3], "settings": settings, "archived": settings["archived"]}

    def in_projects(self) -> list[tuple[str, str, str]]:
        """Every conversation of a project that is not archived: (conversation, account, project). For what is learned (learn.py)."""
        with self._lock:
            rows = self._db.execute("SELECT c.id, c.account, c.project, p.settings FROM conversations c JOIN projects p ON p.id=c.project "
                                    "AND p.account=c.account").fetchall()
        return [row[:3] for row in rows if not setting.read(row[3])["archived"]]

    def projects(self, account: str) -> list[dict]:
        """The account's projects by name, each with the number of its conversations and how it is shown in a list."""
        with self._lock:
            rows = self._db.execute(
                "SELECT p.id, p.name, p.about, p.created, (SELECT count(*) FROM conversations c WHERE c.project=p.id), p.settings FROM projects p "
                "WHERE p.account=? ORDER BY lower(p.name), p.created", (account,)).fetchall()
        return [{"id": r[0], "name": r[1], "about": r[2], "created": r[3], "conversations": r[4]}
                | {key: value for key, value in setting.read(r[5]).items() if key in ("icon", "colour", "archived")} for r in rows]

    def add_project(self, account: str, name, about=None, settings: dict | None = None) -> dict:
        """`settings` are ones komet/hub/projects.py checked: a starting point's, or those of another project of the account."""
        name, about, project = _name(name), _about(about), str(uuid.uuid4())
        settings = setting.FIRST | (settings or {})
        setting.fits({"name": name, "about": about, "settings": settings})
        with self._lock:
            if self._db.execute("SELECT count(*) FROM projects WHERE account=?", (account,)).fetchone()[0] >= PROJECTS:
                raise ProjectRefused(f"An account has up to {PROJECTS} projects.")
            if self._db.execute("SELECT 1 FROM projects WHERE account=? AND lower(name)=lower(?)", (account, name)).fetchone():
                raise ProjectRefused("There is a project of that name already.")
            self._db.execute("INSERT INTO projects (id, account, name, about, created, settings) VALUES (?,?,?,?,?,?)",
                             (project, account, name, about, self._clock(), setting.write(settings)))
        return {"id": project, "name": name, "about": about, "conversations": 0}

    def change_project(self, account: str, project: str, *, name=None, about=None, settings=None) -> dict | None:
        """New name, text or settings for a project of the account, all of the change or none of it; None when it is not
        the account's. Settings that are not named stay as they are."""
        with self._lock:
            row = self._db.execute("SELECT name, about, settings FROM projects WHERE id=? AND account=?", (project, account)).fetchone()
            if row is None:
                return None
            name, about = row[0] if name is None else _name(name), row[1] if about is None else _about(about)
            now = setting.read(row[2]) | (setting.checked(settings) if settings is not None else {})
            setting.fits({"name": name, "about": about, "settings": now})
            if self._db.execute("SELECT 1 FROM projects WHERE account=? AND lower(name)=lower(?) AND id<>?", (account, name, project)).fetchone():
                raise ProjectRefused("There is a project of that name already.")
            self._db.execute("UPDATE projects SET name=?, about=?, settings=? WHERE id=? AND account=?",
                             (name, about, setting.write(now), project, account))
        return {"id": project, "name": name, "about": about}

    def remove_project(self, account: str, project: str) -> bool:
        """Removes an empty project. ProjectRefused while it still has conversations; False when it is not the account's."""
        with self._lock:
            if not self._db.execute("SELECT 1 FROM projects WHERE id=? AND account=?", (project, account)).fetchone():
                return False
            if self._db.execute("SELECT 1 FROM conversations WHERE project=?", (project,)).fetchone():
                raise ProjectRefused("That project still has conversations. Delete them first.")
            self._db.execute("DELETE FROM projects WHERE id=? AND account=?", (project, account))
        return True
