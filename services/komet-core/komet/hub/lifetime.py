"""How long the files of conversations stay, and Flush.

Files stay until the person says otherwise ("keep"). When they choose a time, a file of a conversation outside every
project goes that long after it was last changed; a file they marked Keep does not. Flush deletes the files of all
those conversations at once. For both: the conversation's text stays, a project's folder is never looked into, the
hub's own copies of a file (komet/hub/keep.py) go with it, and a conversation in which anything is under way is left
alone. The hub decides and names each file from a list it made itself (services/komet-engine/sweep.py deletes them).

THE CLOCK. A computer's clock can jump: an empty battery, another system beside this one that sets it, a wrong time
server. Were a file's age "now minus its date", a jump forward would delete everything at once. So age is counted,
not computed: `Counted` adds up the time that really passed, from the kernel's count since it started (which no
setting of the clock moves and which goes on while the computer sleeps). Only while the computer was off is there
nothing but the clock to ask, and it is believed for at most OFF seconds each time. A file's date is asked once, when the
hub first sees the file, and believed for no more than the time since the hub looked before. The one time it is believed
in full is when the person turns this on: then they are told how many files go, and say yes. A mistake can only keep a
file too long.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import EngineError, relative

log = logging.getLogger(__name__)
KEEP = "keep"
LIVES = {KEEP: None, "48h": 48 * 3600, "7d": 7 * 86400, "30d": 30 * 86400}  # the first holds until the person chooses
WORDS = {"48h": "48 hours", "7d": "7 days", "30d": "30 days"}
OFF = 12 * 3600  # of the time the computer was off, by its clock, no more than this is counted at a start
EVERY, FIRST = 600.0, 60.0  # seconds between two looks, and before the first one after a start
MARKS = 2000  # files marked Keep in one conversation
GONE = 200  # names of deleted files remembered for one conversation, the newest
_SCHEMA = """
CREATE TABLE IF NOT EXISTS choice (account TEXT PRIMARY KEY, life TEXT NOT NULL, looked REAL);
CREATE TABLE IF NOT EXISTS counted (one INTEGER PRIMARY KEY CHECK (one=1), boot TEXT NOT NULL,
  up REAL NOT NULL, wall REAL NOT NULL, total REAL NOT NULL);
CREATE TABLE IF NOT EXISTS aged (conversation TEXT NOT NULL, kind TEXT NOT NULL, name BLOB NOT NULL, account TEXT NOT NULL,
  stamp INTEGER NOT NULL, changed REAL NOT NULL, born REAL NOT NULL, PRIMARY KEY (conversation, kind, name));
CREATE TABLE IF NOT EXISTS held (conversation TEXT NOT NULL, name BLOB NOT NULL, PRIMARY KEY (conversation, name));
CREATE TABLE IF NOT EXISTS gone (conversation TEXT NOT NULL, name TEXT NOT NULL, at REAL NOT NULL, why TEXT NOT NULL, PRIMARY KEY (conversation, name));
"""


def _raw(name: str) -> bytes:
    return name.encode("utf-8", "surrogateescape")  # a file's name need not be text


def _plain(name: str) -> bool:
    """Whether Files can show the name, so that it is worth remembering for the conversation's reader."""
    try:
        return relative(name).encode("utf-8") is not None
    except (EngineError, UnicodeEncodeError):
        return False


def machine() -> tuple[str, float, float]:
    """(which start of the computer this is, seconds since it by the kernel's own count, the clock)."""
    try:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip()
        return boot, time.clock_gettime(time.CLOCK_BOOTTIME), time.time()
    except (OSError, AttributeError):
        return _RUN, time.monotonic(), time.time()


_RUN = "run-" + uuid.uuid4().hex  # where the kernel does not say: time is then known within one run of komet-core only


class LifeStore:
    def __init__(self, path, *, machine=machine):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._machine, self._lock = machine, threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def counted(self) -> float:
        """The time that passed, in seconds, since this store was made (see THE CLOCK)."""
        boot, up, wall = self._machine()
        with self._lock:
            row = self._db.execute("SELECT boot, up, wall, total FROM counted").fetchone()
            if row is None:
                total = 0.0
            elif row[0] == boot:
                total = row[3] + max(0.0, up - row[1])
            else:  # started again: it ran for `up` seconds; how long it was off only the clock says
                total = row[3] + up + min(max(0.0, wall - row[2] - up), OFF)
            self._db.execute("INSERT OR REPLACE INTO counted VALUES (1,?,?,?,?)", (boot, up, wall, total))
        return total

    def life(self, account: str) -> str:
        with self._lock:
            row = self._db.execute("SELECT life FROM choice WHERE account=?", (account,)).fetchone()
        return row[0] if row and row[0] in LIVES else KEEP

    def choose(self, account: str, life: str) -> None:
        with self._lock:
            if life == KEEP:  # what was counted is forgotten: turned on again later, the person is asked again
                self._db.execute("DELETE FROM choice WHERE account=?", (account,))
                self._db.execute("DELETE FROM aged WHERE account=?", (account,))
            else:
                self._db.execute("INSERT INTO choice VALUES (?,?,NULL) ON CONFLICT(account) DO UPDATE SET life=excluded.life", (account, life))

    def accounts(self) -> list[tuple[str, str]]:
        with self._lock:
            return [(a, life) for a, life in self._db.execute("SELECT account, life FROM choice").fetchall() if LIVES.get(life)]

    def ages(self, account: str, found: dict[tuple[str, str, str], tuple[int, float]], *, write: bool = True) -> dict[tuple[str, str, str], float]:
        """How old each thing found is, in counted seconds. `found`: {(conversation, "file" or "copy", name): (its stamp, its
        date)}, all there is of this account. With `write` the hub remembers it; without, this is only a question."""
        now, wall, out, rows = self.counted(), self._machine()[2], {}, []
        with self._lock:
            row = self._db.execute("SELECT looked FROM choice WHERE account=?", (account,)).fetchone()
            most = now - row[0] if row and row[0] is not None else None
            known = {(c, kind, bytes(name)): (stamp, born) for c, kind, name, stamp, born in
                     self._db.execute("SELECT conversation, kind, name, stamp, born FROM aged WHERE account=?", (account,))}
            for key, (stamp, changed) in found.items():
                have = known.get((key[0], key[1], _raw(key[2])))
                if have is not None and have[0] == stamp:
                    born = have[1]
                else:
                    age = max(0.0, wall - changed)
                    born = now - (age if most is None else min(age, most))
                out[key] = now - born
                rows.append((key[0], key[1], _raw(key[2]), account, stamp, changed, born))
            if write:
                self._db.execute("BEGIN")
                self._db.execute("DELETE FROM aged WHERE account=?", (account,))
                self._db.executemany("INSERT INTO aged VALUES (?,?,?,?,?,?,?)", rows)
                self._db.execute("UPDATE choice SET looked=? WHERE account=?", (now, account))
                self._db.execute("COMMIT")
        return out

    def left(self, account: str, conversation: str) -> dict[str, tuple[float, float]]:
        """{path: (the date it was last seen with, seconds until it goes)} for a conversation's files, while the clean-up is on."""
        limit = LIVES[self.life(account)]
        if limit is None:
            return {}
        now = self.counted()
        with self._lock:
            rows = self._db.execute("SELECT name, changed, born FROM aged WHERE conversation=? AND account=? AND kind='file'",
                                    (conversation, account)).fetchall()
        return {bytes(name).decode("utf-8", "surrogateescape"): (changed, max(0.0, limit - (now - born))) for name, changed, born in rows}

    def hold(self, conversation: str, name: str, on: bool) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO held VALUES (?,?)" if on else "DELETE FROM held WHERE conversation=? AND name=?",
                             (conversation, _raw(name)))

    def held(self, conversation: str) -> set[str]:
        with self._lock:
            rows = self._db.execute("SELECT name FROM held WHERE conversation=?", (conversation,)).fetchall()
        return {bytes(row[0]).decode("utf-8", "surrogateescape") for row in rows}

    def went(self, conversation: str, names, why: str) -> None:
        """These files were deleted: `why` is a life ("48h"), "flush", or "person" for one the person removed by itself."""
        names, at = list(names), self._machine()[2]
        raw = [(conversation, _raw(name)) for name in names]
        with self._lock:
            self._db.executemany("DELETE FROM held WHERE conversation=? AND name=?", raw)
            self._db.executemany("DELETE FROM aged WHERE conversation=? AND kind='file' AND name=?", raw)
            self._db.executemany("INSERT OR REPLACE INTO gone VALUES (?,?,?,?)",
                                 [(conversation, name, at, why) for name in names if _plain(name)][-GONE:])
            self._db.execute("DELETE FROM gone WHERE conversation=? AND name NOT IN "
                             "(SELECT name FROM gone WHERE conversation=? ORDER BY at DESC, rowid DESC LIMIT ?)",
                             (conversation, conversation, GONE))

    def gone(self, conversation: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT name, at, why FROM gone WHERE conversation=? ORDER BY at DESC, name", (conversation,)).fetchall()
        return [{"path": name, "at": at, "why": why} for name, at, why in rows]

    def copied(self, source: str, fresh: str) -> None:
        """A fork has a copy of the files (komet/hub/forks.py): what is marked Keep is marked there too, and an answer that names
        a file that was already gone says so there too. Their age is not taken over: a copy is a file made now."""
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO held SELECT ?, name FROM held WHERE conversation=?", (fresh, source))
            self._db.execute("INSERT OR IGNORE INTO gone SELECT ?, name, at, why FROM gone WHERE conversation=?", (fresh, source))

    def forget(self, conversation: str) -> None:
        with self._lock:
            for table in ("aged", "held", "gone"):
                self._db.execute(f"DELETE FROM {table} WHERE conversation=?", (conversation,))  # noqa: S608


class Unsure(Exception):
    """More would be deleted than the person was told of: `files` and `size` are what it would be now."""

    def __init__(self, files: int, size: int):
        super().__init__("more than was agreed to")
        self.files, self.size = files, size


class Caretaker:
    """Looks at the files every few minutes and deletes those whose time is up; does the Flush. One thing at a time.

    Given by the hub: `mine(account)` the account's conversations outside projects that started properly, {id: title};
    `gate(conversation)` the lock no message can pass; `rest(account, conversation)` whether nothing at all is under
    way in it, asked under that lock; `after(account, conversation, names)` for what the hub holds in memory of a file."""

    def __init__(self, store: LifeStore, engine, keeper, workspace: str, *, mine, gate, rest, after):
        self.store, self.engine, self.keeper, self.workspace = store, engine, keeper, workspace
        self._mine, self._gate, self._rest, self._after = mine, gate, rest, after
        self._one, self._wake, self._loop = asyncio.Lock(), None, None

    async def _look(self, account: str) -> tuple[dict[str, str], dict[str, dict], dict[str, list[dict]]]:
        """The conversations this is about, what lies in their folders, and the hub's copies of it."""
        mine = await self._mine(account)
        found = await self.engine.sweep_list(self.workspace, account)
        copies = {}
        if self.keeper is not None:
            copies = await asyncio.to_thread(lambda: {one: self.keeper.copies(account, one) for one in mine})
        return mine, {one: found[one] for one in mine if one in found}, {one: rows for one, rows in copies.items() if rows}

    @staticmethod
    def _things(folders, copies) -> dict[tuple[str, str, str], tuple[int, float]]:
        # A file's stamp and date are those of its last real change (ctime): a program can write any date it likes into the
        # other one, as unpacking an archive does, and a file made today would look years old.
        things = {(one, "file", path): (stamp, stamp / 1e9) for one, held in folders.items() for path, _, _, stamp in held["files"]}
        return things | {(one, "copy", copy["id"]): (int(copy["id"]), copy["at"]) for one, rows in copies.items() for copy in rows}

    async def summary(self, account: str) -> dict:
        """What Flush would delete now, in numbers."""
        _, folders, copies = await self._look(account)
        held = await asyncio.to_thread(lambda: {one: self.store.held(one) for one in folders})
        return {"files": sum(len(f["files"]) for f in folders.values()), "size": sum(row[1] for f in folders.values() for row in f["files"]),
                "marked": sum(1 for one, f in folders.items() for row in f["files"] if row[0] in held[one]),
                "conversations": len({one for one, f in folders.items() if f["files"]} | set(copies)),
                "copies": sum(len(rows) for rows in copies.values())}

    def _due(self, ages: dict, limit: float, folders: dict) -> tuple[dict[str, dict[str, int]], dict[str, set[str]]]:
        files, copies, held_in = {}, {}, {one: self.store.held(one) for one in folders}
        stamps = {(one, row[0]): row[3] for one, held in folders.items() for row in held["files"]}
        for (one, kind, name), age in ages.items():
            if age < limit:
                continue
            if kind == "copy":
                copies.setdefault(one, set()).add(name)
            elif name not in held_in[one]:
                files.setdefault(one, {})[name] = stamps[one, name]
        return files, copies

    async def choose(self, account: str, life: str, sure: int | None) -> int:
        """Sets the account's choice. What would go at once is counted first; more than `sure` raises Unsure and changes nothing."""
        limit = LIVES[life]
        async with self._one:
            due = 0
            if limit is not None:
                _, folders, copies = await self._look(account)
                ages = await asyncio.to_thread(self.store.ages, account, self._things(folders, copies), write=False)
                files, _ = await asyncio.to_thread(self._due, ages, limit, folders)
                sizes = {(one, row[0]): row[1] for one, held in folders.items() for row in held["files"]}
                due = sum(len(names) for names in files.values())
                if due > (sure or 0):
                    raise Unsure(due, sum(sizes[one, name] for one, names in files.items() for name in names))
            await asyncio.to_thread(self.store.choose, account, life)
            if limit is not None:  # what was just agreed to is what is remembered: a clock that jumps now adds nothing to it
                await asyncio.to_thread(self.store.ages, account, self._things(folders, copies))
        self.poke()
        return due

    async def _clear(self, account: str, conversation: str, files: dict[str, int], copies, why: str) -> dict | None:
        """Deletes these files of one conversation and what the hub kept of them; None when something is under way there.
        `copies`: the ids of whole copies that go too (what is marked Keep stays in them), or None for all of them."""
        async with self._gate(conversation), (self.keeper.lock(conversation) if self.keeper is not None else contextlib.nullcontext()):
            if conversation not in await self._mine(account) or not await self._rest(account, conversation):
                return None
            done = {"gone": [], "left": [], "size": 0, "whole": True}
            if files or copies is None:  # with no name to give, a Flush still takes what is no file (links, packages, a record)
                done = await self.engine.sweep_remove(self.workspace, account, conversation, files)
            await asyncio.to_thread(self.store.went, conversation, done["gone"], why)
            self._after(account, conversation, done["gone"])
            if self.keeper is not None:
                if copies is None:
                    await asyncio.to_thread(self.keeper.forget, account, conversation)
                else:
                    held = await asyncio.to_thread(self.store.held, conversation)
                    done["whole"] &= await asyncio.to_thread(self.keeper.without, account, conversation, set(done["gone"]), copies, held)
            return done

    async def flush(self, account: str, sure: int) -> dict:
        """Deletes the files of all the account's conversations outside projects, and the hub's copies of them."""
        async with self._one:
            mine, folders, copies = await self._look(account)
            count = sum(len(held["files"]) for held in folders.values())
            if count > sure:
                raise Unsure(count, sum(row[1] for held in folders.values() for row in held["files"]))
            files, size, busy, left = 0, 0, [], 0
            for one in mine:
                held = folders.get(one, {"files": [], "more": False})
                if not held["files"] and not held["more"] and one not in copies:
                    continue
                try:
                    done = await self._clear(account, one, {row[0]: row[3] for row in held["files"]}, None, "flush")
                except EngineError:
                    left += len(held["files"]) or 1
                    continue
                if done is None:
                    busy.append(mine[one])
                    continue
                files, size, left = files + len(done["gone"]), size + done["size"], left + len(done["left"]) + (not done["whole"])
            self.engine.forget_records()  # the engine writes down what komet-core's own commands printed, a document's text among it
        return {"files": files, "size": size, "working": busy, "left": left}

    async def tick(self) -> int:
        """One look at every account that wants its files cleaned up; how many files went."""
        total = 0
        for account, life in await asyncio.to_thread(self.store.accounts):
            async with self._one:
                try:
                    _, folders, copies = await self._look(account)
                    ages = await asyncio.to_thread(self.store.ages, account, self._things(folders, copies))
                    if await asyncio.to_thread(self.store.life, account) != life:
                        continue  # changed while this looked: the next look goes by the new choice
                    files, old = await asyncio.to_thread(self._due, ages, LIVES[life], folders)
                    for one in dict.fromkeys([*files, *old]):
                        done = await self._clear(account, one, files.get(one, {}), old.get(one, set()), life)
                        total += len(done["gone"]) if done else 0
                    if files:
                        self.engine.forget_records()
                except (EngineError, OSError, sqlite3.Error, ValueError, json.JSONDecodeError) as exc:
                    log.warning("a look at the files' time failed: %s", type(exc).__name__)  # the next look tries again
        return total

    def poke(self) -> None:
        if self._wake is not None:
            self._wake.set()

    async def _forever(self) -> None:
        wait = FIRST
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            self._wake.clear()
            wait = EVERY
            try:
                await self.tick()
            except Exception as exc:  # one bad look must not end the looking
                log.warning("a look at the files' time failed: %s", type(exc).__name__)

    def start(self) -> None:
        if self._loop is None:
            self._wake = asyncio.Event()
            self._loop = asyncio.get_running_loop().create_task(self._forever())

    async def stop(self) -> None:
        if self._loop is not None:
            self._loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._loop
            self._loop = None


def routes(hub: FastAPI, caretaker: Caretaker, *, account_of, body_of, owned, refuse) -> None:
    """What the page and the komet command ask of the files' lifetime. `account_of`, `body_of` and `owned` are the hub's own
    (komet/hub/app.py): who asks, and whether the conversation is theirs, is decided there as for everything else."""
    store = caretaker.store

    def told(data: dict) -> int | None:
        """`seen`: how many files the person was told would go. None: they were not told yet."""
        seen = data.get("seen")
        if seen is not None and (type(seen) is not int or seen < 0):
            raise refuse(400, "`seen` is the number of files you were told of.")
        return seen

    def more(exc: Unsure) -> JSONResponse:
        return JSONResponse({"error": "That deletes files. Say yes to the number first.", "files": exc.files, "size": exc.size},
                            status_code=409, headers={"Cache-Control": "no-store"})

    def answer(body: dict) -> JSONResponse:
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @hub.get("/api/files")
    async def files_state(request: Request):
        account = await account_of(request, change=False)
        return answer({"life": await asyncio.to_thread(store.life, account.id), **await caretaker.summary(account.id)})

    @hub.put("/api/files/life")
    async def files_life(request: Request):
        account = await account_of(request, change=True)
        data = await body_of(request)
        life = data.get("life")
        if not isinstance(life, str) or life not in LIVES:
            raise refuse(400, "Files are kept, or deleted after 48h, 7d or 30d.")
        try:
            due = await caretaker.choose(account.id, life, told(data))
        except Unsure as exc:
            return more(exc)
        return answer({"life": life, "files": due})

    @hub.post("/api/files/flush")
    async def files_flush(request: Request):
        account = await account_of(request, change=True)
        seen = told(await body_of(request))
        if seen is None:
            now = await caretaker.summary(account.id)
            return more(Unsure(now["files"], now["size"]))
        try:
            return answer(await caretaker.flush(account.id, seen))
        except Unsure as exc:
            return more(exc)

    @hub.put("/api/conversations/{conversation}/files/keep")
    async def keep_file(conversation: str, request: Request):
        account = await account_of(request, change=True)
        row = await owned(account, conversation)
        data = await body_of(request)
        path, on = data.get("path"), data.get("keep")
        try:
            path = relative(path)
        except EngineError:
            raise refuse(400, "That is not a file of the conversation.") from None
        if not isinstance(on, bool):
            raise refuse(400, "Say whether it is kept.")
        if row["project"]:
            raise refuse(409, "A project's files are never deleted by themselves.")
        if on and len(await asyncio.to_thread(store.held, conversation)) >= MARKS:
            raise refuse(409, "Too many files are marked Keep here.")
        await asyncio.to_thread(store.hold, conversation, path, on)
        return answer({"path": path, "keep": on})


def times(store: LifeStore, account: str, conversation: str, files: list[dict]) -> dict:
    """What a conversation's list of files says of their time: `goes`, seconds until a file is deleted (None: it is not), and `kept`."""
    life = store.life(account)
    limit, left, held = LIVES[life], store.left(account, conversation), store.held(conversation)
    for item in files:
        changed, wait = left.get(item["path"], (0.0, limit))
        if item["modified"] > changed + 1:  # changed after the last look: its time starts anew, which the next look writes down
            wait = limit
        item["kept"] = item["path"] in held
        item["goes"] = None if limit is None or item["kept"] else wait
    there = {item["path"] for item in files}
    return {"life": life, "gone": [one for one in store.gone(conversation) if one["path"] not in there]}
