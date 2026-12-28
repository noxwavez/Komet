"""Stop: the model is let go at once, and what it had written stays.

The engine has two ways to stop. `pause` waits for the step in the making to end, so the model goes on writing for as
long as that takes. `interrupt` hangs up on the model and ends a running command at once, and gives every step that was
left without an answer one, so the next request to the model is a valid one. Stop interrupts; it pauses only when the
engine cannot do that.

The engine keeps an answer only when it is complete, so a half-written one would be gone from the page the moment the
person presses Stop. The hub heard it as it was written (komet/hub/live.py) and keeps it here, by the engine's own mark
of the stop: the page, a fork, the exported file and Search show it at that place. The engine takes no words of KOMET's
from outside, so the model is told of them with the person's next message."""
from __future__ import annotations

import asyncio
import logging
import re

from .engine import EngineError

log = logging.getLogger(__name__)
HEARD = 2.0  # seconds the listener is given to hear that the engine has stopped
LOOKS, APART = 20, 0.1  # how often the engine's mark of the stop is looked for
LAST = 4000  # characters of an unfinished answer the model is given back: its end, where it would go on
WAIT = 6.0  # seconds a message waits for a specialist that is just being stopped
STOPPED = "Stopped here."
UNFINISHED = "Stopped here. The answer above is not finished."

_HEAD = "[KOMET: the person pressed Stop while you were writing. They can read what you had written, which ends unfinished:\n"
_TAIL = "\n(end of the unfinished answer) Go on from it only if the person asks for that.]"
_TOLD = re.compile(re.escape(_HEAD) + ".*" + re.escape(_TAIL), re.DOTALL)
TOLD_NOTE = "KOMET was told what it had written before it was stopped."


def told_of_cuts(texts: list[str]) -> str:
    """What KOMET is to be told with the person's next message; empty when nothing was cut off."""
    parts = [text if len(text) <= LAST else "[...] " + text[-LAST:] for text in texts]
    return _HEAD + "\n\n".join(parts) + _TAIL if parts else ""


def lifted_cut(text: str) -> tuple[str, list[str]]:
    """A message without what KOMET was told with it about an answer that was cut off, and the note for the page."""
    left = _TOLD.sub("", text, count=1)
    return (left.rstrip(), [TOLD_NOTE]) if left != text else (text, [])


_HANDOFF = re.compile(r"\[KOMET: the hand-off to the [^\n]*\. Do not wait for a report\.\]")  # as `untold_line` of komet/hub/team.py says it


def lifted_handoff(text: str) -> tuple[str, list[str]]:
    """The same for the line about a hand-off that was stopped or never began: the page has said so in its place."""
    left = _HANDOFF.sub("", text, count=1)
    return (left.rstrip(), ["KOMET was told not to wait for the specialist's report."]) if left != text else (text, [])


class Halt:
    def __init__(self, store, engine, writing=None):
        self.store, self.engine, self.writing = store, engine, writing

    async def __call__(self, conversation: str, held, child: str | None = None) -> None:
        """Stop KOMET in this conversation, or its specialist `child`. `held` is the hub's reading of the conversation:
        it is locked meanwhile, so nobody reads the engine's mark of the stop before the words that belong to it are kept."""
        at = child or conversation
        async with held.lock:
            if not await self.engine.interrupt(at) or self.writing is None:
                return
            text = await self.writing.cut(at, HEARD)
            if not text.strip():
                return
            try:
                for look in range(LOOKS):
                    if look:
                        await asyncio.sleep(APART)
                    events = await self.engine.events(at, since=held.kids.get(child) if child else held.since)
                    mark = next((event["id"] for event in reversed(events) if event.get("kind") == "InterruptEvent"
                                 and isinstance(event.get("id"), str) and event["id"] not in held.seen), None)
                    if mark:
                        await asyncio.to_thread(self.store.keep_cut, conversation, mark, text, told=bool(child))
                        return
            except EngineError as exc:  # it has stopped all the same
                log.warning("the unfinished answer of a stopped conversation could not be kept: %s", exc)
