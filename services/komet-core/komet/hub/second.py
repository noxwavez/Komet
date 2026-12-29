"""KOMET looks at a program or a document it made a second time, against the person's own words, and puts right what it finds.

Measured on the laptop: a program that passed its own tests was often wrong at a rule the person had written down, and the
same model found it when asked to look again as if somebody else had written it (ASK, word for word as it was measured).

A document is measured first, by a program (services/komet-engine/check-document): its words, its layout, whether its sources
exist, what looks invented. KOMET is given what was measured and not asked for its opinion. Seen on the laptop: an essay of
750 words where 1,500 were asked for, with a course and a teacher nobody had named, handed over as done.

By itself this happens once for a message of the person, when the turn it began has ended as it should and KOMET made or
changed a document in it, or a program and the work was not small (`earned`). By hand it happens when the person asks for it.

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
PAPER = """Before you tell me that it is done, check what you made as a strict reader would who did not write it. KOMET measured it just now. The \
measurements are right, whatever was said before; only what was asked for was read from my words by a program:

{found}

Go back to what I asked for above and write down each thing I asked for, one by one. Then put right every line that begins with PROBLEM and \
everything I asked for that is not there. What is met or right stays as it is: add nothing to it. Where it is too short, keep what is there \
and add whole sections on sides of the subject it does not cover yet, as often as it takes: there is always more to say, and saying the same \
again is not it. A name, course, date, number, quotation or source that neither I nor a page you opened gave you is invented: take it out. \
Say nothing of me that I did not tell you. On a title page put a stand-in like [Instructor Name] in its place. For a source that is not \
shown to exist, use web_search to find a real one that says what the text says, open it, and correct the text to fit it; if there is none, \
take the source and what rests on it out. For a document of text call the tool `make_document` with the same `file`: with the new sections \
in its field `add` where it is too short, or for a correction with a sentence that is there in `replace` and what is to stand there in `with`. It lays \
it out and measures again. For any other document change the program that makes it, then run the "Measure again" command in the terminal. Go on \
until no PROBLEM is left or one cannot be solved. Do not add to what I asked for.

End with a short answer in plain words, without the word PROBLEM and without telling of this request: what you put right, the measured \
numbers, and plainly what is still not as I asked or is mine to fill in. Say nothing is met that was not measured or seen."""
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
WRONG = re.compile(r"^- (?:PROBLEM|NOT SHOWN TO EXIST|Sheets)\b", re.M)  # the sums of a sheet are looked at always
PAPERS = frozenset("docx pdf pptx xlsx odt odp ods md txt rst".split())
NOTES = ("agents.md", "readme.md", "requirements.txt")  # kept beside the work, not asked for as a document
TOLD = 4         # things still wrong that the person is told of by name
ASKED = 12_000   # characters of the person's own words the measuring is told; the last ones
_MAKER = re.compile(r"^\s*(?:from|import)\s+(?:docx|pptx|reportlab)\b|\bopenpyxl\.Workbook\("
                    r"|^\s*from\s+openpyxl\s+import\s+[^\n]*\bWorkbook\b", re.M)
UNCERTAIN = "It is not known whether KOMET began to check its work. It was not asked a second time: use \"Check again\" if you want it."
FAILED = "KOMET could not check its work: the agent engine did not take the request."


def look_of(message: str) -> str:
    """The id of the one look that follows a message by itself, made from the message's: the engine saves an id once."""
    return str(uuid.uuid5(_SPACE, "look:" + message))


def ended_note(row: dict) -> str | None:
    if row["state"] == "sent" and row.get("said", "-") not in ("", "-"):
        return row["said"]
    return {"uncertain": UNCERTAIN, "failed": FAILED}.get(row["state"])


def still_wrong(found: str) -> str:
    """What the person is told when the check is over and something is still not as asked: what was measured, never KOMET's word for
    it. Seen on the laptop: 1,675 words where 1,500 were asked for, and "meets all requirements"."""
    lines, name = [], ""
    for line in found.split("\n"):
        if line.startswith("- PROBLEM: "):
            lines.append(f"{name}: {line[11:]}")
        elif line.startswith("- NOT SHOWN TO EXIST: "):
            lines.append(f"{name}: It is not shown that this source exists: {line.split('take it out: ')[-1]}")
        elif line and not line.startswith("- "):
            name = line
    more = f" And {len(lines) - TOLD} more." if len(lines) > TOLD else ""
    return "Measured after the check, and still not right. " + " ".join(lines[:TOLD]) + more if lines else ""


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
        self.steps, self.program, self.paper, self.made, self.rested = 0, False, False, False, True
        self.began = ""  # when the person wrote: a document changed since then is this turn's
        self.looking = False  # the last request was a look

    def request(self, look: bool, at: str = "") -> None:
        """The person wrote, or a look began. What is written while KOMET works belongs to the turn it is in."""
        if look or self.rested or self.looking:
            self.steps, self.program, self.paper = 0, False, False
            self.began = self.began if look else at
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
                self.paper = self.paper or any(name in self._makers or name.rsplit(".", 1)[-1].lower() in PAPERS and name.rsplit("/", 1)[-1].lower()
                                               not in NOTES for name in names)
                self.program = self.program or any(name.rsplit(".", 1)[-1].lower() in PROGRAMS for name in names
                                                   if name not in self._makers and "." in name.rsplit("/", 1)[-1])

    def _writes(self, tool, action: dict) -> list[str]:
        if tool == "make_document":
            self._makers.add("(typed)")
            return ["(typed)"]
        if tool == "file_editor" and action.get("command") in WRITES:
            names = [action.get("path")]
            if action.get("command") == "create" and isinstance(names[0], str):
                (self._makers.add if _MAKER.search(str(action.get("file_text") or "")) else self._makers.discard)(names[0])
        elif tool == "terminal" and isinstance(action.get("command"), str):
            command = action["command"]
            if _MAKER.search(command) or re.search(r"\bmake-document\s", command):  # a document made by what was typed into the terminal
                self._makers.add("(typed)")
                return ["(typed)"]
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
        return (self.paper or self.program and self.steps >= LEAST) and not self.looking


class Second:
    """`wanted(account)` (async): the account's own switch. `ready(conversation)` is called just before a look goes.
    `measured(conversation, held, office)` (async): what was measured in the documents of this turn, "" when there are none;
    `office`: only in those that are more than text."""

    def __init__(self, store, engine, *, wanted, ready, measured):
        self.store, self.engine, self.wanted, self.ready, self.measured = store, engine, wanted, ready, measured

    async def words(self, conversation: str, held, by_hand: bool = False) -> str:
        """What KOMET is asked with: about the program, about the documents, or both. "" when there is nothing to look at."""
        program = held.work.program and (by_hand or held.work.steps >= LEAST)
        found = await self.measured(conversation, held, program)
        if not by_hand and not WRONG.search(found):
            found = ""  # all that can be measured is right: asked again all the same, KOMET made a good text longer and invented more for a letter
        return "\n\n".join(part for part in (ASK if program or by_hand and not found else "", PAPER.replace("{found}", found) if found else "") if part)

    async def advance(self, account: str, conversation: str, held, status: str, over: bool, handed: list[dict]) -> bool:
        """One look of the follower at a conversation with no hand-off under way, under the conversation's gate. Whether
        KOMET was asked to check its work now."""
        row = await asyncio.to_thread(self.store.open_look, conversation)
        held.watched = row["turn"] if row and row["state"] == "watch" else None
        if row is None:
            if over and held.unsaid:  # its check is over
                look, held.unsaid = held.unsaid, None
                said = still_wrong(await self.measured(conversation, held, False)) if not held.halted else ""
                await asyncio.to_thread(self.store.say_look, conversation, look, said or "-")
                if said:
                    await held.refresh(self.engine, conversation)
            return False
        if row["state"] == "sending":  # left by a komet-core that stopped in the middle; its id says whether it arrived
            await asyncio.to_thread(self.store.move_look, conversation, row["id"], "sending", "sent" if row["id"] in held.seen else "uncertain")
            return False
        if not over:
            return False
        ask = ""
        # One that ran into the same mistake until the engine stopped it is taken up again by the check, once, when a document is there.
        ended = status == "finished" or status == "stuck" and held.work.paper
        if held.work.earned() and ended and not held.halted and held.turn == row["turn"] and await self.wanted(account):
            ask = await self.words(conversation, held)  # before `halting`: it takes seconds, and a Stop is not to wait for it
        async with held.halting:  # a Stop is before this or after it, never in the middle
            if (not ask or held.halted or not ended or held.turn != row["turn"] or not held.work.earned()
                    or time.monotonic() - held.waits < WAITS
                    or any(one["turn"] == held.turn and one["state"] == "uncertain" for one in handed)  # a specialist may be at work all the same
                    or not await self.wanted(account)):
                held.watched = None
                await asyncio.to_thread(self.store.drop_look, conversation)
                return False
            if not await asyncio.to_thread(self.store.move_look, conversation, row["id"], "watch", "sending"):
                return False
            try:
                await self.send(conversation, held, row["id"], ask)
            except EngineError as exc:
                held.watched = None
                await asyncio.to_thread(self.store.move_look, conversation, row["id"], "sending", "uncertain" if exc.uncertain else "failed")
                await held.refresh(self.engine, conversation)  # so that the conversation says it, with nobody asking
                return exc.uncertain  # it may be at work: the follower looks once more
            return True

    async def by_hand(self, conversation: str, held) -> None:
        """The person asked for it. Under the conversation's gate and `held.halting`; an EngineError is the caller's to say."""
        look, ask = str(uuid.uuid4()), await self.words(conversation, held, True)
        await asyncio.to_thread(self.store.add_look, conversation, held.turn, look)
        stopped, held.halted = held.halted, False
        try:
            await self.send(conversation, held, look, ask)
        except EngineError as exc:
            held.halted = held.halted or (stopped and not exc.uncertain)
            if exc.uncertain:
                await asyncio.to_thread(self.store.move_look, conversation, look, "sending", "uncertain")
            else:
                await asyncio.to_thread(self.store.drop_look, conversation, look)
            raise

    async def send(self, conversation: str, held, look: str, ask: str) -> None:
        self.ready(conversation)
        async with held.lock:  # no reading of the events is half-way: it would say afterwards that the turn before is over
            await self.engine.send(conversation, ask, look)
            held.open = held.busy = True
        held.watched = None  # not a moment before: in between, the page and the terminal would be told that KOMET is done
        await asyncio.to_thread(self.store.turn_begins, conversation)
        await asyncio.to_thread(self.store.move_look, conversation, look, "sending", "sent")
