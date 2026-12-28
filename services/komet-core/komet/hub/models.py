"""The models on this computer: which there are, which is in use, and fetching or removing one (Settings, Advanced).

komet-core asks the model server (Ollama) and nobody else. The model server fetches a model itself over the way out it
has always had for that (compose, network `pulls`); nothing is opened here, and komet-core itself fetches nothing. A name
is one of Ollama's own library or of a GGUF file at Hugging Face; no other address can be named.

Which model KOMET works with is not decided here but by komet-hub.sh (`model use`), asked through komet/hub/switches.py:
it makes the alias with the chosen context, restarts what has to be, and puts the old one back when the new does not
answer. So the choice outlives a restart, an update and a backup in the same file as the other switches.

What can use tools, and how much it can read, is what the model server says of it. KOMET works with tools in every step
(the engine sends them with every request, and the model server refuses them for a model that cannot), so a model
without them is listed but cannot be chosen.

One download at a time. It is noted (komet/hub/advanced.py), so after a restart of KOMET the page can offer to go on. What
was fetched stays until the model server starts again: that is when Ollama clears what is unfinished.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .health import GB, disk
from .system import host_state

log = logging.getLogger(__name__)
_PART = r"[A-Za-z0-9][A-Za-z0-9._-]*"
NAME = re.compile(rf"(?!komet-)(?:hf\.co/{_PART}/{_PART}|(?:[a-z0-9][a-z0-9_-]*/)?[a-z0-9][a-z0-9._-]*)(?::{_PART})?")
SIZES = (32, 64, 128, 256)  # K; the same steps as "Reads at a time"
ROOM = 5 * GB  # left free after a download: below that a backup or an update may fail
QUIET = 180.0  # seconds without a word from the model server: the connection is lost
LOST = "The connection was lost. What was fetched is kept: Continue goes on from there."


class ModelRefused(ValueError):
    pass


def named(text) -> str:
    """The model's name in full, or ModelRefused. A name without a tag means :latest, as Ollama reads it."""
    text = text.strip() if isinstance(text, str) else ""
    text = re.sub(r"^(?:https://)?(?:huggingface\.co|hf\.co)/", "hf.co/", text)
    if len(text) > 150 or ".." in text or not NAME.fullmatch(text):
        raise ModelRefused("That is not a model's name. It looks like gpt-oss:20b, or like hf.co/user/repo:quant for a GGUF file at Hugging Face.")
    full = text if ":" in text else text + ":latest"
    if re.search(r"(^|[-:])cloud$", full):
        raise ModelRefused("That model does not run on this computer but on Ollama's. KOMET stays on this computer.")
    return full


def alias(base: str, size: int, own: str) -> str:
    """The name KOMET gives a model with a context of `size` K: the same as `alias_of` in komet-hub.sh."""
    if base == own:
        return f"komet-gemma-{size}k"
    plain = re.sub(r"[^a-z0-9]+", "-", base.lower())[:40]
    return f"komet-use-{plain.removesuffix('-')}-{hashlib.sha256(base.encode()).hexdigest()[:8]}-{size}k"


def made_from(model: str) -> str:
    """An alias without its size: two that have this in common are the same model."""
    return re.sub(r"-\d+k(:latest)?$", "", model)


def _whole(value) -> int:
    return value if type(value) is int and value >= 0 else 0


class Models:
    def __init__(self, url: str, *, base: str, own: str, notes, computer=None, folder="/data", transport=None, memory=None):
        self.url, self.base, self.own, self.notes, self.folder, self.transport = url.rstrip("/"), base, own, notes, folder, transport
        self.computer = computer or (lambda: {})
        self.memory = memory or (lambda: host_state().get("memory_total", 0))
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.job = notes.kept("download")
        if not isinstance(self.job, dict) or not isinstance(self.job.get("name"), str):
            self.job = None
        elif self.job.get("state") == "fetching":  # KOMET was started again in the middle of it
            self._note(state="stopped", text="KOMET was started again in the middle of the download. Continue goes on with it.")

    def _client(self, wait: float = 20.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=httpx.Timeout(wait, connect=5.0), transport=self.transport, trust_env=False)

    def _note(self, **change) -> None:
        self.job = {**(self.job or {}), **change}
        self.notes.keep("download", self.job)

    # ---- what is here ------------------------------------------------------------------------------------------------
    async def _tags(self) -> list[dict]:
        try:
            async with self._client() as client:
                answer = await client.get(self.url + "/api/tags")
                answer.raise_for_status()
                return [one for one in answer.json()["models"] if isinstance(one, dict) and isinstance(one.get("name"), str)]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            raise ModelRefused("The model server does not answer. Nothing was changed.") from None

    async def here(self) -> list[dict]:
        out = []
        for one in await self._tags():
            name, details = one["name"], one.get("details") if isinstance(one.get("details"), dict) else {}
            if name.startswith("komet-"):  # KOMET's own names for a model that is listed itself
                continue
            able = one.get("capabilities") if isinstance(one.get("capabilities"), list) else []
            reads = _whole(details.get("context_length"))
            sizes = [size for size in SIZES if size * 1024 <= reads] if reads else list(SIZES)
            why = ("It cannot use tools, so KOMET cannot work with it." if "tools" not in able else
                   "" if sizes else f"It reads only {reads // 1024}K at a time, and KOMET needs 32K.")
            out.append({"name": name, "size": _whole(one.get("size")), "reads": reads, "tools": "tools" in able, "sizes": sizes if not why else [],
                        "why": why, "own": name == self.own, "used": name == self.base, "slow": self.heavy(_whole(one.get("size")))})
        return sorted(out, key=lambda one: (not one["used"], not one["own"], one["name"]))

    def heavy(self, size: int) -> str:
        """What a model of this many bytes means for this computer; "" when it fits on the graphics card."""
        memory, card = self.memory(), _whole(self.computer().get("card_mib")) * 1024 * 1024
        if memory and size > memory * 0.9:
            return "It is larger than this computer's memory, so it will not start or be too slow to use."
        if card and size > card * 0.9:
            return "It is larger than the graphics card's memory, so a part of it runs on the processor and it is slower."
        return ""

    async def may_use(self, wanted) -> str:
        """The wish "<name> 32k" or "own 256k", checked against what is here; as the switch takes it, or ModelRefused."""
        name, _, size = wanted.rpartition(" ") if isinstance(wanted, str) else ("", "", "")
        if size not in {f"{one}k" for one in SIZES}:
            raise ModelRefused("There is no such choice.")
        name = self.own if name in ("own", self.own) else named(name)
        found = next((one for one in await self.here() if one["name"] == name), None)
        if found is None:
            raise ModelRefused("That model is not on this computer.")
        if found["why"]:
            raise ModelRefused(found["why"])
        if int(size[:-1]) not in found["sizes"]:
            raise ModelRefused(f"{name} reads at most {found['reads'] // 1024}K at a time.")
        return f"{'own' if name == self.own else name} {size}"

    # ---- fetching ----------------------------------------------------------------------------------------------------
    def fetching(self) -> bool:
        return self.task is not None and not self.task.done()

    def room(self) -> int | None:
        found = disk(self.folder)
        return found["free"] if found else None

    async def look(self, text) -> dict:
        """How large a model is, before anything of it is fetched for good: the download is begun, and let go at the
        first word of its size. That way the question goes where the download will, and nobody else is asked."""
        name = named(text)
        async with self.lock:
            if self.fetching():
                raise ModelRefused("A model is being fetched. Wait until it is here, or cancel it.")
            if any(one["name"] == name for one in await self._tags()):
                raise ModelRefused(f"{name} is on this computer already.")
            size = 0
            try:
                async with self._client(60.0) as client, client.stream("POST", self.url + "/api/pull", json={"model": name, "stream": True}) as lines:
                    async for word in self._words(lines):
                        size = _whole(word.get("total"))
                        if size:
                            break
            except httpx.HTTPError:
                raise ModelRefused("The model server could not reach the internet, or it does not answer.") from None
            self.job = None
            self._note(name=name, state="asked", size=size, done=0, text="")
            return self.state()

    @staticmethod
    async def _words(answer):
        """What the model server says of a download, line by line; its "error" is raised in KOMET's words."""
        if answer.status_code not in (200, 201):
            raise ModelRefused("The model server did not take that name.")
        async for line in answer.aiter_lines():
            try:
                word = json.loads(line)
            except ValueError:
                continue
            if not isinstance(word, dict):
                continue
            if word.get("error"):
                said = str(word["error"]).lower()
                raise ModelRefused("There is no model of that name." if "does not exist" in said or "not found" in said or "404" in said else
                                   "The disk is full." if "no space" in said else
                                   "That model needs a newer model server than this KOMET has." if "newer version" in said else
                                   "The model could not be fetched. Is this computer online, and is the name right?")
            yield word

    def fetch(self) -> dict:
        """Begin the download that was looked at, or go on with one that stopped."""
        if self.fetching():
            raise ModelRefused("A model is being fetched already.")
        if self.job is None or self.job["state"] not in ("asked", "stopped", "failed"):
            raise ModelRefused("Say which model first.")
        free, needs = self.room(), max(0, _whole(self.job.get("size")) - _whole(self.job.get("done")))
        if free is not None and free < needs + ROOM:
            raise ModelRefused(f"There is not enough room: it needs {needs / GB:.1f} GB, {free / GB:.0f} GB are free, and KOMET leaves 5 GB free.")
        self._note(state="fetching", text="")
        self.task = asyncio.get_running_loop().create_task(self._fetch(self.job["name"]))
        return self.state()

    async def _fetch(self, name: str) -> None:
        parts: dict[str, tuple[int, int]] = {}
        try:
            async with self._client(QUIET) as client, client.stream("POST", self.url + "/api/pull", json={"model": name, "stream": True}) as lines:
                async for word in self._words(lines):
                    if word.get("status") == "success":
                        self._note(state="done", done=self.job["size"], text=f"{name} is on this computer now.")
                        return
                    if isinstance(word.get("digest"), str):
                        parts[word["digest"]] = (_whole(word.get("total")), max(_whole(word.get("completed")), parts.get(word["digest"], (0, 0))[1]))
                        # in memory only: the note on the disk changes with the state, not with every line
                        self.job["size"] = max(_whole(self.job.get("size")), sum(total for total, _ in parts.values()))
                        self.job["done"] = min(self.job["size"], sum(done for _, done in parts.values()))
            self._note(state="stopped", text=LOST)
        except asyncio.CancelledError:
            self._note(state="stopped", text="Stopped. What was fetched is kept until KOMET's model server starts again: Continue goes on from there.")
            raise
        except ModelRefused as exc:
            self._note(state="failed", text=str(exc))
        except httpx.HTTPError as exc:
            log.warning("A model could not be fetched: %s", type(exc).__name__)
            self._note(state="stopped", text=LOST)

    async def cancel(self) -> dict:
        if self.fetching():
            self.task.cancel()
            await asyncio.wait([self.task], timeout=10)
        return self.state()

    def forget(self) -> dict:
        """The line about the last download goes from the page. No model does."""
        if self.fetching():
            raise ModelRefused("The model is being fetched. Cancel it first.")
        self.job = None
        self.notes.keep("download", None)
        return self.state()

    def state(self) -> dict:
        if self.job is None:
            return {"download": None, "free": self.room()}
        size = _whole(self.job.get("size"))
        return {"download": {"name": self.job["name"], "state": self.job.get("state"), "size": size, "done": _whole(self.job.get("done")),
                             "text": str(self.job.get("text") or ""), "slow": self.heavy(size), "own": self.job["name"] == self.own},
                "free": self.room()}

    # ---- removing ----------------------------------------------------------------------------------------------------
    async def remove(self, name) -> dict:
        """One model and KOMET's own names for it. Only one that is listed and not in use; the model server keeps every
        file another model still needs."""
        async with self.lock:
            tags = await self._tags()
            names = [one["name"] for one in tags]
            if not isinstance(name, str) or name not in names or name.startswith("komet-"):
                raise ModelRefused("That model is not on this computer.")
            if name == self.base:
                raise ModelRefused("KOMET works with that model now. Choose another first, then remove it.")
            if self.fetching() and self.job["name"] == name:
                raise ModelRefused("That model is being fetched. Cancel it first.")
            mine = {alias(name, size, self.own) for size in SIZES}
            try:
                async with self._client(120.0) as client:
                    for one in [*(one for one in names if one.removesuffix(":latest") in mine), name]:
                        # out of memory first: a model that is loaded would keep its file, and so the room, until it leaves
                        await client.post(self.url + "/api/generate", json={"model": one, "keep_alive": 0})
                        gone = await client.request("DELETE", self.url + "/api/delete", json={"model": one})
                        if gone.status_code not in (200, 404):
                            raise ModelRefused("The model server did not remove it.")
            except httpx.HTTPError:
                raise ModelRefused("The model server did not answer. Look at the list again: the model may be gone or still there.") from None
            return {"removed": name}  # no figure: the disk's own count follows only some seconds later (seen with btrfs)


def routes(hub: FastAPI, models: Models | None, *, account_of, body_of, remote, refuse, changing) -> None:
    """`changing()`: whether the computer is making a change right now (komet/hub/switches.py): the model in use may be
    another in a moment, so nothing is removed meanwhile."""
    def answer(body: dict) -> JSONResponse:
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    async def administrator(request: Request, *, change: bool, quiet: bool = False):
        account = await account_of(request, change=change, quiet=quiet)
        if not account.is_admin:
            raise refuse(403, "The models are the administrator's.")
        if models is None:
            raise refuse(404, "This KOMET cannot list its models.")

    @hub.get("/api/models")
    async def list_models(request: Request):
        """What is here, what is in use, and how the last download stands. The page asks again and again during one."""
        await administrator(request, change=False, quiet=True)
        try:
            return answer({"models": await models.here(), "own": models.own, "used": models.base, "may": not remote(request.scope), **models.state()})
        except ModelRefused as exc:
            raise refuse(502, str(exc)) from None

    @hub.post("/api/models")
    async def change_models(request: Request):
        """{"do": "look" | "remove", "name"} or {"do": "fetch" | "cancel" | "forget"}. At this computer only."""
        await administrator(request, change=True)
        if remote(request.scope):
            raise refuse(403, "Models are fetched and removed at the computer KOMET runs on.")
        data = await body_of(request)
        does = data.get("do")
        try:
            if does == "look":
                return answer(await models.look(data.get("name")))
            if does == "fetch":
                return answer(models.fetch())
            if does == "cancel":
                return answer(await models.cancel())
            if does == "forget":
                return answer(models.forget())
            if does == "remove":
                if await asyncio.to_thread(changing):
                    raise ModelRefused("Another change is being made. Wait until it has ended.")
                return answer(await models.remove(data.get("name")))
        except ModelRefused as exc:
            raise refuse(409, str(exc)) from None
        raise refuse(400, "There is no such thing to do.")
