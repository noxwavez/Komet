"""KOMET looks at a program it wrote a second time, against the person's own words, and puts right what it finds.

Measured on the laptop: a program that passed its own tests was often wrong at a rule the person had written down, and the
same model found it when asked to look again as if somebody else had written it (ASK, word for word as it was measured).

By itself this happens once for a message of the person, when the turn it began has ended as it should, KOMET wrote or
changed a program in it and the work was not small (`earned`). By hand it happens when the person asks for it.

The hub decides it, from the engine's own events, and sends it at most once: a row is written before the person's message
goes ("watch": this turn is to be looked at when it ends), and only the one that moves it to "sending" sends. So after a
restart of komet-core the turn is still looked at, and when it is not known whether the request arrived it is not
repeated: the conversation says so. The request is known by its id, never by its words, so it is not taken for the
person's, and the person's words are never taken for it. Whatever the person writes or stops goes first."""
from __future__ import annotations

import asyncio
import re
import time
import uuid

from .engine import EngineError
from .view import DONE as DID

ASK = """Take a second look at what you just made, as if somebody else had written it and you did not trust its tests. Go back \
to my request above and write down each rule in it, one by one, in its own words. For each rule work out by hand a few \
inputs and the result the words demand, the odd cases first (empty, a single item, first and last, at the limit, two \
rules at once), and run them in a throwaway script outside this folder. Where the result differs, quote the words that \
decide it. Change what the program does only where my words clearly rule it out; where they allow what it does, leave \
it and correct your expectation. Do not add to what I asked for. Then run all the tests again and tell me what you \
found and changed."""
NOTE = "KOMET is checking its work"
DONE = "KOMET's check of its work"  # the same line where it is read later: in an exported file
LEAST = 8        # steps a turn took before it is looked at by itself: less is a small thing
WAITS = 10.0     # seconds for which a client's word that a message of the person is waiting counts; it says so at every look
PROGRAMS = frozenset("py pyw js mjs cjs jsx ts tsx sh bash zsh fish ps1 bat go rs java kt kts scala c h cc cpp cxx hh hpp m cs fs vb rb php pl pm lua "
                     "r jl swift dart ex exs erl hs ml clj groovy sql awk".split())
WRITES = ("create", "str_replace", "insert", "undo_edit")
NO_STEP = ("finish", "think")
_SPACE = uuid.UUID("0c3b1a52-6d0e-4b0a-8f3b-2f9d1c7e5a40")
_HERE = re.compile(r"<<-?\s*([\"']?)(\w+)\1")
_INTO = re.compile(r"(?:(?<![0-9&=])>{1,2}|\btee\s+(?:-a\s+)?|\bsed\s+-i\S*\s[^|;&]*?\s)\s*([\"']?)([^\s\"'<>|;&()]+)\1")
_MAKER = re.compile(r"^\s*(?:from|import)\s+(?:docx|pptx|reportlab)\b|\bopenpyxl\.Workbook\("
                    r"|^\s*from\s+openpyxl\s+import\s+[^\n]*\bWorkbook\b", re.M)
UNCERTAIN = "It is not known whether KOMET began to check its work. It was not asked a second time: use \"Check again\" if you want it."
FAILED = "KOMET could not check its work: the agent engine did not take the request."


def look_of(message: str) -> str:
    """The id of the one look that follows a message by itself, made from the message's: the engine saves an id once."""
    return str(uuid.uuid5(_SPACE, "look:" + message))


def ended_note(row: dict) -> str | None:
    return {"uncertain": UNCERTAIN, "failed": FAILED}.get(row["state"])


def written_by(command: str) -> list[str]:
    """The files a command line writes with `>`, `tee` or `sed -i`. The text it hands on (<<EOF ... EOF) is not read."""
    found, end = [], None
    for line in command.split("\n"):
        if end is not None:
            end = None if line.strip() == end else end
            continue
        found += [match.group(2) for match in _INTO.finditer(line)]
        here = _HERE.search(line)
        end = here.group(2) if here else None
    return found


class Work:
    """What KOMET did for the person's last message, counted from the engine's events as they are read (`_Events.refresh`).
    A specialist's steps count too: it works for the same message in the same folder."""

    def __init__(self, folder: str):
        self.folder, self._open = folder, {}  # the steps that write and have not come back
        self._makers: set[str] = set()  # scripts that only make a document: the document was asked for, not a program with rules
        self.steps, self.program, self.made, self.rested = 0, False, False, True
        self.looking = False  # the last request was a look

    def request(self, look: bool) -> None:
        """The person wrote, or a look began. What is written while KOMET works belongs to the turn it is in."""
        if look or self.rested or self.looking:
            self.steps, self.program = 0, False
            self.made = self.made and look  # the first answer's files are still there to be looked at
        self.looking, self.rested = look, False

    def saw(self, event: dict) -> None:
        kind, action = event.get("kind"), event.get("action")
        if kind == "ActionEvent" and event.get("tool_name") not in NO_STEP:
            self.steps += 1
            if isinstance(action, dict) and isinstance(event.get("id"), str):
                self._open[event["id"]] = self._writes(event.get("tool_name"), action)
        elif event.get("action_id") in self._open:
            names = self._open.pop(event["action_id"])
            answer = event.get("observation")
            done = kind == "UserRejectObservation" and str(event.get("rejection_reason")).startswith(DID)  # done by the guard itself
            if done or kind == "ObservationEvent" and not (isinstance(answer, dict) and answer.get("is_error") is True):
                self.made = self.made or bool(names)
                self.program = self.program or any(name.rsplit(".", 1)[-1].lower() in PROGRAMS for name in names
                                                   if name not in self._makers and "." in name.rsplit("/", 1)[-1])

    def _writes(self, tool, action: dict) -> list[str]:
        if tool == "file_editor" and action.get("command") in WRITES:
            names = [action.get("path")]
            if action.get("command") == "create" and isinstance(names[0], str):
                (self._makers.add if _MAKER.search(str(action.get("file_text") or "")) else self._makers.discard)(names[0])
        elif tool == "terminal" and isinstance(action.get("command"), str):
            command = action["command"]
            away = re.search(r"\bcd\s+[\"']?([/~][^\s\"';&|]*)", command)  # it went elsewhere: a throwaway script in /tmp is nothing made
            if away and away.group(1) != self.folder and not away.group(1).startswith(self.folder + "/"):
                names = [name for name in written_by(command) if name.startswith("/")]
            else:
                names = written_by(command)
        else:
            return []
        return [name for name in names if isinstance(name, str) and ".." not in name.split("/")
                and (name.startswith(self.folder + "/") or not name.startswith(("/", "~", "$")))]

    def earned(self) -> bool:
        return self.program and self.steps >= LEAST and not self.looking


class Second:
    """`wanted(account)` (async): the account's own switch. `ready(conversation)` is called just before a look goes."""

    def __init__(self, store, engine, *, wanted, ready):
        self.store, self.engine, self.wanted, self.ready = store, engine, wanted, ready

    async def advance(self, account: str, conversation: str, held, status: str, over: bool, handed: list[dict]) -> bool:
        """One look of the follower at a conversation with no hand-off under way, under the conversation's gate. Whether
        KOMET was asked to check its work now."""
        row = await asyncio.to_thread(self.store.open_look, conversation)
        held.watched = row["turn"] if row and row["state"] == "watch" else None
        if row is None:
            return False
        if row["state"] == "sending":  # left by a komet-core that stopped in the middle; its id says whether it arrived
            await asyncio.to_thread(self.store.move_look, conversation, row["id"], "sending", "sent" if row["id"] in held.seen else "uncertain")
            return False
        if not over:
            return False
        async with held.halting:  # a Stop is before this or after it, never in the middle
            if (held.halted or status != "finished" or held.turn != row["turn"] or not held.work.earned()
                    or time.monotonic() - held.waits < WAITS
                    or any(one["turn"] == held.turn and one["state"] == "uncertain" for one in handed)  # a specialist may be at work all the same
                    or not await self.wanted(account)):
                held.watched = None
                await asyncio.to_thread(self.store.drop_look, conversation)
                return False
            if not await asyncio.to_thread(self.store.move_look, conversation, row["id"], "watch", "sending"):
                return False
            try:
                await self.send(conversation, held, row["id"])
            except EngineError as exc:
                held.watched = None
                await asyncio.to_thread(self.store.move_look, conversation, row["id"], "sending", "uncertain" if exc.uncertain else "failed")
                await held.refresh(self.engine, conversation)  # so that the conversation says it, with nobody asking
                return exc.uncertain  # it may be at work: the follower looks once more
            return True

    async def by_hand(self, conversation: str, held) -> None:
        """The person asked for it. Under the conversation's gate and `held.halting`; an EngineError is the caller's to say."""
        look = str(uuid.uuid4())
        await asyncio.to_thread(self.store.add_look, conversation, held.turn, look)
        stopped, held.halted = held.halted, False
        try:
            await self.send(conversation, held, look)
        except EngineError as exc:
            held.halted = held.halted or (stopped and not exc.uncertain)
            if exc.uncertain:
                await asyncio.to_thread(self.store.move_look, conversation, look, "sending", "uncertain")
            else:
                await asyncio.to_thread(self.store.drop_look, conversation, look)
            raise

    async def send(self, conversation: str, held, look: str) -> None:
        self.ready(conversation)
        async with held.lock:  # no reading of the events is half-way: it would say afterwards that the turn before is over
            await self.engine.send(conversation, ASK, look)
            held.open = held.busy = True
        held.watched = None  # not a moment before: in between, the page and the terminal would be told that KOMET is done
        await asyncio.to_thread(self.store.turn_begins, conversation)
        await asyncio.to_thread(self.store.move_look, conversation, look, "sending", "sent")
