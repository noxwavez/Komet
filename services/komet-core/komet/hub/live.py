"""What KOMET is writing right now, before the answer is finished.

The engine keeps an answer only when it is complete; while the model writes, it sends the pieces over its event
socket and forgets them. This holds those pieces for the conversations in which KOMET is working, so the page and
the `komet` command can show the words as they come. Nothing here is kept: when the engine has the finished step,
the pieces are dropped and the step is read from the engine like everything else. If the socket cannot be opened or
breaks, nothing is shown early and the answer still arrives whole: this is a convenience, not the record. The one
exception is an answer that Stop ends: the engine never has it, so what was heard of it is handed on (komet/hub/halt.py).
"""
from __future__ import annotations

import asyncio

from .engine import EngineError

DONE = ("MessageEvent", "ActionEvent")  # the engine now holds what was being written: the pieces are dropped
ENDED = ("finished", "error", "stuck", "paused", "idle")
MAX_TEXT = 200_000  # characters of one answer in the making; more than any answer the model may write
MAX_FOLLOWED = 16   # conversations listened to at once


class Writing:
    def __init__(self, listen, *, quiet: float = 900.0):
        """`listen(conversation)` gives the engine's events as they happen (Engine.listen)."""
        self._listen, self._quiet = listen, quiet
        self._held: dict[str, dict] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._cut: dict[str, str] = {}  # what was written of a step that Stop ended, until it is asked for (komet/hub/halt.py)

    def follow(self, conversation: str) -> bool:
        """Start listening to a conversation in which KOMET works; False when it is listened to already or there are too many."""
        task = self._tasks.get(conversation)
        if task is not None and not task.done():
            return False
        if sum(1 for other in self._tasks.values() if not other.done()) >= MAX_FOLLOWED:
            return False
        self._held[conversation] = {"text": "", "thinking": ""}
        self._tasks[conversation] = asyncio.get_running_loop().create_task(self._run(conversation))
        return True

    def now(self, conversation: str) -> dict | None:
        """The words written so far of the step in the making, and the model's thinking before them; None when there are none."""
        held = self._held.get(conversation)
        if not held or not (held["text"] or held["thinking"]):
            return None
        return {"text": held["text"], "thinking": held["thinking"]}

    async def cut(self, conversation: str, wait: float) -> str:
        """After a stop: the words of the step it ended, once; empty when that step was complete or had no words yet. The
        listener hears the engine's events in their order, so it is given a moment to hear of the stop itself."""
        task = self._tasks.get(conversation)
        if task is not None and not task.done():
            await asyncio.wait({task}, timeout=wait)
        return self._cut.pop(conversation, None) or (self.now(conversation) or {"text": ""})["text"]

    async def _run(self, conversation: str) -> None:
        held = self._held[conversation]
        try:
            events = self._listen(conversation).__aiter__()
            while True:
                event = await asyncio.wait_for(events.__anext__(), timeout=self._quiet)
                kind = event.get("kind")
                if kind == "StreamingDeltaEvent":
                    self._cut.pop(conversation, None)  # of an earlier stop that nobody asked about
                    for key, name in (("content", "text"), ("reasoning_content", "thinking")):
                        piece = event.get(key)
                        if isinstance(piece, str) and piece and len(held[name]) < MAX_TEXT:
                            held[name] = (held[name] + piece)[:MAX_TEXT]
                elif kind in DONE and event.get("source") == "agent":
                    held["text"] = held["thinking"] = ""
                elif kind == "ConversationStateUpdateEvent" and event.get("key") == "execution_status" and event.get("value") in ENDED:
                    if event["value"] == "paused" and held["text"]:
                        self._cut[conversation] = held["text"]
                    break
        except (EngineError, TimeoutError, StopAsyncIteration):
            pass  # no early words; the finished answer is read from the engine as always
        finally:
            if self._held.get(conversation) is held:
                del self._held[conversation]
            if self._tasks.get(conversation) is asyncio.current_task():
                del self._tasks[conversation]

    async def close(self) -> None:
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
