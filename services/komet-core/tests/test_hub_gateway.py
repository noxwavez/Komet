"""The hub gateway: sign-in, local-host and same-page rules, server-held ownership, and what reaches the engine."""
import asyncio
import contextlib
import io
import json
import shlex
import tarfile

import httpx
import pytest
from fastapi import FastAPI

from komet.hub import accounts as accounts_module
from komet.hub.accounts import AccountStore
from komet.hub.agent import HOOKS, agent_spec
from komet.hub.app import COOKIE, create_hub, origins
from komet.hub.brain import BrainStore
from komet.hub.engine import Engine, in_folder
from komet.hub.keep import Keeper
from komet.hub.memory import MemoryStore
from komet.hub.settings import SettingsStore
from komet.hub.store import ConversationStore
from komet.hub.words import Words

ORIGIN = "http://localhost:3090"
KEY = "k" * 40
PASSWORD = "correct horse 42"
BROWSER = {"origin": ORIGIN, "content-type": "application/json"}


class FakeEngine:
    """The agent server's routes the hub uses, in memory. Records every call and checks the key."""

    def __init__(self):
        self.calls, self.conversations, self.fail = [], {}, {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["x-session-api-key"] == KEY
        is_json = request.headers.get("content-type", "") == "application/json"
        body = json.loads(request.content) if request.content and is_json else None
        path = request.url.path
        self.calls.append((request.method, path, body))
        failure = self.fail.get((request.method, path.rsplit("/", 1)[-1]))
        if failure == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if failure == "down":
            raise httpx.ConnectError("down", request=request)
        if isinstance(failure, int):
            return httpx.Response(failure, json={"detail": "secret engine detail " + KEY})
        if path.startswith(("/api/bash/", "/api/file/")):
            return self.folder_call(request, body)
        parts = path.strip("/").split("/")
        if path == "/alive":
            return httpx.Response(200, json={"status": "ok"})
        if request.method == "POST" and path == "/api/conversations":
            prompt = self._event("SystemPromptEvent", "agent", system_prompt={"text": "SYSTEM " + KEY})
            laid = getattr(self, "laid_down", {}).pop(body["conversation_id"], None)  # a copied history lying there is taken up
            self.conversations[body["conversation_id"]] = {"events": laid or [prompt], "status": "idle", "start": body}
            return httpx.Response(201, json={"id": body["conversation_id"]})
        if request.method == "GET" and path == "/api/conversations":  # several at once, null for one it does not have
            asked = request.url.params.get_list("ids")
            return httpx.Response(200, json=[{"id": one, "execution_status": self.conversations[one]["status"], "agent": {"llm": {"api_key": KEY}}}
                                             if one in self.conversations else None for one in asked])
        held = self.conversations.get(parts[2]) if len(parts) > 2 else None
        if held is None:
            return httpx.Response(404, json={"detail": "nope"})
        if request.method == "GET" and len(parts) == 3:
            return httpx.Response(200, json={"id": parts[2], "execution_status": held["status"], "workspace": held["start"]["workspace"],
                                             "agent": {**held["start"]["agent"], "llm": {**held["start"]["agent"]["llm"], "api_key": KEY}}})
        if request.method == "DELETE" and len(parts) == 3:
            del self.conversations[parts[2]]
            return httpx.Response(200, json={"success": True})
        if request.method == "POST" and parts[3:] == ["events"]:
            held["events"].append(self._event("MessageEvent", "user", llm_message={"role": "user", "content": body["content"]}))
            held["events"][-1]["id"] = body.get("message_id") or held["events"][-1]["id"]  # the event has the id it was sent with
            held["status"] = "running"
            return httpx.Response(200, json={"success": True})
        if request.method == "POST" and parts[3:] == ["fork"]:  # the events as they are, the folder the original's
            ids = [event["id"] for event in held["events"]]
            upto = ids.index(body["from_event_id"]) + 1 if body.get("from_event_id") else len(ids)
            self.conversations[body["id"]] = {"events": json.loads(json.dumps(held["events"][:upto])), "status": "idle", "start": held["start"]}
            told = held["start"]["agent"]
            return httpx.Response(201, json={"id": body["id"], "agent": {**told, "llm": {**told["llm"], "api_key": "**********"}}})
        if request.method == "POST" and parts[3:] == ["switch_llm"]:
            held["start"]["agent"] = {**held["start"]["agent"], "llm": body["llm"]}
            return httpx.Response(200, json={"success": True})
        if request.method == "POST" and parts[3:] == ["interrupt"]:  # nothing happens to one at rest
            if held["status"] == "running":
                held["status"] = "paused"
                held["events"].append(self._event("InterruptEvent", "user"))
            return httpx.Response(200, json={"success": True})
        if request.method == "POST" and parts[3:] == ["pause"]:
            held["status"] = "paused"
            return httpx.Response(200, json={"success": True})
        if request.method == "GET" and parts[3:] == ["events", "search"]:
            since = request.url.params.get("timestamp__gte")
            items = [e for e in held["events"] if since is None or e["timestamp"] >= since]
            start = int(request.url.params.get("page_id") or 0)
            limit = int(request.url.params["limit"])
            page = items[start:start + limit]
            return httpx.Response(200, json={"items": page, "next_page_id": str(start + limit) if start + limit < len(items) else None})
        if request.method == "GET" and len(parts) == 5 and parts[3] == "events":  # one event by its id
            found = next((e for e in held["events"] if e["id"] == parts[4]), None)
            return httpx.Response(200, json=found) if found else httpx.Response(404, json={"detail": "nope"})
        return httpx.Response(500, json={"detail": "unexpected"})

    def folder_call(self, request, body):
        """The engine's own file routes over `self.files` ({absolute path: bytes}) and `self.links` ({path: where it leads})."""
        files, links = self.__dict__.setdefault("files", {}), self.__dict__.setdefault("links", {})
        path = request.url.path
        if path == "/api/bash/bash_events" and request.method == "DELETE":
            return httpx.Response(200, json={"cleared_count": 0})
        if path == "/api/bash/execute_bash_command":
            command, folder = body["command"], body["cwd"]
            if "; find . " in command:  # not at the start since a file KOMET was writing anew is brought back first
                lines = [f"{len(data)}\t1798280948.5\t{name[len(folder) + 1:]}" for name, data in files.items() if name.startswith(folder + "/")]
                lines += getattr(self, "odd_lines", [])
                return httpx.Response(200, json={"exit_code": 0, "stdout": "\n".join(lines) + "\n"})
            if command.startswith("realpath -e -- "):
                wanted = shlex.split(command)[-1]
                real = links.get(wanted, wanted if wanted in files else None)
                return httpx.Response(200, json={"exit_code": 0 if real else 1, "stdout": real + "\n" if real else None})
            if command.startswith("python3 /opt/komet/doctext.py "):
                code, printed = getattr(self, "documents", {}).get(shlex.split(command)[-1], (127, ""))
                return httpx.Response(200, json={"exit_code": code, "stdout": printed})
            if command.startswith("python3 /opt/komet/docpages.py "):  # a document's first pages, written as pictures into a folder
                words = shlex.split(command)
                self.__dict__.setdefault("laid", []).append(words[2:])
                if words[2] == "--pdf":  # "Save as PDF": the whole document into the folder
                    code, printed, data = getattr(self, "pdfs", {}).get(words[3], (2, "usage: docpages.py <file>\n", b""))
                    if data:
                        files[f"{words[4]}/document.pdf"] = data
                    return httpx.Response(200, json={"exit_code": code, "stdout": printed})
                code, printed, pictures = getattr(self, "layouts", {}).get(words[2], (127, "", []))
                if code == 0 and len(words) == 5 and json.loads(printed)["stamp"] == words[4]:
                    return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps({"stamp": words[4], "same": True}) + "\n"})
                for number, picture in enumerate(pictures, 1):
                    files[f"{words[3]}/{number}.png"] = picture
                if words[2] in getattr(self, "said", {}):  # what the drawn pages say, for a kind the reader cannot read
                    files[f"{words[3]}/text.txt"] = self.said[words[2]]
                return httpx.Response(200, json={"exit_code": code, "stdout": printed})
            if command.startswith("python3 /opt/komet/browsershot.py "):  # whose the engine's one browser is
                words = shlex.split(command)
                if words[2] == "--rest":
                    self.__dict__.setdefault("rested", []).append(words[3])
                    return httpx.Response(200, json={"exit_code": 0, "stdout": ""})
                return httpx.Response(200, json={"exit_code": 3, "stdout": "usage\n"})
            if command.startswith("python3 /opt/komet/copychat.py "):  # tests/test_copychat.py tries the program itself
                words = shlex.split(command)[2:]
                self.__dict__.setdefault("copier", []).append(words)
                if words[0] in ("--ready", "--place", "--back", "--clear", "--done"):
                    said = self.moves(words, files)
                    return httpx.Response(200, json={"exit_code": 1 if said is None else 0, "stdout": json.dumps(said) + "\n" if said else ""})
                if words[0] == "--drop":
                    self.__dict__.setdefault("laid_down", {}).pop(words[1], None)
                    return httpx.Response(200, json={"exit_code": 0, "stdout": "{}"})
                if getattr(self, "copier_fails", False):
                    return httpx.Response(200, json={"exit_code": 1, "stdout": ""})
                passing, fresh, old, new = words[:4]
                self.__dict__.setdefault("laid_down", {})[fresh] = json.loads(json.dumps(self.conversations[passing]["events"]).replace(old, new))
                mine = {name: data for name, data in files.items() if name.startswith(old + "/")} if len(words) == 5 else {}
                files.update({new + name[len(old):]: data for name, data in mine.items()})
                said = {"files": words[4] if len(words) == 5 else None, "copied": len(mine), "left": 0}
                return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps(said) + "\n"})
            if command.startswith("check-document "):  # tests/test_engine_check_document.py tries the program itself
                self.__dict__.setdefault("measures", []).append(shlex.split(command)[1:])
                return httpx.Response(200, json={"exit_code": 0, "stdout": getattr(self, "measured", "")})
            if command.startswith("python3 /opt/komet/browserfeed.py "):  # the live feed: tells the door a test holds open
                return httpx.Response(200, json={"exit_code": 0, "stdout": getattr(self, "feed_says", "") + "\n"})
            if command.startswith("rm -rf -- "):
                gone = shlex.split(command)[3]
                self.__dict__.setdefault("removed", []).append(gone)
                if getattr(self, "rm_fails", False):
                    return httpx.Response(200, json={"exit_code": 1, "stdout": ""})
                for name in [name for name in files if name.startswith(gone + "/")]:
                    del files[name]
                return httpx.Response(200, json={"exit_code": 0, "stdout": ""})
            words = shlex.split(command) + [""] * 4
            if words[:2] == ["sh", "-c"] and words[3] == "komet-remove":  # one file: a link is not a file, and what is not there is 3
                parent, top, last = words[4:7]
                assert top == folder and (parent == folder or parent.startswith(folder + "/")) and last.startswith("./") and "/" not in last[2:]
                wanted = f"{parent}/{last[2:]}"
                self.__dict__.setdefault("removed_files", []).append(wanted)
                if getattr(self, "rm_fails", False):
                    return httpx.Response(200, json={"exit_code": 1, "stdout": ""})
                if wanted not in files or any(link == parent or parent.startswith(link + "/") for link in links):
                    return httpx.Response(200, json={"exit_code": 3, "stdout": ""})
                del files[wanted]
                return httpx.Response(200, json={"exit_code": 0, "stdout": ""})
            if words[:2] == ["sh", "-c"] and words[3] == "komet-free":  # the first name of the folder nothing has
                stem, ending = words[4:6]
                held = {name[len(folder) + 1:].split("/")[0] for name in list(files) + list(links) if name.startswith(folder + "/")}
                free = next(name for name in [stem + ending] + [f"{stem} ({n}){ending}" for n in range(2, 1000)] if name not in held)
                return httpx.Response(200, json={"exit_code": 0, "stdout": free})
            return httpx.Response(500, json={"detail": "a command the hub does not send"})
        wanted = request.url.params["path"]
        if path == "/api/file/download":
            if wanted not in files:
                return httpx.Response(404, json={"detail": "File not found " + KEY})
            return httpx.Response(200, content=files[wanted], headers={"content-type": "application/octet-stream"})
        if path == "/api/file/archive":
            assert request.url.params["format"] == "tar.gz" and request.url.params["use_default_excludes"] == "true"
            raw, top = io.BytesIO(), wanted.rsplit("/", 1)[-1]
            with tarfile.open(fileobj=raw, mode="w:gz") as archive:
                inside = [(top + name[len(wanted):], data) for name, data in files.items() if name.startswith(wanted + "/")]
                for name, data in [(f"{top}/archive_manifest.json", b"{}"), *inside]:
                    member = tarfile.TarInfo(name)
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
                for name, target in getattr(self, "archive_extras", []):
                    member = tarfile.TarInfo(name)
                    member.type, member.linkname = tarfile.SYMTYPE, target
                    archive.addfile(member)
            return httpx.Response(200, content=raw.getvalue(), headers={"content-type": "application/gzip"})
        if path == "/api/file/upload":
            boundary = request.headers["content-type"].split("boundary=")[1].encode()
            files[wanted] = request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--" + boundary, 1)[0]
            return httpx.Response(200, json={"success": True, "file_size": len(files[wanted])})
        return httpx.Response(500, json={"detail": "unexpected"})

    def moves(self, words, files):
        """copychat.py's steps of a move, over `files` and the histories: what the program itself does is tried in test_copychat.py."""
        step, ready = words[0], self.__dict__.setdefault("ready", {})
        if step in getattr(self, "move_fails", ()):
            return None
        if step == "--ready":
            passing, one, old, new = words[1:5]
            mine = {name[len(old):]: data for name, data in files.items() if name.startswith(old + "/")} if len(words) == 6 else {}
            to = words[5] if mine else None
            events = json.loads(json.dumps(self.conversations[passing]["events"]).replace(old, to or new))
            ready[one] = {"events": events, "files": {to + name: data for name, data in mine.items()}}
            return {"files": to, "copied": len(mine), "left": 0}
        one = words[1]
        if step == "--place":
            if one in self.conversations:
                return None
            self.__dict__.setdefault("laid_down", {})[one] = ready[one]["events"]
            files.update(ready[one]["files"])
        elif step in ("--back", "--clear"):
            for name in ready.pop(one, {"files": {}})["files"]:
                files.pop(name, None)
            if step == "--back":
                self.__dict__.setdefault("laid_down", {}).pop(one, None)
        else:
            ready.pop(one, None)
        return {"ok": True}

    def _event(self, kind, source, **more):
        self._n = getattr(self, "_n", 0) + 1
        stamp = f"2026-12-26T08:00:{self._n // 100:02d}.{self._n % 100:02d}0000+00:00"
        return {"id": f"e{self._n}", "timestamp": stamp, "kind": kind, "source": source, **more}

    def agent_works(self, conversation):
        held = self.conversations[conversation]
        held["events"] += [
            self._event("ActionEvent", "agent", thought=[{"type": "text", "text": "I will look."}], tool_name="terminal",
                        action={"kind": "TerminalAction", "command": "ls /work"}, tool_call={"arguments": "RAW " + KEY}),
            self._event("ActionEvent", "agent", thought=[], tool_name="terminal",
                        action={"command": f"cd {held['start']['workspace']['working_dir']} && cat {held['start']['workspace']['working_dir']}/a.py"}),
            self._event("ObservationEvent", "environment", tool_name="terminal",
                        observation={"content": [{"type": "text", "text": "a.py\nb.py"}], "is_error": False, "exit_code": 0,
                                     "full_output_save_dir": "/root/secret"}),
            self._event("ActionEvent", "agent", thought=[], tool_name="file_editor",
                        action={"command": "create", "path": "/work/c.py", "file_text": "print(1)"}),
            self._event("ObservationEvent", "environment", tool_name="file_editor",
                        observation={"content": [{"type": "text", "text": "File created"}], "is_error": False}),
            self._event("ActionEvent", "agent", thought=[], tool_name="terminal", action={"command": "python c.py"}),
            self._event("ObservationEvent", "environment", tool_name="terminal",
                        observation={"content": [{"type": "text", "text": "Traceback"}], "is_error": False, "exit_code": 1}),
            self._event("MessageEvent", "agent", llm_message={"role": "assistant", "content": [{"type": "text", "text": "Done: three files."}]}),
            self.stats(4168),
        ]
        held["status"] = "finished"

    def agent_remembers(self, conversation, command, output=None, code=0, finish=True):
        """The agent runs one terminal command; by default the `remember` program's own answer comes back."""
        held = self.conversations[conversation]
        step = self._event("ActionEvent", "agent", thought=[], tool_name="terminal", action={"command": command})
        words = shlex.split(command)
        text = output if output is not None else "Passed to KOMET's memory: " + " ".join(words[words.index("remember") + 1:])
        held["events"] += [step, self._event("ObservationEvent", "environment", tool_name="terminal", action_id=step["id"],
                                             observation={"content": [{"type": "text", "text": text}], "is_error": False, "exit_code": code})]
        if finish:
            held["status"] = "finished"
        return step["id"]

    def stats(self, used, window=32768):
        counts = {"model": "openai/komet-gemma-32k", "prompt_tokens": 9000, "per_turn_token": used, "context_window": window}
        return self._event("ConversationStateUpdateEvent", "environment", key="stats", value={"usage_to_metrics": {
            "agent": {"model_name": "openai/komet-gemma-32k", "accumulated_token_usage": counts},
            "condenser": {"accumulated_token_usage": {"per_turn_token": 0, "context_window": 0}}}})


class Hub:
    def __init__(self, tmp_path, warm=None, keep=False, memory=False, listener=None, writing=None, browser=False, door=None, words=False,
                 brain=False, learns=None, follow=False):
        self.engine = FakeEngine()
        self.accounts = AccountStore(tmp_path / "hub" / "accounts.sqlite")
        self.conversations = ConversationStore(tmp_path / "hub" / "conversations.sqlite")
        with contextlib.suppress(accounts_module.AccountError):  # a second hub over the same folder: komet-core started again
            self.accounts.add("owner@example.org", PASSWORD, admin=True)
            self.accounts.add("guest@example.org", PASSWORD)

        self.system_state = {"load": 1.5, "cores": 32, "models": []}

        async def system():
            return dict(self.system_state)

        engine = Engine("http://komet-engine:8000", KEY, transport=httpx.MockTransport(self.engine), door=door)
        self.engine_client = engine
        self.keeper = Keeper(tmp_path / "hub" / "keep", engine) if keep else None
        self.memory = MemoryStore(tmp_path / "hub" / "memory.sqlite") if memory else None
        self.settings = SettingsStore(tmp_path / "hub" / "settings.sqlite")
        self.words = Words(tmp_path / "hub" / "words.sqlite") if words else None
        self.brain = BrainStore(tmp_path / "hub" / "brain.sqlite") if brain else None
        hub = create_hub(accounts=self.accounts, conversations=self.conversations, origin=ORIGIN + ",http://127.0.0.1:3090",
                         engine=engine, keeper=self.keeper, memory=self.memory, listener=listener, settings=self.settings,
                         model="komet-gemma-32k", model_url="http://komet-ollama:11434/v1", system=system,
                         warm=warm, writing=writing, browser=browser, words=self.words,
                         brain=self.brain, learns=learns, follow=follow)
        self.app = FastAPI()
        self.app.mount("/hub", hub)
        self.hub = hub

    def keeper_save(self, conversation):
        """Take a copy now, as the hub does when a turn ends (for tests that do not read events themselves)."""
        account = self.conversations._db.execute("SELECT account FROM conversations WHERE id=?", (conversation,)).fetchone()[0]
        folder = self.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
        return asyncio.run(self.keeper.save(account, conversation, folder))

    def client(self, host="localhost:3090"):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://" + host)

    @contextlib.asynccontextmanager
    async def signed(self, name="owner@example.org"):
        async with self.client() as client:
            answer = await client.post("/hub/api/login", json={"name": name, "password": PASSWORD}, headers=BROWSER)
            assert answer.status_code == 200, answer.text
            yield client


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


def test_the_page_is_served_whole_with_its_headers_and_no_inline_code(hub):
    async def scenario():
        async with hub.client() as client:
            page, script, style = [await client.get(path) for path in ("/hub/", "/hub/hub.js", "/hub/hub.css")]
        assert [r.status_code for r in (page, script, style)] == [200, 200, 200]
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store"
        for marker in ('<canvas id="orb"', 'id="signin-form"', 'id="system"', 'id="now-state"', 'id="terminal"', 'id="text"', 'id="stop" hidden',
                       # one view: a menu under KOMET,
                       # Settings, and the terminal and files in a panel that is closed until there is work
                       'id="brand"', 'id="menu" role="menu"', 'id="settings"', 'id="workspace" hidden', 'href="hub.css"', 'src="hub.js" defer'):
            assert marker in page.text, marker
        assert "mode-companion" not in page.text and 'id="who"' in page.text.split('id="settings"')[1]  # the name is in Settings, not on the page
        assert "style=" not in page.text and "<script>" not in page.text and "onclick" not in page.text
        for banned in ("innerHTML", "localStorage", "sessionStorage", "eval(", "http:", "https:", "document.cookie", "insertAdjacentHTML"):
            assert banned not in script.text, banned
        assert "prefers-reduced-motion" in script.text and "url(" not in style.text and "@import" not in style.text

    run(scenario())


@pytest.mark.parametrize("host", ["evil.example", "localhost:3080", "192.168.0.10:3090", "localhost"])
def test_another_host_name_is_refused_before_anything_else(hub, host):
    async def scenario():
        async with hub.client(host) as client:
            assert (await client.get("/hub/")).status_code == 403
            assert (await client.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=BROWSER)).status_code == 403
        assert hub.engine.calls == []

    run(scenario())


def test_the_browser_gets_a_cookie_it_cannot_read_and_no_token_in_the_answer(hub):
    async def scenario():
        async with hub.client() as client:
            answer = await client.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=BROWSER)
            cookie = answer.headers["set-cookie"]
            assert answer.json() == {"name": "owner@example.org", "role": "admin"}
            assert cookie.startswith(COOKIE + "=") and "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/hub" in cookie
            me = await client.get("/hub/api/me")
            # `listen` since the hub has speech input: whether the page shows its microphone button
            # `remote` since KOMET has a remote door: whether this page is being looked at through it (here: no)
            assert me.json() == {"name": "owner@example.org", "role": "admin", "model": "komet-gemma-32k", "listen": False, "remote": False,
                                 "home": None,  # where KOMET's folder is; this hub was not told
                                 "welcome": False}  # whether the welcome is still to be shown
            assert (await client.post("/hub/api/logout", json={}, headers=BROWSER)).status_code == 200
            client.cookies.set(COOKIE, cookie.split(";")[0].split("=", 1)[1])
            assert (await client.get("/hub/api/me")).status_code == 401  # the session itself ended, not only the cookie

    run(scenario())


def test_a_wrong_password_is_refused_without_saying_which_part_was_wrong(hub):
    async def scenario():
        async with hub.client() as client:
            texts = set()
            for name, password in (("owner@example.org", "wrong password 1"), ("nobody@example.org", PASSWORD), ("owner@example.org", None)):
                answer = await client.post("/hub/api/login", json={"name": name, "password": password}, headers=BROWSER)
                assert answer.status_code == 401 and "set-cookie" not in answer.headers
                texts.add(answer.text)
            assert len(texts) == 1

    run(scenario())


def test_the_terminal_command_signs_in_without_a_browser_and_carries_its_own_token(hub):
    async def scenario():
        async with hub.client() as client:
            answer = await client.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers={"x-komet-client": "cli"})
            assert answer.status_code == 200 and "set-cookie" not in answer.headers
            token = answer.json()["token"]
            bearer = {"authorization": "Bearer " + token}
            assert (await client.get("/hub/api/me", headers=bearer)).status_code == 200
            made = await client.post("/hub/api/conversations", json={"text": "hello"}, headers=bearer)
            assert made.status_code == 201
            assert (await client.post("/hub/api/logout", json={}, headers=bearer)).status_code == 200
            assert (await client.get("/hub/api/me", headers=bearer)).status_code == 401

    run(scenario())


@pytest.mark.parametrize("headers", [
    {"content-type": "application/json"},                                           # no Origin, no token of its own
    {"content-type": "application/json", "origin": "http://evil.example"},
    {"content-type": "application/json", "origin": "http://localhost:3080"},
    {"content-type": "application/json", "origin": "null"},
])
def test_a_change_that_does_not_come_from_the_hub_page_is_refused_even_with_a_live_cookie(hub, headers):
    async def scenario():
        async with hub.signed() as client:
            for method, path in (("POST", "/hub/api/conversations"), ("POST", "/hub/api/logout"), ("POST", "/hub/api/login")):
                answer = await client.request(method, path, json={"text": "do it", "name": "owner@example.org", "password": PASSWORD}, headers=headers)
                assert answer.status_code == 403, (method, path)
            assert (await client.get("/hub/api/me")).status_code == 200  # the refused sign-out did not end the session
        assert hub.engine.calls == []

    run(scenario())


def test_a_read_from_another_site_is_refused(hub):
    async def scenario():
        async with hub.signed() as client:
            assert (await client.get("/hub/api/conversations", headers={"sec-fetch-site": "cross-site"})).status_code == 403
            assert (await client.get("/hub/api/conversations", headers={"origin": "http://evil.example"})).status_code == 403
            assert (await client.get("/hub/api/conversations", headers={"sec-fetch-site": "same-origin"})).status_code == 200

    run(scenario())


@pytest.mark.parametrize("headers", [
    {}, {"authorization": "Bearer nonsense-nonsense-nonsense-nonsense"}, {"authorization": 'Bearer {"id":"1","role":"admin"}'},
    {"cookie": COOKIE + '={"name":"owner@example.org","role":"admin"}'}, {"x-komet-user": "owner@example.org"},
    {"authorization": "Basic a2hhbGlsOng="},
])
def test_nothing_shaped_like_an_identity_is_a_session(hub, headers):
    async def scenario():
        async with hub.client() as client:
            for path in ("/hub/api/me", "/hub/api/conversations", "/hub/api/system"):
                assert (await client.get(path, headers=headers)).status_code == 401
        assert hub.engine.calls == []

    run(scenario())


def test_a_conversation_is_started_with_the_servers_own_id_folder_and_model(hub):
    async def scenario():
        async with hub.signed() as client:
            sent = {"text": "List the files.", "id": "11111111-1111-4111-8111-111111111111", "model": "evil", "model_url": "http://evil.example",
                    "account": "guest@example.org", "working_dir": "/", "conversation_id": "22222222-2222-4222-8222-222222222222"}
            made = await client.post("/hub/api/conversations", json=sent, headers=BROWSER)
            assert made.status_code == 201
            conversation = made.json()["id"]
        assert conversation not in (sent["id"], sent["conversation_id"])
        (_, _, start), (_, send_path, message) = hub.engine.calls
        account = hub.accounts.sign_in("owner@example.org", PASSWORD)[0]
        assert start["conversation_id"] == conversation and start["workspace"]["working_dir"] == f"/workspace/hub/{account.id}/{conversation}"
        assert start["agent"]["llm"]["model"] == "openai/komet-gemma-32k" and start["agent"]["llm"]["base_url"] == "http://komet-ollama:11434/v1"
        assert [tool["name"] for tool in start["agent"]["tools"]] == ["terminal", "file_editor"]
        assert start["agent"] == in_folder(agent_spec(model="komet-gemma-32k", model_url="http://komet-ollama:11434/v1", context=32768),
                                           start["workspace"]["working_dir"])
        assert start["hook_config"] == HOOKS  # KOMET's guard, named by the server; the page has no say in it
        assert send_path == f"/api/conversations/{conversation}/events" and message["run"] is True
        assert message["content"] == [{"type": "text", "text": "List the files."}] and len(message["message_id"]) == 36

    run(scenario())


def test_the_page_gets_the_small_shape_of_events_in_order_and_from_where_it_left_off(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation = (await client.post("/hub/api/conversations", json={"text": "List the files."}, headers=BROWSER)).json()["id"]
            first = (await client.get(f"/hub/api/conversations/{conversation}/events")).json()
            assert [i["kind"] for i in first["items"]] == ["user"] and first["working"] is True and first["title"] == "List the files."
            hub.engine.agent_works(conversation)
            rest = await client.get(f"/hub/api/conversations/{conversation}/events?after={first['next']}")
            data = rest.json()
            assert [(i["n"], i["kind"]) for i in data["items"]] == [
                (1, "thought"), (2, "command"), (3, "command"), (4, "output"), (5, "file"), (6, "result"), (7, "command"), (8, "output"),
                (9, "assistant")]
            assert data["items"][1]["text"] == "ls /work" and data["items"][4]["text"] == "create /work/c.py"
            assert data["items"][2]["text"] == "cat a.py"  # its own folder is where it is; going there is not shown
            assert (data["items"][3]["failed"], data["items"][7]["failed"], data["items"][7]["exit"]) == (False, True, 1)
            assert data["status"] == "finished" and data["working"] is False and data["next"] == 10
            again = (await client.get(f"/hub/api/conversations/{conversation}/events?after=10")).json()
            assert again["items"] == [] and again["next"] == 10
            for text in (rest.text, json.dumps(first)):
                assert KEY not in text and "SYSTEM" not in text and "/root/secret" not in text and "RAW" not in text

    run(scenario())


def test_another_account_gets_the_same_answer_as_for_a_conversation_that_does_not_exist(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            conversation = (await owner.post("/hub/api/conversations", json={"text": "mine"}, headers=BROWSER)).json()["id"]
            before = len(hub.engine.calls)
            missing = "33333333-3333-4333-8333-333333333333"
            for target in (conversation, missing):
                answers = [await guest.get(f"/hub/api/conversations/{target}/events"),
                           await guest.post(f"/hub/api/conversations/{target}/messages", json={"text": "x"}, headers=BROWSER),
                           await guest.post(f"/hub/api/conversations/{target}/stop", json={}, headers=BROWSER),
                           await guest.request("DELETE", f"/hub/api/conversations/{target}", headers=BROWSER)]
                assert [a.status_code for a in answers] == [404] * 4 and len({a.text for a in answers}) == 1
            assert len(hub.engine.calls) == before
            assert (await guest.get("/hub/api/conversations")).json() == {"conversations": []}
            assert [c["id"] for c in (await owner.get("/hub/api/conversations")).json()["conversations"]] == [conversation]

    run(scenario())


def test_when_the_engine_does_not_answer_a_send_nothing_is_sent_again_and_the_page_is_told(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation = (await client.post("/hub/api/conversations", json={"text": "first"}, headers=BROWSER)).json()["id"]
            hub.engine.fail[("POST", "events")] = "timeout"
            before = len(hub.engine.calls)
            answer = await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "second"}, headers=BROWSER)
            assert answer.status_code == 502 and answer.json()["uncertain"] is True
            assert len(hub.engine.calls) == before + 1

    run(scenario())


def test_a_start_the_engine_never_got_leaves_nothing_and_an_unconfirmed_start_is_kept_and_not_repeated(hub):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.fail[("POST", "conversations")] = "down"
            answer = await client.post("/hub/api/conversations", json={"text": "hello"}, headers=BROWSER)
            assert answer.status_code == 502 and answer.json() == {"error": "The agent engine is not reachable.", "uncertain": False}
            assert (await client.get("/hub/api/conversations")).json() == {"conversations": []}
            hub.engine.fail[("POST", "conversations")] = "timeout"
            before = len(hub.engine.calls)
            answer = await client.post("/hub/api/conversations", json={"text": "hello"}, headers=BROWSER)
            assert answer.status_code == 502 and answer.json()["uncertain"] is True and len(hub.engine.calls) == before + 1
            kept = (await client.get("/hub/api/conversations")).json()["conversations"]
            assert [(c["id"], c["state"]) for c in kept] == [(answer.json()["id"], "uncertain")]

    run(scenario())


def test_an_engine_refusal_never_passes_the_engines_own_words_on(hub):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.fail[("POST", "conversations")] = 500
            answer = await client.post("/hub/api/conversations", json={"text": "hello"}, headers=BROWSER)
            assert answer.status_code == 502 and KEY not in answer.text and "secret engine detail" not in answer.text

    run(scenario())


def test_stop_pauses_and_remove_takes_it_from_both_sides_even_when_the_engine_has_lost_it(hub):
    async def scenario():
        async with hub.signed() as client:
            first = (await client.post("/hub/api/conversations", json={"text": "one"}, headers=BROWSER)).json()["id"]
            second = (await client.post("/hub/api/conversations", json={"text": "two"}, headers=BROWSER)).json()["id"]
            assert (await client.post(f"/hub/api/conversations/{first}/stop", json={}, headers=BROWSER)).status_code == 202
            assert (await client.get(f"/hub/api/conversations/{first}/events")).json()["status"] == "paused"
            assert (await client.request("DELETE", f"/hub/api/conversations/{first}", headers=BROWSER)).status_code == 200
            assert first not in hub.engine.conversations
            del hub.engine.conversations[second]
            assert (await client.request("DELETE", f"/hub/api/conversations/{second}", headers=BROWSER)).status_code == 200
            assert (await client.get("/hub/api/conversations")).json() == {"conversations": []}

    run(scenario())


@pytest.mark.parametrize("body, kind, status", [
    (b'{"text": ""}', "application/json", 400), (b'{"text": "   "}', "application/json", 400), (b'{"text": 5}', "application/json", 400),
    (b'["text"]', "application/json", 400), (b"not json", "application/json", 400), (b'{"text": "x"}', "text/plain", 415),
    (json.dumps({"text": "x" * 20_001}).encode(), "application/json", 400), (b'{"text": "' + b"x" * 70_000 + b'"}', "application/json", 413),
])
def test_a_message_that_is_not_a_message_is_refused_before_the_engine(hub, body, kind, status):
    async def scenario():
        async with hub.signed() as client:
            answer = await client.post("/hub/api/conversations", content=body, headers={"origin": ORIGIN, "content-type": kind})
            assert answer.status_code == status
        assert hub.engine.calls == []

    run(scenario())


def test_the_page_is_told_how_full_the_context_is_and_when_the_earlier_part_was_summarised(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation = (await client.post("/hub/api/conversations", json={"text": "A long task."}, headers=BROWSER)).json()["id"]
            first = (await client.get(f"/hub/api/conversations/{conversation}/events")).json()
            assert first["context"] is None  # the model has not been called yet
            held = hub.engine.conversations[conversation]
            held["events"] += [hub.engine.stats(21000), hub.engine._event("Condensation", "environment", summary="USER_CONTEXT: " + KEY,
                                                                          forgotten_event_ids=["e1"])]
            answer = await client.get(f"/hub/api/conversations/{conversation}/events?after={first['next']}")
            data = answer.json()
            assert data["context"] == {"used": 21000, "of": 32768} and [i["kind"] for i in data["items"]] == ["note"]
            assert "summarised the earlier part" in data["items"][0]["text"] and "USER_CONTEXT" not in answer.text and KEY not in answer.text
            held["events"].append(hub.engine.stats(12300))
            later = (await client.get(f"/hub/api/conversations/{conversation}/events?after={data['next']}")).json()
            assert later["context"] == {"used": 12300, "of": 32768} and later["items"] == []
            assert (await client.get(f"/hub/api/conversations/{conversation}/events?after={later['next']}")).json()["context"] == later["context"]

    run(scenario())


def test_the_system_panel_has_the_model_loaded_again_when_ollama_answers_without_it(tmp_path):
    class Warm:
        seen = []

        def nudge(self, models=None, wait=0.0):
            # `wait` since a picture takes the model off the card on purpose: the panel leaves a model that was there
            # alone for two minutes (tests/test_hub_warm.py has the waiting itself)
            assert wait == 120.0
            self.seen.append(models)
            return "loading"

    async def scenario():
        hub = Hub(tmp_path, warm=Warm())
        async with hub.signed() as client:
            assert "model_state" not in (await client.get("/hub/api/system")).json() and Warm.seen == []  # Ollama did not answer
            hub.system_state["ollama"] = True
            assert (await client.get("/hub/api/system")).json()["model_state"] == "loading" and Warm.seen == [[]]
        async with hub.client() as client:
            assert (await client.get("/hub/api/system")).status_code == 401 and Warm.seen == [[]]

    run(scenario())


def test_the_system_panel_is_for_signed_in_people_and_says_whether_the_engine_is_up(hub):
    async def scenario():
        async with hub.signed() as client:
            # `internet` since the agent can be given a way out: whether this hub's engine was started with it;
            # `browser`: whether the owner turned it on
            # `team`: whether the owner turned that on
            assert (await client.get("/hub/api/system")).json() == {"load": 1.5, "cores": 32, "models": [], "engine": True, "listen": None,
                                                                    "internet": False,
                                                                    "team": False,
                                                                    "browser": False,  # speech input: None while this hub has none
                                                                    # `remote` since remote access can be turned on: whether it is, and where
                                                                    "remote": {"on": False, "address": None}}
            hub.engine.fail[("GET", "alive")] = "down"
            assert (await client.get("/hub/api/system")).json()["engine"] is False

    run(scenario())


@pytest.mark.parametrize("text", ["", "http://example.org:3090", "http://localhost:3090/path", "ftp://localhost:3090", "http://user@localhost:3090",
                                  "http://192.168.0.10:3090", "http://localhost:3090,http://komet.example"])
def test_only_local_origins_can_be_configured(text):
    with pytest.raises(ValueError):
        origins(text)


def test_the_engine_needs_a_real_address_and_a_long_key():
    good = "http://komet-engine:8000"
    for url, key in (("komet-engine:8000", KEY), (good, "short"), ("http://u:p@komet-engine:8000", KEY), (good, "")):
        with pytest.raises(ValueError):
            Engine(url, key)
