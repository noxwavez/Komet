"""Loading the agent's model before the first message, so that nobody waits for it (about 80 s on the laptop).

komet-core asks Ollama to load the model the hub is configured for, at its own start and again when the System
panel has found it gone for a while (Ollama restarted). A load is one request with no prompt; it is never sent
while another is under way, and a failed one is not repeated for a minute. The page chooses nothing here.

Why "for a while": a model can be gone for a moment and come back by itself, with the agent's next step, say. A load sent
in that moment would only be in its way. So a model that was there and is gone is loaded again only when it has stayed
gone for `wait` seconds.

`keep` is how long the model stays loaded after its last use (Settings, Advanced): -1 is always. With a time, a model
that left did so on purpose, and only a message brings it back.
"""
from __future__ import annotations

import asyncio
import logging
import time

import httpx

log = logging.getLogger(__name__)
PAUSE, LOAD_SECONDS, TRIES, GAP = 60.0, 600.0, 40, 3.0


class Warm:
    def __init__(self, ollama_url: str, model: str, *, transport=None, clock=time.monotonic, gap: float = GAP, keep: int | str = -1):
        self.url, self.model = ollama_url.rstrip("/"), model
        self.transport, self.clock, self.gap, self.keep = transport, clock, gap, keep
        self.state = "idle"  # idle | loading | ready | failed
        self.task: asyncio.Task | None = None
        self.last: float | None = None
        self.gone: float | None = None  # since when the model, once ready, has been seen missing

    def holds(self, models) -> bool:
        """Whether Ollama's list of loaded models has the hub's model (with or without the :latest it adds)."""
        names = {item.get("name") for item in models or [] if isinstance(item, dict)}
        return bool(names & {self.model, self.model + ":latest"})

    def nudge(self, models=None, *, wait: float = 0.0) -> str:
        """Start a load unless the model is there, one is under way or one failed within the last minute. With `wait`,
        a model that was ready and is gone is left alone until it has been gone that many seconds ("away")."""
        if models is not None and self.holds(models):
            self.state, self.gone = "ready", None
        elif self.task is not None and not self.task.done():
            self.state = "loading"
        elif wait and self.state in ("ready", "away") and (self.keep != -1 or self.gone is None or self.clock() - self.gone < wait):
            self.gone = self.clock() if self.gone is None else self.gone
            self.state = "away"
        elif self.last is None or self.clock() - self.last >= PAUSE:
            self.gone = None
            self.last, self.state = self.clock(), "loading"
            self.task = asyncio.get_running_loop().create_task(self._load())
        return self.state

    async def _load(self) -> None:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(LOAD_SECONDS, connect=5.0), transport=self.transport,
                                         trust_env=False) as client:
                for attempt in range(TRIES):  # Ollama may still be starting when komet-core is
                    try:
                        answer = await client.post(self.url + "/api/generate", json={"model": self.model, "keep_alive": self.keep})
                    except httpx.ConnectError:
                        if attempt + 1 == TRIES:
                            raise
                        await asyncio.sleep(self.gap)
                        continue
                    self.state = "ready" if answer.status_code == 200 else "failed"
                    if self.state == "failed":
                        log.warning("The agent's model was not loaded: Ollama answered %s", answer.status_code)
                    return
        except httpx.HTTPError as exc:
            self.state = "failed"
            log.warning("The agent's model was not loaded: %s", type(exc).__name__)
