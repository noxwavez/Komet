"""The hub's only door to the agent engine (OpenHands agent server).

The engine is never published to the host: komet-core reaches it on an internal network and holds its
key. The key is sent in one header and is never logged, returned or put in an error. Errors are fixed
texts; an engine answer body never reaches a caller as an error. Nothing is sent a second time: when
it is not known whether the engine took a request, the caller is told so.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import secrets
import shlex
import struct
import uuid
from urllib.parse import urlsplit

import httpx

log = logging.getLogger(__name__)
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
PAGE = 100
MAX_PAGES = 200
MAX_FILES, MAX_PATH = 500, 400
RECORDS = 400  # commands of komet-core's own the engine keeps a record of before the records are cleared (two small files each)
TOOLBOX, TOOLS_FOLDER = "python3 /opt/komet/toolbox.py", "/workspace/.komet-tools"
READER = "python3 /opt/komet/doctext.py"  # in the engine's image (services/komet-engine/Dockerfile)
MEASURED = 6000  # characters of what was measured that KOMET is given
MEASURE = "check-document"  # also in the image, and the agent's to use: what a document really has
PAGER = "python3 /opt/komet/docpages.py"  # the same for its layout: the document's first pages as pictures in a folder
PAGES_FOLDER = "/tmp/komet-pages"  # noqa: S108  in the engine's container, outside every conversation's folder
MAX_WORDS, MAX_SAVED = 500_000, 64 * 1024 * 1024  # bytes of what drawn pages say; of a document's whole PDF
MAX_SHEETS, MAX_SHEET, MAX_SHEETS_BYTES = 10, 3 * 1024 * 1024, 24 * 1024 * 1024  # pages of one document that are fetched; the bytes of one; of all
STAMP = re.compile(r"[0-9a-f]{1,32}-[0-9a-f]{1,16}")  # what the engine's program says a file is right now
HAND = "python3 /opt/komet/browsershot.py"  # the same: which conversation holds the engine's one browser
COPIER = "python3 /opt/komet/copychat.py"  # the same: a copied conversation laid down with a folder of its own
COPYING = 120  # seconds the copy of a conversation and its files may take
HOME = "/workspace"  # where the copier is run: it is given every folder by name
FEED = "python3 /opt/komet/browserfeed.py"  # the same: what that browser shows, sent as it changes
SWEEP = "python3 /opt/komet/sweep.py"  # the same: lists and deletes the files of conversations (komet/hub/lifetime.py)
SWEEP_BYTES = 60_000  # of file names in one command: a command's longest word is 128 KB
BROWSER_PROFILE = "/tmp/komet-browser/profile"  # noqa: S108  in the engine's container, not here
MAX_LIVE, MAX_ABOUT = 2 * 1024 * 1024, 32 * 1024  # bytes of one picture of the feed, and of what is said with it
FEED_BEAT, FEED_SILENT = 4.0, 15.0  # seconds between two signs that the feed is read; without a word from it, it is broken
FOLDER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,80}")  # one level of the workspace: an account's id, a conversation's, project-<id>
# Regular files only (a link is not listed); the engine's own record of the folder (.git) and tools' caches left out.
LIST = ("find . \\( -name .git -o -name __pycache__ -o -name .pytest_cache -o -name node_modules -o -name .venv \\) -prune"
        " -o -type f -printf '%s\\t%T@\\t%P\\n' 2>/dev/null | head -n " + str(MAX_FILES + 1))
# A file KOMET was writing anew when the engine was stopped waits beside the folders (services/komet-engine/anew.py): back first.
LIST = "[ ! -d /workspace/.komet-aside ] || python3 /opt/komet/anew.py --settle >/dev/null 2>&1 </dev/null; " + LIST

# Removing one file ($1 its directory, $2 the folder, $3 its name with ./ before it): 3 when there is no such file there.
REMOVE = ('cd -P -- "$1" 2>/dev/null || exit 3; case "$(pwd -P)/" in "$2"/*) ;; *) exit 3 ;; esac; '
          '[ -f "$3" ] && [ ! -L "$3" ] || exit 3; rm -f -- "$3" && [ ! -e "$3" ] && [ ! -L "$3" ]')
# The first name nothing in the folder has ($1 the name before its ending, $2 the ending): 3 after 999 tries.
FREE = ('n=1; name="$1$2"; while [ -e "./$name" ] || [ -L "./$name" ]; do n=$((n+1)); [ "$n" -gt 999 ] && exit 3; '
        'name="$1 ($n)$2"; done; printf %s "$name"')


def relative(path) -> str:
    """A path inside a conversation's folder as the page may name it; raises EngineError for anything else."""
    if (not isinstance(path, str) or not 0 < len(path) <= MAX_PATH or path.startswith("/") or "\\" in path
            or any(ch < " " or ch == "\x7f" for ch in path)):
        raise EngineError("That is not a file in this conversation.")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts) or parts[0] == ".git":
        raise EngineError("That is not a file in this conversation.")
    return path

HELD = re.compile(r"/api/conversations/[0-9a-f-]{36}(?=/|$)")  # the conversation a path is about


# web_search and web_pictures: the engine starts KOMET's own small program for each conversation that may use the internet.
# It works in the conversation's folder, which only the start knows (`start` below, for a new conversation, a copy,
# a moved one and a specialist's alike). The proxy is named here because the engine hands a tool's program none of its own
# environment, and gives none out again when the conversation is copied.
WEB, PROXY = "web", "http://komet-egress:3128"


def web_tools(folder: str = "/workspace", internet: bool = True) -> dict:
    return {WEB: {"command": "python3", "args": ["/opt/komet/webtools.py", folder, PROXY if internet else "-"]}}


ADDED = "tools"  # what the person added in Settings, Tools (komet/hub/tools.py), behind one small program of KOMET's


CHAT = "@"  # before a conversation's id: the program looks there first for what was chosen in it (`choose` below)


def added_tools(tools, internet: bool, folder: str = "/workspace", conversation: str = "") -> dict:
    """`tools`: "web" for KOMET's own web tools, and the ids of added ones."""
    return {ADDED: {"command": "python3", "args": ["/opt/komet/toolbox.py", "serve", folder, PROXY if internet else "-", CHAT + conversation, *tools]}}


def in_folder(agent: dict, folder: str, conversation: str = "") -> dict:
    """The agent with its web tools and added tools, if it has them, working in this folder as this conversation."""
    given = agent.get("mcp_config")
    if not isinstance(given, dict):
        return agent
    given = dict(given)
    if WEB in given:
        given |= web_tools(folder, (given[WEB].get("args") or [""])[-1] != "-")
    words = (given.get(ADDED) or {}).get("args")
    if isinstance(words, list) and len(words) > 4:
        given |= added_tools(words[5:], words[3] == PROXY, folder, conversation)
    return {**agent, "mcp_config": given}


class EngineError(RuntimeError):
    """`uncertain` is True when the engine may have taken the request (it was sent and no answer was read)."""

    def __init__(self, text: str, *, uncertain: bool = False, missing: bool = False):
        super().__init__(text)
        self.uncertain, self.missing = uncertain, missing


class Engine:
    def __init__(self, base_url: str, key: str, *, transport=None, timeout: float = 30.0, socket=None, door=None):
        parsed = urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
            raise ValueError("An engine address is required.")
        if not isinstance(key, str) or len(key) < 32:
            raise ValueError("An engine key of at least 32 characters is required.")
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), headers={"X-Session-API-Key": key}, timeout=timeout,
                                         transport=transport, follow_redirects=False, trust_env=False)
        # The engine's event socket, for what the model is writing right now (listen). The key goes in the same header as
        # everywhere else, never in the address. `socket` stands in for the connection in tests.
        self._socket_url = ("wss" if parsed.scheme == "https" else "ws") + "://" + parsed.netloc + parsed.path.rstrip("/")
        self._socket_headers, self._socket = {"X-Session-API-Key": key}, socket
        # The door of the browser's feed: another port of the same host, on the same closed network. `door` stands in for it in tests.
        self._host, self._door = parsed.hostname, door or asyncio.open_connection
        self.steps = lambda: 60  # the most steps of one turn, for a conversation begun now (Settings, Advanced: komet/hub/advanced.py)
        self._gate, self._running, self._recorded = asyncio.Lock(), 0, RECORDS  # the first command clears what an earlier run left

    async def close(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, path: str, *, json=None, params=None, ok=(200,), mutation: bool = False, wait: float | None = None):
        try:
            response = await self._client.request(method, path, json=json, params=params, timeout=wait or httpx.USE_CLIENT_DEFAULT)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.UnsupportedProtocol):
            raise EngineError("The agent engine is not reachable.") from None
        except httpx.HTTPError:
            raise EngineError("The agent engine did not answer.", uncertain=mutation) from None
        if response.status_code == 404:
            if (held := HELD.match(path)) and (method, path) != ("GET", held[0]) and await self._still_held(held[0]):
                raise EngineError("KOMET was cut off a moment ago and is opening this conversation again. Try again in a minute.")
            raise EngineError("The agent engine does not have that conversation.", missing=True)
        if response.status_code not in ok:
            raise EngineError("The agent engine refused the request.")
        try:
            return response.json()
        except ValueError:
            raise EngineError("The agent engine gave an answer that could not be read.", uncertain=mutation) from None

    async def _still_held(self, conversation: str) -> bool:
        """Whether the engine has this conversation on disk and does not work with it yet. An engine that was killed, not
        stopped, leaves its mark on its conversations for up to 45 seconds; one in a new container waits for that and
        answers 404 meanwhile (seen; the same container started again, as after a power cut, does not wait). That is not
        "gone": a deletion believing so would leave the conversation's words behind."""
        try:
            there = await self._client.get(conversation)
            return there.status_code == 200 and (await self._client.get(f"{conversation}/events/search", params={"limit": 1})).status_code == 404
        except httpx.HTTPError:
            return False

    @staticmethod
    def _id(conversation_id) -> str:
        if not isinstance(conversation_id, str) or not UUID.fullmatch(conversation_id):
            raise EngineError("That is not a conversation.")
        return conversation_id

    async def alive(self) -> bool:
        try:
            await self._call("GET", "/alive")
        except EngineError:
            return False
        return True

    async def start(self, conversation_id: str, *, working_dir: str, agent: dict, hooks: dict | None = None,
                    max_iterations: int | None = None, first: tuple[str, str] | None = None) -> None:
        """`agent` and `hooks` are what komet/hub/agent.py made; nothing of them comes from the page. `first` is
        (text, message id) of a message the conversation starts work on at once: one request, so there is no moment
        in which it exists without its task (a specialist's conversation, komet/hub/team.py)."""
        body = {
            "conversation_id": self._id(conversation_id),
            "workspace": {"kind": "LocalWorkspace", "working_dir": working_dir},
            "agent": in_folder(agent, working_dir, self._id(conversation_id)), "max_iterations": max_iterations or self.steps(), "autotitle": False,
        }
        if hooks:
            body["hook_config"] = hooks
        if first:
            body["initial_message"] = {"role": "user", "content": [{"type": "text", "text": first[0]}], "run": True, "message_id": first[1]}
        await self._call("POST", "/api/conversations", json=body, ok=(200, 201), mutation=True)

    async def fork(self, source: str, fresh: str, *, folder: str, working_dir: str, files: str | None, agent, hooks: dict,
                   event: str | None = None, max_iterations: int | None = None) -> dict:
        """Copy a conversation under the id `fresh`, working in `working_dir`: all of it, or up to and with `event`.

        The engine copies the events; its copy would go on working in the original's folder, so it is only a passing
        one: KOMET's own program (services/komet-engine/copychat.py) writes it down again with the new folder's name
        and, with `files`, copies the files there. Then the conversation is started like any other, with its folder
        and the guard, and the engine takes the history up. `agent` makes the new agent from the original's.
        Returns what the program said and `last`, the last copied event. After a failure nothing of it is left."""
        passing = self._passing(fresh)
        body = {"id": passing, "reset_metrics": False} | ({"from_event_id": event} if event else {})
        laid = started = False
        try:
            try:
                made = await self._call("POST", f"/api/conversations/{self._id(source)}/fork", json=body, ok=(200, 201), mutation=True, wait=120)
                theirs = agent(made.get("agent") if isinstance(made, dict) else None)
                if theirs is None:
                    raise EngineError("The agent engine gave a copy that could not be read.")
                laid = True
                said = await self.copier(passing, self._id(fresh), folder, working_dir, *([files] if files else []))
                try:
                    said = {"files": said["files"], "copied": int(said["copied"]), "left": int(said["left"])}
                except (ValueError, KeyError, TypeError):
                    raise EngineError("The copy could not be made.") from None
            finally:  # the passing copy goes, whatever came of it; its folder is the original's and is not touched
                try:
                    await self.delete(passing)
                except EngineError as exc:
                    if not exc.missing:
                        log.warning("a passing copy of a conversation could not be removed from the engine")
            started = True
            await self.start(fresh, working_dir=working_dir, agent=theirs, hooks=hooks, max_iterations=max_iterations)
            events = await self.events(fresh)
            if not events or not isinstance(events[-1].get("id"), str):
                raise EngineError("The copy came out empty.")
            return {**said, "last": events[-1]["id"], "seen": {one["id"] for one in events if isinstance(one.get("id"), str)}}
        except BaseException:
            if laid:
                await self.unfork(fresh, files, started=started)
            raise

    async def copier(self, *words: str) -> dict:
        """KOMET's own program for copied and moved conversations, run in the engine; what it said, or EngineError."""
        code, out = await self._bash(" ".join([COPIER, *(shlex.quote(word) for word in words)]), HOME, COPYING)
        try:
            said = json.loads(out.strip().splitlines()[-1]) if code == 0 else None
        except (ValueError, IndexError):
            said = None
        if not isinstance(said, dict):
            raise EngineError("The copy could not be made.")
        return said

    async def toolbox(self, *words: str, wait: int = 60) -> dict:
        """KOMET's program for added tools (services/komet-engine/toolbox.py), run in the engine: what it said. No key is ever in `words`:
        the engine writes down the commands komet-core runs."""
        code, out = await self._bash(" ".join([TOOLBOX, *(shlex.quote(word) for word in words)]), HOME, wait)
        try:
            said = json.loads(out.strip().splitlines()[-1]) if code == 0 else None
        except (ValueError, IndexError):
            said = None
        if not isinstance(said, dict):
            raise EngineError("The agent engine did not answer.")
        return said

    async def tool_told(self, tool: str, told: dict) -> None:
        """What a tool is started with, its keys too, as a file only the engine's user reads."""
        await self._bash(f"mkdir -p -m 700 {TOOLS_FOLDER}/{shlex.quote(tool)}", HOME)
        response = await self._client.post("/api/file/upload", params={"path": f"{TOOLS_FOLDER}/{tool}/tool.json"},
                                           files={"file": ("upload", json.dumps(told).encode(), "application/octet-stream")}, timeout=30.0)
        if response.status_code not in (200, 201):
            raise EngineError("The agent engine did not take the tool's settings.")

    async def choose(self, conversation_id: str, tools) -> None:
        """Which tools a conversation has, laid down for the programs that give them (toolbox.py, guard.py)."""
        chat = self._id(conversation_id).replace("-", "")
        await self._bash(f"mkdir -p -m 700 {TOOLS_FOLDER}/.chats", HOME)
        response = await self._client.post("/api/file/upload", params={"path": f"{TOOLS_FOLDER}/.chats/{chat}.json"},
                                           files={"file": ("upload", json.dumps({"tools": list(tools)}).encode(), "application/octet-stream")},
                                           timeout=30.0)
        if response.status_code not in (200, 201):
            raise EngineError("The agent engine did not take the choice of tools.")

    async def reload(self, conversation_id: str) -> None:
        """The engine lets go of a conversation nothing runs in and takes it up again with the next message: only then does it ask
        its programs anew which tools there are. Looked at with this engine: nothing that was said is lost."""
        try:
            await self._call("POST", f"/api/conversations/{self._id(conversation_id)}/archive", ok=(200, 201), mutation=True)
        finally:
            await self.wake(conversation_id)

    async def wake(self, conversation_id: str) -> None:
        await self._call("POST", f"/api/conversations/{self._id(conversation_id)}/unarchive", ok=(200, 201), mutation=True)

    async def unchoose(self, conversation_id: str) -> None:
        with contextlib.suppress(EngineError):
            await self._bash(f"rm -f {TOOLS_FOLDER}/.chats/{self._id(conversation_id).replace('-', '')}.json", HOME)

    async def use_model(self, conversation_id: str, llm: dict) -> None:
        """The conversation goes on with another model; what makes its summaries does too (looked at with this engine)."""
        await self._call("POST", f"/api/conversations/{self._id(conversation_id)}/switch_llm", json={"llm": llm}, ok=(200, 201), mutation=True)

    async def copy(self, source: str, passing: str) -> None:
        """The engine's own copy of a whole conversation under another id. It works in the source's folder still."""
        await self._call("POST", f"/api/conversations/{self._id(source)}/fork", json={"id": self._id(passing), "reset_metrics": False},
                         ok=(200, 201), mutation=True, wait=120)

    async def info(self, conversation_id: str) -> dict:
        """What the engine says of a conversation: its folder and its agent, with the key left out."""
        data = await self._call("GET", f"/api/conversations/{self._id(conversation_id)}")
        if not isinstance(data, dict):
            raise EngineError("The agent engine gave an answer that could not be read.")
        return data

    @staticmethod
    def _passing(fresh: str) -> str:
        """The passing copy's id, made from the fork's: one that a stopped komet-core left can still be found."""
        return str(uuid.uuid5(uuid.UUID(fresh), "komet-passing-copy"))

    async def unfork(self, fresh: str, files: str | None, *, started: bool = True) -> None:
        """Take away what a fork that did not become whole left in the engine. Never raises: the fork failed already."""
        try:
            for one in (fresh, self._passing(fresh)) if started else ():
                try:
                    await self.delete(one)
                except EngineError as exc:
                    if not exc.missing:
                        raise
            await self._bash(" ".join([COPIER, "--drop", self._id(fresh), *([shlex.quote(files)] if files else [])]), HOME, COPYING)
        except EngineError:
            log.warning("what a failed copy of a conversation left in the engine could not be removed")

    async def send(self, conversation_id: str, text: str, message_id: str, *, sender: str | None = None) -> None:
        """`message_id` becomes the saved event's id, and the engine saves an id once. `sender` names the conversation
        a message comes from when it is not the person's: the engine then tells the model so itself."""
        body = {"role": "user", "content": [{"type": "text", "text": text}], "run": True, "message_id": message_id}
        if sender is not None:
            body["sender_conversation_id"] = self._id(sender)
        await self._call("POST", f"/api/conversations/{self._id(conversation_id)}/events", json=body, mutation=True)

    async def status(self, conversation_id: str) -> str:
        data = await self._call("GET", f"/api/conversations/{self._id(conversation_id)}")
        value = data.get("execution_status") if isinstance(data, dict) else None
        return value if isinstance(value, str) and re.fullmatch(r"[a-z_]{1,40}", value) else "unknown"

    async def statuses(self, conversation_ids: list[str]) -> dict[str, str | None]:
        """The status of several conversations by one request; None for one the engine does not have."""
        ids = [self._id(one) for one in conversation_ids]
        data = await self._call("GET", "/api/conversations", params={"ids": ids})
        if not isinstance(data, list):
            raise EngineError("The agent engine gave an answer that could not be read.")
        found = {item.get("id"): item.get("execution_status") for item in data if isinstance(item, dict)}
        return {one: found.get(one) if isinstance(found.get(one), str) else None for one in ids}

    async def answer(self, conversation_id: str) -> str:
        """The last answer the agent of a conversation gave, as the engine holds it; empty when it gave none."""
        data = await self._call("GET", f"/api/conversations/{self._id(conversation_id)}/agent_final_response")
        value = data.get("response") if isinstance(data, dict) else None
        return value if isinstance(value, str) else ""

    async def working(self) -> list[str]:
        """The ids of the conversations the engine is running right now (a page of them: one model, so there are few)."""
        data = await self._call("GET", "/api/conversations/search", params={"status": "running", "limit": PAGE})
        items = data.get("items") if isinstance(data, dict) else None
        found = [item.get("id") for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        return [name for name in found if isinstance(name, str) and UUID.fullmatch(name)]

    async def running(self) -> int:
        """How many conversations have a turn running right now, whoever's they are. One model serves this computer,
        so the scheduler of tasks (komet/hub/tasks.py) starts nothing while this is above zero."""
        data = await self._call("GET", "/api/conversations/count", params={"status": "running"})
        if not isinstance(data, int) or isinstance(data, bool) or data < 0:
            raise EngineError("The agent engine gave an answer that could not be read.")
        return data

    async def pause(self, conversation_id: str) -> None:
        await self._call("POST", f"/api/conversations/{self._id(conversation_id)}/pause", mutation=True)

    async def interrupt(self, conversation_id: str) -> bool:
        """Stop at once: the engine hangs up on the model and ends a running command. True when it did (also when there
        was nothing to stop); False when it could not and was asked to stop after the step in the making instead."""
        try:
            await self._call("POST", f"/api/conversations/{self._id(conversation_id)}/interrupt", mutation=True, wait=10.0)
        except EngineError:
            await self.pause(conversation_id)
            return False
        return True

    async def delete(self, conversation_id: str) -> None:
        await self._call("DELETE", f"/api/conversations/{self._id(conversation_id)}", ok=(200, 204), mutation=True)

    async def listen(self, conversation_id: str):
        """The engine's events for one conversation as they happen, each a dict, until the engine closes the socket.

        Used only for the pieces of an answer while it is written (StreamingDeltaEvent), which the engine keeps nowhere:
        what a conversation holds is always read with `events`. Raises EngineError when the socket cannot be opened.
        """
        url = f"{self._socket_url}/sockets/events/{self._id(conversation_id)}"
        connect = self._socket
        if connect is None:
            from websockets.asyncio.client import connect  # imported here: a hub that never streams does not need it
        try:
            async with connect(url, additional_headers=self._socket_headers, max_size=4 * 1024 * 1024, open_timeout=10, proxy=None) as socket:
                async for raw in socket:
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        yield event
        except (OSError, TimeoutError, ValueError):
            raise EngineError("The agent engine's event socket is not reachable.") from None
        except Exception as exc:  # the socket library's own errors (refused, closed in the middle): fixed text, nothing of theirs
            if type(exc).__module__.split(".")[0] != "websockets":
                raise
            raise EngineError("The agent engine's event socket closed.") from None

    async def events(self, conversation_id: str, *, since: str | None = None) -> list[dict]:
        """Raw events in time order, from `since` (an event timestamp, inclusive) or from the start."""
        path, out, page = f"/api/conversations/{self._id(conversation_id)}/events/search", [], None
        for _ in range(MAX_PAGES):
            params = {"limit": PAGE, "sort_order": "TIMESTAMP"}
            if since:
                params["timestamp__gte"] = since
            if page:
                params["page_id"] = page
            data = await self._call("GET", path, params=params)
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                raise EngineError("The agent engine gave an answer that could not be read.")
            out.extend(item for item in items if isinstance(item, dict))
            page = data.get("next_page_id")
            if not isinstance(page, str) or not page:
                break
        return out

    async def event(self, conversation_id: str, event_id: str) -> dict:
        """One raw event of a conversation, by its id (for the picture of a page it holds)."""
        if not isinstance(event_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", event_id):
            raise EngineError("That is not an event.", missing=True)
        data = await self._call("GET", f"/api/conversations/{self._id(conversation_id)}/events/{event_id}")
        if not isinstance(data, dict):
            raise EngineError("The agent engine gave an answer that could not be read.")
        return data

    async def browser_feed(self, folder: str):
        """What the engine's browser shows, as it changes, for the conversation of this folder: ({"open", "url", "title"},
        a JPEG or nothing), one after the other. `open` is false while the conversation does not hold the browser or none
        is open; the feed goes on, and says so when that changes. KOMET's own program in the engine sends it
        (services/komet-engine/browserfeed.py) and asks before every picture whose the browser is. It opens a door on
        the engine's network for one visit and tells its number and a key in the answer; the byte sent every
        FEED_BEAT seconds is what keeps it running, so it ends by itself when this is no longer read."""
        code, out = await self._bash(f"{FEED} {shlex.quote(folder)}", folder)
        try:
            said = json.loads(out.strip().splitlines()[-1]) if code == 0 else {}
            port, key = said["port"], said["key"]
        except (ValueError, IndexError, KeyError, TypeError):
            raise EngineError("The agent engine gave no view of its browser.") from None
        if type(port) is not int or not 0 < port < 65536 or not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
            raise EngineError("The agent engine gave no view of its browser.")
        writer, beat = None, None
        try:
            async with asyncio.timeout(5):
                reader, writer = await self._door(self._host, port)
            writer.write(key.encode())

            async def beats():
                while True:
                    await asyncio.sleep(FEED_BEAT)
                    writer.write(b".")
                    await writer.drain()

            beat = asyncio.get_running_loop().create_task(beats())
            while True:
                async with asyncio.timeout(FEED_SILENT):
                    words, size = struct.unpack(">II", await reader.readexactly(8))
                    if words > MAX_ABOUT or size > MAX_LIVE:
                        raise EngineError("The view of the browser was too large.")
                    about, picture = json.loads(await reader.readexactly(words)), await reader.readexactly(size)
                if not isinstance(about, dict) or (picture and not picture.startswith(b"\xff\xd8\xff")):
                    raise EngineError("The view of the browser could not be read.")
                is_open = about.get("open") is True
                words_of = {name: about[name][:2000] if is_open and isinstance(about.get(name), str) else "" for name in ("url", "title")}
                yield {"open": is_open, **words_of}, picture if is_open else b""
        except (OSError, TimeoutError, ValueError, asyncio.IncompleteReadError):
            raise EngineError("The view of the browser broke off.") from None
        finally:
            if beat is not None:
                beat.cancel()
                await asyncio.gather(beat, return_exceptions=True)
            if writer is not None:
                writer.close()

    async def browser_rest(self, folder: str) -> None:
        """A turn that used the browser has ended: the conversation keeps its tabs for its next turn but no longer
        keeps other conversations out of the engine's one browser (services/komet-engine/browsershot.py)."""
        await self._bash(f"{HAND} --rest {shlex.quote(folder)}", folder)

    async def _bash(self, command: str, folder: str, seconds: int = 20) -> tuple[int, str]:
        """A command komet-core wrote itself, run in a conversation's folder. Nothing of the page is in it unquoted."""
        await self._tidy()
        self._running += 1
        try:
            # A command given longer than the usual is also waited for longer than the usual answer is.
            data = await self._call("POST", "/api/bash/execute_bash_command", json={"command": command, "cwd": folder, "timeout": seconds},
                                    wait=seconds + 15 if seconds > 20 else None)
        finally:
            self._running -= 1
        code, out = (data.get("exit_code"), data.get("stdout")) if isinstance(data, dict) else (None, None)
        return (code if isinstance(code, int) else -1), (out if isinstance(out, str) else "")

    async def _tidy(self) -> None:
        """The engine writes down every command komet-core runs and never throws a record away. After RECORDS commands
        they are cleared, with the engine's own call, at a moment when no command of komet-core's is under way; one
        that arrives meanwhile waits. These are not the agent's commands: those are part of a conversation."""
        async with self._gate:
            self._recorded += 1
            if self._recorded <= RECORDS or self._running:
                return
            self._recorded = 0
            try:
                await self._call("DELETE", "/api/bash/bash_events")
            except EngineError:
                pass  # the command itself says what is wrong with the engine; the records wait for the next round

    async def files(self, folder: str) -> tuple[list[dict], bool]:
        """The files of a conversation's folder: (path, size, modified) by path, and whether there are more."""
        code, out = await self._bash(LIST, folder)
        if code != 0:
            return [], False
        found = []
        for line in out.split("\n"):
            size, _, rest = line.partition("\t")
            stamp, _, path = rest.partition("\t")
            try:
                found.append({"path": relative(path), "size": int(size), "modified": float(stamp)})
            except (EngineError, ValueError):
                continue  # an empty line, or a name the page could not ask for
        more = len(found) > MAX_FILES
        return sorted(found[:MAX_FILES], key=lambda item: item["path"].lower()), more

    async def _inside(self, folder: str, path: str) -> str:
        """Where a file of the folder really is. A name that is not there, or a link that leads out of the folder, is refused."""
        wanted = f"{folder}/{relative(path)}"
        code, out = await self._bash("realpath -e -- " + shlex.quote(wanted), folder)
        real = out.strip("\n")
        if code != 0 or not real.startswith(folder + "/") or "\n" in real:
            raise EngineError("The agent engine does not have that file.", missing=True)
        return real

    async def document_text(self, folder: str, path: str) -> tuple[int, str]:
        """What a document of the folder says: (the reader's exit code, what it printed).

        The document is opened inside the engine by KOMET's own reader (services/komet-engine/doctext.py), never
        by komet-core: 0 with the text, 3 with one line saying why not, anything else when the engine has no reader."""
        real = await self._inside(folder, path)
        return await self._bash(READER + " " + shlex.quote(real), folder)

    async def measure(self, folder: str, since: str, asked: str, *, office: bool, online: bool) -> str:
        """The documents of the folder that were written since a moment (as the engine writes it), measured against the
        person's words (services/komet-engine/check-document). "" when there are none, or the engine has no such program."""
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT[\d:.]{5,15}(?:Z|\+00:00)?", since):
            return ""
        words = base64.b64encode(asked.encode("utf-8", "replace")).decode()
        code, out = await self._bash(f"{MEASURE} --since {since} --asked {words}{' --office' if office else ''}{'' if online else ' --offline'}",
                                     folder, 60)
        return out.strip()[:MEASURED] if code == 0 else ""

    async def document_pages(self, folder: str, path: str, have: str | None = None, words: bool = False) -> tuple[int, str, list[bytes], str]:
        """A document of the folder as its first pages: (the exit code of the engine's program, what it printed, the pages
        as PNG pictures, and with `words` what those pages say).

        The document is laid out inside the engine by KOMET's own program (services/komet-engine/docpages.py), never
        by komet-core, into a folder of the engine's that komet-core names itself and removes again, whatever came of
        it. `have` is the stamp of the pictures the caller kept: the program then says "the same" instead of drawing
        them again. The only word of the page's in the command is the file's path, after it was found to be a real
        file of the folder."""
        real = await self._inside(folder, path)
        kept = f"{PAGES_FOLDER}/{secrets.token_hex(16)}"
        known = " " + have if isinstance(have, str) and STAMP.fullmatch(have) else ""
        try:
            code, printed = await self._bash(f"{PAGER} {shlex.quote(real)} {kept}{known}", folder, 45)
            if code != 0:
                return code, printed, [], ""
            try:
                said = json.loads(printed.strip().splitlines()[-1])
                count = 0 if said.get("same") is True else said["pages"]
            except (ValueError, IndexError, KeyError, AttributeError):
                return -1, "", [], ""
            if type(count) is not int or not 0 <= count <= MAX_SHEETS:
                return -1, "", [], ""
            pictures, total = [], 0
            for number in range(1, count + 1):
                try:
                    response = await self._client.get("/api/file/download", params={"path": f"{kept}/{number}.png"})
                except httpx.HTTPError:
                    raise EngineError("The agent engine did not answer.") from None
                total += len(response.content)
                if (response.status_code != 200 or len(response.content) > MAX_SHEET or total > MAX_SHEETS_BYTES
                        or not response.content.startswith(b"\x89PNG\r\n\x1a\n")):
                    return -1, "", [], ""
                pictures.append(response.content)
            said = await self._made(f"{kept}/text.txt", MAX_WORDS) if words and count else b""
            return code, printed, pictures, (said or b"").decode("utf-8", "replace")
        finally:
            try:
                await self._bash(f"rm -rf -- {kept} {kept}.work", folder)
            except EngineError:
                pass  # what went wrong above is what the caller hears; the engine's program clears old folders itself

    async def document_pdf(self, folder: str, path: str) -> tuple[int, str, bytes]:
        """A whole document of the folder as a PDF: (the exit code of the engine's program, what it printed, the PDF).
        Made and removed as the pages are (document_pages); nothing of it stays in the engine."""
        real = await self._inside(folder, path)
        kept = f"{PAGES_FOLDER}/{secrets.token_hex(16)}"
        try:
            code, printed = await self._bash(f"{PAGER} --pdf {shlex.quote(real)} {kept}", folder, 85)
            if code != 0:
                return code, printed, b""
            data = await self._made(f"{kept}/document.pdf", MAX_SAVED)
            return (code, printed, data) if data is not None and data.startswith(b"%PDF-") else (-1, "", b"")
        finally:
            try:
                await self._bash(f"rm -rf -- {kept} {kept}.work", folder)
            except EngineError:
                pass  # as in document_pages

    async def _made(self, path: str, limit: int) -> bytes | None:
        """A file the engine's program wrote for this call; None when it is not there or larger than it may be."""
        data = bytearray()
        try:
            async with self._client.stream("GET", "/api/file/download", params={"path": path}) as response:
                if response.status_code != 200:
                    return None
                async for block in response.aiter_bytes():
                    data += block
                    if len(data) > limit:
                        return None
        except httpx.HTTPError:
            raise EngineError("The agent engine did not answer.") from None
        return bytes(data)

    async def open_file(self, folder: str, path: str) -> httpx.Response:
        """A file of the folder as an open stream (the caller closes it). A link that leads out of the folder is refused."""
        real = await self._inside(folder, path)
        try:
            response = await self._client.send(self._client.build_request("GET", "/api/file/download", params={"path": real}), stream=True)
        except httpx.HTTPError:
            raise EngineError("The agent engine did not answer.") from None
        if response.status_code != 200:
            await response.aclose()
            raise EngineError("The agent engine does not have that file.", missing=True)
        return response

    async def archive(self, folder: str) -> httpx.Response:
        """The folder as a gzip archive, as an open stream (the caller closes it). Caches and the engine's own records are left out."""
        try:
            response = await self._client.send(self._client.build_request(
                "GET", "/api/file/archive", params={"path": folder, "format": "tar.gz", "use_default_excludes": "true"}, timeout=300.0), stream=True)
        except httpx.HTTPError:
            raise EngineError("The agent engine did not answer.") from None
        if response.status_code != 200:
            await response.aclose()
            raise EngineError("The agent engine gave no archive.")
        return response

    async def remove_folder(self, root: str, folder: str) -> bool:
        """Delete a conversation's or a project's folder with all that is in it; whether it is gone.

        Only a folder exactly two levels under `root` (the account's folder, then the conversation's or project's own),
        named in letters, digits and hyphens, is ever removed: never `root`, an account's folder or anything above them.
        A link standing where the folder was is taken away as a link; what it led to is not touched."""
        inside = folder[len(root) + 1:].split("/") if isinstance(folder, str) and folder.startswith(root + "/") else []
        if not root.startswith("/") or len(inside) != 2 or not all(FOLDER.fullmatch(part) for part in inside):
            raise EngineError("That is not a folder KOMET removes.")
        quoted = shlex.quote(folder)
        code, _ = await self._bash(f"rm -rf -- {quoted} && [ ! -e {quoted} ] && [ ! -L {quoted} ]", root)
        return code == 0

    @staticmethod
    def _account(root: str, account: str) -> str:
        """An account's folder in the workspace: one level under `root`, named as the hub names accounts. Never `root` itself."""
        if not isinstance(root, str) or not root.startswith("/") or root == "/" or not isinstance(account, str) or not FOLDER.fullmatch(account):
            raise EngineError("That is not a folder KOMET cleans up.")
        return f"{root}/{account}"

    async def sweep_list(self, root: str, account: str) -> dict[str, dict]:
        """What lies in each conversation's folder of an account: {conversation: {"files": [[path, size, date, stamp]], "more":
        whether anything Files does not list is there}}. A project's folder is not among them (services/komet-engine/sweep.py)."""
        code, out = await self._bash(f"{SWEEP} list {shlex.quote(self._account(root, account))}", "/", 60)  # `root` may not be there yet
        try:
            if code != 0:
                raise ValueError
            found = {}
            for one, held in json.loads(out).items():
                rows = [[path, int(size), float(date), int(stamp)] for path, size, date, stamp in held["files"] if isinstance(path, str) and path]
                if UUID.fullmatch(one):
                    found[one] = {"files": rows, "more": held["more"] is True}
            return found
        except (ValueError, TypeError, KeyError, AttributeError):
            raise EngineError("The agent engine did not say what files there are.") from None

    async def sweep_remove(self, root: str, account: str, conversation: str, files: dict[str, int]) -> dict:
        """Delete these files ({path: the stamp the list gave}) of one conversation's folder, and what else there holds their
        content. {"gone": paths, "left": paths, "size": bytes, "whole": whether all that had to go went}."""
        where, one = self._account(root, account), self._id(conversation)
        rounds, size = [[]], 0
        for path, stamp in files.items():
            size += len(json.dumps(path)) + 40
            if size > SWEEP_BYTES:
                rounds.append([])
                size = len(json.dumps(path)) + 40
            rounds[-1].append([path, stamp])
        done = {"gone": [], "left": [], "size": 0, "whole": True}
        for asked in rounds:
            code, out = await self._bash(f"{SWEEP} remove {shlex.quote(where)} {one} {shlex.quote(json.dumps(asked))}", "/", 60)
            try:
                if code != 0:
                    raise ValueError
                said = json.loads(out)
                known = {path for path, _ in asked}
                done["gone"] += [path for path in said["gone"] if path in known]
                done["left"] += [path for path in said["left"] if path in known]
                done["size"], done["whole"] = done["size"] + int(said["size"]), done["whole"] and said["whole"] is True
            except (ValueError, TypeError, KeyError):
                raise EngineError("The agent engine did not delete the files.") from None
        return done

    def forget_records(self) -> None:
        """The engine's records of komet-core's own commands (_tidy) are cleared before the next command, not after RECORDS."""
        self._recorded = RECORDS

    async def remove_file(self, folder: str, path: str) -> None:
        """Delete one file of the folder: a regular file at exactly that path, as the list of files shows it.

        The shell goes into the file's own directory by its real place first and that place must be inside the
        folder, so a link on the way that leads out is refused; then it removes a name in the directory it stands
        in. A link standing at the name is refused too (the list does not show links), and so is a directory.
        The path and the folder are arguments of the script, never part of its text."""
        name = relative(path)
        parent, _, last = f"{folder}/{name}".rpartition("/")
        words = " ".join(shlex.quote(word) for word in (parent, folder, "./" + last))
        code, _ = await self._bash(f"sh -c {shlex.quote(REMOVE)} komet-remove {words}", folder)
        if code == 3:
            raise EngineError("The agent engine does not have that file.", missing=True)
        if code != 0:
            raise EngineError("The agent engine did not remove the file.")

    async def free_name(self, folder: str, name: str) -> str:
        """The name itself when nothing at the top of the folder has it, else the first of `name (2).ext`,
        `name (3).ext`, ... that nothing has. A folder that is not there yet has nothing in it."""
        if "/" in relative(name):
            raise EngineError("That is not a file name.")
        dot = name.rfind(".")
        stem, ending = (name[:dot], name[dot:]) if dot > 0 else (name, "")
        code, out = await self._bash(f"sh -c {shlex.quote(FREE)} komet-free {shlex.quote(stem)} {shlex.quote(ending)}", folder)
        if code == 3:
            raise EngineError("There are too many files with that name.")
        free = out if code == 0 and out else name
        if free != name and (not free.startswith(stem + " (") or not free.endswith(")" + ending) or "/" in relative(free)):
            raise EngineError("The agent engine gave no name for the file.")
        return free

    async def put_file(self, folder: str, name: str, data: bytes) -> None:
        """A file given by the person, into the top of the folder. Sent once."""
        if "/" in relative(name):
            raise EngineError("That is not a file name.")
        await self.write_file(folder, name, data)

    async def write_file(self, folder: str, path: str, data: bytes) -> None:
        """A file into the folder at a path inside it (the engine makes the folders on the way). Sent once."""
        name = relative(path)
        try:
            response = await self._client.post("/api/file/upload", params={"path": f"{folder}/{name}"},
                                               files={"file": ("upload", data, "application/octet-stream")}, timeout=120.0)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            raise EngineError("The agent engine is not reachable.") from None
        except httpx.HTTPError:
            raise EngineError("The agent engine did not answer.", uncertain=True) from None
        if response.status_code != 200:
            raise EngineError("The agent engine refused the file.")
