"""Move to project, and Take out of the project: a conversation goes on in another folder and stays the same conversation.

The engine has no way to change a conversation's folder. A copy under a new id would lose what hangs on the old one (its
place in the list, its pin, its tasks, the specialists' reports, links from Search), so the id is kept, and the engine is
made to let go of the conversation and take it up again in the new folder. That has a moment in which the engine does not
have it, so the order is:

  1 "ready"    the engine makes a passing copy, whole; the new history and the copied files are laid down beside
               everything that is there (services/komet-engine/copychat.py --ready). Whatever fails here changed nothing.
  2 "placing"  the engine lets go of the conversation, the two get their names, the engine takes it up in the new folder,
               and every event that was there before must be there again. Whatever fails here is put back from the passing copy.
  3 "moved"    the hub's own row says where it belongs. Only now do the passing copy and the old folder go.
  4 "tell"     KOMET is told with the person's next message where it works now and where its files are.

The stage is written down before each step, so a komet-core that was stopped in the middle finishes or puts back when it
starts, and one that lost the engine does so as soon as it answers again (`take_up`). Nothing waits on a guess: which folder
the engine has it in is asked, not remembered.

What goes along: into a project, a copy of the conversation's files in a folder of its own there, with nothing written over.
Out of a project (or from one to another) no file goes along: a project's files belong to all its conversations. The
tools the conversation began with (internet, browser, specialists) stay as they were in either case."""
from __future__ import annotations

import asyncio
import logging
import re
import uuid

from .engine import EngineError
from .forks import COPIED, COPIED_WAS
from .place import folder_name

_TOOLS = re.compile(r"\[KOMET: the person changed your tools for this conversation\.[^\]\n]*\]")

log = logging.getLogger(__name__)
TRIES, APART = 3, 2.0  # putting back is tried again a little later, for an engine that is just starting
INTO = "[KOMET: this conversation was moved into a project. You now work in the project's folder, which its other conversations share"
LOOK = " Look before you rely on what was said about the folder.]"
FILES = "; the files of this conversation are in its folder \"{}\"."
OUT = "[KOMET: this conversation was taken out of its project. You now work in a new folder of its own, which is empty: the files named " \
      "above stayed in the project and cannot be reached from here. What the project asked for no longer holds.]"


def folder_for(title: str, conversation: str) -> str:
    """The name of the conversation's folder in the project's, as a person would look for it: its title."""
    return folder_name(title, conversation).rsplit(" (", 1)[0].replace("'", "").replace("&", "and").strip() or "Conversation"


_INTO = re.compile(re.escape(INTO) + r"(?:\.|" + re.escape(FILES).replace(re.escape("{}"), r'[^"\n]*') + ")" + re.escape(LOOK))


def lifted(text: str) -> tuple[str, list[str]]:
    """A message as the person wrote it, and what KOMET was told with it about its folder, each as a note for the page."""
    notes = []
    for line, note in ((_TOOLS, "KOMET was told which tools it has now."),
                       (_INTO, "KOMET was told that it works in the project's folder now."),
                       (OUT, "KOMET was told that it works in a folder of its own now."),
                       (COPIED, "KOMET was told that the files may be newer than what was said so far."),
                       (COPIED_WAS, "KOMET was told that the files may be newer than what was said so far.")):
        left = line.sub("", text, count=1) if isinstance(line, re.Pattern) else text.replace(line, "", 1)
        if left != text:
            text, notes = left.rstrip(), [*notes, note]
    return text, notes


def told_of_move(row: dict | None) -> str:
    """What KOMET is to be told with the next message; empty when there is nothing."""
    if row is None or row["stage"] != "tell":
        return ""
    if not row["goes"]:
        return OUT
    return INTO + (FILES.format(row["files"]) if row["files"] else ".") + LOOK


class Mover:
    """`folder_at(account, conversation, project)` where a conversation works; `agent(theirs)` its agent with the model as
    the hub reaches it now; `hooks(conversation)` its guard; `emptied(folder)` removes a folder of the hub's;
    `arrived(conversation, row)` what else the hub keeps by the place of a conversation (it can be asked twice)."""

    def __init__(self, conversations, engine, *, folder_at, agent, hooks, emptied, arrived):
        self.store, self.engine, self._folder_at, self._agent, self._hooks = conversations, engine, folder_at, agent, hooks
        self._emptied, self._arrived = emptied, arrived

    @staticmethod
    def passing(conversation: str) -> str:
        return str(uuid.uuid5(uuid.UUID(conversation), "komet-moving-copy"))

    async def move(self, account: str, conversation: str, title: str, was: str | None, goes: str | None) -> dict:
        """Carries it out, or raises EngineError with everything as it was. The caller holds the conversation's lock
        and has seen that nothing is under way in it. Returns {"files": the folder's name in the project or None}."""
        await self.take_up(conversation)  # what an earlier move left to be cleared
        old, new = self._folder_at(account, conversation, was), self._folder_at(account, conversation, goes)
        wanted = [f"{new}/{folder_for(title, conversation)}"] if goes and not was else []
        passing, before = self.passing(conversation), await self._ids(conversation)
        await asyncio.to_thread(self.store.move_begins, conversation, account, was, goes)
        try:
            await self._drop(passing)  # one that came late, after an earlier try had given up on it
            await self.engine.copy(conversation, passing)
            if await self._ids(passing) != before:
                raise EngineError("The copy came out short.")
            said = await self.engine.copier("--ready", passing, conversation, old, new, *wanted)
            name = said["files"].rsplit("/", 1)[-1] if isinstance(said.get("files"), str) else ""
            await asyncio.to_thread(self.store.move_stage, conversation, "placing", name)
            theirs = await self._agent_of(passing)
            await self.engine.delete(conversation)
            await self.engine.copier("--place", conversation)
            await self._start(conversation, new, theirs)
            if not await asyncio.to_thread(self.store.moved, conversation, account, goes):
                raise EngineError("The project is not there any more.")
        except BaseException:
            await self._back(conversation)
            raise
        await self._finish(conversation)
        return {"files": name or None}

    async def _ids(self, conversation: str) -> list[str]:
        return [one["id"] for one in await self.engine.events(conversation) if isinstance(one.get("id"), str)]

    async def _agent_of(self, passing: str) -> dict:
        theirs = self._agent((await self.engine.info(passing)).get("agent"))
        if theirs is None:
            raise EngineError("The agent engine gave a copy that could not be read.")
        return theirs

    async def _start(self, conversation: str, folder: str, agent: dict) -> None:
        """The engine takes up the history that lies there; all that the passing copy holds must be in it."""
        await self.engine.start(conversation, working_dir=folder, agent=agent, hooks=self._hooks(conversation))
        if not set(await self._ids(self.passing(conversation))) <= set(await self._ids(conversation)):
            raise EngineError("The conversation did not come out whole.")

    async def _back(self, conversation: str) -> bool:
        """Everything as it was before the move. False when the engine does not answer: the hub asks for `take_up` until it does."""
        for attempt in range(TRIES):
            if attempt:
                await asyncio.sleep(APART)
            try:
                await self._put_back(await asyncio.to_thread(self.store.move, conversation), conversation)
                return True
            except EngineError as exc:
                log.warning("a conversation that was being moved could not be put back yet: %s", exc)
        return False

    async def _put_back(self, row: dict, conversation: str) -> None:
        old, passing = self._folder_at(row["account"], conversation, row["was"]), self.passing(conversation)
        try:
            info = await self.engine.info(conversation)
        except EngineError as exc:
            if not exc.missing:
                raise
            info = None
        workspace = info.get("workspace") if info else None
        there = isinstance(workspace, dict) and workspace.get("working_dir") == old
        if row["stage"] == "placing" and not there:
            theirs = await self._agent_of(passing)  # first of all: without the passing copy nothing is taken away
            if info is not None:
                await self.engine.delete(conversation)
            await self.engine.copier("--back", conversation, passing)
            await self.engine.copier(passing, conversation, old, old)
            await self._start(conversation, old, theirs)
        else:
            await self.engine.copier("--clear", conversation)
        await self._drop(passing)
        await asyncio.to_thread(self.store.move_over, conversation)

    async def _drop(self, passing: str) -> None:
        try:
            await self.engine.delete(passing)
        except EngineError as exc:
            if not exc.missing:
                raise

    async def _finish(self, conversation: str) -> bool:
        """The move is done and proven: the passing copy goes, and the old folder when it was the conversation's own."""
        row = await asyncio.to_thread(self.store.move, conversation)
        await self._arrived(conversation, row)
        try:
            await self._drop(self.passing(conversation))
            await self.engine.copier("--done", conversation)
        except EngineError:
            log.warning("what a move of a conversation left in the engine is removed later")
            return False  # the row stays at "moved", so `take_up` comes here again
        if row["goes"] and not row["was"]:
            await self._emptied(self._folder_at(row["account"], conversation, None))
        await asyncio.to_thread(self.store.move_stage, conversation, "tell", row["files"])
        return True

    async def take_up(self, conversation: str) -> None:
        """A move that was cut off is finished when it was proven, and put back when not. Raises when it cannot be yet."""
        row = await asyncio.to_thread(self.store.move, conversation)
        if row is None or row["stage"] == "tell":
            return
        if not await (self._finish if row["stage"] == "moved" else self._back)(conversation):
            raise EngineError("An earlier move of that conversation is not cleared up yet.")
