"""Settings, Tools: tools a person adds to KOMET over the Model Context Protocol (MCP), komet-core's side.

komet-core runs none of them and fetches nothing. It keeps which there are, what they are started with and which of their
actions KOMET may use, and has the engine's program do the rest (services/komet-engine/toolbox.py, which says how a tool is
kept from the other conversations and from stopping one). A tool comes from one of three places: the list of those tried with
KOMET (vetted.py), the public registry (what the page names is looked up in what the registry answered, never taken from the
page), or by hand: an address, a command, or the JSON other programs' instructions give.

A tool belongs to this KOMET, like a model: an administrator adds it at this computer. Every new conversation begins with the
default ones (`on`), a few of which KOMET fetches by itself (`seed`), and with KOMET's own web tools and browser; in a conversation
anybody can turn on what is here and turn off what is on (`offered`, `pick`; the plus beside the message
box). A key is written here and to the engine, and is never given back to the page.

How many actions are on at once is limited (`most`): the model reads all of them in every answer, and a small model picks
the wrong one when there are many.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shlex

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .engine import EngineError
from .vetted import VETTED

log = logging.getLogger(__name__)
SEEDED = "tools_seeded"
OWN = {"web": ("Web search and pictures", "Looks things up, and finds real pictures for answers and files."),
       "browser": ("Browser", "Opens web pages and works in them. You can watch it under Work.")}
KEPT, MOST_TOOLS, MOST_ACTIONS, FIRST, LONG = "tools", 20, 30, 8, 4000
PLACE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_-]*)\}")
SECRET = re.compile(r"key|token|secret|password|auth|bearer|credential", re.I)
PACKAGE = re.compile(r"(?:@[a-z0-9._~-]+/)?[A-Za-z0-9][A-Za-z0-9._-]*")


class ToolRefused(ValueError):
    pass


def by_hand(text) -> dict:
    """{title, run, needs, values} from an address, an `npx` or `uvx` command, or the JSON of an "mcpServers" setting."""
    text = text.strip() if isinstance(text, str) else ""
    if not 0 < len(text) <= LONG:
        raise ToolRefused("Paste an address, a command, or the JSON from the tool's instructions.")
    around, heads, title = {}, {}, ""
    if text.startswith(("{", '"')):
        try:
            told = json.loads(text if text.startswith("{") else "{" + text.rstrip().rstrip(",") + "}")
        except ValueError:
            raise ToolRefused("That JSON is not complete. Copy all of it, from the first { to the last }.") from None
        for word in ("mcp", "mcpServers", "servers", "context_servers"):
            told = told[word] if isinstance(told.get(word), dict) else told
        if not any(key in told for key in ("command", "url", "serverUrl", "httpUrl")):
            named = [(name, one) for name, one in told.items() if isinstance(one, dict)]
            if len(named) != 1:
                raise ToolRefused("Paste one tool at a time." if named else "There is no command and no address in that JSON.")
            title, told = named[0]
        around, heads = told.get("env") or {}, told.get("headers") or {}
        if not isinstance(around, dict) or not isinstance(heads, dict):
            raise ToolRefused("KOMET cannot read that JSON.")
        command = told.get("command")
        words = [*(command if isinstance(command, list) else [command] if command else []), *(told.get("args") or [])]
        address = told.get("url") or told.get("serverUrl") or told.get("httpUrl")
        words = [str(address)] if address else [str(word) for word in words]
    else:
        try:
            words = shlex.split(text)
        except ValueError:
            raise ToolRefused("There is a quotation mark missing in that command.") from None
        while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
            name, _, value = words.pop(0).partition("=")
            around[name] = value
    if not words:
        raise ToolRefused("There is no command and no address in that.")
    needs, values = [], {}

    def filled(name: str, value) -> str:
        """The text with its key taken out: `Bearer abc` is kept as `Bearer {NAME}`, and abc apart from it."""
        value = str(value)
        lead = "Bearer " if value.startswith("Bearer ") else ""
        inner = value[len(lead):].strip()
        blank = not inner or re.fullmatch(r"<.*>|\$?\{.*\}|\[.*\]|your[-_ ].*|x{3,}|\.\.\.|.*_here", inner, re.I) is not None
        if not blank and not SECRET.search(name):
            return value
        place = re.sub(r"[^A-Za-z0-9_]", "_", name)
        needs.append({"name": place, "about": "", "secret": True, "must": True, "choices": [], "default": ""})
        if not blank:
            values[place] = inner
        return lead + "{" + place + "}"

    first = words[0].rsplit("/", 1)[-1] if not words[0].startswith("http") else words[0]
    if first.startswith("http"):
        if not first.startswith("https://") or len(words) != 1:
            raise ToolRefused("KOMET uses only services with an https address.")
        run = {"kind": "remote", "url": first, "headers": {str(name): filled(str(name), value) for name, value in heads.items()}}
        title = title or re.sub(r"^(?:www|mcp|api)\.|\.[a-z]+$", "", first.split("/")[2].split(":")[0])
    else:
        rest = words[1:]
        if first in ("npm", "pnpm", "yarn", "bun") and rest[:1] and rest[0] in ("exec", "dlx", "x"):
            first, rest = "npx", rest[1:]
        if first == "uv" and rest[:2] == ["tool", "run"]:
            first, rest = "uvx", rest[2:]
        if first not in ("npx", "bunx", "uvx", "pipx"):
            raise ToolRefused("KOMET cannot run a tool in a container (docker). See whether its instructions also give an "
                              "npx or uvx command, or an address."
                              if first in ("docker", "podman") else "KOMET knows commands that begin with npx or uvx, and https addresses.")
        kind, package = ("npm" if first in ("npx", "bunx") else "pypi"), ""
        while rest and not package:
            word = rest.pop(0)
            if word in ("--from", "-p", "--package") and rest:
                package = rest.pop(0)
                rest = rest[1:] if rest and not rest[0].startswith("-") else rest  # the program's own name comes after it
            elif not word.startswith("-") and word != "run":
                package = word
        name, _, version = package.partition("==") if kind == "pypi" else (package, "", "")
        if kind == "npm" and "@" in package[1:]:
            name, _, version = package[0] + package[1:].partition("@")[0], "", package[1:].partition("@")[2]
        elif kind == "pypi" and "@" in name:
            name, _, version = name.partition("@")
        if not PACKAGE.fullmatch(name) or not re.fullmatch(r"[A-Za-z0-9.+_-]*", version):
            raise ToolRefused("KOMET takes tools from npm and PyPI by their name.")
        run = {"kind": kind, "package": name, "version": "" if version == "latest" else version, "args": rest,
               "env": {str(key): filled(str(key), value) for key, value in around.items()}}
        title = title or name.rsplit("/", 1)[-1]
    return {"title": " ".join(title.replace("_", " ").replace("-", " ").split())[:60] or "Tool", "run": run, "needs": needs, "values": values}


def slug(text: str, taken) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32].strip("-") or "tool"
    return next(name for name in (base, *(f"{base}-{number}" for number in range(2, 100))) if name not in taken)


class Tools:
    """`notes`: komet/hub/advanced.py, which keeps a value by name (it is in the backup with the other settings)."""

    def __init__(self, engine, notes, *, context: int = 131072, internet: bool = False, zone: str = "UTC"):
        self.engine, self.notes, self.internet = engine, notes, internet
        self.zone = zone  # the computer's: a tool that tells the time says it in this one
        self.most = min(8000, max(2000, context // 16))  # tokens of the model's reading that the actions which are on may take
        kept = notes.kept(KEPT)
        self.all: dict[str, dict] = kept if isinstance(kept, dict) else {}
        for one in self.all.values():
            if one.get("state") == "installing":
                one.update(state="failed", text="KOMET was started again in the middle of it. Press Try again.")
        self.found: dict[str, dict] = {}  # what the registry answered last: only from here can the page name one
        self.task: asyncio.Task | None = None
        self.lock = asyncio.Lock()

    def _keep(self) -> None:
        self.notes.keep(KEPT, self.all)

    # ---- what KOMET is given -------------------------------------------------------------------------------------------
    def offered(self, *, browser: bool, without=(), have=None) -> list[dict]:
        """What a conversation can have, each with whether it is on in one that has `have` (None: a new one)."""
        internet = self.internet and "internet" not in without
        own = [name for name in OWN if (internet if name == "web" else browser and "browser" not in without)]
        rows = [{"id": name, "title": OWN[name][0], "about": OWN[name][1], "default": True, "actions": 0, "room": 0} for name in own]
        for name, one in self.all.items():
            if one["state"] == "ready" and one["use"] and (internet or one["run"]["kind"] != "remote"):
                rows.append({"id": name, "title": one["title"], "about": one.get("about", ""), "default": one["on"], "actions": len(one["use"]),
                             "room": sum(action["room"] for action in one["actions"] if action["name"] in one["use"])})
        return [{**row, "on": row["default"] if have is None else row["id"] in have} for row in rows]

    def pick(self, wanted, rows: list[dict], had=()) -> list[str]:
        """The ids out of `rows` the page asked for; what is more than the model can keep apart is refused, fewer than `had` never."""
        known = {row["id"]: row for row in rows}
        if not isinstance(wanted, list) or any(not isinstance(one, str) or one not in known for one in wanted):
            raise ToolRefused("One of those tools is not here any more. Open the menu again.")
        out = [name for name in known if name in wanted]
        if not set(out) <= set(had) and (sum(known[one]["actions"] for one in out) > MOST_ACTIONS or sum(known[one]["room"]
                                                                                                         for one in out) > self.most):
            raise ToolRefused("That is more than the model can keep apart in one conversation. Turn another tool off first.")
        return out

    def told(self, have) -> str:
        """What KOMET is told with the next message; `lifted` in komet/hub/moves.py takes it out again for the page."""
        titles = [OWN[one][0] if one in OWN else self.all[one]["title"].replace("]", "") for one in have if one in OWN or one in self.all]
        return ("[KOMET: the person changed your tools for this conversation. Beside the terminal and the file editor you have now: "
                f"{', '.join(titles) or 'none'}. Every other tool from before is off.]")

    async def seed(self, *, apart: float = 20.0) -> None:
        """Fetch the default tools once, when the internet is on. One the person removed does not come back."""
        done = set(self.notes.kept(SEEDED) or [])
        for plan in VETTED if self.internet else ():
            for _ in range(3):
                if plan.get("default") is not True or plan["id"] in done:
                    break
                for name in [name for name, one in self.all.items() if one.get("vetted") == plan["id"] and one["state"] == "failed"]:
                    del self.all[name]  # KOMET was started again in the middle of fetching it
                if any(one.get("vetted") == plan["id"] for one in self.all.values()):
                    done.add(plan["id"])
                    self.notes.keep(SEEDED, sorted(done))
                    break
                try:
                    async with self.lock:
                        name = self.add("vetted", plan["id"], {})["added"]
                    await asyncio.wait({self.task})
                    async with self.lock:
                        if self.all.get(name, {}).get("state") == "failed":  # the engine is still starting, or the computer is not online
                            del self.all[name]
                            self._keep()
                            await asyncio.sleep(0)
                        else:
                            continue  # it is here: the next look notes that
                except ToolRefused:
                    pass  # another tool is being set up
                await asyncio.sleep(apart)

    def used(self, but: str = "") -> tuple[int, int]:
        """(actions, their room in tokens) of the tools that are on."""
        rows = [action for name, one in self.all.items() if name != but and one["on"] and one["state"] == "ready"
                for action in one["actions"] if action["name"] in one["use"]]
        return len(rows), sum(action["room"] for action in rows)

    # ---- what the page is told -----------------------------------------------------------------------------------------
    @staticmethod
    def _plan(one: dict) -> dict:
        """What a tool is, before it is here. Nothing in it is a key."""
        run = one["run"] or {}
        return {"id": one["id"], "title": one["title"], "about": one.get("about", ""), "by": one.get("by", ""), "site": one.get("site", ""),
                "kind": run.get("kind", ""), "what": run.get("url") or " ".join([run.get("package", ""), run.get("version", "")]).strip(),
                "needs": one.get("needs", []), "why": one.get("why", ""), "paid": one.get("paid") is True, "key": one.get("key") is True,
                "default": one.get("default") is True}

    def state(self) -> dict:
        actions, room = self.used()
        mine = [{**self._plan({**one, "id": name}), "state": one["state"], "text": one.get("text", ""), "on": one["on"], "use": one["use"],
                 "actions": one["actions"],
                 "from": one["from"], "vetted": one.get("vetted", ""), "ask": one.get("ask", ""),
                 "needs": [{**need, "filled": bool(one["values"].get(need["name"]))} for need in one["needs"]]} for name, one in self.all.items()]
        here = {one.get("vetted") for one in self.all.values()}
        return {"tools": mine, "vetted": [self._plan(one) for one in VETTED if one["id"] not in here], "internet": self.internet,
                "used": {"actions": actions, "room": room}, "most": {"actions": MOST_ACTIONS, "room": self.most, "tools": MOST_TOOLS},
                "busy": self.busy()}

    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    async def search(self, words) -> dict:
        words = " ".join(words.split()) if isinstance(words, str) else ""
        if not 3 <= len(words) <= 60:
            raise ToolRefused("Type what the tool is for, in one or two words.")
        if not self.internet:
            raise ToolRefused("KOMET's internet is off. Turn it on under Switches to search.")
        said = await self.engine.toolbox("search", words, wait=100)
        if said.get("ok") is not True:
            raise ToolRefused(str(said.get("why") or "The list of tools could not be searched."))
        self.found = {one["id"]: one for one in said["found"]}
        mine = {(one["run"].get("package") or one["run"].get("url")) for one in self.all.values()}
        tried = [one for one in VETTED if any(word.lower() in f"{one['title']} {one['about']}".lower() for word in words.split() if len(word) > 2)]
        return {"found": [{**self._plan(one), "here": bool(one["run"]) and (one["run"].get("package") or one["run"].get("url")) in mine}
                          for one in said["found"]],
                "all": said["all"], "vetted": [one["id"] for one in tried]}

    # ---- adding and changing -------------------------------------------------------------------------------------------
    def _free(self) -> None:
        if self.busy():
            raise ToolRefused("Another tool is being set up. Wait until it is done.")

    @staticmethod
    def _values(needs: list[dict], given, had: dict) -> dict:
        """The settings, from what the page sent: a field left empty keeps what was there."""
        given = given if isinstance(given, dict) else {}
        out = {}
        for need in needs:
            value = given.get(need["name"])
            value = value.strip() if isinstance(value, str) else ""
            if len(value) > LONG or "\n" in value or "\r" in value or "\0" in value:
                raise ToolRefused(f"{need['name']} has to be one line.")
            if need["choices"] and value and value not in need["choices"]:
                raise ToolRefused(f"{need['name']} has to be one of the choices.")
            value = value or had.get(need["name"], "") or need["default"]
            if value:
                out[need["name"]] = value
        return out

    def add(self, source, what, values) -> dict:
        """Begin to set a tool up. When something has to be filled in first, that is the answer, and nothing was begun."""
        self._free()
        if len(self.all) >= MOST_TOOLS:
            raise ToolRefused(f"There are {MOST_TOOLS} tools already. Remove one first.")
        if source == "vetted":
            plan = next((one for one in VETTED if one["id"] == what), None)
        elif source == "found":
            plan = self.found.get(what) if isinstance(what, str) else None
        elif source == "hand":
            plan = by_hand(what)
        elif source == "plan":  # what is meant by a text typed by hand, and nothing is begun
            plan = by_hand(what)
            return {"asks": {**self._plan({"id": "", **plan}), "filled": sorted(plan["values"])}}
        else:
            plan = None
        if plan is None:
            raise ToolRefused("That tool is not in the list any more. Search again.")
        if not plan["run"]:
            raise ToolRefused(plan.get("why") or "KOMET cannot run that tool.")
        if not self.internet:
            raise ToolRefused("KOMET's internet is off. Turn it on under Switches, then add the tool.")
        if source == "vetted" and any(one.get("vetted") == what for one in self.all.values()):
            raise ToolRefused("That tool is here already.")
        filled = self._values(plan["needs"], values, plan.get("values") or {})
        asks = [need for need in plan["needs"] if need["must"] and not filled.get(need["name"])]
        if asks or (values is None and plan["needs"]):
            return {"asks": {**self._plan({"id": "", **plan}), "filled": sorted(filled)}}
        name = slug(plan["title"] if source != "vetted" else plan["id"], {*self.all, *OWN})
        self.all[name] = {"title": plan["title"], "about": plan.get("about", ""), "by": plan.get("by", ""), "site": plan.get("site", ""),
                          "run": plan["run"],
                          "needs": plan["needs"], "values": filled, "from": source, "vetted": plan["id"] if source == "vetted" else "",
                          "want": plan.get("use"), "ask": plan.get("ask", ""), "key": plan.get("key") is True,
                          "on": plan.get("default") is True, "use": [], "actions": [], "state": "installing", "text": "Fetching it…"}
        self._keep()
        self._begin(name, fetch=True)
        return {"added": name}

    def _begin(self, name: str, *, fetch: bool) -> None:
        self.task = asyncio.get_running_loop().create_task(self._set_up(name, fetch))

    def _say(self, name: str, **change) -> None:
        if name in self.all:
            self.all[name].update(change)
            self._keep()

    async def _tell(self, name: str) -> None:
        one = self.all[name]
        await self.engine.tool_told(name, {**{key: one[key] for key in ("title", "run", "values", "on", "use")}, "zone": self.zone})

    async def _set_up(self, name: str, fetch: bool) -> None:
        """Fetch it, start it once, and see what it can do."""
        try:
            await self._tell(name)
            for step, text, wait in ((("install", "Fetching it…", 460),) if fetch else ()) + (("check", "Trying it…", 200),):
                self._say(name, state="installing", text=text)
                said = await self.engine.toolbox(step, name, wait=wait)
                if said.get("ok") is not True:
                    self._say(name, state="failed", text=str(said.get("why") or "That did not work.")[:600])
                    return
            one = self.all[name]
            one["actions"] = said["actions"]
            one["use"] = self._first(name, one)
            await self._tell(name)
            self._say(name, state="ready", text="" if one["use"] else "Choose under Customize what KOMET may do with it.")
        except (EngineError, KeyError, TypeError) as exc:
            log.warning("a tool could not be set up: %s", type(exc).__name__)
            self._say(name, state="failed", text="The agent engine did not answer. Try again.")

    def _first(self, name: str, one: dict) -> list[str]:
        """What is on: what was chosen before, else what was tried with KOMET, else the first few that only read."""
        there = {action["name"]: action for action in one["actions"]}
        wanted = [action for action in one["use"] if action in there] or [action for action in one.get("want") or [] if action in there] \
            or [action["name"] for action in one["actions"] if not action["changes"]][:FIRST]
        count, room = self.used(but=name) if one["on"] else (0, 0)
        out = []
        for action in wanted:
            count, room = count + 1, room + there[action]["room"]
            if count > MOST_ACTIONS or room > self.most:
                break
            out.append(action)
        return out

    def _one(self, name) -> dict:
        one = self.all.get(name) if isinstance(name, str) else None
        if one is None:
            raise ToolRefused("That tool is not here any more.")
        return one

    async def change(self, name, *, on=None, use=None, values=None, title=None) -> None:
        self._free()
        one = self._one(name)
        now = {"on": one["on"] if on is None else on is True, "use": one["use"]}
        if use is not None:
            there = [action["name"] for action in one["actions"]]
            if not isinstance(use, list) or any(action not in there for action in use):
                raise ToolRefused("That tool cannot do that.")
            now["use"] = [action for action in there if action in use]
        if title is not None:
            title = " ".join(title.split()) if isinstance(title, str) else ""
            if not 0 < len(title) <= 60:
                raise ToolRefused("A name has 1 to 60 characters.")
            now["title"] = title
        if now["on"] or use is not None:
            count, room = self.used(but=name) if now["on"] else (0, 0)
            rooms = {action["name"]: action["room"] for action in one["actions"]}
            count, room = count + len(now["use"]), room + sum(rooms[action] for action in now["use"])
            had, held = self.used() if now["on"] else (0, 0)
            if (count > MOST_ACTIONS and count > had) or (room > self.most and room > held):  # fewer than now is always allowed
                raise ToolRefused("That is more than the model can keep apart. Turn off actions you do not need, here or in another tool.")
        filled = self._values(one["needs"], values, one["values"]) if values is not None else one["values"]
        again = filled != one["values"]
        before = dict(one)
        one.update(now, values=filled)
        try:
            await self._tell(name)
        except EngineError:
            self.all[name] = before
            raise
        self._keep()
        if again:
            self._begin(name, fetch=False)

    def again(self, name) -> None:
        self._free()
        self._one(name)
        if not self.internet:
            raise ToolRefused("KOMET's internet is off. Turn it on under Switches first.")
        self._begin(name, fetch=True)
        self._say(name, state="installing", text="Fetching it…")

    async def remove(self, name) -> None:
        self._free()
        self._one(name)
        await self.engine.toolbox("remove", name)
        del self.all[name]
        self._keep()


def routes(hub: FastAPI, tools: Tools | None, *, account_of, body_of, remote, refuse) -> None:
    def answer(body: dict) -> JSONResponse:
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    async def administrator(request: Request, *, change: bool, quiet: bool = False):
        account = await account_of(request, change=change, quiet=quiet)
        if not account.is_admin:
            raise refuse(403, "Tools are the administrator's.")
        if tools is None:
            raise refuse(404, "This KOMET takes no added tools.")

    @hub.get("/api/tools")
    async def list_tools(request: Request):
        await administrator(request, change=False, quiet=True)
        return answer({**tools.state(), "may": not remote(request.scope)})

    @hub.post("/api/tools")
    async def change_tools(request: Request):
        """{"do": "search", "words"}, {"do": "add", "from", "what", "values"}, {"do": "change", "id", "on"?, "use"?, "values"?, "title"?},
        {"do": "again" | "remove", "id"}. At this computer only."""
        await administrator(request, change=True)
        if remote(request.scope):
            raise refuse(403, "Tools are added and changed at the computer KOMET runs on.")
        data = await body_of(request)
        does = data.get("do")
        try:
            if does == "search":
                return answer(await tools.search(data.get("words")))
            async with tools.lock:
                if does == "add":
                    return answer(tools.add(data.get("from"), data.get("what"), data.get("values")) | tools.state() | {"may": True})
                if does == "change":
                    await tools.change(data.get("id"), **{key: data[key] for key in ("on", "use", "values", "title") if key in data})
                elif does == "again":
                    tools.again(data.get("id"))
                elif does == "remove":
                    await tools.remove(data.get("id"))
                else:
                    raise refuse(400, "There is no such thing to do.")
            return answer({**tools.state(), "may": True})
        except ToolRefused as exc:
            raise refuse(409, str(exc)) from None
