"""What was said in the conversations, kept so that Search can find it by its words.

The engine holds the conversations and has no search of its own, so komet-core keeps a second record of two things in
them: the messages the person wrote and the answers KOMET gave. Nothing else goes in: no command, no output, no page the
agent read, no thought. It is an SQLite full text index (FTS5) beside the hub's other data, in the folder that only
KOMET's own user can open, and it can be made again from the engine at any time: one that cannot be read is thrown away.

`Words` is the index. `Reader` fills it: a conversation is read when a turn in it has ended, and when komet-core starts,
those that were never read, or had a turn since, are read one after the other in the background. It only reads: unlike
opening a conversation it carries nothing out (no note to remember, no hand-off, no task).

A search takes the letters and digits that were typed and nothing else: every word is quoted, so no sign in it means
anything to FTS5. A word finds those that begin with it; capitals and accents do not matter.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path

from .engine import EngineError
from .paths import said
from .store import ASKED, FOUND, WORDS
from .view import view, with_cut

log = logging.getLogger(__name__)

VERSION = 1  # of the table below: an index of another version is made again from the engine
_SCHEMA = """
CREATE TABLE IF NOT EXISTS said (
  id INTEGER PRIMARY KEY, account TEXT NOT NULL, conversation TEXT NOT NULL, event TEXT NOT NULL, who TEXT NOT NULL,
  at TEXT NOT NULL, text TEXT NOT NULL, UNIQUE (conversation, event));
CREATE TABLE IF NOT EXISTS upto (conversation TEXT PRIMARY KEY, since TEXT, turned REAL, whole INTEGER NOT NULL);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(
  text, content='said', content_rowid='id', tokenize="unicode61 remove_diacritics 2", prefix='1 2 3');
CREATE TRIGGER IF NOT EXISTS said_in AFTER INSERT ON said BEGIN INSERT INTO words(rowid, text) VALUES (new.id, new.text); END;
CREATE TRIGGER IF NOT EXISTS said_out AFTER DELETE ON said BEGIN
  INSERT INTO words(words, rowid, text) VALUES ('delete', old.id, old.text); END;
"""
OPEN, SHUT = "\x02", "\x03"  # around a found word in an excerpt: the text itself never holds them (komet/hub/view.py _clip)
AROUND, SHOWN = 16, 110  # words of an excerpt; characters of it before, between and after the found ones
RUNNING = ("running", "waiting_for_confirmation")
TRIES, PAUSE, BREATH, LOOKS = 3, 5.0, 0.05, 60  # of one reading; seconds between two; between two conversations; at a silent engine
_SIGNS = re.compile(r"\*\*|`+|(?m:^\s*#{1,6}\s)")  # Markdown an excerpt can do without


def query_of(text) -> str:
    """What was typed as an FTS5 query that can only mean "all of these words, or longer ones"; "" when it holds no word."""
    if not isinstance(text, str):
        return ""
    # Cut into its runs of letters and digits: a sign alone would be a phrase of nothing. A mark that sits on a letter
    # (an accent written as a character of its own) stays with it.
    parts = re.findall(r"[^\W_][^\W_\u0300-\u036f]*(?:[\u0300-\u036f]+[^\W_]*)*", text[:ASKED])
    return " ".join(f'"{part}"*' for part in parts[:WORDS])


def excerpt_of(marked: str) -> list[dict]:
    """An excerpt as pieces of plain text, each a found word (`hit`) or not. The page and the terminal put them together."""
    marked, out = " ".join(_SIGNS.sub("", marked).split()), []
    for number, piece in enumerate(re.split(f"[{OPEN}{SHUT}]", marked)):
        hit = number % 2 == 1
        if not hit and len(piece) > SHOWN:  # one long "word" (an address, a line of code) would push the found one out of sight
            piece = "…" + piece[-SHOWN:].lstrip() if not out else piece[:SHOWN].rstrip() + "…"
        if piece:
            out.append({"text": piece[:SHOWN * 2], "hit": hit})
    return out


class Words:
    def __init__(self, path):
        self.path, self._lock = Path(path), threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = self._open()
        except sqlite3.DatabaseError as exc:  # broken, or of another version: it holds nothing the engine does not
            log.warning("The index of what was said is made again: %s", type(exc).__name__)
            for name in (self.path, *(self.path.with_name(self.path.name + end) for end in ("-wal", "-shm"))):
                name.unlink(missing_ok=True)
            self._db = self._open()

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        try:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, VERSION):
                raise sqlite3.DatabaseError("another version")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA secure_delete=ON")  # what is deleted is written over, not only let go
            db.executescript(_SCHEMA)
            db.execute("INSERT INTO words(words, rank) VALUES ('secure-delete', 1)")
            db.execute(f"PRAGMA user_version={VERSION}")
            db.execute("SELECT count(*) FROM words WHERE words MATCH '\"a\"*'").fetchone()
        except BaseException:
            db.close()
            raise
        return db

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextlib.contextmanager
    def _whole(self):
        """All of a change or none of it."""
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def since(self, conversation: str) -> str | None:
        """The time of the newest event that was read, where the next reading begins."""
        with self._lock:
            row = self._db.execute("SELECT since FROM upto WHERE conversation=?", (conversation,)).fetchone()
        return row[0] if row else None

    def put(self, account: str, conversation: str, rows, since: str | None, turned: float | None, whole: bool) -> None:
        """Write down what a reading found: `rows` of (event, who, at, text). An event that is there already stays as it is.
        `turned` is when the last turn began, as the hub noted it before the reading, and `whole` whether that turn was over."""
        with self._whole() as db:
            db.executemany("INSERT INTO said (account, conversation, event, who, at, text) VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                           [(account, conversation, *row) for row in rows])
            db.execute("INSERT OR REPLACE INTO upto (conversation, since, turned, whole) VALUES (?,?,?,?)", (conversation, since, turned, int(whole)))

    def forget(self, conversation: str) -> None:
        with self._whole() as db:
            db.execute("DELETE FROM said WHERE conversation=?", (conversation,))
            db.execute("DELETE FROM upto WHERE conversation=?", (conversation,))
        with self._lock:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()  # the words are not left in the journal either

    def read(self) -> dict[str, float | None]:
        """The conversations read to the end of a turn, each with when that turn began."""
        with self._lock:
            return dict(self._db.execute("SELECT conversation, turned FROM upto WHERE whole=1").fetchall())

    def held(self) -> list[str]:
        with self._lock:
            return [row[0] for row in self._db.execute("SELECT conversation FROM upto UNION SELECT conversation FROM said")]

    def messages(self, conversation: str, after: str = "") -> list[tuple[str, str, str]]:
        """What was said in a conversation later than `after`, in order: (when, "you" or "komet", the words)."""
        with self._lock:
            return self._db.execute("SELECT at, who, text FROM said WHERE conversation=? AND at>? ORDER BY at, id", (conversation, after)).fetchall()

    def last(self) -> dict[str, str]:
        """When the last message of each conversation was said."""
        with self._lock:
            return dict(self._db.execute("SELECT conversation, max(at) FROM said GROUP BY conversation").fetchall())

    def find(self, account: str, text, *, named=(), limit: int = 20) -> tuple[list[dict], bool]:
        """The account's conversations in which one message holds every word of `text`: for each the newest such message,
        the newest first, and whether there are more. `named` are those the same search found by their title: the title
        is usually the first message, so for them that one does not count."""
        query, limit = query_of(text), max(1, min(int(limit), FOUND))
        if not query:
            return [], False
        named = list(named)[:FOUND + 1]
        with self._lock:
            rows = self._db.execute(
                # max() makes SQLite take the other columns from the same row: the newest message
                "SELECT s.id, s.conversation, s.event, s.who, max(s.at), count(*) FROM words w JOIN said s ON s.id=w.rowid "  # noqa: S608
                f"WHERE words MATCH ? AND s.account=? AND NOT (s.conversation IN ({','.join('?' * len(named))}) "
                "AND s.id=(SELECT min(f.id) FROM said f WHERE f.conversation=s.conversation)) "
                "GROUP BY s.conversation ORDER BY max(s.at) DESC LIMIT ?", (query, account, *named, limit + 1)).fetchall()
            cut = [self._db.execute("SELECT snippet(words, 0, ?, ?, '…', ?) FROM words WHERE words MATCH ? AND rowid=?",
                                    (OPEN, SHUT, AROUND, query, row[0])).fetchone()[0] for row in rows[:limit]]
        return [{"id": row[1], "event": row[2], "who": row[3], "at": row[4], "hits": row[5], "excerpt": excerpt_of(piece)}
                for row, piece in zip(rows, cut, strict=False)], len(rows) > limit


def spoken(events: list[dict], folder: str, cuts: dict[str, str] | None = None, looks=()) -> list[tuple[str, str, str, str]]:
    """The messages among an engine's events as the page shows them, those Stop cut off (`cuts`) too and
    without KOMET's own requests to check its work (`looks`, by their ids): (event, "you" or "komet", when, the words)."""
    out = []
    for event in events:
        key = event.get("id")
        for item in with_cut(view(event), event, (cuts or {}).get(key)) if isinstance(key, str) and key and key not in looks else []:
            if item["kind"] in ("user", "assistant"):
                out.append((key, "you" if item["kind"] == "user" else "komet", item["at"], said(item["text"], folder)))
    return out


class Reader:
    """Keeps the index filled. `folder_of(account, conversation, project)` is where a conversation works."""

    def __init__(self, words: Words, conversations, engine, folder_of):
        self.words, self.conversations, self.engine, self.folder_of = words, conversations, engine, folder_of
        self.waiting: OrderedDict[str, None] = OrderedDict()
        self.old = 0  # conversations the start found unread and has not come to yet: the page says so
        self._task: asyncio.Task | None = None
        self._sweep: asyncio.Task | None = None

    def wanted(self, conversation: str) -> None:
        """A turn in it has ended: read it soon. Never waits and never fails."""
        self.waiting[conversation] = None
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._work())

    async def _work(self) -> None:
        while self.waiting:
            await self.quietly(self.waiting.popitem(last=False)[0])

    def start(self) -> asyncio.Task:
        """komet-core has started: read what is not read yet, in the background."""
        self._sweep = asyncio.get_running_loop().create_task(self.catch_up())
        return self._sweep

    async def catch_up(self) -> None:
        try:
            there = await asyncio.to_thread(self.conversations.turned)
            for gone in set(await asyncio.to_thread(self.words.held)) - set(there):  # deleted while the index could not be written
                await asyncio.to_thread(self.words.forget, gone)
            read = await asyncio.to_thread(self.words.read)
            unread = [one for one, turned in there.items() if one not in read or read[one] != turned]  # the newest first
            self.old = len(unread)
            for _ in range(LOOKS if unread else 0):
                if await self.engine.alive():
                    break
                await asyncio.sleep(PAUSE)
            for one in unread:
                await self.quietly(one)
                self.old -= 1
                await asyncio.sleep(BREATH)  # what a person asks for goes before this
        except Exception as exc:  # the search by name works without it, and the next start tries again
            log.warning("reading the old conversations for the search stopped: %s", type(exc).__name__)
        finally:
            self.old = 0

    async def quietly(self, conversation: str) -> None:
        for left in reversed(range(TRIES)):
            try:
                return await self.read(conversation)
            except EngineError as exc:
                if exc.missing or not left:
                    return  # it is not marked as read: the next turn in it, or the next start, reads it
                await asyncio.sleep(PAUSE)
            except Exception as exc:  # never a word of the conversation in the log
                log.warning("a conversation could not be read for the search: %s", type(exc).__name__)
                return

    async def read(self, conversation: str) -> None:
        whose = await asyncio.to_thread(self.conversations.whose, conversation)
        if whose is None or whose["state"] == "starting":
            return
        _, turned = await asyncio.to_thread(self.conversations.turn, conversation)  # before the engine is asked: see `put`
        since = await asyncio.to_thread(self.words.since, conversation)
        over = await self.engine.status(conversation) not in RUNNING
        events = await self.engine.events(conversation, since=since)
        stamps = [event["timestamp"] for event in events if isinstance(event.get("timestamp"), str)]
        cuts = await asyncio.to_thread(self.conversations.cuts, conversation)
        looks = {row["id"] for row in await asyncio.to_thread(self.conversations.looks, conversation)}
        rows = spoken(events, self.folder_of(whose["account"], conversation, whose["project"]), cuts, looks)
        await asyncio.to_thread(self.words.put, whose["account"], conversation, rows, max([*stamps, since or ""]) or None, turned, over)
        if await asyncio.to_thread(self.conversations.whose, conversation) is None:  # deleted while it was read
            await asyncio.to_thread(self.words.forget, conversation)
