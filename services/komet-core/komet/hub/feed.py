"""The live feed of the agent's browser on its way to the page.

The engine sends a picture whenever the page in KOMET's browser changes (Engine.browser_feed). This passes them on to
the Browser tab, the newest one always: when the page reads more slowly than the pictures come, those in between are
dropped, so what is seen is never behind. Nothing of it is kept.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import struct

from .engine import EngineError

PER_CONVERSATION, AT_ONCE = 3, 8  # feeds of one conversation (its windows), and of all, at the same time
WAKE = 1.0  # seconds after which a feed looks up although nothing came: has its reader left?


class Feeds:
    """How many feeds are open. A place is taken before the first byte and given back when the feed ends."""

    def __init__(self):
        self._open: dict[str, int] = {}

    def take(self, conversation: str) -> bool:
        if self._open.get(conversation, 0) >= PER_CONVERSATION or sum(self._open.values()) >= AT_ONCE:
            return False
        self._open[conversation] = self._open.get(conversation, 0) + 1
        return True

    def give_back(self, conversation: str) -> None:
        left = self._open.get(conversation, 0) - 1
        if left > 0:
            self._open[conversation] = left
        else:
            self._open.pop(conversation, None)


def record(about: dict, picture: bytes) -> bytes:
    """One record as the page reads it: two lengths (4 bytes each, big-endian), JSON, and a JPEG or nothing."""
    words = json.dumps(about).encode()
    return struct.pack(">II", len(words), len(picture)) + words + picture


async def newest(source, allowed):
    """The feed's records, the newest only, until the source ends or `allowed()` says that the reader may no longer
    look or has left. It is asked before every record and at least every WAKE seconds."""
    held: list = [None, b""]  # what is said, and the picture that goes with it
    came, over = asyncio.Event(), False

    async def read():
        nonlocal over
        try:
            async for about, picture in source:
                # words without a picture (the page's name changed) go with a picture that still waits; when the browser
                # is no longer this conversation's, a picture that waits is not sent any more
                held[0], held[1] = about, picture or (held[1] if about["open"] else b"")
                came.set()
        except EngineError:
            pass  # the page sees the feed end and asks again
        finally:
            over = True
            came.set()

    task = asyncio.get_running_loop().create_task(read())
    try:
        while True:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(WAKE):
                    await came.wait()
            if not await allowed():
                return
            came.clear()
            about, picture = held
            held[0], held[1] = None, b""
            if about is not None:
                yield record(about, picture)
            elif over:
                return
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await source.aclose()
