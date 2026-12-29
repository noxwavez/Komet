"""The hub gateway: KOMET's own sign-in in front of the agent engine, and the hub page.

Every request must name a configured local host, or, when it came through the remote door (komet/hub/door.py),
the one remote address the owner turned on. A request that changes something must also come from
the hub page itself (its Origin) or from a client that is not a browser and carries its token itself
(the komet terminal command). Who is asking is read from the session on the server; which conversation
they may touch is read from the server's own table. Nothing the page sends names an account, an engine
address, a model or a folder.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import functools
import json
import logging
import re
import time
import uuid
import weakref
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import preview as looks
from . import projects as setting
from . import team as helpers
from .accounts import LIFE_SECONDS, Account, AccountError, AccountStore
from .advanced import Advanced
from .advanced import routes as advanced_routes
from .agent import agent_spec, hooks, in_zone, project_block, with_brain
from .brain import BrainStore
from .brainroutes import add_brain
from .door import is_remote
from .engine import Engine, EngineError, relative
from .export import as_markdown, file_name
from .feed import Feeds, newest
from .forks import COPIED, fork_title, past_of, told_of, with_model
from .halt import WAIT as STOPS
from .halt import Halt, told_of_cuts
from .health import Health, disk
from .health import routes as health_routes
from .keep import Keeper, KeepError
from .kontext import routes as kontext_routes
from .learn import Learner, Model, when
from .lifetime import Caretaker, LifeStore, times
from .lifetime import routes as lifetime_routes
from .listen import MAX_BYTES as MAX_RECORDING
from .listen import Listener, ListenError, kind_of
from .live import Writing
from .memory import NOTES, MemoryRefused, MemoryStore, asked, passed
from .models import ModelRefused, Models, made_from
from .models import routes as model_routes
from .moves import Mover, told_of_move
from .paths import said, shown
from .place import folder_name
from .release import routes as release_routes
from .removal import routes as removal_routes
from .second import ASKED, Second, Work, look_of
from .second import NOTE as CHECKING
from .second import ended_note as look_note
from .settings import CHOICES, WORDS, SettingsRefused, SettingsStore, wishes
from .store import TITLE, ConversationRefused, ConversationStore, ProjectRefused
from .support import routes as support_routes
from .switches import CHOICES as SWITCHES
from .switches import WIDER, Switches
from .tasks import PER_HOUR, RUN_LINE, WAITING, Runner, TaskFailed, TaskRefused, TaskStore
from .tasks import TASKS as MAX_TASKS
from .tasks import asked as task_asked
from .tasks import passed as task_passed
from .team import Team
from .tools import ToolRefused, Tools
from .tools import routes as tool_routes
from .view import replaces, shot, usage, view, with_cut, with_replaced
from .warm import Warm
from .words import Reader, Words

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
FILES = {"/": ("index.html", "text/html; charset=utf-8"), "/hub.js": ("hub.js", "text/javascript; charset=utf-8"),
         "/project.js": ("project.js", "text/javascript; charset=utf-8"), "/brain.js": ("brain.js", "text/javascript; charset=utf-8"),
         "/more.js": ("more.js", "text/javascript; charset=utf-8"), "/tools.js": ("tools.js", "text/javascript; charset=utf-8"),
         "/kontext.js": ("kontext.js", "text/javascript; charset=utf-8"),
         "/hub.css": ("hub.css", "text/css; charset=utf-8")}
COOKIE = "komet_hub"
MAX_BODY, MAX_TEXT, MAX_CACHED = 64 * 1024, 20_000, 64
MAX_UPLOAD, MAX_PENDING = 50 * 1024 * 1024, 20
LOOPBACK = ("127.0.0.1", "localhost", "::1")
HEADERS = {"cache-control": "no-store", "x-content-type-options": "nosniff", "referrer-policy": "no-referrer",
           "content-security-policy": "default-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}
RUNNING = ("running", "waiting_for_confirmation")
FEED_CHECK = 5.0  # seconds between two looks at whether the one who watches the browser is still signed in and may
WARM_WAIT = 120.0  # a model that left the card is loaded again by the System panel only after this long (komet/hub/warm.py)
EVERY = 1.0  # seconds between two looks of the follower at a conversation in which something is under way
LOST = 60  # looks in a row at which the engine did not answer before the follower gives up (it is started again by the next read)


TAKEN = {"error": "There is already a file with that name.", "taken": True}  # the page asks: replace, keep both, or neither


class _Refused(Exception):
    def __init__(self, status: int, text: str):
        super().__init__(text)
        self.status, self.text = status, text


class _Unbegun(Exception):
    """A conversation that did not start as asked: the engine's error, and the conversation's id when it was kept."""

    def __init__(self, error: EngineError, conversation: str | None):
        super().__init__(str(error))
        self.error, self.conversation = error, conversation


class _Feed(StreamingResponse):
    """A stream with something to do when it is over, also when it never began to be read."""

    def __init__(self, content, after, **more):
        super().__init__(content, **more)
        self.after = after

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self.body_iterator.aclose()
            self.after()


def _json(status: int, body) -> JSONResponse:
    return JSONResponse(body, status_code=status, headers=HEADERS)


def origins(text: str) -> tuple[str, ...]:
    """The configured origins of the hub page at this computer's door. Local addresses only: the remote door has one
    address of its own (remote_origin), which is never put on this list."""
    out = []
    for raw in (part.strip().rstrip("/") for part in text.split(",")):
        if not raw:
            continue
        parsed = urlsplit(raw)
        if (parsed.scheme not in ("http", "https") or parsed.hostname not in LOOPBACK or parsed.username
                or parsed.path or parsed.query or parsed.fragment):
            raise ValueError("A hub origin is a local address such as http://localhost:3090.")
        out.append(raw.lower())
    if not out:
        raise ValueError("A hub origin is required.")
    return tuple(out)


REMOTE_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.ts\.net")


def remote_origin(text: str | None) -> str | None:
    """The one address KOMET answers to at the remote door, or None when remote access is off. It is this
    computer's own name on the owner's Tailscale network, over https on the usual port: `komet-hub.sh remote on`
    reads it from Tailscale and nobody types it. Anything else is refused, never mended."""
    raw = (text or "").strip()
    if not raw:
        return None
    parsed = urlsplit(raw)
    if parsed.scheme != "https" or parsed.netloc != parsed.hostname or parsed.path or parsed.query or parsed.fragment \
            or not REMOTE_NAME.fullmatch(parsed.hostname or ""):
        raise ValueError("A remote address is this computer's own Tailscale name, such as https://laptop.example.ts.net.")
    return raw


class _Events:
    """The page items of one conversation, kept in the engine's order and filled from where the last read ended."""

    def __init__(self, folder: str = "", take=None, hand=None, *, mark=None, plan=None, copied=None, cuts=None, looks=None):
        self.folder = folder  # the conversation's own folder in the engine; never given to the page (komet/hub/paths.py)
        self.take = take  # stores a note KOMET asked for, for this conversation's account (komet/hub/memory.py)
        # Hand-offs to specialists (komet/hub/team.py): (the store, the account's id, whether they are carried out). A
        # specialist's conversation is read here together with the conversation that asked for it and nowhere else.
        self.hand = hand
        self.wanted: dict[str, tuple[str, str]] = {}  # `handoff` steps that have not come back yet: the step's id, who and what
        self.turn = ""  # the id of the person's last message: what the number of hand-offs is counted against
        self.open = False  # a message was sent and the turn it began has not ended, as the engine's own events say
        self.halted = False  # the person pressed Stop and has written nothing since: nothing is started, and no turn goes on
        self.kids: dict[str, str | None] = {}  # the specialists' conversations read so far, and where each read ended
        self.closed: set[str] = set()  # those that are over and were read to their end
        self.noted: set[str] = set()  # hand-offs whose end the conversation already says
        self.usage: dict[str, dict] = {}  # how full a specialist's context was at its last call, by its conversation
        self.at_work: tuple[str, str] | None = None  # the specialist's conversation that may be working now, and its name
        self.latest = ""  # the newest time of anything read
        self.asked: dict[str, str] = {}  # `remember` steps that have not come back yet: the step's id and its sentence
        self.mark = mark  # whether a message of this conversation was sent by a task: the hub's own record (komet/hub/tasks.py)
        self.plan = plan  # makes a task KOMET asked for, for this conversation's account, and says what came of it
        self.planned: dict[str, tuple[str, str]] = {}  # `task-add` steps that have not come back yet: the step's id, when and what
        # A fork's history up to where it was copied is read and never carried out (komet/hub/forks.py).
        self.copied = copied  # asks the hub's own record where the copied part ends; asked once
        self.past: tuple[str, dict] | None = None  # the last copied event, and what the page shows at the copied ones
        self.extra: dict[str, dict] = {}  # what was shown at an event beside the engine's own words: a fork of this one keeps it
        self.answers: dict[str, str] = {}  # KOMET's answers, and the event each is over with: where it can be forked from
        self.prior: dict[str, tuple[str, str]] = {}  # the person's messages, and the event before each with its time: a fork cut there asks anew
        self.passed: tuple[str, str] | None = None  # this conversation's own last event so far that is no mere note of its state
        self.replaced: dict[str, str] = {}  # steps that write a file of KOMET's own anew, and what was in it: said just before each
        self.items: list[dict] = []
        self.seen: set[str] = set()
        self.since: str | None = None
        self.context: dict | None = None  # how full the model's context was at its last call (view.usage)
        self.added: list[str] = []  # files the person put in since their last message; named to the agent with the next
        self.browsed = False  # the agent used the browser since the last turn ended: when it stops, others may have the browser
        self.busy = False  # the agent was working when last looked at: when it stops, the hub keeps a copy of the files
        self.lock = asyncio.Lock()
        self.cuts = cuts  # answers that Stop cut off, by the engine's mark of the stop: the hub's own record (komet/hub/halt.py)
        self.looks = looks  # KOMET's own requests to check its work: the hub's own record of their ids (komet/hub/second.py)
        self.work = Work(folder)  # what was done for the person's last message
        self.unsaid: str | None = None  # a check that is over as soon as this turn is: what is still wrong then is measured and said
        self.watched: str | None = None  # the message whose turn is to be checked when it ends
        self.waits = float("-inf")  # when a client last said that a message of the person waits for KOMET to be done
        self.sent = 0  # messages that went into it: a look at the engine from before the last one says nothing about it
        self.halting = asyncio.Lock()  # held by a Stop and by a message on its way: neither ever meets the other half-way

    async def refresh(self, engine: Engine, conversation: str) -> None:
        async with self.lock:
            if self.copied is not None:
                self.past = past_of(await asyncio.to_thread(self.copied, conversation))
                self.copied = None
            rows = await asyncio.to_thread(self.hand[0].handoffs, conversation) if self.hand is not None else []
            reports, known = {helpers.report_of(row["step"]): row for row in rows}, {row["step"]: row for row in rows}
            # The conversation's own events and those of its specialists, each in the engine's order, laid together by
            # time. The two never work at the same time (komet/hub/team.py), so this is the order things happened in.
            merged = self._timed(await engine.events(conversation, since=self.since), None)
            for row in rows:
                child = row["child"]
                if child in self.closed or row["state"] in ("asked", "extra"):
                    continue
                try:
                    merged += self._timed(await engine.events(child, since=self.kids.get(child)), row)
                except EngineError as exc:
                    if not exc.missing:
                        raise
                if row["state"] in helpers.FINAL:
                    self.closed.add(child)  # it has stopped for good, and this read was after that
            merged.sort(key=lambda entry: entry[0])  # stable: events of one conversation keep the engine's order
            ends = [row for row in rows if row["state"] in helpers.FINAL and row["step"] not in self.noted and helpers.ended_note(row)]
            stops = any(event.get("kind") == "InterruptEvent" for _, _, event in merged)
            cuts = await asyncio.to_thread(self.cuts, conversation) if stops and self.cuts is not None else {}
            asked = {look["id"]: look for look in await asyncio.to_thread(self.looks, conversation)} if self.looks is not None else {}
            unsent = [look for look in asked.values() if look_note(look) and look["id"] not in self.noted]
            for stamp, row, event in merged:
                key = event.get("id")
                if not isinstance(key, str) or key in self.seen:
                    continue
                for over in [over for over in ends if over["noted"] and over["noted"] < stamp]:
                    self._add([self._ended(over)])  # where it stood when the conversation first said it
                    ends.remove(over)
                for look in [look for look in unsent if look["noted"] and look["noted"] < stamp]:
                    self._add([self._unsent(look)])
                    unsent.remove(look)
                self.seen.add(key)
                self.latest = max(self.latest, stamp)
                if anew := replaces(event):
                    self.replaced[anew[0]] = anew[1]
                self.work.saw(event)
                at = event.get("timestamp")
                if event.get("kind") == "ActionEvent" and str(event.get("tool_name") or "").startswith("browser_"):
                    self.browsed = True
                if row is not None:  # a specialist's: shown under its name; its task is the hand-off's note, not a message
                    if isinstance(at, str) and (self.kids.get(row["child"]) is None or at > self.kids[row["child"]]):
                        self.kids[row["child"]] = at
                    self.usage[row["child"]] = usage(event) or self.usage.get(row["child"])
                    task = event.get("kind") == "MessageEvent" and event.get("source") == "user"
                    self._add([] if task else self._seen_as(event, cuts.get(key)), row["who"])
                    continue
                if isinstance(at, str) and (self.since is None or at > self.since):
                    self.since = at
                self.context = usage(event) or self.context
                if self.passed is not None and event.get("kind") == "MessageEvent" and event.get("source") == "user":
                    self.prior[key] = self.passed
                if event.get("kind") != "ConversationStateUpdateEvent":
                    self.passed = (key, at if isinstance(at, str) else "")
                if event.get("action_id") in self.answers and event.get("kind") == "ObservationEvent":
                    self.answers[event["action_id"]] = key  # an answer that was a step: cut before this, the model would not see it
                if event.get("kind") == "ConversationStateUpdateEvent" and event.get("key") == "execution_status" and event.get("value") not in RUNNING:
                    self.work.rested = True
                if event.get("kind") == "MessageEvent" and event.get("source") == "user" and key not in reports and not event.get("sender"):
                    self.work.request(key in asked, at if isinstance(at, str) else "")
                if key in asked:  # KOMET's own request to itself: the page is told that it checks its work, and none of these words
                    self.open = self.past is None
                    self._add([{"kind": "note", "at": at if isinstance(at, str) and len(at) <= 40 else "", "text": CHECKING, "check": True}])
                    if self.past is not None and key == self.past[0]:
                        self.past = None
                    continue
                if self.past is not None:
                    self._copied_event(event, key, cuts.get(key))
                    continue
                if event.get("kind") == "ConversationStateUpdateEvent" and event.get("key") == "execution_status":
                    self.open = event.get("value") in RUNNING
                if event.get("kind") == "MessageEvent" and event.get("source") == "user":
                    self.open = True
                    if key in reports:  # the one message of a hand-off: KOMET's to read; the conversation says that it went
                        note = {"kind": "note", "at": at if isinstance(at, str) and len(at) <= 40 else "", "text": helpers.passed_note(reports[key])}
                        self.extra[key] = {"only": True, "notes": [note["text"]]}
                        self._add([note])
                        continue
                    if not event.get("sender"):
                        self.turn = key  # the person wrote (or a task of theirs did): hand-offs are counted from here
                items = self._named(self._seen_as(event, cuts.get(key)), key)
                wrote = self._wrote(items)
                if self.mark is not None and wrote and await asyncio.to_thread(self.mark, key):
                    wrote["task"] = True  # the engine gave the event the id the hub sent the task's message with
                    self.extra[key] = {"task": True}
                own = len(items)
                if self.take is not None:
                    items += await self._remember(event)
                if self.hand is not None:
                    items += await self._handoff(event, conversation, known)
                if self.plan is not None:
                    items += await self._task_add(event)
                if len(items) > own:
                    self.extra.setdefault(key, {})["notes"] = [item["text"] for item in items[own:]]
                self._add(items)
            for over in ends:
                await asyncio.to_thread(self.hand[0].note_handoff, over["step"], self.latest)
                self._add([self._ended(over)])
            for look in unsent:
                await asyncio.to_thread(self.hand[0].note_look, conversation, look["id"], self.latest)
                self._add([self._unsent(look)])
            last = next((look for look in reversed(asked.values()) if look["state"] == "sent"), None)
            self.unsaid = last["id"] if last and self.work.looking and last["said"] == "" else None
            self.at_work = next(((row["child"], row["who"]) for row in rows if row["state"] in ("starting", "running", "stopping")), None)

    @staticmethod
    def _wrote(items: list[dict]) -> dict | None:
        """The message among an event's items: notes of what KOMET was told with it may stand before it."""
        return next((item for item in items if item["kind"] == "user"), None)

    def _seen_as(self, event: dict, cut: str | None) -> list[dict]:
        return with_replaced(with_cut(view(event), event, cut), self.replaced.pop(event["id"], None))

    def _named(self, items: list[dict], key: str) -> list[dict]:
        for item in items:
            if item["kind"] in ("user", "assistant"):
                item["event"] = key  # so that a message can be named: Search opens a conversation at one, a fork is cut at one
            if item["kind"] == "assistant":
                self.answers[key] = key
        return items

    def _copied_event(self, event: dict, key: str, cut: str | None = None) -> None:
        """An event of the copied part: shown as the original showed it, and nothing done about it."""
        kept = self.past[1].get(key)
        kept = kept if isinstance(kept, dict) else {}
        items = [] if kept.get("only") else self._named(self._seen_as(event, cut), key)
        if kept:
            self.extra[key] = kept
            wrote = self._wrote(items)
            if kept.get("task") and wrote:
                wrote["task"] = True
            at = event.get("timestamp")
            items += [{"kind": "note", "at": at if isinstance(at, str) and len(at) <= 40 else "", "text": text} for text in kept.get("notes", [])]
        self._add(items)
        self.browsed = False  # the original's browser, not this one's
        if key == self.past[0]:
            self.past = None

    @staticmethod
    def _timed(events: list[dict], row) -> list[tuple[str, dict | None, dict]]:
        """Events of one conversation with a time that never goes back (the engine writes a step's time a moment before
        the time of what it noted on the way), so that laying two conversations together keeps each one's order."""
        out, last = [], ""
        for event in events:
            stamp = event.get("timestamp")
            last = max(last, stamp) if isinstance(stamp, str) else last
            out.append((last, row, event))
        return out

    def _add(self, items: list[dict], who: str | None = None) -> None:
        for item in items:
            # KOMET's own words name no engine path; its steps are shown as its terminal shows them (komet/hub/paths.py).
            # A specialist works in the same folder, so the same holds for what it says and does.
            item["text"] = said(item["text"], self.folder) if item["kind"] in ("assistant", "thought") \
                else shown(item["text"], self.folder, command=item["kind"] == "command")
            for more in ("title", "why", "made", "was", "now"):
                if more in item:
                    item[more] = said(item[more], self.folder) if more == "why" else shown(item[more], self.folder)
            if who:
                item["who"] = who
            item["n"] = len(self.items)
            self.items.append(item)

    def _ended(self, row: dict) -> dict:
        self.noted.add(row["step"])
        return {"kind": "note", "at": "", "text": helpers.ended_note(row)}

    def _unsent(self, look: dict) -> dict:
        self.noted.add(look["id"])
        return {"kind": "note", "at": "", "text": look_note(look)}

    async def _handoff(self, event: dict, conversation: str, rows: dict[str, dict]) -> list[dict]:
        """The conversation's note when this event is the answer to a `handoff` step, and the hand-off written down
        (once: the step's id is its key). Only the conversation's own events come here, never a specialist's, so a
        specialist can hand nothing on. The command must be the hand-off and nothing else, and the program must have
        answered with this very task: a line that only looks like its answer starts nothing."""
        kind = event.get("kind")
        if kind == "ActionEvent" and event.get("tool_name") == "terminal":
            found = helpers.wanted((event.get("action") or {}).get("command") if isinstance(event.get("action"), dict) else None)
            if found and isinstance(event.get("id"), str):
                self.wanted[event["id"]] = found
            return []
        found = self.wanted.pop(event.get("action_id"), None) if isinstance(event.get("action_id"), str) else None
        if found is None or kind != "ObservationEvent":
            return []
        observation = event.get("observation") if isinstance(event.get("observation"), dict) else {}
        content = observation.get("content")
        output = "".join(part.get("text", "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)) \
            if isinstance(content, list) else content
        if observation.get("exit_code") != 0 or not helpers.handed(output, *found):
            return []
        store, account, on = self.hand
        step, (who, task) = event["action_id"], found
        if step not in rows:
            if not on or not self.turn:
                return []  # hand-offs are switched off: the step is a command like any other
            await asyncio.to_thread(lambda: store.add_handoff(step=step, parent=conversation, account=account, folder=self.folder, who=who,
                                                              task=task, turn=self.turn, child=helpers.child_of(step)))
        at = event.get("timestamp")
        return [{"kind": "note", "at": at if isinstance(at, str) and len(at) <= 40 else "",
                 "text": helpers.asked_note({"who": who, "task": task})}]

    async def _remember(self, event: dict) -> list[dict]:
        """The page's note when this event is the answer to a `remember` step; the step itself is only written down."""
        kind = event.get("kind")
        if kind == "ActionEvent" and event.get("tool_name") == "terminal":
            sentence = asked((event.get("action") or {}).get("command") if isinstance(event.get("action"), dict) else None)
            if sentence and isinstance(event.get("id"), str):
                self.asked[event["id"]] = sentence
            return []
        sentence = self.asked.pop(event.get("action_id"), None) if isinstance(event.get("action_id"), str) else None
        if sentence is None or kind != "ObservationEvent":
            return []
        observation = event.get("observation") if isinstance(event.get("observation"), dict) else {}
        content = observation.get("content")
        output = "".join(part.get("text", "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)) \
            if isinstance(content, list) else content
        if observation.get("exit_code") != 0 or not passed(output, sentence):
            return []
        answer = await asyncio.to_thread(self.take, sentence, event["action_id"])
        text = {"kept": "KOMET will remember: " + sentence, "off": "Not kept: KOMET's memory is switched off.",
                "full": "Not kept: KOMET's memory is full."}.get(answer)
        at = event.get("timestamp")
        return [{"kind": "note", "at": at if isinstance(at, str) and len(at) <= 40 else "", "text": text}] if text else []

    async def _task_add(self, event: dict) -> list[dict]:
        """The page's note when this event is the answer to a `task-add` step, known the way `_remember` knows its own:
        that command alone, run, ended with 0, and its marked line saying what the hub read from the command."""
        kind = event.get("kind")
        if kind == "ActionEvent" and event.get("tool_name") == "terminal":
            wanted = task_asked((event.get("action") or {}).get("command") if isinstance(event.get("action"), dict) else None)
            if wanted and isinstance(event.get("id"), str):
                self.planned[event["id"]] = wanted
            return []
        wanted = self.planned.pop(event.get("action_id"), None) if isinstance(event.get("action_id"), str) else None
        if wanted is None or kind != "ObservationEvent":
            return []
        observation = event.get("observation") if isinstance(event.get("observation"), dict) else {}
        content = observation.get("content")
        output = "".join(part.get("text", "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str)) \
            if isinstance(content, list) else content
        if observation.get("exit_code") != 0 or not task_passed(output, *wanted):
            return []
        text = await asyncio.to_thread(self.plan, wanted[0], wanted[1], event["action_id"])
        at = event.get("timestamp")
        return [{"kind": "note", "at": at if isinstance(at, str) and len(at) <= 40 else "", "text": text}] if text else []


def create_hub(*, accounts: AccountStore, conversations: ConversationStore, engine: Engine, origin: str,
               model: str, model_url: str, context: int = 32768, workspace: str = "/workspace/hub", system=None,
               warm: Warm | None = None, writing: Writing | None = None, keeper: Keeper | None = None, memory: MemoryStore | None = None,
               listener: Listener | None = None, settings: SettingsStore | None = None, internet: bool = False,
               browser: bool = False, tasks: TaskStore | None = None, tasks_on: bool = False,
               remote: str | None = None, team: bool = False, follow: bool = False, switches: Switches | None = None,
               last_backup=None, words: Words | None = None, brain: BrainStore | None = None, learns: Model | None = None,
               life: LifeStore | None = None, health: Health | None = None, version=None,
               advanced: Advanced | None = None, models: Models | None = None, tools: Tools | None = None, loaded: str = "always", computer=None,
               home: str | None = None,
               prefix: str = "/hub") -> FastAPI:
    """`team`: the owner turned KOMET's specialists on (komet/hub/team.py). `follow`: komet-core itself follows every
    turn it started to its end, so that a hand-off is carried out with no page open; komet-core's own hub always
    does (komet/hub/mount.py). Without it the hub does only what a request asks of it. `home`: where KOMET's folder is on
    the computer, only to be shown to somebody at that computer; the hub itself never reads or writes there by it."""
    allowed = origins(origin)
    follow = follow or team  # a hand-off is carried out by the follower and by nothing else
    # `remote`: the address of the remote door while the owner has remote access on (komet-hub.sh remote on), else None.
    # It is never added to `allowed`: each door answers to its own names only.
    remote_at = remote_origin(remote)
    remote_hosts = {urlsplit(remote_at).netloc, urlsplit(remote_at).netloc + ":443"} if remote_at else set()
    # the same for every conversation; made once. `internet` is whether the engine was started with its way out (the proxy).
    # `writing` is there when the hub listens for the words of an answer as they are written: only then is the model asked to send them so.
    # `without`: what a conversation's project does without; it only takes away from what this KOMET has.
    def agent_of(without: tuple[str, ...] = (), added: tuple | None = None) -> dict:
        return agent_with(without, advanced.temperature if advanced is not None else None, added)

    @functools.lru_cache(maxsize=32)
    def agent_with(without: tuple[str, ...], temperature: float | None, added: tuple | None) -> dict:
        return agent_spec(model=model, model_url=model_url, context=context, internet=internet, stream=writing is not None,
                          browser=browser, team=helpers.told() if team else "",  # `browser`: the owner turned the agent's own browser on
                          tasks=tasks is not None and tasks_on, # tasks turned on: only then is the agent told of `task-add`
                          without=without, temperature=temperature, added=added)
    if advanced is not None:
        engine.steps = lambda: advanced.steps
    fitted: set[str] = set()  # the conversations known to go with the model in use (see `fit`)
    hosts = {urlsplit(item).netloc for item in allowed}
    secure = all(item.startswith("https://") for item in allowed)
    cache: OrderedDict[str, _Events] = OrderedDict()
    sheets, laying = looks.Sheets(), asyncio.Lock()  # the pages of the documents looked at last; one is laid out at a time
    pdf: dict[tuple[str, str], tuple[str, int, bytes]] = {}  # the PDF made last, until it is fetched: (folder, path) -> (stamp, pages, bytes)

    def unkept(folder: str, path: str | None = None) -> None:
        """What is kept in memory of a document, or of all of a folder's, goes: it was removed, or its folder was."""
        if path is None:
            sheets.forget(folder)
        else:
            sheets.drop(folder, path)
        for key in [key for key in pdf if key[0] == folder and path in (None, key[1])]:
            del pdf[key]
    hub = FastAPI(title="KOMET hub", docs_url=None, redoc_url=None, openapi_url=None)
    hub.state.warm = warm  # komet-core nudges it once at its own start (komet/app.py)

    placed: dict[str, str | None] = {}  # the project of each conversation read since komet-core started (owned() and new fill it)

    def folder_of(account: Account, conversation: str) -> str:
        """Where a conversation works: its own folder, or its project's, which all the project's conversations share."""
        project = placed.get(conversation)
        return folder_at(account.id, conversation, project)

    def folder_at(account: str, conversation: str, project: str | None) -> str:
        return f"{workspace}/{account}/project-{project}" if project else f"{workspace}/{account}/{conversation}"

    # Search in what was said (komet/hub/words.py): filled when a turn ends, and at komet-core's start with what is not in it yet.
    reader = Reader(words, conversations, engine, folder_at) if words is not None else None
    hub.state.words = reader

    async def emptied(folder: str) -> bool:
        """Remove a deleted conversation's or project's folder from the engine's workspace; whether it is gone."""
        unkept(folder)  # the pages kept of its documents go first, whatever becomes of the folder
        try:
            return await engine.remove_folder(workspace, folder)
        except EngineError:
            return False  # the hub's own record is gone all the same; the answer says the files were left

    async def place_of(account: Account, conversation: str, row: dict) -> str:
        """The name of the folder on the person's computer for this conversation's files (komet/hub/place.py): the
        project's when it belongs to one, as the files are the project's. Made here from the hub's own rows."""
        if row["project"]:
            project = await asyncio.to_thread(conversations.project, account.id, row["project"])
            if project is not None:
                return folder_name(project["name"], project["id"])
        return folder_name(row["first"], conversation)  # the title it began with: another name does not move its files to a new folder

    # A project's Brain (komet/hub/brain.py). While work is under way in a conversation of the project its pages are in the
    # engine, in a folder of that conversation's own beside the project's, for the command `brain`; the hub reads nothing
    # back from there, so whatever happens to that copy changes no page.
    def brain_at(account: str, conversation: str) -> str:
        return f"{workspace}/{account}/brain-{conversation}"

    async def brain_out(account: Account, conversation: str) -> None:
        """Lay the pages down before a turn. That it did not work holds up no message: the command then says so."""
        project = placed.get(conversation)
        pages = await asyncio.to_thread(brain.copy, account.id, project) if brain is not None and project else None
        if pages is not None:
            try:
                await engine.write_file(brain_at(account.id, conversation), "pages.json", json.dumps(pages, ensure_ascii=False).encode())
                laid.add(conversation)
            except EngineError as exc:
                log.warning("the Brain was not laid down for a turn: %s", type(exc).__name__)

    async def brain_in(account: Account, conversation: str) -> None:
        """Take them away again when nothing is under way any more."""
        if conversation in laid:
            laid.discard(conversation)
            await emptied(brain_at(account.id, conversation))

    laid: set[str] = set()

    def copies_of(conversation: str) -> str:
        """Whose kept copies a conversation's are: its own, or its project's (one folder, one set of copies)."""
        return placed.get(conversation) or conversation

    PLANNED = {"off": "No task was made: tasks are switched off on this KOMET.",
               "full": f"No task was made: you have {MAX_TASKS} tasks already. Delete one under Tasks first.",
               "many": "No task was made: turn on or delete the tasks KOMET made before, under Tasks, first.",
               "past": "No task was made: that time has passed.", "unread": "No task was made: KOMET did not understand when."}

    def plan_for(account: Account, conversation: str):
        """What `task-add` in this conversation comes to: a task of this account, made switched off, in the project the
        conversation belongs to when it has one. Whose it is and where it runs are the hub's own records, not the agent's words."""
        def plan(phrase: str, what: str, origin: str) -> str | None:
            project = placed.get(conversation)
            answer, task = tasks.take(account.id, phrase, what, origin, on=tasks_on, place="project" if project else "new", target=project,
                                      made_in=conversation)
            if task is not None:
                return f"KOMET made a task: {task['text']} ({task['when']}). It is off until you turn it on under Tasks."
            return PLANNED.get(answer)
        return plan

    def events_of(account: Account, conversation: str) -> _Events:
        held = cache.get(conversation)
        if held is None:
            take = (lambda sentence, origin: memory.take(account.id, sentence, origin)) if memory is not None else None
            given = conversations.given(conversation)
            held = cache[conversation] = _Events(
                folder_of(account, conversation), take, (conversations, account.id, team and "team" not in (given["without"] if given else ())),
                mark=(lambda message: tasks.marked(conversation, message)) if tasks is not None else None,
                plan=plan_for(account, conversation) if tasks is not None else None, copied=conversations.fork, cuts=conversations.cuts,
                looks=conversations.looks)
            while len(cache) > MAX_CACHED:
                cache.popitem(last=False)
        cache.move_to_end(conversation)
        return held

    def token_of(request: Request) -> tuple[str | None, bool]:
        """(token, carried by the client itself). A cookie is sent by the browser on its own; a Bearer header is not."""
        header = request.headers.get("authorization", "")
        if header[:7].lower() == "bearer ":
            return header[7:].strip(), True
        return request.cookies.get(COOKIE), False

    def guard(request: Request, *, change: bool) -> None:
        # Which door the request came through is the server's own knowledge (komet/hub/door.py), never a header's word:
        # not Host, which a far device writes as it likes, and not X-Forwarded-*, which nothing here reads.
        outside = is_remote(request.scope)
        if request.headers.get("host", "").lower() not in (remote_hosts if outside else hosts):
            raise _Refused(403, "This address is not the hub's.")
        if outside and "tailscale-funnel-request" in request.headers:
            # Tailscale writes this on a request from the public internet (Funnel) and removes it from what a device
            # sends. KOMET never turns Funnel on; should somebody, the page still stays private. It only ever refuses.
            raise _Refused(403, "KOMET is not reached from the public internet.")
        origin_header = request.headers.get("origin")
        _, own = token_of(request)
        if origin_header is not None:
            if origin_header.lower() not in ((remote_at,) if outside else allowed):
                raise _Refused(403, "The request did not come from the hub page.")
        elif change and not own and request.headers.get("x-komet-client") != "cli":
            raise _Refused(403, "The request did not come from the hub page.")
        elif not change and request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            raise _Refused(403, "The request did not come from the hub page.")

    async def account_of(request: Request, *, change: bool, quiet: bool = False) -> Account:
        """`quiet`: a question the page asks by itself on a timer; it does not count as the person using their sign-in."""
        guard(request, change=change)
        token, _ = token_of(request)
        account = await asyncio.to_thread(lambda: accounts.session(token, remote=is_remote(request.scope), touch=not quiet))
        if account is None:
            raise _Refused(401, "Sign in to KOMET.")
        return account

    async def body_of(request: Request) -> dict:
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise _Refused(415, "JSON is required.")
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise _Refused(413, "That is too long.")
        try:
            data = json.loads(raw)
        except ValueError:
            raise _Refused(400, "JSON is required.") from None
        if not isinstance(data, dict):
            raise _Refused(400, "JSON is required.")
        return data

    def text_of(data: dict) -> str:
        text = data.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise _Refused(400, f"A message is 1 to {MAX_TEXT} characters.")
        return text

    moving: set[str] = set()  # the conversations being moved right now: what is asked of one waits until it is there

    cut = {one for one in conversations.half_moves() if conversations.move(one)["stage"] != "moved"}  # to be put back first (see `mend`)

    async def owned(account: Account, conversation: str) -> dict:
        if conversation in moving:
            async with gate_of(conversation):
                pass
        row = await asyncio.to_thread(conversations.owned, account.id, conversation)
        if row is None:
            raise _Refused(404, "No such conversation.")
        if conversation in cut:
            raise _Refused(503, "A move of this conversation was interrupted. KOMET is putting it back where it was; try again in a moment.")
        placed[conversation] = row["project"]
        return row

    feeds = Feeds()

    # One thing follows a turn the hub started to its end: this. It is the only place that carries a hand-off out, one
    # look after the other, so a specialist is started only when KOMET's own turn has ended and the report is sent
    # only when the specialist has: the two never work at the same time. A request only reads, or stops.
    followers: dict[str, asyncio.Task] = {}
    gates: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def gate_of(conversation: str) -> asyncio.Lock:
        """One lock for a conversation: a message into it and a look that carries a hand-off out never overlap, so a
        specialist cannot be started in the moment a message of the person goes to KOMET."""
        gate = gates.get(conversation)
        if gate is None:
            gate = gates[conversation] = asyncio.Lock()
        return gate

    halt = Halt(conversations, engine, writing)

    async def halt_specialist(parent: str, child: str) -> None:
        whose = await asyncio.to_thread(conversations.whose, parent)
        if whose is None:  # being deleted: there is nothing to keep
            await engine.interrupt(child)
        else:
            placed.setdefault(parent, whose["project"])
            await halt(parent, events_of(Account(whose["account"], "", ""), parent), child)

    async def settle(account: Account, conversation: str, held: _Events) -> None:
        """A turn has ended (KOMET's or a specialist's): keep a copy of the files as they are, and let other
        conversations have the browser. What was said in the turn can be found from now on."""
        if reader is not None:
            reader.wanted(conversation)
        if keeper is not None and held.busy:
            keeper.later(account.id, copies_of(conversation), folder_of(account, conversation))
        held.busy = False
        if held.browsed:
            held.browsed = False
            try:
                await engine.browser_rest(folder_of(account, conversation))
            except EngineError:
                pass  # the browser frees itself a little later (HOLD in services/komet-engine/browsershot.py)

    async def followed(account: Account, conversation: str, begun: bool) -> str:
        """Look at a conversation until nothing is under way in it; the status it ended with. Never raises."""
        missed, waited = 0, None
        try:
            while True:
                if begun:  # a message has just gone: there is nothing to see for a moment
                    await asyncio.sleep(EVERY)
                begun = True
                try:
                    held = events_of(account, conversation)
                    sent = held.sent
                    status = await engine.status(conversation)
                    await held.refresh(engine, conversation)
                    running = status in RUNNING
                    if running and held.halted:  # a turn that began just as Stop was pressed (a report on its way) is stopped too
                        async with held.halting:
                            if held.halted:  # not when the person has written since: this look was before that
                                await halt(conversation, held)
                    if running:
                        held.busy, waited = True, None
                        if writing is not None:
                            writing.follow(conversation)  # also after a restart of komet-core in the middle of a turn
                    elif not held.open:
                        waited = None
                    elif waited is None:
                        waited = time.monotonic()
                    # The turn is over when the engine's events say so. A turn that never began (the engine took a
                    # message and ran nothing) is over after a while, so nothing waits for it for ever.
                    over = not running and (not held.open or time.monotonic() - waited >= helpers.YOUNG)
                    if over and (held.busy or held.browsed):
                        await settle(account, conversation, held)
                    async with gate_of(conversation):
                        if held.sent != sent:  # a message went since this look began: what it saw is the turn before
                            waited = None
                            continue
                        under = await crew.advance(conversation, "paused" if held.halted else status, over, held.seen, held.turn)
                        if not under:
                            under = await second.advance(account.id, conversation, held, status, over, await crew.rows(conversation))
                            waited = None if under else waited
                            if under and writing is not None:
                                writing.follow(conversation)
                    missed = 0
                    if over and not under:
                        await brain_in(account, conversation)
                        return status
                except EngineError as exc:
                    missed += 1
                    if exc.missing or missed >= LOST:
                        return "unknown"
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a fault of KOMET's own: said in the log by its kind only, and the next read starts again
            log.warning("following a conversation failed: %s", type(exc).__name__)
            return "unknown"

    def under_way(account: Account, conversation: str, rows: list[dict]) -> bool:
        """Whether a hand-off keeps the conversation at work though KOMET's own turn is over: a specialist at work, its
        report on its way, or one asked for that the follower is about to start. `rows` are the conversation's hand-offs."""
        held = events_of(account, conversation)
        # it is about to check its work: the page and the terminal are not told that KOMET is done in between
        ahead = (held.watched is not None and held.watched == held.turn and held.work.earned() or held.unsaid is not None) and not held.halted
        return any(row["state"] in (*helpers.AT_WORK, "asked") for row in rows) or ((held.open or ahead) and conversation in followers)

    def follow_turn(account: Account, conversation: str, *, begun: bool = False) -> asyncio.Task:
        """The task that follows this conversation to the end of what is under way in it; its result is the status
        it ended with ("unknown" when the engine could not be asked). One for a conversation: asked again while it
        runs, the same task is given. For a conversation in which nothing is under way it ends at its first look."""
        if begun:
            events_of(account, conversation).busy = True
            if writing is not None:
                writing.follow(conversation)
        task = followers.get(conversation)
        if task is not None and not task.done():
            return task
        loop = asyncio.get_running_loop()
        if not follow:  # a hub that follows nothing by itself: the page's reads see the turn's end, as before
            task = loop.create_future()
            task.set_result("unknown")
            return task
        task = followers[conversation] = loop.create_task(followed(account, conversation, begun))
        task.add_done_callback(lambda done: followers.pop(conversation, None) if followers.get(conversation) is done else None)
        return task

    async def child_ended(row: dict) -> None:
        held = cache.get(row["parent"])
        if held is not None:
            held.busy = True  # the specialist changed the files
            await settle(Account(row["account"], "", ""), row["parent"], held)

    def report_sent(parent: str) -> None:
        held = cache.get(parent)
        if held is not None:
            held.open, held.busy = True, True  # KOMET's next turn has begun

    # Who each specialist is and what it may use: made here. Of a hand-off only a name and a task are the agent's.
    def specialist(name: str, without=(), rules: str = "") -> dict:
        return helpers.spec(name, model=model, model_url=model_url, context=context, internet=internet, stream=writing is not None,
                            browser=browser, without=without, rules=rules)

    async def specialist_of(row: dict) -> tuple[dict, dict] | None:
        """The specialist for a hand-off in a project: under its rules, and without what KOMET itself is without there. What
        the conversation began without counts, and what the project was told to do without since then."""
        where = await asyncio.to_thread(conversations.whose, row["parent"])
        project = await asyncio.to_thread(conversations.project, row["account"], where["project"]) if where and where["project"] else None
        given = await asyncio.to_thread(conversations.given, row["parent"])
        without = tuple(part for part in setting.SWITCHES if part in (*setting.taken(project), *(given["without"] if given else ())))
        if project is None and not without and tasks is None:
            return None
        made = specialist(row["who"], without, setting.rules_block(project) if project else "")
        if tasks is not None:  # as KOMET itself, in `begin`
            made = in_zone(made, (await asyncio.to_thread(tasks.switch, row["account"]))["zone"])
        return made, hooks(without)

    crew = Team(conversations, engine, on=team, writing=writing, ended=child_ended, sent=report_sent, halt=halt_specialist, shaped=specialist_of,
                specs={name: specialist(name) for name in helpers.SPECIALISTS})

    async def checks(account: str) -> bool:
        """The account's own switch, as it is at the end of the turn. A hub that keeps no settings checks nothing by itself."""
        return settings is not None and (await asyncio.to_thread(settings.get, account))["recheck"]

    async def measured(conversation: str, held: _Events, office: bool) -> str:
        """The documents KOMET made since the person wrote, measured in the engine against what the person asked for."""
        said = "\n".join(item["text"] for item in held.items if item["kind"] == "user")[-ASKED:]
        given = await asyncio.to_thread(conversations.given, conversation)
        try:
            return await engine.measure(held.folder, held.work.began, said, office=office,
                                        online=internet and "internet" not in (given["without"] if given else ()))
        except EngineError:
            return ""

    second = Second(conversations, engine, wanted=checks, ready=lambda conversation: make_way(), measured=measured)

    async def news_of(account: Account, conversation: str, text: str) -> tuple[str, dict | None]:
        """What the next message has to bring along: the project's words when they are not the ones this conversation was
        told, because the person changed them or moved it here (komet/hub/projects.py). And the project."""
        project = await asyncio.to_thread(conversations.project, account.id, placed.get(conversation))
        if project is None:
            return "", None
        given = await asyncio.to_thread(conversations.given, conversation)
        moved = given is None or given["project"] != project["id"]
        if not moved and given["stamp"] == setting.stamp(project):
            return "", None
        pages = await asyncio.to_thread(lambda: brain.block(account.id, project["id"], text, command=False)) if moved and brain is not None else ""
        return setting.told_now(project, moved=moved, brain=pages), project

    mover = Mover(conversations, engine, folder_at=folder_at, agent=lambda theirs: with_model(theirs, agent_of()), emptied=emptied,
                  arrived=lambda conversation, row: arrived(conversation, row),
                  hooks=lambda conversation: hooks((conversations.given(conversation) or {"without": ()})["without"]))  # as it began

    async def fit(conversation: str) -> None:
        """The administrator chose another model since this conversation was last written in: it goes on with that one,
        looked at once. One that has more behind it than the new model can read is refused before anything is sent. A
        conversation of the same model with another context keeps its own, as it always did."""
        if conversation in fitted:
            return
        try:
            told = await engine.info(conversation)
            agent = told.get("agent")
            if told.get("archived_at"):  # komet-core was stopped in the middle of a change of its tools (`Engine.reload`)
                await engine.wake(conversation)
        except EngineError:
            return  # sending says what is wrong
        theirs, now = agent.get("llm") if isinstance(agent, dict) else None, agent_of()["llm"]
        if not isinstance(theirs, dict) or not isinstance(theirs.get("model"), str):
            return
        if made_from(theirs["model"]) != made_from(now["model"]):
            reads = theirs.get("max_input_tokens")
            if isinstance(reads, int) and reads > context:
                raise _Refused(409, f"This conversation was begun with a model that reads {reads // 1024}K at a time, and the one KOMET has now reads "
                                    f"{context // 1024}K. Begin a new conversation, or let the administrator choose the earlier model again.")
            await engine.use_model(conversation, now)
        fitted.add(conversation)

    async def tell(account: Account, conversation: str, text: str, *, message: str | None = None, check: bool = True) -> None:
        """Send a message into a conversation and follow the turn it begins. Refused (409) while a specialist is at
        work or its report is on its way, before anything is sent: KOMET and a specialist never work at the same time.
        A hand-off that was asked for and not begun is dropped, and KOMET is told so with this message. `check`: the
        person wrote it, so what KOMET makes of it may be checked a second time (komet/hub/second.py)."""
        make_way()
        held = events_of(account, conversation)
        until = time.monotonic() + STOPS  # a specialist that was just stopped is about to be over: the follower's next look says so
        while held.halted and time.monotonic() < until and (await crew.live(conversation) or {}).get("state") == "stopping":
            await asyncio.sleep(0.1)
        message = message or str(uuid.uuid4())
        async with gate_of(conversation), held.halting:  # a Stop pressed just before this has done its work first
            live = await crew.live(conversation)
            if live is not None:
                raise _Refused(409, f"KOMET handed work to the {live['who']}. Wait for its report, or press Stop.")
            await fit(conversation)
            await crew.stop(conversation, "message")
            await crew.quieten(conversation)
            line, steps = await crew.untold(conversation)
            news, project = await news_of(account, conversation, text)
            await brain_out(account, conversation)
            fork = await asyncio.to_thread(conversations.fork, conversation)
            if fork and fork["tell"]:
                line = "\n".join(part for part in (COPIED, line) if part)
            went = told_of_move(await asyncio.to_thread(conversations.move, conversation))
            line = "\n".join(part for part in (went, line) if part)
            choice = await asyncio.to_thread(conversations.chosen, conversation) if tools is not None else None
            if choice and choice["tell"]:
                line = "\n".join(part for part in (tools.told(choice["tools"]), line) if part)
            cuts = await asyncio.to_thread(conversations.untold_cuts, conversation)
            line = "\n".join(part for part in (told_of_cuts(list(cuts.values())), line) if part)
            if check:
                await asyncio.to_thread(conversations.watch_look, conversation, message, look_of(message))
            else:
                await asyncio.to_thread(conversations.drop_look, conversation)
            held.watched = None  # what the turn before had earned is not checked now: this message goes first
            stopped, held.halted = held.halted, False  # before it is sent: a Stop pressed from now on is about this message
            try:
                await engine.send(conversation, "\n\n".join(part for part in (text, line, news) if part), message)
            except EngineError as exc:
                held.halted = held.halted or (stopped and not exc.uncertain)
                if not exc.uncertain:
                    await asyncio.to_thread(conversations.drop_look, conversation)
                raise
            held.open = True
            held.sent += 1
            await asyncio.to_thread(conversations.turn_begins, conversation)
            await crew.told(steps)
            if choice and choice["tell"]:
                await asyncio.to_thread(conversations.choice_told, conversation)
            await asyncio.to_thread(conversations.cuts_told, conversation, cuts, message)
            if project is not None:  # only once it has gone: what the engine refused is told with the next message
                await asyncio.to_thread(conversations.give, conversation, project["id"], setting.stamp(project))
            if fork and fork["tell"]:
                await asyncio.to_thread(conversations.fork_told, conversation)
            if went:
                await asyncio.to_thread(conversations.move_over, conversation)
        follow_turn(account, conversation, begun=True)

    mending: dict[str, asyncio.Task] = {}

    async def mend(conversation: str) -> None:
        """A move was cut off, by a stop of komet-core or of the engine: finished or put back as soon as the engine answers.
        Without this a conversation the engine had just let go of would be missing until komet-core's next start."""
        pause = 1.0
        while True:
            try:
                async with gate_of(conversation):
                    await mover.take_up(conversation)
                    cut.discard(conversation)
                    cache.pop(conversation, None)
                mending.pop(conversation, None)
                return
            except EngineError as exc:
                log.warning("a move that was cut off is not cleared up yet: %s", exc)
            await asyncio.sleep(pause)
            pause = min(pause * 1.5, 30.0)

    async def arrived(conversation: str, row: dict) -> None:
        """What the hub keeps by the place of a conversation, once a move of it is proven (komet/hub/moves.py)."""
        placed[conversation] = row["goes"]
        if row["goes"] is None and await asyncio.to_thread(conversations.given, conversation):  # back in it later, it is told the rules anew
            await asyncio.to_thread(conversations.give, conversation, "", "")  # what it began without stays known
        if row["goes"] and life is not None:  # a project's files have no time of theirs to go (komet/hub/lifetime.py)
            await asyncio.to_thread(life.forget, conversation)

    async def resume() -> None:
        """komet-core has started: take up what a stopped one left. Every conversation with a hand-off that is not over
        is followed again (the store says how far each got, so nothing is started or sent twice), and so is every
        conversation the engine is running now, so that a hand-off asked for in it is carried out with no page open."""
        for _ in range(LOST):
            if await engine.alive():
                break
            await asyncio.sleep(5)
        for half, account, project in await asyncio.to_thread(conversations.half_forks):  # a copy that never became whole
            await engine.unfork(half, None if project else folder_at(account, half, None))
            if life is not None:
                await asyncio.to_thread(life.forget, half)
            await asyncio.to_thread(conversations.remove, half)
        for half in await asyncio.to_thread(conversations.half_moves):  # a move that was cut off: finished, or put back
            mending[half] = asyncio.create_task(mend(half))
        found = await asyncio.to_thread(conversations.open_handoffs) + await asyncio.to_thread(conversations.open_looks)
        try:
            for conversation in await engine.working():
                whose = await asyncio.to_thread(conversations.whose, conversation)
                if whose is not None:
                    found.append((whose["account"], conversation))
        except EngineError:
            pass  # those are followed from the first read of the page instead
        for account, conversation in dict.fromkeys(found):
            whose = await asyncio.to_thread(conversations.whose, conversation)
            if whose is not None:
                placed[conversation] = whose["project"]
                if brain is not None and whose["project"]:
                    laid.add(conversation)  # its pages were laid down by the komet-core before this one
                follow_turn(Account(account, "", ""), conversation)

    def resumed() -> asyncio.Task | None:
        hub.state.seeding = asyncio.get_running_loop().create_task(tools.seed()) if tools is not None else None
        hub.state.resuming = asyncio.get_running_loop().create_task(resume()) if follow else None  # held, so it is not lost half-way
        return hub.state.resuming

    hub.state.follow, hub.state.tell, hub.state.resume = follow_turn, tell, resumed  # komet-core's own callers (komet/app.py)
    hub.state.following = followers  # which conversations are followed now (read by tests)

    @hub.exception_handler(_Refused)
    async def refused(_: Request, exc: _Refused):
        return _json(exc.status, {"error": exc.text})

    @hub.exception_handler(EngineError)
    async def engine_failed(_: Request, exc: EngineError):
        return _json(502, {"error": str(exc), "uncertain": exc.uncertain})

    @hub.get("/")
    @hub.get("/hub.js")
    @hub.get("/project.js")
    @hub.get("/brain.js")
    @hub.get("/more.js")
    @hub.get("/tools.js")
    @hub.get("/kontext.js")
    @hub.get("/hub.css")
    async def static(request: Request):
        guard(request, change=False)
        name, kind = FILES[request.url.path.removeprefix(request.scope.get("root_path", "")) or "/"]
        return Response((STATIC / name).read_bytes(), media_type=kind, headers=HEADERS)

    @hub.post("/api/login")
    async def login(request: Request):
        guard(request, change=True)
        data = await body_of(request)
        outside = is_remote(request.scope)  # the sign-in is kept with its door, and wrong ones are counted for it
        signed = await asyncio.to_thread(accounts.sign_in, data.get("name"), data.get("password"), remote=outside)
        if signed is None:
            raise _Refused(401, "That name and password were not accepted.")
        account, token = signed
        if request.headers.get("origin") is None:  # not a browser: the client keeps the token itself
            return _json(200, {"name": account.name, "role": account.role, "token": token})
        answer = _json(200, {"name": account.name, "role": account.role})
        # at the remote door the page is https, and the cookie is never sent any other way
        answer.set_cookie(COOKIE, token, max_age=LIFE_SECONDS, httponly=True, samesite="strict", secure=secure or outside, path=prefix)
        return answer

    @hub.post("/api/logout")
    async def logout(request: Request):
        guard(request, change=True)
        token, _ = token_of(request)
        await asyncio.to_thread(accounts.sign_out, token)
        answer = _json(200, {"signed_out": True})
        answer.delete_cookie(COOKIE, path=prefix)
        return answer

    @hub.post("/api/password")
    async def change_password(request: Request):
        """The signed-in account sets a new password by giving the one it has. Every sign-in of the account ends."""
        account = await account_of(request, change=True)
        if is_remote(request.scope):  # from outside, the sign-in is the only place where a password can be tried
            raise _Refused(403, "The password is changed at the computer KOMET runs on.")
        data = await body_of(request)
        current, new = data.get("current"), data.get("new")
        if isinstance(new, str) and new == current:
            raise _Refused(400, "The new password is the one you have.")
        try:
            changed = await asyncio.to_thread(accounts.change_password, account.name, current, new)
        except AccountError as exc:
            raise _Refused(400, str(exc)) from None
        if not changed:
            raise _Refused(403, "The current password was not accepted.")
        answer = _json(200, {"changed": True})
        answer.delete_cookie(COOKIE, path=prefix)
        return answer

    @hub.get("/api/me")
    async def me(request: Request):
        account = await account_of(request, change=False)
        made = await asyncio.to_thread(accounts.made, account.id) if advanced is not None else None
        return _json(200, {"name": account.name, "role": account.role, "model": model, "listen": listener is not None,
                           "welcome": advanced is not None and advanced.welcome(account.id, made),
                           "home": None if is_remote(request.scope) else home,  # another device is not told: a path can hold a person's name
                           "remote": is_remote(request.scope)})  # the page is being looked at from another device

    @hub.get("/api/sessions")
    async def list_sessions(request: Request):
        """The account's own sign-ins: when each was made and last used, which were made remotely, which is this one."""
        account = await account_of(request, change=False)
        token, _ = token_of(request)
        rows = await asyncio.to_thread(accounts.sessions, account.id, token=token)
        return _json(200, {"sessions": [{key: row[key] for key in ("made", "used", "remote", "this")} for row in rows]})

    @hub.post("/api/sessions/end-remote")
    async def end_remote_sessions(request: Request):
        """End the account's sign-ins made through the remote door (a lost phone). From either door: it only closes."""
        account = await account_of(request, change=True)
        ended = await asyncio.to_thread(accounts.end_remote, account.id)
        answer = _json(200, {"ended": ended})
        if is_remote(request.scope):  # the one that asked was among them
            answer.delete_cookie(COOKIE, path=prefix)
        return answer

    @hub.get("/api/settings")
    async def read_settings(request: Request):
        """The account's choices about the page (komet/hub/settings.py), and what each can be set to."""
        account = await account_of(request, change=False)
        if settings is None:
            raise _Refused(404, "This KOMET keeps no settings.")
        chosen = await still_there(account, await asyncio.to_thread(settings.get, account.id))
        return _json(200, {"settings": chosen, "choices": {key: list(values) for key, values in CHOICES.items()}, "words": WORDS})

    async def still_there(account: Account, chosen: dict) -> dict:
        """The project the page was showing is given only while the account has it: one that was deleted is none."""
        if chosen.get("project") and await asyncio.to_thread(conversations.project, account.id, chosen["project"]) is None:
            return chosen | {"project": ""}
        return chosen

    @hub.put("/api/settings")
    async def change_settings(request: Request):
        account = await account_of(request, change=True)
        if settings is None:
            raise _Refused(404, "This KOMET keeps no settings.")
        change = await body_of(request)
        # The project the page shows is kept only when it is one of the account's own; all of a change or none of it.
        showing = change.get("project") if isinstance(change, dict) else None
        if showing and isinstance(showing, str) and await asyncio.to_thread(conversations.project, account.id, showing) is None:
            raise _Refused(400, "That setting cannot be set to that.")
        try:
            return _json(200, {"settings": await still_there(account, await asyncio.to_thread(settings.put, account.id, change))})
        except SettingsRefused as exc:
            raise _Refused(400, str(exc)) from None

    @hub.get("/api/system")
    async def system_state(request: Request):
        account = await account_of(request, change=False)
        state = await system() if system else {}
        if warm is not None and state.get("ollama"):  # the model is gone (Ollama restarted): load it again, after a while
            state["model_state"] = warm.nudge(state.get("models"), wait=WARM_WAIT)
        state["engine"] = await engine.alive()
        state["listen"] = (await listener.ready()) if listener is not None else None
        state["internet"] = internet
        state["browser"] = browser
        # whether the owner turned remote access on, and the page's address for his other devices
        state["remote"] = {"on": remote_at is not None, "address": f"{remote_at}{prefix}/" if remote_at else None}
        state["team"] = team
        if tasks is not None:
            state["tasks"] = tasks_on  # whether KOMET runs tasks at their times on this computer (komet-hub.sh tasks on)
            if account.is_admin:  # numbers only: nobody's tasks are the administrator's to read
                state["tasks_counts"] = await asyncio.to_thread(tasks.counts)
        if last_backup is not None:  # when the last backup was made and whether it is encrypted (komet/hub/backups.py)
            state["backup"] = await asyncio.to_thread(last_backup)
        if version is not None:  # the commit that was started, as the computer's own script noted it
            state["version"] = await asyncio.to_thread(version)
        if health is not None:  # the room on the disk: the page warns of little (komet/hub/health.py)
            state["disk"] = await asyncio.to_thread(disk, health.folder)
        return _json(200, state)

    health_routes(hub, health, engine, account_of=account_of)
    advanced_routes(hub, advanced, account_of=account_of, body_of=body_of, refuse=_Refused)
    model_routes(hub, models, account_of=account_of, body_of=body_of, remote=is_remote, refuse=_Refused,
                 changing=lambda: switches is not None and under_change(switches.state()))
    tool_routes(hub, tools, account_of=account_of, body_of=body_of, remote=is_remote, refuse=_Refused)
    support_routes(hub, health, engine, account_of=account_of, version=version, computer=computer,
                   model=models.base if models else model, context=context,
                   parts={"internet": internet, "browser": browser, "specialists": team, "tasks": tasks_on,
                          "remote access": remote is not None})
    release_routes(hub, switches, account_of=account_of, body_of=body_of, remote=is_remote, refuse=_Refused,
                   fetching=lambda: models is not None and models.fetching())
    removal_routes(hub, switches, accounts, account_of=account_of, body_of=body_of, remote=is_remote, refuse=_Refused)

    def under_change(state: dict) -> bool:
        return state["waiting"] or bool(state["last"] and state["last"]["state"] == "working")

    @hub.get("/api/switches")
    async def read_switches(request: Request):
        """What the install's switches say, whether this account may turn them here, and what became of the last change.
        The page asks again and again while a change is made, so it does not count as the person using their sign-in."""
        account = await account_of(request, change=False, quiet=True)
        state = await asyncio.to_thread(switches.state) if switches is not None else {"here": False, "last": None, "waiting": False}
        values = {"internet": internet, "browser": browser, "team": team, "tasks": tasks_on}
        may = account.is_admin and not is_remote(request.scope)
        if state["last"] and state["last"]["word"] not in (*SWITCHES, "model"):  # "Delete everything" has its own part (komet/hub/removal.py)
            state = {**state, "last": None}
        return _json(200, {"values": {key: "on" if value else "off" for key, value in values.items()}
                           | {"context": f"{context // 1024}k", "loaded": loaded},
                           "choices": {key: list(value) for key, value in SWITCHES.items()}, "wider": [f"{word} {value}" for word, value in WIDER],
                           "on": switches is not None, "may": may, **(state if account.is_admin else {**state, "last": None})})

    @hub.post("/api/switches")
    async def change_switch(request: Request):
        """Ask the computer for one change (scripts/hub/komet_switch.py makes it). An administrator, at this computer;
        what lets the agent reach more also takes the password, counted like a sign-in, and is asked about again on the
        computer's desktop by the other side. 202: asked, not done."""
        account = await account_of(request, change=True)
        if is_remote(request.scope):
            raise _Refused(403, "KOMET's switches are changed at the computer KOMET runs on.")
        if not account.is_admin:
            raise _Refused(403, "KOMET's switches are the administrator's.")
        if switches is None:
            raise _Refused(404, "Changing them here is not turned on (komet-hub.sh switches on).")
        data = await body_of(request)
        word, value, halt = data.get("word"), data.get("value"), data.get("stop", False)
        if word == "model" and models is not None and isinstance(halt, bool):  # not from a list written here: from what is on this computer
            try:
                value = await models.may_use(value)
            except ModelRefused as exc:
                raise _Refused(409, str(exc)) from None
        elif not isinstance(word, str) or word not in SWITCHES or value not in SWITCHES[word] or not isinstance(halt, bool):
            raise _Refused(400, "There is no such switch.")
        if models is not None and models.fetching():  # every change starts parts of KOMET again, and the download would end with them
            raise _Refused(409, "A model is being fetched. Wait until it is here, or cancel it, and then make this change.")
        state = await asyncio.to_thread(switches.state)
        if not state["here"]:
            raise _Refused(503, "The service that makes the change is not running on this computer.")
        if state["last"] and state["last"]["state"] == "asking":
            raise _Refused(409, "KOMET is waiting for an answer on the computer's screen. Give it there first.")
        if under_change(state):
            raise _Refused(409, "Another change is being made. Wait until it has ended.")
        if (word, value) in WIDER and await asyncio.to_thread(
                lambda: accounts.sign_in(account.name, data.get("password"), keep=False)) is None:
            raise _Refused(403, "The password was not accepted. Nothing was changed.")
        try:
            return _json(202, {"id": await asyncio.to_thread(lambda: switches.ask(word, value, stop=halt))})
        except OSError:
            raise _Refused(503, "The change could not be asked for. Nothing was changed.") from None

    @hub.get("/api/conversations")
    async def list_conversations(request: Request):
        account = await account_of(request, change=False)
        project = request.query_params.get("project")
        if project and await asyncio.to_thread(conversations.project, account.id, project) is None:  # "" asks for those of no project
            raise _Refused(404, "No such project.")
        return _json(200, {"conversations": await asyncio.to_thread(conversations.list, account.id, 100, project)})

    @hub.get("/api/turns")
    async def turns(request: Request):
        """In which of the account's conversations KOMET is working, and which have ended a turn that was not looked at.
        The page asks this every few seconds, so it is cheap: the hub's own notes, and one request to the engine about
        the conversations noted as working, none when there are none. When the engine does not answer, the notes stand."""
        account = await account_of(request, change=False)
        noted = await asyncio.to_thread(conversations.turns, account.id)
        working = [one for one, (turn, _) in noted.items() if turn == "working"]
        fresh = [one for one in noted if one not in working]
        if working:
            try:
                states = await engine.statuses(working)
            except EngineError:
                states = dict.fromkeys(working, RUNNING[0])
            for one in [one for one in working if states[one] not in RUNNING]:
                if states[one] is not None and under_way(account, one, await crew.rows(one)):
                    continue  # KOMET waits for a specialist: the conversation is still at work
                lost = states[one] is None  # the engine has it no more: there is nothing new to read
                await asyncio.to_thread(conversations.turn_ends, one, noted[one][1], seen=lost)
                working.remove(one)
                if not lost:
                    fresh.append(one)
        return _json(200, {"working": working, "new": fresh})

    @hub.get("/api/search")
    async def find(request: Request):
        """The account's own conversations by title, projects by name, and `said`: conversations by the words of a message
        in them, each with that message and an excerpt (komet/hub/words.py). Read from the hub's own records: the engine
        is not asked. `reading` says that old conversations are still being read, so more may be found in a while."""
        account = await account_of(request, change=False)
        typed = request.query_params.get("q", "")
        found = await asyncio.to_thread(conversations.find, account.id, typed)
        hits, more = await asyncio.to_thread(lambda: words.find(account.id, typed, named=[row["id"] for row in found["conversations"]])) \
            if words is not None else ([], False)
        out = []
        for hit in hits:
            row = await asyncio.to_thread(conversations.owned, account.id, hit["id"])  # whose it is, the hub's table says
            if row is not None:
                by_task = tasks is not None and hit["who"] == "you" and await asyncio.to_thread(tasks.marked, hit["id"], hit["event"])
                out.append({**hit, "title": row["title"], "project": row["project"], **({"task": True} if by_task else {})})
        return _json(200, {**found, "said": out, "said_more": more, "reading": reader is not None and reader.old > 0})

    @hub.put("/api/conversations/{conversation}")
    async def change_conversation(conversation: str, request: Request):
        """Another title, or pinned to the top of the list or let go. Both are the hub's own notes about the conversation:
        the engine is not told, so they can be changed while KOMET works in it."""
        account = await account_of(request, change=True)
        data = await body_of(request)
        title, pinned = data.get("title"), data.get("pinned")
        if (title is None) == (pinned is None) or (pinned is not None and not isinstance(pinned, bool)):
            raise _Refused(400, "Give a title, or say whether it is pinned.")  # one of the two: a refusal then leaves nothing half done
        await owned(account, conversation)
        try:
            if title is not None:
                await asyncio.to_thread(conversations.rename, account.id, conversation, title)
            if pinned is not None:
                await asyncio.to_thread(conversations.pin, account.id, conversation, pinned)
        except ConversationRefused as exc:
            raise _Refused(400, str(exc)) from None
        row = await owned(account, conversation)
        return _json(200, {"id": row["id"], "title": row["title"], "pinned": row["pinned"]})

    @hub.get("/api/projects")
    async def list_projects(request: Request):
        account = await account_of(request, change=False)
        return _json(200, {"projects": await asyncio.to_thread(conversations.projects, account.id)})

    @hub.get("/api/project-starts")
    async def list_starts(request: Request):
        await account_of(request, change=False)
        return _json(200, {"starts": setting.starts()})

    @hub.post("/api/projects")
    async def new_project(request: Request):
        """A new project: with nothing set, from a starting point (`start`), or with the settings of another project of the
        account (`like`). Of that one the settings come along, and nothing of its files, conversations or being archived."""
        account = await account_of(request, change=True)
        data = await body_of(request)
        about = data.get("about")
        try:
            own = setting.begun(data["start"]) if data.get("start") is not None else {}
            if data.get("like") is not None:
                other = await asyncio.to_thread(conversations.project, account.id, data["like"])
                if other is None:
                    raise _Refused(404, "No such project.")
                own = {key: value for key, value in other["settings"].items() if key not in ("pinned", "archived")}
                about = other["about"] if about is None else about
            return _json(201, await asyncio.to_thread(conversations.add_project, account.id, data.get("name"), about, own))
        except ProjectRefused as exc:
            raise _Refused(400, str(exc)) from None

    @hub.get("/api/projects/{project}")
    async def read_project(project: str, request: Request):
        """One project with everything that is set for it. `here`: what this KOMET has at all, since a project can only do
        without; `room`: how much its words take and may take."""
        account = await account_of(request, change=False)
        row = await asyncio.to_thread(conversations.project, account.id, project)
        if row is None:
            raise _Refused(404, "No such project.")
        return _json(200, {"id": row["id"], "name": row["name"], "about": row["about"], "settings": row["settings"],
                           "used": len(setting.words(row)), "room": setting.ROOM, "rules": setting.RULES,
                           "here": {"internet": internet, "browser": browser, "team": team}})

    @hub.put("/api/projects/{project}")
    async def change_project(project: str, request: Request):
        account = await account_of(request, change=True)
        data = await body_of(request)
        try:
            changed = await asyncio.to_thread(lambda: conversations.change_project(
                account.id, project, name=data.get("name"), about=data.get("about"), settings=data.get("settings")))
        except ProjectRefused as exc:
            raise _Refused(400, str(exc)) from None
        if changed is None:
            raise _Refused(404, "No such project.")
        return _json(200, changed)

    @hub.delete("/api/projects/{project}")
    async def remove_project(project: str, request: Request):
        account = await account_of(request, change=True)
        try:
            if not await asyncio.to_thread(conversations.remove_project, account.id, project):
                raise _Refused(404, "No such project.")
        except ProjectRefused as exc:
            raise _Refused(409, str(exc)) from None
        if brain is not None:
            make_way(project)
            await asyncio.to_thread(brain.forget, account.id, project)
        gone = await emptied(f"{workspace}/{account.id}/project-{project}")  # the project's files go with it
        if keeper is not None:
            await asyncio.to_thread(keeper.forget, account.id, project)
        return _json(200, {"removed": True, "files": "removed" if gone else "left"})

    async def told_first(account: Account, project: dict | None, text: str = "") -> dict:
        """What a new conversation is given beside the persona. The order counts, later standing over earlier: what KOMET
        remembers of the person, how they like it (the project's own choices over the account's), and the project's rules last."""
        own = project["settings"] if project else setting.FIRST
        known = await asyncio.to_thread(memory.block, account.id) if memory is not None and own["notes"] else None
        liked = wishes(setting.shape(own, await asyncio.to_thread(settings.get, account.id) if settings is not None else {}))
        last = "\n\n".join(part for part in (known, liked, setting.rules_block(project) if project else "") if part)
        context = {"system_message_suffix": last} if last else {}
        if project:
            context.update(project_context=project_block(project["name"], project["about"], setting.about_block(project)), load_project_skills=True)
            pages = await asyncio.to_thread(brain.block, account.id, project["id"], text) if brain is not None else ""
            if pages:
                context["project_context"] += "\n\n" + pages
        return context

    async def begin(account: Account, text: str, project: dict | None, *, hold: bool = False, title: str | None = None,
                    message: str | None = None, before=None, check: bool = True, picked=None) -> str:
        """Make a conversation for the account and, unless `hold`, send its first message: the one way a conversation
        starts, whether the person wrote the message or a task of theirs is due. `project` is a row of this account's,
        looked up by the caller. `before(conversation)` is called once the conversation has its id and before the
        engine is asked for anything; `message` is the id the first message is sent with. Raises _Unbegun."""
        make_way()
        conversation = await asyncio.to_thread(conversations.create, account.id, title or text, project["id"] if project else None)
        placed[conversation] = project["id"] if project else None
        if before is not None:
            await asyncio.to_thread(before, conversation)
        try:
            context, without = await told_first(account, project, text), setting.taken(project)
            if project:
                await asyncio.to_thread(conversations.give, conversation, project["id"], setting.stamp(project), without)
            mine = agent_of(without)
            if tools is not None:
                rows = tools.offered(browser=browser, without=without)
                have = [row["id"] for row in rows if row["on"]] if picked is None else tools.pick(picked, rows)
                mine = agent_of(without, tuple((row["id"], row["title"]) for row in rows if row["id"] in have and row["id"] != "browser"))
                await asyncio.to_thread(conversations.choose, conversation, have)
                if browser and "browser" not in without and "browser" not in have:  # the engine's own: it is there, and the guard keeps it shut
                    await engine.choose(conversation, have)
            if context:
                mine = {**mine, "agent_context": context}
            if tasks is not None:  # it keeps each account's time zone
                mine = in_zone(mine, (await asyncio.to_thread(tasks.switch, account.id))["zone"])
            if project and brain is not None:
                mine = with_brain(mine, brain_at(account.id, conversation) + "/pages.json")
            await engine.start(conversation, working_dir=folder_of(account, conversation), agent=mine, hooks=hooks(without))
            fitted.add(conversation)
            await asyncio.to_thread(conversations.mark, conversation, "ready")
            if not hold:
                await brain_out(account, conversation)
                message = message or str(uuid.uuid4())
                if check:  # as in `tell`
                    await asyncio.to_thread(conversations.watch_look, conversation, message, look_of(message))
                await engine.send(conversation, text, message)
                await asyncio.to_thread(conversations.turn_begins, conversation)
                follow_turn(account, conversation, begun=True)
        except EngineError as exc:
            if exc.uncertain:  # kept, so that the person can look; never started or sent again by KOMET
                await asyncio.to_thread(conversations.mark, conversation, "uncertain")
                raise _Unbegun(exc, conversation) from None
            row = await asyncio.to_thread(conversations.owned, account.id, conversation)
            if row and row["state"] == "starting":
                await asyncio.to_thread(conversations.remove, conversation)
                raise _Unbegun(exc, None) from None
            raise _Unbegun(exc, conversation) from None
        return conversation

    @hub.post("/api/conversations")
    async def new_conversation(request: Request):
        """`send: false` makes the conversation and waits: files are put in first, then the message is sent."""
        account = await account_of(request, change=True)
        data = await body_of(request)
        text, hold = text_of(data), data.get("send") is False
        project = None
        if data.get("project") is not None:  # a project of this account, looked up here; never a folder the page names
            project = await asyncio.to_thread(conversations.project, account.id, data.get("project"))
            if project is None:
                raise _Refused(404, "No such project.")
            if project["archived"]:
                raise _Refused(409, "That project is archived. Take it out of the archive to start something in it.")
        try:
            picked = data.get("tools")  # the ids turned on in the menu beside the message box; nothing said: the default ones
            if picked is not None and tools is not None:
                tools.pick(picked, tools.offered(browser=browser, without=setting.taken(project)))
            conversation = await begin(account, text, project, hold=hold, picked=picked)
        except ToolRefused as exc:
            raise _Refused(409, str(exc)) from None
        except _Unbegun as exc:
            answer = {"error": str(exc.error), "uncertain": exc.error.uncertain}
            return _json(502, answer | {"id": exc.conversation} if exc.conversation else answer)
        return _json(201, {"id": conversation})

    @hub.post("/api/conversations/{conversation}/messages")
    async def send_message(conversation: str, request: Request):
        account = await account_of(request, change=True)
        row = await owned(account, conversation)
        text = text_of(await body_of(request))
        if row["state"] == "starting":
            raise _Refused(409, "That conversation did not start.")
        held = events_of(account, conversation)
        names = list(held.added)  # the files the person put in since their last message: the agent is told their names
        await tell(account, conversation, text if not names else f"{text}\n\n[Files added to your folder: {', '.join(names)}]")
        held.added = [name for name in held.added if name not in names]
        return _json(202, {"sent": True})

    async def settled(account: Account, conversation: str, held: _Events, doing: str) -> None:
        """Refused (409) while a turn runs in the conversation, or a specialist's work, or either is about to begin."""
        await held.refresh(engine, conversation)
        if await engine.status(conversation) in RUNNING or under_way(account, conversation, await crew.rows(conversation)):
            raise _Refused(409, f"KOMET is working in that conversation. Wait until it is done, or press Stop, and {doing} then.")

    @hub.post("/api/conversations/{conversation}/fork")
    async def fork_chat(conversation: str, request: Request):
        """Fork chat (komet/hub/forks.py): the conversation copied, all of it, up to and with the answer `event`, or up to
        before the person's message `before`, which the page then sends once more there, as it was or changed. The
        original is only read, and stands still meanwhile: a message into it waits for its lock."""
        account = await account_of(request, change=True)
        row = await owned(account, conversation)
        data = await body_of(request)
        event, before = data.get("event"), data.get("before")
        if event is not None and before is not None:
            raise _Refused(400, "A fork is cut at one place.")
        if row["state"] != "ready":
            raise _Refused(409, "That conversation did not start, so there is nothing to copy.")
        held = events_of(account, conversation)
        async with gate_of(conversation):
            await settled(account, conversation, held, "fork it")
            if not held.items:
                raise _Refused(409, "Nothing has been said in that conversation yet.")
            if event is not None and (not isinstance(event, str) or event not in held.answers):
                raise _Refused(404, "A conversation is forked at one of KOMET's answers, and that is none of this one's.")
            cut = held.answers[event] if event else None
            until = next((item.get("at") for item in held.items if event and item.get("event") == event), None)
            if before is not None:  # a message a task sent is the task's to send again
                if not any(item["kind"] == "user" and item.get("event") == before and not item.get("task") for item in held.items):
                    raise _Refused(404, "That is no message you wrote in this conversation.")
                if before not in held.prior:
                    raise _Refused(409, "KOMET cannot go back to before that message.")
                cut, until = held.prior[before]
            extra, folder, project = dict(held.extra), folder_of(account, conversation), row["project"]
            if project and (await asyncio.to_thread(conversations.project, account.id, project) or {"archived": False})["archived"]:
                raise _Refused(409, "Its project is archived. Take it out of the archive to fork a conversation in it.")
            fresh = await asyncio.to_thread(conversations.create, account.id, fork_title(row["title"], TITLE), project)
            placed[fresh] = project
            await asyncio.to_thread(conversations.add_fork, fresh, conversation, row["title"], cut)
            whole = False
            given = await asyncio.to_thread(conversations.given, conversation)
            without = given["without"] if given else ()  # what the original began without, the fork is without too
            choice = await asyncio.to_thread(conversations.chosen, conversation)
            try:
                if choice:  # the fork has the tools its original has now
                    await asyncio.to_thread(conversations.choose, fresh, choice["tools"], tell=choice["tell"])
                    await engine.choose(fresh, choice["tools"])
                made = await engine.fork(conversation, fresh, folder=folder, working_dir=folder_of(account, fresh), hooks=hooks(without),
                                         files=None if project else folder_of(account, fresh),
                                         agent=lambda theirs: with_model(theirs, agent_of(without)), event=cut)
                if given:  # told the same of the project; cut at an answer, that may have come later: it is told once more
                    await asyncio.to_thread(conversations.give, fresh, given["project"], "" if cut else given["stamp"], given["without"])
                if life is not None and not project:
                    await asyncio.to_thread(life.copied, conversation, fresh)
                await asyncio.to_thread(conversations.cuts_too, conversation, fresh, set(made["seen"]))
                await asyncio.to_thread(conversations.looks_too, conversation, fresh, set(made["seen"]))
                await asyncio.to_thread(conversations.fork_whole, fresh, made["last"], told_of(extra, made["seen"]))
                await asyncio.to_thread(conversations.move_news_too, conversation, fresh)
                whole = True
                if brain is not None and project:  # what was learned from the original is not learned again from its copy
                    await asyncio.to_thread(brain.copied, conversation, fresh, when(until or "") if cut else None)
            except EngineError as exc:
                log.warning("a conversation could not be forked: %s", exc)
                raise _Refused(502, "The fork could not be made. The conversation itself is as it was.") from None
            finally:
                if not whole:
                    placed.pop(fresh, None)
                    if life is not None:
                        await asyncio.to_thread(life.forget, fresh)
                    await asyncio.to_thread(conversations.remove, fresh)
        if reader is not None:
            reader.wanted(fresh)
        if keeper is not None and not project:
            keeper.later(account.id, copies_of(fresh), folder_of(account, fresh))
        return _json(201, {"id": fresh, "files": "project" if project else "copied", "left": made["left"]})

    async def tools_in(account: Account, conversation, project=None) -> tuple[list[dict], list[str]]:
        """What a conversation can have and has now (komet/hub/tools.py); for none yet, what a new one in `project` begins with."""
        if conversation is None:
            row = await asyncio.to_thread(conversations.project, account.id, project) if project else None
            rows = tools.offered(browser=browser, without=setting.taken(row))
        else:
            await owned(account, conversation)
            given = await asyncio.to_thread(conversations.given, conversation)
            choice = await asyncio.to_thread(conversations.chosen, conversation)  # none: it is from before tools could be chosen in it
            rows = tools.offered(browser=browser, without=given["without"] if given else (), have=choice["tools"] if choice else ("web", "browser"))
        return rows, [row["id"] for row in rows if row["on"]]

    @hub.get("/api/chat-tools")
    async def chat_tools(request: Request, conversation: str | None = None, project: str | None = None):
        account = await account_of(request, change=False, quiet=True)
        if tools is None:
            return _json(200, {"tools": [], "none": True})
        rows, _ = await tools_in(account, conversation, project)
        return _json(200, {"tools": rows, "settings": account.is_admin})

    @hub.post("/api/conversations/{conversation}/tools")
    async def choose_tools(conversation: str, request: Request):
        """{"tools": [ids]}: what the conversation has from its next message on."""
        account = await account_of(request, change=True)
        if tools is None:
            raise _Refused(404, "This KOMET takes no added tools.")
        row = await owned(account, conversation)
        wanted = (await body_of(request)).get("tools")
        if row["state"] != "ready":
            raise _Refused(409, "That conversation did not start.")
        async with gate_of(conversation):
            await settled(account, conversation, events_of(account, conversation), "change its tools")
            rows, had = await tools_in(account, conversation)
            try:
                have = tools.pick(wanted, rows, had)
            except ToolRefused as exc:
                raise _Refused(409, str(exc)) from None
            if have != had:
                if await asyncio.to_thread(conversations.chosen, conversation) is None:
                    config = ((await engine.info(conversation)).get("agent") or {}).get("mcp_config") or {}
                    folder = str(((config.get("web") or {}).get("args") or ["", ""])[1])
                    if "tools" not in config and not folder.endswith("/" + conversation):
                        raise _Refused(409, "This conversation began before its tools could be chosen. Start a new one to choose them.")
                await engine.choose(conversation, have)
                await engine.reload(conversation)
                await asyncio.to_thread(conversations.choose, conversation, have, tell=True)
            return _json(200, {"tools": [{**one, "on": one["id"] in have} for one in rows]})

    @hub.post("/api/conversations/{conversation}/move")
    async def move_chat(conversation: str, request: Request):
        """Into a project of the account (`project`), or out of the one it is in (`project` null): komet/hub/moves.py."""
        account = await account_of(request, change=True)
        await owned(account, conversation)
        data = await body_of(request)
        if "project" not in data or not isinstance(data["project"], str | None):
            raise _Refused(400, "Say which project, or none.")
        goes = data["project"]
        if goes is not None:
            project = await asyncio.to_thread(conversations.project, account.id, goes)
            if project is None:
                raise _Refused(404, "No such project.")
            if project["archived"]:
                raise _Refused(409, "That project is archived. Take it out of the archive to move something into it.")
        async with gate_of(conversation):
            row = await asyncio.to_thread(conversations.owned, account.id, conversation)  # as it is now: another request may have come first
            if row is None:
                raise _Refused(404, "No such conversation.")
            if row["state"] != "ready":
                raise _Refused(409, "That conversation did not start, so it cannot be moved.")
            if row["project"] == goes:
                raise _Refused(409, "It is in that project already." if goes else "It is in no project.")
            held = events_of(account, conversation)
            await settled(account, conversation, held, "move it")
            moving.add(conversation)
            make_way()
            if row["project"]:  # what the Brain of the project it leaves is reading in it now is let go
                make_way(row["project"])
            try:
                made = await mover.move(account.id, conversation, row["title"], row["project"], goes)
            except EngineError as exc:
                log.warning("a conversation could not be moved: %s", exc)
                if await asyncio.to_thread(conversations.move, conversation) is not None:  # not put back yet: the engine is away
                    cut.add(conversation)
                    mending[conversation] = asyncio.create_task(mend(conversation))
                    raise _Refused(502, "The conversation could not be moved, because the agent engine stopped answering. KOMET puts it back "
                                        "where it was, with its files, as soon as the engine answers again.") from None
                raise _Refused(502, "The conversation could not be moved. It is where it was, with its files.") from None
            finally:
                moving.discard(conversation)
            if conversation in await asyncio.to_thread(conversations.half_moves):  # it is there; what the move left is cleared later
                mending[conversation] = asyncio.create_task(mend(conversation))
            cache.pop(conversation, None)  # read again from the engine, in its new folder
            if made["files"]:  # a file put in and not told of yet lies in the folder that came along
                events_of(account, conversation).added = [f"{made['files']}/{name}" for name in held.added]
        if keeper is not None and goes:
            keeper.later(account.id, copies_of(conversation), folder_of(account, conversation))
        return _json(200, {"id": conversation, "project": goes, "files": made["files"]})

    @hub.post("/api/listen")
    async def listen(request: Request):
        """One recording from the page's microphone button; the words go back to the message box. Nothing is kept."""
        await account_of(request, change=True)
        if listener is None:
            raise _Refused(409, "KOMET's speech input is not running.")
        try:
            kind_of(request.headers.get("content-type"))
        except ListenError as exc:
            raise _Refused(exc.status, str(exc)) from None
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > MAX_RECORDING:
            raise _Refused(413, "That recording is too large.")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_RECORDING:
                raise _Refused(413, "That recording is too large.")
        try:
            return _json(200, {"text": await listener.hear(bytes(data), request.headers.get("content-type"))})
        except ListenError as exc:
            raise _Refused(exc.status, str(exc)) from None

    @hub.get("/api/memory")
    async def read_memory(request: Request):
        account = await account_of(request, change=False)
        if memory is None:
            return _json(200, {"give": False, "take": False, "notes": [], "limit": 0})
        now, notes = await asyncio.to_thread(memory.settings, account.id), await asyncio.to_thread(memory.notes, account.id)
        return _json(200, {**now, "notes": notes, "limit": NOTES})

    @hub.post("/api/memory")
    async def add_memory(request: Request):
        account = await account_of(request, change=True)
        data = await body_of(request)
        if memory is None:
            raise _Refused(404, "KOMET's memory is not set up.")
        try:
            return _json(201, await asyncio.to_thread(memory.add, account.id, data.get("text")))
        except MemoryRefused as exc:
            raise _Refused(400, str(exc)) from None

    @hub.put("/api/memory/settings")
    async def set_memory(request: Request):
        account = await account_of(request, change=True)
        data = await body_of(request)
        if memory is None:
            raise _Refused(404, "KOMET's memory is not set up.")
        try:
            return _json(200, await asyncio.to_thread(lambda: memory.set(account.id, give=data.get("give"), take=data.get("take"))))
        except MemoryRefused as exc:
            raise _Refused(400, str(exc)) from None

    @hub.delete("/api/memory")
    async def clear_memory(request: Request):
        account = await account_of(request, change=True)
        return _json(200, {"forgotten": await asyncio.to_thread(memory.clear, account.id) if memory is not None else 0})

    @hub.delete("/api/memory/{note}")
    async def forget_memory(note: str, request: Request):
        account = await account_of(request, change=True)
        if memory is None or not note.isascii() or not note.isdigit() or len(note) > 12 \
                or not await asyncio.to_thread(memory.forget, account.id, int(note)):
            raise _Refused(404, "There is no such note.")
        return _json(200, {"forgotten": 1})

    # Tasks (komet/hub/tasks.py). A task is the signed-in account's own: another account's, like one that does not
    # exist, is "No such task", and the engine is not asked. A task's text is kept and sent as a message; nothing
    # here reads it as a command.
    def task_store() -> TaskStore:
        if tasks is None:
            raise _Refused(404, "This KOMET keeps no tasks.")
        return tasks

    async def task_place(account: Account, data: dict) -> tuple[str, str | None]:
        """Where a task is to run, as the page named it: a project or a conversation of this account, or neither."""
        place, target = data.get("place", "new"), data.get("target")
        if place == "project" and await asyncio.to_thread(conversations.project, account.id, target) is None:
            raise _Refused(404, "No such project.")
        if place == "conversation" and await asyncio.to_thread(conversations.owned, account.id, target) is None:
            raise _Refused(404, "No such conversation.")
        return place, target

    async def task_view(account: Account, task: dict) -> dict:
        """A task as the page and the terminal are given it, with the names of where it runs and where it was made."""
        out = {key: task[key] for key in ("id", "text", "schedule", "when", "zone", "place", "target", "paused", "source", "confirmed", "next", "done")}
        if task["place"] == "project":
            row = await asyncio.to_thread(conversations.project, account.id, task["target"])
            out["where"] = row["name"] if row else None
        elif task["place"] == "conversation":
            row = await asyncio.to_thread(conversations.owned, account.id, task["target"])
            out["where"] = row["title"] if row else None
        if task["source"] == "komet":
            row = await asyncio.to_thread(conversations.owned, account.id, task["made_in"])
            out["made_in"] = {"id": row["id"], "title": row["title"]} if row else None
        last = task["last"]
        out["last"], out["waiting"] = None, bool(last and last["state"] in WAITING)
        if last:
            row = await asyncio.to_thread(conversations.owned, account.id, last["conversation"])
            out["last"] = {key: last[key] for key in ("state", "kind", "due", "at", "late", "passed", "held", "why")} | \
                {"conversation": row["id"] if row else None}
        return out

    @hub.get("/api/tasks")
    async def list_tasks(request: Request):
        """The account's tasks and the two switches: `on` is this KOMET's (komet-hub.sh tasks on), `auto` the account's own."""
        account = await account_of(request, change=False)
        store = task_store()
        mine = await asyncio.to_thread(store.switch, account.id)
        rows = [await task_view(account, task) for task in await asyncio.to_thread(store.list, account.id)]
        return _json(200, {"tasks": rows, "on": tasks_on, "auto": mine["auto"], "zone": mine["zone"], "limit": MAX_TASKS, "now": store.now()})

    @hub.get("/api/tasks/news")
    async def task_news(request: Request):
        """The account's runs that ended after `after` (a `now` this route gave earlier): what the open page asks on a
        timer to show its quiet notice. Nothing is asked of the engine, and asking does not keep a sign-in alive."""
        account = await account_of(request, change=False, quiet=True)
        store = task_store()
        try:
            after = float(request.query_params.get("after", "0"))
        except ValueError:
            raise _Refused(400, "`after` is a time this route gave before.") from None
        if not 0 <= after < 1e11:  # also what is not a number at all (nan, inf)
            raise _Refused(400, "`after` is a time this route gave before.")
        mine = await asyncio.to_thread(store.switch, account.id)
        ended = await asyncio.to_thread(store.news, account.id, after) if after > 0 else []
        return _json(200, {"now": store.now(), "ended": ended, "on": tasks_on, "auto": mine["auto"]})

    @hub.put("/api/tasks/settings")
    async def set_tasks(request: Request):
        """The account's own switch (whether KOMET may run its tasks by itself) and its time zone."""
        account = await account_of(request, change=True)
        data = await body_of(request)
        try:
            mine = await asyncio.to_thread(lambda: task_store().set_switch(account.id, auto=data.get("auto"), zone=data.get("zone")))
        except TaskRefused as exc:
            raise _Refused(400, str(exc)) from None
        runner.poke()
        return _json(200, {"auto": mine["auto"], "zone": mine["zone"], "on": tasks_on})

    def task_schedule(store: TaskStore, data: dict, zone: str):
        """The schedule a request names: `when`, a phrase read here by a fixed grammar, or `schedule`, the form's own fields."""
        return store.read(data.get("when"), zone) if data.get("when") is not None else data.get("schedule")

    @hub.post("/api/tasks")
    async def add_task(request: Request):
        """A task the person makes. `zone`, when given, is the time zone their page or terminal is in; it is kept for the account."""
        account = await account_of(request, change=True)
        store, data = task_store(), await body_of(request)
        place, target = await task_place(account, data)
        try:
            zone = data.get("zone") if data.get("zone") is not None else (await asyncio.to_thread(store.switch, account.id))["zone"]
            task = await asyncio.to_thread(lambda: store.add(account.id, data.get("text"), task_schedule(store, data, zone), zone=zone,
                                                             place=place, target=target))
            if data.get("zone") is not None:  # only once the task is made: a refused request changes nothing
                await asyncio.to_thread(lambda: store.set_switch(account.id, zone=zone))
        except TaskRefused as exc:
            raise _Refused(400, str(exc)) from None
        runner.poke()
        return _json(201, await task_view(account, task))

    @hub.put("/api/tasks/{task}")
    async def change_task(task: str, request: Request):
        """Any of: text, when or schedule, zone, place with target, paused. Taking the pause off is how a task KOMET made is turned on."""
        account = await account_of(request, change=True)
        store, data = task_store(), await body_of(request)
        found = await asyncio.to_thread(store.get, account.id, task)
        if found is None:
            raise _Refused(404, "No such task.")
        place, target = await task_place(account, data) if data.get("place") is not None else (None, None)
        try:
            zone = data.get("zone")
            schedule = task_schedule(store, data, zone if isinstance(zone, str) else found["zone"]) \
                if data.get("when") is not None or data.get("schedule") is not None else None
            changed = await asyncio.to_thread(lambda: store.change(account.id, task, text=data.get("text"), schedule=schedule, zone=zone,
                                                                   place=place, target=target, paused=data.get("paused")))
        except TaskRefused as exc:
            raise _Refused(400, str(exc)) from None
        if changed is None:
            raise _Refused(404, "No such task.")
        runner.poke()
        return _json(200, await task_view(account, changed))

    @hub.delete("/api/tasks/{task}")
    async def remove_task(task: str, request: Request):
        account = await account_of(request, change=True)
        if not await asyncio.to_thread(task_store().remove, account.id, task):
            raise _Refused(404, "No such task.")
        return _json(200, {"removed": True})

    @hub.post("/api/tasks/{task}/run")
    async def run_task_now(task: str, request: Request):
        """Run now: the person's own press, so it needs neither the account's switch nor the task to be unpaused. It
        does need tasks to be on for this KOMET, and it waits its turn like any run."""
        account = await account_of(request, change=True)
        store = task_store()
        if await asyncio.to_thread(store.get, account.id, task) is None:
            raise _Refused(404, "No such task.")
        if not tasks_on:
            raise _Refused(409, "Tasks are switched off on this KOMET, so nothing runs. "
                                "Whoever looks after it turns them on with: komet-hub.sh tasks on")
        if await asyncio.to_thread(store.starts, store.now() - 3600, account.id) >= PER_HOUR:
            raise _Refused(429, f"KOMET starts up to {PER_HOUR} tasks an hour for one account. Try again later.")
        if await asyncio.to_thread(store.run_now, account.id, task) == "busy":
            raise _Refused(409, "That task is already waiting to run, or running.")
        runner.poke()
        return _json(202, {"waiting": True})

    async def run_task(task: dict, message: str, placed_at) -> None:
        """A task's run (komet/hub/tasks.py Runner): the task's text sent for its account as that account's own message
        would be, with the same agent, guard and switches. Everything is looked up again now, for the owning account:
        a project or a conversation that is gone, or not the account's, ends the run and pauses the task."""
        account = await asyncio.to_thread(accounts.by_id, task["account"])
        if account is None:
            raise TaskFailed("Not run: its account is disabled or no longer exists.")
        text = task["text"] + "\n\n" + RUN_LINE
        if task["place"] == "conversation":
            row = await asyncio.to_thread(conversations.owned, account.id, task["target"])
            if row is None:
                raise TaskFailed("Its conversation no longer exists. Choose where the task runs, then turn it on again.", pause=True)
            if row["state"] != "ready":  # one that did not start, or of which the hub does not know whether it did: the person's to look at
                raise TaskFailed("Its conversation did not start properly. Choose where the task runs, then turn it on again.", pause=True)
            placed[row["id"]] = row["project"]
            held = events_of(account, row["id"])
            names = list(held.added)  # as with the person's own message: the files put in since the last one are named
            await asyncio.to_thread(placed_at, row["id"])
            try:
                await tell(account, row["id"], text if not names else f"{text}\n\n[Files added to your folder: {', '.join(names)}]", message=message,
                           check=False)
            except _Refused as exc:  # raised before anything is sent: a specialist came to be at work there since the scheduler looked
                raise TaskFailed("Not run: " + exc.text) from None
            held.added = [name for name in held.added if name not in names]
            return
        project = None
        if task["place"] == "project":
            project = await asyncio.to_thread(conversations.project, account.id, task["target"])
            if project is None:
                raise TaskFailed("Its project no longer exists. Choose where the task runs, then turn it on again.", pause=True)
            if project["archived"]:
                raise TaskFailed("Its project is archived. Take it out of the archive, then turn the task on again.", pause=True)
        try:
            await begin(account, text, project, title=task["text"], message=message, before=placed_at, check=False)
        except _Unbegun as exc:
            raise exc.error from None

    async def turns_under_way() -> int:
        """How many conversations have work under way, whoever's. The engine's own count is not enough: between KOMET's
        turn, a specialist's and the report's (komet/hub/team.py) nothing runs in it for a moment, and a task started
        there would meet the specialist. What the hub follows covers that moment. Just after komet-core's start the
        hand-offs a stopped one left are still being taken up: until that is done, work counts as under way."""
        resuming = getattr(hub.state, "resuming", None)
        followed_now = sum(1 for task in followers.values() if not task.done()) + (resuming is not None and not resuming.done())
        return followed_now or await engine.running()

    async def task_status(conversation: str) -> str:
        """How a task's turn stands. It is over when the hand-offs made in it are, not when KOMET's first turn is."""
        task = followers.get(conversation)
        return "running" if task is not None and not task.done() else await engine.status(conversation)

    # The one scheduler. It is made also while tasks are off: it then starts nothing and only moves due times on, so
    # that turning tasks on never brings back what passed while they were off. komet-core starts it (komet/app.py).
    runner = Runner(tasks, on=tasks_on, begin=run_task, alive=lambda account: accounts.by_id(account) is not None,
                    running=turns_under_way, status=task_status) if tasks is not None else None
    hub.state.tasks = runner

    # How long files stay, and Flush (komet/hub/lifetime.py). What it may touch and when is said here, from the hub's own records.
    async def outside_projects(account: str) -> dict[str, str]:
        rows = await asyncio.to_thread(conversations.list, account, 1_000_000, "")
        return {row["id"]: row["title"] for row in rows if row["state"] == "ready" and row["project"] is None}

    async def at_rest(account: str, conversation: str) -> bool:
        """Nothing at all is under way: no turn, no hand-off or report, nothing a stopped komet-core left to take up."""
        resuming, task = getattr(hub.state, "resuming", None), followers.get(conversation)
        if (resuming is not None and not resuming.done()) or (task is not None and not task.done()):
            return False
        if any(row["state"] in (*helpers.AT_WORK, "asked") for row in await crew.rows(conversation)):
            return False
        try:
            return await engine.status(conversation) not in RUNNING
        except EngineError as exc:
            return exc.missing  # the engine has no such conversation, so nothing runs in it; any other failure: not known, so no

    def deleted(account: str, conversation: str, names: list[str]) -> None:
        unkept(f"{workspace}/{account}/{conversation}")  # the pages of its documents held in memory
        held = cache.get(conversation)
        if held is not None:  # the agent is not told of an added file that is gone
            held.added = [name for name in held.added if name not in names]

    caretaker = None if life is None else Caretaker(life, engine, keeper, workspace, mine=outside_projects, gate=gate_of, rest=at_rest, after=deleted)
    hub.state.files = caretaker  # komet-core starts and stops it (komet/app.py)
    if caretaker is not None:
        lifetime_routes(hub, caretaker, account_of=account_of, body_of=body_of, owned=owned, refuse=_Refused)

    @hub.get("/api/conversations/{conversation}/files")
    async def list_files(conversation: str, request: Request):
        account = await account_of(request, change=False)
        row = await owned(account, conversation)
        whose = (account.id, conversation) if life is not None and not row["project"] else None
        return await listed(folder_of(account, conversation), await place_of(account, conversation, row), whose)

    @hub.get("/api/conversations/{conversation}/files/content")
    async def read_file(conversation: str, request: Request, path: str = "", into: str | None = None):
        """One file of the conversation's folder, always as a download: nothing the agent wrote is shown as a page.

        `into` is there when the person pressed Open or Save: the folder on their computer that KOMET's window is to
        put the file in. It must be the name the hub itself gave with the list of files; any other is refused, so
        the window can take the name from the address of a download that succeeded."""
        account = await account_of(request, change=False)
        row = await owned(account, conversation)
        if into is not None and into != await place_of(account, conversation, row):
            raise _Refused(400, "That is not this conversation's folder.")
        return await download(folder_of(account, conversation), path)

    async def listed(folder: str, place: str, whose: tuple[str, str] | None = None) -> Response:
        """The files of a folder, each with how the page may look at it, and the folder's name on the person's computer.
        `whose` is given for a conversation outside projects: its files may have a time (komet/hub/lifetime.py)."""
        found, more = await engine.files(folder)
        time_left = await asyncio.to_thread(times, life, *whose, found) if whose is not None else {}
        return _json(200, {**time_left, "files": [{**item, "look": looks.kind_of(item["path"])} for item in found], "more": more, "folder": place})

    async def download(folder: str, path: str) -> StreamingResponse:
        """One file of a folder, always as a download."""
        try:
            source = await engine.open_file(folder, path)
        except EngineError as exc:
            if exc.missing:
                raise _Refused(404, "There is no such file.") from None
            raise _Refused(400 if "not a file" in str(exc) else 502, str(exc)) from None

        async def body():
            try:
                async for chunk in source.aiter_bytes():
                    yield chunk
            finally:
                await source.aclose()

        headers = {**HEADERS, "content-disposition": "attachment; filename*=utf-8''" + quote(path.rsplit("/", 1)[-1], safe="")}
        if source.headers.get("content-length", "").isdigit() and "content-encoding" not in source.headers:
            headers["content-length"] = source.headers["content-length"]
        return StreamingResponse(body(), media_type="application/octet-stream", headers=headers)

    async def whole_file(folder: str, path: str, limit: int, *, cut: bool = False) -> bytes:
        """A file's bytes up to `limit`. Larger: its first `limit` + 1 bytes when `cut`, else refused."""
        try:
            source = await engine.open_file(folder, path)
        except EngineError as exc:
            if exc.missing:
                raise _Refused(404, "There is no such file.") from None
            raise _Refused(400 if "not a file" in str(exc) else 502, str(exc)) from None
        data = bytearray()
        try:
            async for chunk in source.aiter_bytes():
                data += chunk
                if len(data) > limit:
                    if cut:
                        return bytes(data[:limit + 1])
                    raise _Refused(413, "That file is too large to show. Download it instead.")
        finally:
            await source.aclose()
        return bytes(data)

    @hub.get("/api/conversations/{conversation}/files/view")
    async def view_file(conversation: str, request: Request, path: str = "", page: str = ""):
        """A file to look at in the hub page: a picture as a picture, a text as text, a web page as text, or (`page=1`,
        asked for by the person) rendered in a frame with no origin and no way to load anything; a document as the
        text the engine's reader finds in it (komet/hub/preview.py)."""
        account = await account_of(request, change=False)
        await owned(account, conversation)
        return await looked_at(folder_of(account, conversation), path, page)

    async def looked_at(folder: str, path: str, page: str) -> Response:
        """A file of a folder in the form the page shows it in."""
        look = looks.kind_of(path)
        if look is None:
            raise _Refused(415, "That kind of file is not shown here. Download it instead.")
        if look == "picture":
            data = await whole_file(folder, path, looks.MAX_PICTURE)
            kind = looks.picture_type(path, data[:4096])
            if kind is None:
                raise _Refused(415, "That file is not the picture its name says.")
            return Response(data, media_type=kind, headers={**HEADERS, "content-security-policy": looks.STILL, "content-disposition": "inline"})
        if look == "page" and page == "1":
            data = await whole_file(folder, path, looks.MAX_PAGE)
            return Response(data, media_type="text/html; charset=utf-8", headers={**HEADERS, "content-security-policy": looks.BOXED})
        if look == "document" and looks.ending(path) in looks.WORDED:  # its text is what its pages say: they are laid out for it
            laid = await laid_out(folder, path)
            return _json(200, {"kind": look, "text": laid.text or "", "cut": laid.more})
        if look == "document" and looks.ending(path) != "csv":  # a csv is text already
            try:
                text, cut = looks.document(*await engine.document_text(folder, path))
            except EngineError as exc:
                if exc.missing:
                    raise _Refused(404, "There is no such file.") from None
                raise _Refused(400 if "not a file" in str(exc) else 502, str(exc)) from None
            except ValueError as exc:
                raise _Refused(415, str(exc)) from None
            return _json(200, {"kind": look, "text": text, "cut": cut})
        text, cut = looks.as_text(await whole_file(folder, path, looks.MAX_TEXT, cut=True))
        return _json(200, {"kind": look, "text": text, "cut": cut})

    # A document as it looks: its first pages as pictures. Two addresses, as a page with pictures needs: one that
    # says how many pages there are (and has them laid out, in the engine), one that gives a single page as a PNG.
    # Both go through the same checks as every other look at a file: the account, the conversation or project being
    # that account's, and the path being a real file of that folder (the engine's own check, in document_pages).
    async def laid_out(folder: str, path: str) -> looks.Laid:
        """A document's pages, laid out now or kept from before."""
        key = document_key(path)
        async with laying:  # one document at a time, and the second asker of the same one finds it kept
            kept = sheets.get(folder, key)
            try:
                with told():
                    code, printed, pictures, text = await engine.document_pages(folder, key, kept.stamp if kept else None,
                                                                                looks.ending(key) in looks.WORDED)
                    said = looks.pages(code, printed)
                    if said.get("same"):
                        if kept is None or kept.stamp != said["stamp"]:
                            raise ValueError(looks.UNLAID)
                        return kept
                    if len(pictures) != said["pages"]:
                        raise ValueError(looks.UNLAID)
            except _Refused:
                sheets.drop(folder, key)
                raise
            laid = looks.Laid(said["stamp"], tuple(pictures), said["more"], said.get("count"), text)
            sheets.put(folder, key, laid)
            return laid

    def document_key(path: str) -> str:
        try:
            key = relative(path)
        except EngineError as exc:
            raise _Refused(400, str(exc)) from None
        if looks.kind_of(key) != "document":
            raise _Refused(415, "Only a document is shown as pages.")
        return key

    @contextlib.contextmanager
    def told():
        """What went wrong with a document in the engine, as the page's answer."""
        try:
            yield
        except EngineError as exc:
            if exc.missing:
                raise _Refused(404, "There is no such file.") from None
            raise _Refused(400 if "not a file" in str(exc) else 502, str(exc)) from None
        except ValueError as exc:
            raise _Refused(415, str(exc)) from None

    async def sheets_of(folder: str, path: str) -> Response:
        laid = await laid_out(folder, path)
        count = {} if laid.count is None else {"count": laid.count}  # only when it is known
        return _json(200, {"pages": len(laid.pictures), "more": laid.more, "stamp": laid.stamp, **count})

    async def sheet(folder: str, path: str, number: str, stamp: str) -> Response:
        """One page, as a PNG picture and nothing else. The stamp is the one the list of pages came with: a document
        that changed since is laid out again, and the page then asks for its pages anew."""
        kept = sheets.get(folder, path) if isinstance(path, str) else None
        if kept is None or kept.stamp != stamp:
            kept = await laid_out(folder, path)
        if kept.stamp != stamp:
            raise _Refused(409, "That document has changed. Look at it again.")
        if not number.isascii() or not number.isdigit() or len(number) > 2 or not 1 <= int(number) <= len(kept.pictures):
            raise _Refused(404, "There is no such page.")
        return Response(kept.pictures[int(number) - 1], media_type="image/png",
                        headers={**HEADERS, "content-security-policy": looks.STILL, "content-disposition": "inline"})

    # "Save as PDF": the whole document, laid out as its pages are, as a download. Two addresses again: one that has it
    # made, so that the page can wait for it and say in words why there is none, and one that gives it, once, with the
    # checks and the headers of every other download. In between it is in komet-core's memory, one at a time; one that
    # is gone from there (another was made meanwhile) is made again.
    async def pdf_made(folder: str, path: str) -> tuple[str, int, bytes]:
        key = document_key(path)
        if looks.ending(key) == "pdf":
            raise _Refused(415, "This document is a PDF already.")
        async with laying:
            with told():
                code, printed, data = await engine.document_pdf(folder, key)
                said = looks.saved(code, printed)
                if len(data) != said["bytes"]:
                    raise ValueError(looks.UNLAID)
            pdf.clear()
            pdf[(folder, key)] = made = (said["stamp"], said["pages"], data)
            return made

    async def pdf_ready(folder: str, path: str) -> Response:
        stamp, pages, data = await pdf_made(folder, path)
        return _json(200, {"name": looks.pdf_name(path), "size": len(data), "pages": pages, "stamp": stamp})

    async def pdf_download(folder: str, path: str, stamp: str) -> Response:
        key = document_key(path)
        made = pdf.get((folder, key))
        if made is None or made[0] != stamp:
            made = await pdf_made(folder, path)
        if made[0] != stamp:
            raise _Refused(409, "That document has changed. Save it again.")
        pdf.pop((folder, key), None)
        return Response(made[2], media_type="application/octet-stream",
                        headers={**HEADERS, "content-disposition": "attachment; filename*=utf-8''" + quote(looks.pdf_name(key), safe="")})

    @hub.get("/api/conversations/{conversation}/files/pdf/ready")
    async def make_pdf(conversation: str, request: Request, path: str = ""):
        account = await account_of(request, change=False)
        await owned(account, conversation)
        return await pdf_ready(folder_of(account, conversation), path)

    @hub.get("/api/conversations/{conversation}/files/pdf")
    async def read_pdf(conversation: str, request: Request, path: str = "", stamp: str = "", into: str | None = None):
        """`into` is as for the file itself: the name of the conversation's folder, or the download is refused."""
        account = await account_of(request, change=False)
        row = await owned(account, conversation)
        if into is not None and into != await place_of(account, conversation, row):
            raise _Refused(400, "That is not this conversation's folder.")
        return await pdf_download(folder_of(account, conversation), path, stamp)

    @hub.get("/api/conversations/{conversation}/files/pages")
    async def list_pages(conversation: str, request: Request, path: str = ""):
        account = await account_of(request, change=False)
        await owned(account, conversation)
        return await sheets_of(folder_of(account, conversation), path)

    @hub.get("/api/conversations/{conversation}/files/page")
    async def read_page(conversation: str, request: Request, path: str = "", number: str = "", stamp: str = ""):
        account = await account_of(request, change=False)
        await owned(account, conversation)
        return await sheet(folder_of(account, conversation), path, number, stamp)

    @hub.get("/api/conversations/{conversation}/files/copies")
    async def list_copies(conversation: str, request: Request):
        """The copies of this conversation's files that the hub keeps for itself, newest first."""
        account = await account_of(request, change=False)
        await owned(account, conversation)
        found = await asyncio.to_thread(keeper.copies, account.id, copies_of(conversation)) if keeper is not None else []
        return _json(200, {"copies": [{key: copy[key] for key in ("id", "at", "files", "size")} for copy in found]})

    @hub.post("/api/conversations/{conversation}/files/restore")
    async def restore_files(conversation: str, request: Request):
        """Put a kept copy's files back into the folder. It overwrites files of the same name and deletes nothing."""
        account = await account_of(request, change=True)
        await owned(account, conversation)
        data = await body_of(request)
        if keeper is None:
            raise _Refused(409, "KOMET keeps no copies here.")
        if await engine.status(conversation) in RUNNING or await crew.live(conversation) is not None:
            raise _Refused(409, "KOMET is working in this conversation. Stop it, or wait, then restore.")
        try:
            async with gate_of(conversation):  # not while it is moved to another folder; the folder is asked for inside
                count = await keeper.restore(account.id, copies_of(conversation), folder_of(account, conversation), data.get("copy"))
        except KeepError as exc:
            raise _Refused(404, str(exc)) from None
        return _json(200, {"restored": count})

    @hub.post("/api/conversations/{conversation}/files")
    async def add_file(conversation: str, request: Request, name: str = "", taken: str = "replace"):
        """A file from the person into the conversation's folder. The agent is told its name with the next message:
        the name the file has there, which is another when `taken` is "both" and the name was taken."""
        account = await account_of(request, change=True)
        row = await owned(account, conversation)
        if row["state"] != "ready":
            raise _Refused(409, "That conversation did not start.")
        data = await sent_file(request, name, taken)
        async with gate_of(conversation):  # as for a restore
            name = await put_in(folder_of(account, conversation), name, data, taken)
            held = events_of(account, conversation)
        if name is None:
            return _json(409, TAKEN)
        if name not in held.added and len(held.added) < MAX_PENDING:
            held.added.append(name)
        return _json(201, {"name": name, "size": len(data)})

    @hub.delete("/api/conversations/{conversation}/files")
    async def remove_file(conversation: str, request: Request, path: str = ""):
        """Delete one file of the conversation's folder, for the person. KOMET's kept copies are not touched, so
        Restore still brings it back; a file the agent was to be told of with the next message is no longer named."""
        account = await account_of(request, change=True)
        await owned(account, conversation)
        async with gate_of(conversation):  # not while it is moved to another folder
            await taken_away(folder_of(account, conversation), path)
            if life is not None and not placed.get(conversation):  # an answer that names it says so, as for a file whose time was up
                await asyncio.to_thread(life.went, conversation, [relative(path)], "person")
        held = events_of(account, conversation)
        held.added = [name for name in held.added if name != path]
        return _json(200, {"removed": path})

    async def taken_away(folder: str, path: str) -> None:
        try:
            await engine.remove_file(folder, path)
        except EngineError as exc:
            if exc.missing:
                raise _Refused(404, "There is no such file.") from None
            raise _Refused(400 if "not a file" in str(exc) else 502, str(exc)) from None
        unkept(folder, relative(path))  # a removed document's pages are not kept either

    async def put_in(folder: str, name: str, data: bytes, taken: str) -> str | None:
        """Put a sent file at the top of a folder and say the name it has there. When the name is taken: "replace"
        writes over the file (what happened before there was a choice, and what the komet command does), "both"
        writes it beside as `name (2).ext`, "ask" writes nothing and gives None, so the page can ask the person."""
        if taken != "replace":
            try:
                free = await engine.free_name(folder, name)
            except EngineError as exc:
                raise _Refused(400 if "not a file" in str(exc) or "too many" in str(exc) else 502, str(exc)) from None
            if free != name and taken == "ask":
                return None
            name = free
        await engine.put_file(folder, name, data)
        return name

    async def sent_file(request: Request, name: str, taken: str = "replace") -> bytes:
        """What the person sent as one file: a plain name, sent as it is, up to the limit. Refused before the engine is asked."""
        if taken not in ("replace", "both", "ask"):
            raise _Refused(400, "A file whose name is taken is put in with replace, both or ask.")
        try:
            if "/" in relative(name):
                raise EngineError("That is not a file name.")
        except EngineError:
            raise _Refused(400, "A file needs a plain name.") from None
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/octet-stream":
            raise _Refused(415, "A file is sent as it is.")
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > MAX_UPLOAD:
            raise _Refused(413, f"A file may be up to {MAX_UPLOAD // (1024 * 1024)} MB.")
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_UPLOAD:
                raise _Refused(413, f"A file may be up to {MAX_UPLOAD // (1024 * 1024)} MB.")
        return bytes(data)

    # A project's folder, reached by the project itself: it has files before it has a conversation, and the person
    # puts them there. The folder is always the one the hub makes from the account and a project found in its own
    # records for that account; the page names a project, never a folder.
    async def project_folder(account: Account, project: str) -> tuple[str, str]:
        """The project's folder in the workspace, and its name on the person's computer (as place_of gives it)."""
        row = await asyncio.to_thread(conversations.project, account.id, project)
        if row is None:
            raise _Refused(404, "No such project.")
        return f"{workspace}/{account.id}/project-{project}", folder_name(row["name"], row["id"])

    @hub.get("/api/projects/{project}/files")
    async def list_project_files(project: str, request: Request):
        account = await account_of(request, change=False)
        return await listed(*await project_folder(account, project))

    @hub.get("/api/projects/{project}/files/content")
    async def read_project_file(project: str, request: Request, path: str = "", into: str | None = None):
        """`into` is as for a conversation's file: the name the hub gave with the list, or the download is refused."""
        account = await account_of(request, change=False)
        folder, place = await project_folder(account, project)
        if into is not None and into != place:
            raise _Refused(400, "That is not this project's folder.")
        return await download(folder, path)

    @hub.get("/api/projects/{project}/files/view")
    async def view_project_file(project: str, request: Request, path: str = "", page: str = ""):
        account = await account_of(request, change=False)
        return await looked_at((await project_folder(account, project))[0], path, page)

    @hub.get("/api/projects/{project}/files/pdf/ready")
    async def make_project_pdf(project: str, request: Request, path: str = ""):
        account = await account_of(request, change=False)
        return await pdf_ready((await project_folder(account, project))[0], path)

    @hub.get("/api/projects/{project}/files/pdf")
    async def read_project_pdf(project: str, request: Request, path: str = "", stamp: str = "", into: str | None = None):
        account = await account_of(request, change=False)
        folder, place = await project_folder(account, project)
        if into is not None and into != place:
            raise _Refused(400, "That is not this project's folder.")
        return await pdf_download(folder, path, stamp)

    @hub.get("/api/projects/{project}/files/pages")
    async def list_project_pages(project: str, request: Request, path: str = ""):
        account = await account_of(request, change=False)
        return await sheets_of((await project_folder(account, project))[0], path)

    @hub.get("/api/projects/{project}/files/page")
    async def read_project_page(project: str, request: Request, path: str = "", number: str = "", stamp: str = ""):
        account = await account_of(request, change=False)
        return await sheet((await project_folder(account, project))[0], path, number, stamp)

    @hub.post("/api/projects/{project}/files")
    async def add_project_file(project: str, request: Request, name: str = "", taken: str = "replace"):
        """A file from the person into the project's folder, where every conversation of the project finds it."""
        account = await account_of(request, change=True)
        folder, _ = await project_folder(account, project)
        data = await sent_file(request, name, taken)
        name = await put_in(folder, name, data, taken)
        if name is None:
            return _json(409, TAKEN)
        return _json(201, {"name": name, "size": len(data)})

    @hub.delete("/api/projects/{project}/files")
    async def remove_project_file(project: str, request: Request, path: str = ""):
        """Delete one file of the project's folder, for the person. The project's kept copies are not touched."""
        account = await account_of(request, change=True)
        folder, _ = await project_folder(account, project)
        await taken_away(folder, path)
        return _json(200, {"removed": path})

    @hub.get("/api/conversations/{conversation}/events")
    async def read_events(conversation: str, request: Request, after: int = 0, waiting: int = 0):
        """`waiting`: a message of the person is held back by the client until KOMET is done (the komet command does that):
        it goes before a second look at the work."""
        account = await account_of(request, change=False)
        row = await owned(account, conversation)
        held = events_of(account, conversation)
        if waiting:
            held.waits, held.watched = time.monotonic(), None
        turn, turned = await asyncio.to_thread(conversations.turn, conversation)  # before the engine is asked: see turn_ends
        await held.refresh(engine, conversation)
        status = await engine.status(conversation)
        # A hand-off under way is part of the conversation's work: a specialist at work, its report on its way, or one
        # asked for that the follower is about to start. The page then goes on asking, and shows who is working.
        rows = await crew.rows(conversation)
        live = next((row for row in rows if row["state"] in helpers.AT_WORK), None)
        ahead = under_way(account, conversation, rows)
        if turn is not None and status not in RUNNING and not ahead:  # the person is looking at it: nothing in it is new to them
            await asyncio.to_thread(conversations.turn_ends, conversation, turned, seen=True)
        elif turn != "working" and (status in RUNNING or ahead):  # a turn the hub did not note, as in a store from before turns
            await asyncio.to_thread(conversations.turn_begins, conversation)
        if status in RUNNING or ahead:
            follow_turn(account, conversation)  # also after a restart of komet-core in the middle of a turn
        if status not in RUNNING and (held.busy or held.browsed) and live is None:  # a turn has ended
            await settle(account, conversation, held)
        held.busy = held.busy or status in RUNNING
        if writing is not None and status in RUNNING:
            writing.follow(conversation)  # also after a restart of komet-core in the middle of a turn
        who = live["who"] if live is not None and live["state"] != "reporting" else None
        start = max(0, min(after, len(held.items)))
        fork = await asyncio.to_thread(conversations.fork, conversation)
        forked = {"title": fork["title"], "part": fork["event"] is not None, **({"id": fork["source"]} if fork["there"] else {})} if fork else None
        return _json(200, {"title": row["title"], "project": row["project"], "forked": forked,
                           "status": "running" if ahead and status not in RUNNING else status, "working": status in RUNNING or ahead, "who": who,
                           "checking": held.work.looking and (status in RUNNING or ahead),
                           "check": held.work.made and row["state"] == "ready" and not (status in RUNNING or ahead),  # "Check again" can be offered
                           "context": (held.usage.get(live["child"]) if who else None) or held.context,
                           "items": held.items[start:start + 500], "next": min(len(held.items), start + 500)})

    @hub.get("/api/conversations/{conversation}/export")
    async def export_chat(conversation: str, request: Request):
        """The conversation as a Markdown file to keep: what was said by whom, and a line for each step (komet/hub/export.py)."""
        account = await account_of(request, change=False)
        row = await owned(account, conversation)
        held = events_of(account, conversation)
        await held.refresh(engine, conversation)
        return Response(as_markdown(row["title"], held.items), media_type="text/markdown; charset=utf-8",
                        headers={**HEADERS, "content-disposition": "attachment; filename*=utf-8''" + quote(file_name(row["title"]), safe="")})

    @hub.get("/api/conversations/{conversation}/shots/{event}")
    async def read_shot(conversation: str, event: str, request: Request):
        """The picture the agent took of a page in its browser, by the event that holds it (an item's `shot`). A PNG
        and nothing else: shown as a still picture that can run and load nothing."""
        account = await account_of(request, change=False)
        await owned(account, conversation)
        data = None
        # the conversation itself, then the specialists it handed work to: their pictures are shown in it too
        for holder in [conversation] + [row["child"] for row in await crew.rows(conversation) if row["state"] not in ("asked", "extra")]:
            try:
                data = shot(await engine.event(holder, event))
                break
            except EngineError as exc:
                if not exc.missing:
                    raise _Refused(502, str(exc)) from None
        if data is None or len(data) > looks.MAX_PICTURE * 4 // 3 + 4:
            raise _Refused(404, "There is no such picture.")
        try:
            picture = base64.b64decode(data, validate=True)
        except ValueError:
            raise _Refused(404, "There is no such picture.") from None
        if not picture.startswith(b"\x89PNG\r\n\x1a\n"):
            raise _Refused(415, "That is not a picture KOMET shows.")
        return Response(picture, media_type="image/png", headers={**HEADERS, "content-security-policy": looks.STILL, "content-disposition": "inline"})

    @hub.get("/api/conversations/{conversation}/browser")
    async def browser_feed(conversation: str, request: Request):
        """What the conversation's browser shows, as it changes, for as long as the page looks at the Browser tab
        (komet/hub/feed.py says how a record is made up). A page that stands still sends nothing but a word now and
        then. Who is asking is looked up again while the feed runs: it ends with the sign-in or the conversation."""
        account = await account_of(request, change=False, quiet=True)
        await owned(account, conversation)
        if not browser:
            raise _Refused(404, "KOMET's browser is switched off.")
        if not feeds.take(conversation):
            raise _Refused(429, "This browser is already being watched in as many places as KOMET allows.")
        checked = time.monotonic()

        async def allowed() -> bool:
            nonlocal checked
            if await request.is_disconnected():
                return False
            if time.monotonic() - checked >= FEED_CHECK:
                try:
                    if (await account_of(request, change=False, quiet=True)).id != account.id:
                        return False
                    await owned(account, conversation)
                except _Refused:
                    return False
                checked = time.monotonic()
            return True

        pictures = newest(engine.browser_feed(folder_of(account, conversation)), allowed)
        return _Feed(pictures, lambda: feeds.give_back(conversation), media_type="application/octet-stream", headers=HEADERS)

    @hub.get("/api/conversations/{conversation}/writing")
    async def read_writing(conversation: str, request: Request):
        """What KOMET has written so far of the step it is on: asked often by the page while KOMET works, so it is cheap
        (nothing is asked of the engine). `writing` is null when there is nothing yet or the hub does not listen."""
        account = await account_of(request, change=False)
        await owned(account, conversation)
        held = cache.get(conversation)
        child, who = (held.at_work if held is not None else None) or (None, None)  # a specialist's words while it is the one at work
        now = writing.now(child or conversation) if writing is not None else None  # never KOMET's own old words under a specialist's name
        if now is not None:
            folder = folder_of(account, conversation)
            now = {key: said(value, folder, unfinished=True) for key, value in now.items()}
        return _json(200, {"writing": now, **({"who": who} if child else {})})  # `who` only while a specialist is the one writing

    @hub.post("/api/conversations/{conversation}/stop")
    async def stop(conversation: str, request: Request):
        account = await account_of(request, change=True)
        await owned(account, conversation)
        # First of all: a hand-off the hub has not read yet must not be started after this (the follower asks `halted`).
        held = events_of(account, conversation)
        held.halted = True
        async with held.halting:
            held.halted = True  # also for a message that was on its way when Stop was pressed
            await asyncio.to_thread(conversations.drop_look, conversation)  # kept on disk: also not after a restart
            handed = await crew.stop(conversation)  # a specialist at work is stopped too, and nothing of it is passed on
            try:
                await halt(conversation, held)
            finally:
                if handed:
                    follow_turn(account, conversation)  # sees the specialist's end and says so in the conversation
        return _json(202, {"stopping": True})

    @hub.post("/api/conversations/{conversation}/check")
    async def check_again(conversation: str, request: Request):
        """The person asks KOMET to look at what it made for their last message once more (komet/hub/second.py)."""
        account = await account_of(request, change=True)
        row = await owned(account, conversation)
        if row["state"] != "ready":
            raise _Refused(409, "That conversation did not start.")
        held = events_of(account, conversation)
        async with gate_of(conversation), held.halting:
            await settled(account, conversation, held, "ask for a check")
            if not held.work.made:
                raise _Refused(409, "KOMET made no files for your last message, so there is nothing to check.")
            await brain_out(account, conversation)
            await second.by_hand(conversation, held)
            held.sent += 1
        follow_turn(account, conversation, begun=True)
        return _json(202, {"checking": True})

    @hub.delete("/api/conversations/{conversation}")
    async def remove(conversation: str, request: Request):
        """A conversation KOMET is working in is deleted only when the request says so (`working=stop`): the engine ends
        the work as it deletes. Without the word the answer is 409 with `working`, and the page asks the person."""
        account = await account_of(request, change=True)
        await owned(account, conversation)
        if request.query_params.get("working") != "stop":
            # KOMET's own turn may be over: a specialist at work, or one that is about to be started, is KOMET at work.
            at_work = any(row["state"] in (*helpers.AT_WORK, "asked") for row in await crew.rows(conversation))
            if not at_work:
                try:
                    at_work = await engine.status(conversation) in RUNNING
                except EngineError as exc:
                    if not exc.missing:
                        raise  # (missing: the engine never had it or has lost it, so nothing is at work there)
            if at_work:
                return _json(409, {"error": "KOMET is working in that conversation. Stop it first.", "working": True})
        # Under the conversation's lock, from the first specialist to the hub's own row: a start or a report on its way
        # is waited for, so its conversation is there to be deleted, and nothing is started in between.
        async with gate_of(conversation):
            task = followers.pop(conversation, None)
            if task is not None:
                task.cancel()
            await crew.forget(conversation)  # the specialists' conversations go first: the engine does not remove them with it
            try:
                await engine.delete(conversation)
            except EngineError as exc:
                if not exc.missing:  # the engine never had it or has lost it: the hub's own row still goes
                    raise
            folder = folder_of(account, conversation)
            if tools is not None and await asyncio.to_thread(conversations.chosen, conversation):
                await engine.unchoose(conversation)
            await asyncio.to_thread(conversations.remove, conversation)
            if tasks is not None:  # which of its messages were a task's: gone with it
                await asyncio.to_thread(tasks.forget_conversation, conversation)
            if brain is not None:  # what was learned from it alone is offered for deletion in the project's Brain
                make_way(placed.get(conversation) or "")
                await brain_in(account, conversation)
                await asyncio.to_thread(brain.gone, conversation)
            if words is not None:  # and what was said in it can no longer be found
                await asyncio.to_thread(words.forget, conversation)
        cache.pop(conversation, None)
        if placed.pop(conversation, None):  # a project's files and kept copies stay with the project
            if keeper is not None:  # copies from before it was moved into the project were its own
                await asyncio.to_thread(keeper.forget, account.id, conversation)
            return _json(200, {"removed": True, "files": "project"})
        gone = await emptied(folder)  # a conversation of its own: its files go with it
        if keeper is not None:
            await asyncio.to_thread(keeper.forget, account.id, conversation)
        if life is not None:
            await asyncio.to_thread(life.forget, conversation)
        return _json(200, {"removed": True, "files": "removed" if gone else "left"})

    # The Brain (komet/hub/brain.py), and the one that learns for it when nobody uses KOMET (komet/hub/learn.py). komet-core
    # starts it (komet/app.py); a hub without it keeps the pages the person writes and learns none.
    learner = Learner(brain, conversations, words, learns, turns_under_way) if None not in (brain, words, learns) else None
    hub.state.learner = learner

    def make_way(project: str | None = None) -> None:
        if learner is not None:
            learner.make_way(project)

    async def tools_for_new(account: Account, project) -> list[dict]:
        return (await tools_in(account, None, project))[0] if tools is not None else []

    kontext_routes(hub, learns, tools_for_new, account_of=account_of, body_of=body_of, refuse=_Refused, make_way=make_way)
    if brain is not None:
        add_brain(hub, store=brain, conversations=conversations, words=words, learner=learner, account_of=account_of, body_of=body_of,
                  refuse=_Refused, answer=_json)
    return hub
