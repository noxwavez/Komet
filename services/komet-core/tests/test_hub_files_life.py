"""How long files stay, and Flush (komet/hub/lifetime.py), with the real sweep.py deleting in real folders.

The engine is the usual stand-in, but its answer to a sweep.py command is what the program itself says over a folder of the
test's own; the clock of the lifetime is the test's, so that days pass at once and the computer's clock can jump."""
import asyncio
import io
import json
import os
import shlex
import subprocess
import sys
import time
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_hub_compose import REPO
from test_hub_gateway import BROWSER, KEY, ORIGIN, PASSWORD, FakeEngine
from test_hub_gateway import Hub as PlainHub
from test_komet_cli import ADDRESS, cli

from komet.hub import accounts as accounts_module
from komet.hub.accounts import AccountStore
from komet.hub.app import create_hub
from komet.hub.engine import Engine, EngineError
from komet.hub.keep import Keeper
from komet.hub.lifetime import OFF, LifeStore
from komet.hub.store import ConversationStore

SWEEP = REPO / "services" / "komet-engine" / "sweep.py"
HOUR, DAY = 3600.0, 86400.0


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


class DiskEngine(FakeEngine):
    """The stand-in's files lie in a real folder while sweep.py looks at them."""

    def __init__(self, root):
        super().__init__()
        self.root, self.files, self.links, self.during = root, {}, {}, None

    def folder_call(self, request, body):
        command = body["command"] if body and "command" in body else ""
        if not command.startswith("python3 /opt/komet/sweep.py "):
            return super().folder_call(request, body)
        words = shlex.split(command)[2:]
        self.put()
        if words[0] == "remove" and self.during is not None:
            self.during()
        done = subprocess.run([sys.executable, str(SWEEP), words[0], str(self.root) + words[1], *words[2:]],
                              capture_output=True, text=True, check=False)
        self.files = {name: data for name, data in self.files.items() if (self.root / name[1:]).is_file()}
        return httpx.Response(200, json={"exit_code": done.returncode, "stdout": done.stdout})

    def put(self):
        for name, data in self.files.items():
            path = self.root / name[1:]
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.is_file() or path.read_bytes() != data:
                path.write_bytes(data)


class Clock:
    def __init__(self):
        self.boot, self.up, self.wall = "one", 1000.0, time.time()

    def __call__(self):
        return self.boot, self.up, self.wall

    def passes(self, seconds):
        self.up, self.wall = self.up + seconds, self.wall + seconds

    def off(self, seconds, boot):
        self.boot, self.up, self.wall = boot, 5.0, self.wall + seconds + 5.0


class Hub(PlainHub):
    def __init__(self, tmp_path):
        self.clock, self.engine = Clock(), DiskEngine(tmp_path / "disk")
        self.accounts = AccountStore(tmp_path / "hub" / "accounts.sqlite")
        self.conversations = ConversationStore(tmp_path / "hub" / "conversations.sqlite")
        for name in ("owner@example.org", "guest@example.org"):
            self.accounts.add(name, PASSWORD, admin=name.startswith("owner"))
        self.life = LifeStore(tmp_path / "hub" / "files.sqlite", machine=self.clock)
        client = Engine("http://komet-engine:8000", KEY, transport=httpx.MockTransport(self.engine))
        self.keeper = Keeper(tmp_path / "hub" / "keep", client, clock=lambda: self.clock.wall)
        self.hub = create_hub(accounts=self.accounts, conversations=self.conversations, origin=ORIGIN, engine=client, keeper=self.keeper,
                              model="komet-gemma-32k", model_url="http://komet-ollama:11434/v1", life=self.life)
        self.care = self.hub.state.files
        self.app = FastAPI()
        self.app.mount("/hub", self.hub)

    async def begun(self, client, project=None, **files):
        """A conversation whose turn is over, with these files ({name with _ for its dot: text}) in its folder."""
        body = {"text": "make files"} | ({"project": project} if project else {})
        made = (await client.post("/hub/api/conversations", json=body, headers=BROWSER)).json()["id"]
        self.engine.conversations[made]["status"] = "finished"
        folder = self.folder(made)
        self.engine.files.update({f"{folder}/{name.replace('_', '.')}": text.encode() for name, text in files.items()})
        self.engine.put()
        return made

    def folder(self, conversation):
        return self.engine.conversations[conversation]["start"]["workspace"]["working_dir"]

    def names(self, conversation):
        folder = self.folder(conversation) + "/"
        return sorted(name[len(folder):] for name in self.engine.files if name.startswith(folder))


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.life.close()
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def flush(client, seen):
    return await client.post("/hub/api/files/flush", json={} if seen is None else {"seen": seen}, headers=BROWSER)


async def live(client, life, seen=None):
    return await client.put("/hub/api/files/life", json={"life": life} | ({} if seen is None else {"seen": seen}), headers=BROWSER)


# ---------------------------------------------------------------- Flush

def test_flush_says_the_number_first_and_then_deletes_the_files_of_conversations_and_never_a_projects(hub):
    async def scenario():
        async with hub.signed() as client:
            project = (await client.post("/hub/api/projects", json={"name": "Course"}, headers=BROWSER)).json()["id"]
            one, two = await hub.begun(client, a_txt="aaaa", b_txt="bb"), await hub.begun(client, c_txt="c")
            own = await hub.begun(client, project, kept_txt="mine")
            async with hub.signed("guest@example.org") as guest:
                other = await hub.begun(guest, d_txt="d")
            before = (await client.get("/hub/api/files")).json()
            asked = await flush(client, None)
            assert asked.status_code == 409 and asked.json()["files"] == 3 and asked.json()["size"] == 7
            assert hub.names(one) == ["a.txt", "b.txt"]  # nothing went yet
            done = (await flush(client, 3)).json()
            assert before["life"] == "keep" and (before["files"], before["size"], before["conversations"]) == (3, 7, 2)
            assert done == {"files": 3, "size": 7, "working": [], "left": 0}
            assert hub.names(one) == hub.names(two) == [] and hub.names(own) == ["kept.txt"] and hub.names(other) == ["d.txt"]
            said = (await client.get(f"/hub/api/conversations/{one}/files")).json()
            assert {(row["path"], row["why"]) for row in said["gone"]} == {("a.txt", "flush"), ("b.txt", "flush")}
            assert (await client.get(f"/hub/api/conversations/{one}/events")).status_code == 200  # the conversation itself stays
            assert "gone" not in (await client.get(f"/hub/api/conversations/{own}/files")).json()
    run(scenario())


def test_flush_deletes_nothing_when_there_is_more_than_the_person_was_told_of(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a", b_txt="b")
            assert (await flush(client, 1)).status_code == 409 and hub.names(one) == ["a.txt", "b.txt"]
            for bad in (-1, True, "2", 1.0):
                assert (await client.post("/hub/api/files/flush", json={"seen": bad}, headers=BROWSER)).status_code == 400
            assert hub.names(one) == ["a.txt", "b.txt"]
    run(scenario())


def test_flush_is_only_for_who_is_signed_in_and_only_from_the_hubs_own_page(hub):
    async def scenario():
        async with hub.client() as nobody:
            assert (await flush(nobody, 9)).status_code == 401 and (await nobody.get("/hub/api/files")).status_code == 401
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a")
            for headers in ({"origin": "http://evil.example"}, {}):
                assert (await client.post("/hub/api/files/flush", json={"seen": 9}, headers=headers)).status_code == 403
            assert hub.names(one) == ["a.txt"]
    run(scenario())


def test_the_hubs_own_copies_of_flushed_files_go_too_so_nothing_brings_them_back(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a")
            account = hub.folder(one).split("/")[-2]
            await hub.keeper.save(account, one, hub.folder(one))
            assert len(hub.keeper.copies(account, one)) == 1
            assert (await flush(client, 1)).json()["files"] == 1
            assert hub.keeper.copies(account, one) == [] and not (hub.keeper.folder / account / one).exists()
            # A conversation whose files are gone already but for a kept copy is flushed too.
            hub.engine.files[hub.folder(one) + "/b.txt"] = b"b"
            await hub.keeper.save(account, one, hub.folder(one))
            hub.engine.files.clear()
            (hub.engine.root / hub.folder(one)[1:] / "b.txt").unlink(missing_ok=True)
            assert (await flush(client, 0)).status_code == 200 and hub.keeper.copies(account, one) == []
    run(scenario())


@pytest.mark.parametrize("why", ["turn", "handoff", "unknown", "unready"])
def test_a_conversation_with_anything_under_way_is_left_alone_and_named(hub, why):
    async def scenario():
        async with hub.signed() as client:
            one, idle = await hub.begun(client, a_txt="a"), await hub.begun(client, b_txt="b")
            account = hub.folder(one).split("/")[-2]
            if why == "turn":
                hub.engine.conversations[one]["status"] = "running"
            elif why == "handoff":
                hub.conversations.add_handoff(step="s", parent=one, account=account, folder=hub.folder(one), who="writer",
                                              task="t", turn="u", child=str(uuid.uuid4()))
            elif why == "unready":
                hub.conversations.mark(one, "starting")
            else:  # the engine does not say how it stands: not known is not at rest
                hub.engine.fail[("GET", one)] = 500
            done = (await flush(client, 2)).json()
            assert hub.names(one) == ["a.txt"] and hub.names(idle) == [] and done["files"] == 1
            assert done["working"] == ([] if why == "unready" else ["make files"])
            hub.life.choose(account, "48h")
            await hub.care.tick()
            hub.clock.passes(3 * DAY)
            await hub.care.tick()
            assert hub.names(one) == ["a.txt"]
    run(scenario())


def test_a_file_changed_between_the_look_and_the_deletion_stays(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a", b_txt="b")

            def written():
                hub.engine.files[hub.folder(one) + "/a.txt"] = b"new words"
                hub.engine.put()
            hub.engine.during = written
            done = (await flush(client, 2)).json()
            assert hub.names(one) == ["a.txt"] and (done["files"], done["left"]) == (1, 1)
    run(scenario())


# ---------------------------------------------------------------- a time for files

def test_files_are_kept_until_the_person_says_otherwise_and_turning_it_on_says_what_goes_now(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a", b_txt="b")
            hub.clock.passes(400 * DAY)
            assert await hub.care.tick() == 0 and hub.names(one) == ["a.txt", "b.txt"]
            refused = await live(client, "48h")
            assert refused.status_code == 409 and refused.json()["files"] == 2 and (await client.get("/hub/api/files")).json()["life"] == "keep"
            assert await hub.care.tick() == 0  # a refused choice changes nothing
            assert (await live(client, "48h", 2)).json() == {"life": "48h", "files": 2}
            assert await hub.care.tick() == 2 and hub.names(one) == []
            for bad in ("1h", "", None, 48, "keep "):
                assert (await live(client, bad)).status_code == 400
    run(scenario())


def test_a_file_goes_when_its_time_is_up_and_not_before_and_a_change_begins_it_anew(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a", b_txt="b")
            assert (await live(client, "48h")).status_code == 200
            await hub.care.tick()
            hub.clock.passes(47 * HOUR)
            assert await hub.care.tick() == 0
            listed = {row["path"]: row for row in (await client.get(f"/hub/api/conversations/{one}/files")).json()["files"]}
            assert 0 < listed["a.txt"]["goes"] <= HOUR + 5 and listed["a.txt"]["kept"] is False
            hub.engine.files[hub.folder(one) + "/b.txt"] = b"changed"  # its change is dated by the real clock, long "ago" for the test's
            hub.engine.put()
            hub.clock.passes(600)
            await hub.care.tick()
            hub.clock.passes(HOUR)
            assert await hub.care.tick() == 1 and hub.names(one) == ["b.txt"]
            assert (await client.get(f"/hub/api/conversations/{one}/files")).json()["gone"][0]["why"] == "48h"
    run(scenario())


def test_a_clock_that_jumps_forward_deletes_nothing_and_a_clock_set_back_keeps_nothing_for_ever(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a")
            await live(client, "48h")
            await hub.care.tick()
            hub.clock.wall += 3650 * DAY  # ten years on, in a moment
            new = await hub.begun(client, n_txt="n")  # made while the clock is wrong, dated long before it
            assert await hub.care.tick() == 0 and hub.names(one) == ["a.txt"] and hub.names(new) == ["n.txt"]
            hub.clock.off(0, "two")  # and also when the computer is started again with it
            hub.clock.wall += 3650 * DAY
            assert await hub.care.tick() == 0 and hub.names(one) == ["a.txt"]
            hub.clock.wall -= 9000 * DAY  # set right, and then some
            hub.clock.passes(48 * HOUR)
            assert await hub.care.tick() == 2 and hub.names(one) == []
    run(scenario())


def test_time_goes_on_over_a_restart_of_komet_and_the_hours_the_computer_was_off_count_up_to_a_limit(tmp_path):
    clock, path = Clock(), tmp_path / "files.sqlite"
    store = LifeStore(path, machine=clock)
    start = store.counted()
    clock.passes(HOUR)
    store.close()
    store = LifeStore(path, machine=clock)  # komet-core started again
    assert store.counted() - start == pytest.approx(HOUR)
    clock.off(8 * HOUR, "two")  # a night
    assert store.counted() - start == pytest.approx(9 * HOUR + 5)
    clock.off(30 * DAY, "three")  # a month in a drawer, or a clock that says so: not told apart
    assert store.counted() - start == pytest.approx(9 * HOUR + 5 + OFF + 5)
    clock.off(-300 * DAY, "four")
    assert store.counted() - start == pytest.approx(9 * HOUR + 5 + OFF + 10, abs=6)
    store.close()


def test_a_file_marked_keep_stays_and_a_projects_file_cannot_be_marked(hub):
    async def scenario():
        async with hub.signed() as client:
            project = (await client.post("/hub/api/projects", json={"name": "Course"}, headers=BROWSER)).json()["id"]
            one, own = await hub.begun(client, a_txt="a", b_txt="b"), await hub.begun(client, project, p_txt="p")
            account = hub.folder(one).split("/")[-2]
            await hub.keeper.save(account, one, hub.folder(one))
            keep = f"/hub/api/conversations/{one}/files/keep"
            assert (await client.put(keep, json={"path": "a.txt", "keep": True}, headers=BROWSER)).status_code == 200
            assert (await client.put(keep.replace(one, own), json={"path": "p.txt", "keep": True}, headers=BROWSER)).status_code == 409
            for bad in ({"path": "../a.txt", "keep": True}, {"path": "/etc/passwd", "keep": True}, {"path": "a.txt", "keep": 1}, {"keep": True}):
                assert (await client.put(keep, json=bad, headers=BROWSER)).status_code == 400
            async with hub.signed("guest@example.org") as guest:
                assert (await guest.put(keep, json={"path": "a.txt", "keep": False}, headers=BROWSER)).status_code == 404
            await live(client, "48h")
            await hub.care.tick()
            hub.clock.passes(49 * HOUR)
            assert await hub.care.tick() == 1 and hub.names(one) == ["a.txt"] and hub.names(own) == ["p.txt"]
            copy = hub.keeper.copies(account, one)
            assert [row["files"] for row in copy] == [1]  # the copy lost b.txt and has a.txt still
            row = (await client.get(f"/hub/api/conversations/{one}/files")).json()["files"][0]
            assert (row["kept"], row["goes"]) == (True, None)
            await client.put(keep, json={"path": "a.txt", "keep": False}, headers=BROWSER)
            assert await hub.care.tick() == 1 and hub.names(one) == [] and hub.keeper.copies(account, one) == []
    run(scenario())


def test_a_removed_file_is_said_to_be_gone_and_a_deleted_conversation_leaves_no_record(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a", b_txt="b")
            assert (await client.delete(f"/hub/api/conversations/{one}/files?path=a.txt", headers=BROWSER)).status_code == 200
            gone = (await client.get(f"/hub/api/conversations/{one}/files")).json()["gone"]
            assert [(row["path"], row["why"]) for row in gone] == [("a.txt", "person")]
            hub.engine.files[hub.folder(one) + "/a.txt"] = b"again"  # made again under its name: not gone any more
            assert (await client.get(f"/hub/api/conversations/{one}/files")).json()["gone"] == []
            assert (await client.delete(f"/hub/api/conversations/{one}", headers=BROWSER)).status_code == 200
            assert hub.life.gone(one) == []
    run(scenario())


def test_an_engine_that_does_not_answer_deletes_nothing_and_the_next_look_tries_again(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, a_txt="a")
            await live(client, "48h")
            await hub.care.tick()
            hub.clock.passes(49 * HOUR)
            hub.engine.fail[("POST", "execute_bash_command")] = "down"
            assert await hub.care.tick() == 0
            assert (await flush(client, 5)).status_code == 502
            hub.engine.fail.clear()
            assert hub.names(one) == ["a.txt"] and await hub.care.tick() == 1
    run(scenario())


def test_the_loop_starts_looks_and_stops(hub, monkeypatch):
    monkeypatch.setattr("komet.hub.lifetime.FIRST", 0.01)

    async def scenario():
        looked = asyncio.Event()

        async def tick():
            looked.set()
            raise RuntimeError("a bad look")
        monkeypatch.setattr(hub.care, "tick", tick)
        hub.care.start()
        await asyncio.wait_for(looked.wait(), 5)
        looked.clear()
        await asyncio.sleep(0.02)
        hub.care.poke()
        await asyncio.wait_for(looked.wait(), 5)  # one bad look did not end it
        await hub.care.stop()
        await hub.care.stop()
    run(scenario())


# ---------------------------------------------------------------- the page and the terminal

def test_the_page_has_the_part_of_settings_and_asks_before_it_deletes():
    static = REPO / "services" / "komet-core" / "komet" / "hub" / "static"
    page, code = (static / "index.html").read_text(encoding="utf-8"), (static / "hub.js").read_text(encoding="utf-8")
    part = page.split('<section data-part="files" hidden>')[1].split("</section>")[0]
    assert '<button type="button" data-part="files">Files</button>' in page and '<option value="keep">Keep them</option>' in part
    for words in ("Files of projects are never deleted", "The conversations stay", "kept copies of a deleted file go with it",
                  "Outputs folder, and backups"):
        assert words in part
    assert code.index('const sure=await ask(count?"Delete "') < code.index('call("POST","api/files/flush"')
    assert code.count('"api/files/flush"') == 1 and "This cannot be undone." in code


class Bench:
    """The komet command over the hub of these tests."""

    def __init__(self, hub, tmp_path):
        self.client, self.env = TestClient(hub.app, base_url=ADDRESS), {"KOMET_CLI_STATE": str(tmp_path / "cli.json")}

    def transport(self, method, url, headers, body, timeout):
        answer = self.client.request(method, url, headers=headers, content=body)
        return answer.status_code, answer.content

    def run(self, *argv, stdin="", terminal=False):
        out, err, given = io.StringIO(), io.StringIO(), io.StringIO(stdin)
        given.isatty = lambda: terminal
        code = cli.main(list(argv), stdin=given, stdout=out, stderr=err, transport=self.transport, env=self.env)
        return code, out.getvalue(), err.getvalue()


def test_the_command_flushes_after_a_yes_and_deletes_nothing_without_one(hub, tmp_path):
    bench = Bench(hub, tmp_path)
    assert bench.run("login", "--name", "owner@example.org", stdin=PASSWORD + "\n")[0] == 0
    code, out, _ = bench.run("files", "flush")
    assert code == 0 and "nothing to flush" in out

    async def made():
        async with hub.signed() as client:
            return await hub.begun(client, a_txt="aaaa")
    one = run(made())
    code, _, err = bench.run("files", "flush")  # nobody to ask
    assert code == 2 and "--yes" in err and hub.names(one) == ["a.txt"]
    code, out, _ = bench.run("files", "flush", stdin="y\n", terminal=True)
    assert code == 1 and "Nothing was deleted" in out and hub.names(one) == ["a.txt"]
    assert bench.run("files", "flush", "a.txt", "--yes")[0] == 2 and hub.names(one) == ["a.txt"]  # it is about all, so a name is a mistake
    code, out, _ = bench.run("files", "flush", stdin="yes\n", terminal=True)
    assert code == 0 and "This deletes 1 file (4 B)" in out and "Deleted 1 file (4 B)." in out and hub.names(one) == []
    two = run(made())
    assert json.loads(bench.run("--json", "files", "flush", "--yes")[1])["files"] == 1 and hub.names(two) == []


# ---------------------------------------------------------------- the program that deletes, by itself

ONE, TWO = str(uuid.uuid4()), str(uuid.uuid4())


def sweep(*words):
    done = subprocess.run([sys.executable, str(SWEEP), *map(str, words)], capture_output=True, text=True, check=False)
    return done.returncode, json.loads(done.stdout) if done.stdout else None


def asked(folder, *names):
    return json.dumps([[name, os.lstat(folder / name).st_ctime_ns] for name in names])


@pytest.fixture
def account(tmp_path):
    folder = tmp_path / "hub" / "abcd"
    (folder / ONE / "sub").mkdir(parents=True)
    (folder / f"project-{TWO}").mkdir()
    (folder / f"project-{TWO}" / "p.txt").write_text("p")
    (folder / ONE / "a.txt").write_text("a")
    (folder / ONE / "sub" / "b.txt").write_text("bb")
    (tmp_path / "outside.txt").write_text("outside")
    return folder


def test_a_projects_folder_is_not_listed_and_cannot_be_named(account):
    code, found = sweep("list", account)
    assert code == 0 and list(found) == [ONE] and [row[0] for row in found[ONE]["files"]] == ["a.txt", "sub/b.txt"]
    for name in (f"project-{TWO}", "", ".", "..", "../" + account.name, ONE + "/sub", ONE[:-1]):
        assert sweep("remove", account, name, "[]")[0] == 2
    assert (account / f"project-{TWO}" / "p.txt").exists() and (account / ONE / "a.txt").exists()


def test_no_link_leads_a_deletion_out_of_the_folder(account, tmp_path):
    inside = account / ONE
    (inside / "out").symlink_to(tmp_path)
    (inside / "file-link").symlink_to(tmp_path / "outside.txt")
    stamp = os.lstat(tmp_path / "outside.txt").st_ctime_ns
    names = ["out/outside.txt", "file-link", "../../../outside.txt", "/outside.txt", "sub/../a.txt"]
    code, done = sweep("remove", account, ONE, json.dumps([[name, stamp] for name in names]))
    assert code == 0 and done["gone"] == [] and sorted(done["left"]) == sorted(names)
    code, done = sweep("remove", account, ONE, asked(inside, "a.txt", "sub/b.txt"))
    assert done["gone"] == ["a.txt", "sub/b.txt"] and done["size"] == 3
    assert (tmp_path / "outside.txt").read_text() == "outside" and os.listdir(inside) == []  # the links went as links
    # The conversation's own folder, or one above it, being a link is refused as a whole.
    (account / TWO).symlink_to(tmp_path)
    (tmp_path / "hub" / "linked").symlink_to(account)
    assert sweep("remove", account, TWO, json.dumps([["outside.txt", stamp]]))[0] == 1
    assert sweep("remove", tmp_path / "hub" / "linked", ONE, "[]")[0] == 1
    assert TWO not in sweep("list", account)[1] and (tmp_path / "outside.txt").exists()


def test_what_else_holds_the_content_goes_and_the_version_record_is_begun_anew(account):
    if subprocess.run(["git", "--version"], capture_output=True, check=False).returncode:
        pytest.skip("git is not here")
    inside, git = account / ONE, ["git", "-c", "user.name=t", "-c", "user.email=t@example.org"]
    subprocess.run([*git, "init", "-q", "."], cwd=inside, check=True)
    assert sweep("list", account)[1][ONE]["more"] is True  # the folder `sub` is there
    subprocess.run([*git, "add", "-A"], cwd=inside, check=True)
    subprocess.run([*git, "commit", "-qm", "all"], cwd=inside, check=True)
    (inside / "__pycache__").mkdir()
    (inside / "__pycache__" / "a.pyc").write_text("a")
    code, done = sweep("remove", account, ONE, asked(inside, "a.txt"))
    assert code == 0 and done["whole"] and not (inside / "__pycache__").exists() and (inside / "sub" / "b.txt").exists()
    assert not [path for path in (inside / ".git" / "objects").rglob("*") if path.is_file()]
    assert subprocess.run(["git", "status"], cwd=inside, capture_output=True, check=False).returncode == 0
    code, done = sweep("remove", account, ONE, asked(inside, "sub/b.txt"))
    assert os.listdir(inside) == [".git"] and sweep("list", account)[1][ONE] == {"files": [], "more": False}


def test_a_folder_that_is_gone_or_a_list_that_is_none_deletes_nothing(account):
    assert sweep("remove", account, TWO, json.dumps([["a.txt", 1]])) == (0, {"gone": ["a.txt"], "left": [], "size": 0, "whole": True})
    for bad in ("{}", '["a.txt"]', '[["a.txt"]]', '[["", 1]]', '[["a.txt", "1"]]', '[["a.txt", true]]', "x"):
        assert sweep("remove", account, ONE, bad)[0] != 0
    assert (account / ONE / "a.txt").exists()


def test_the_engines_side_refuses_an_outer_folder_and_sends_long_lists_in_parts():
    sent = []

    def answer(request):
        if request.method == "DELETE":  # the engine's records of commands, cleared first
            return httpx.Response(200, json={})
        words = shlex.split(json.loads(request.content)["command"])
        sent.append(words)
        names = [path for path, _ in json.loads(words[5])]
        return httpx.Response(200, json={"exit_code": 0, "stdout": json.dumps({"gone": names, "left": [], "size": len(names), "whole": True})})
    engine = Engine("http://komet-engine:8000", KEY, transport=httpx.MockTransport(answer))

    async def scenario():
        for root, account, conversation in (("/", "abcd", ONE), ("", "abcd", ONE), ("/w", "", ONE), ("/w", "..", ONE), ("/w", "a/b", ONE),
                                            ("/w", "abcd", ""), ("/w", "abcd", f"project-{ONE}")):
            with pytest.raises(EngineError):
                await engine.sweep_remove(root, account, conversation, {"a.txt": 1})
        assert sent == []
        files = {f"{'x' * 180}{number}.txt": number for number in range(1000)}
        done = await engine.sweep_remove("/w", "abcd", ONE, files)
        assert done["size"] == 1000 and set(done["gone"]) == set(files) and len(sent) > 3
        assert max(len(words[5]) for words in sent) < 70_000 and all(words[3:5] == ["/w/abcd", ONE] for words in sent)
    run(scenario())


def test_a_fork_keeps_what_was_marked_keep_and_its_copies_are_as_old_as_the_fork(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, plan_txt="kept", notes_txt="not kept")
            assert (await live(client, "48h", 2)).status_code == 200
            await hub.care.tick()
            hub.life.hold(one, "plan.txt", True)
            hub.life.went(one, ["old.txt"], "person")
            hub.clock.passes(40 * 3600)
            await hub.care.tick()
            answer = await client.post(f"/hub/api/conversations/{one}/fork", json={}, headers=BROWSER)
            assert answer.status_code == 201, answer.text
            two = answer.json()["id"]
            hub.engine.conversations[two]["status"] = "finished"
            hub.engine.put()
            assert hub.names(two) == ["notes.txt", "plan.txt"] and hub.life.held(two) == {"plan.txt"}
            assert [row["path"] for row in hub.life.gone(two)] == ["old.txt"]
            await hub.care.tick()
            hub.clock.passes(10 * 3600)
            await hub.care.tick()  # 50 hours after the original's files, 10 after the fork's
            assert hub.names(one) == ["plan.txt"] and hub.names(two) == ["notes.txt", "plan.txt"]
            hub.clock.passes(40 * 3600)
            await hub.care.tick()
            assert hub.names(two) == ["plan.txt"]
    run(scenario())


def test_a_fork_that_fails_leaves_no_mark(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, plan_txt="kept")
            hub.life.hold(one, "plan.txt", True)

            def broken(*_):
                raise EngineError("no")
            hub.conversations.fork_whole = broken
            assert (await client.post(f"/hub/api/conversations/{one}/fork", json={}, headers=BROWSER)).status_code == 502
            assert hub.life._db.execute("SELECT DISTINCT conversation FROM held").fetchall() == [(one,)]
    run(scenario())


def test_a_conversation_moved_into_a_project_takes_no_marks_and_no_clean_up_along(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await hub.begun(client, plan_txt="kept", notes_txt="not kept")
            hub.life.hold(one, "plan.txt", True)
            garden = (await client.post("/hub/api/projects", json={"name": "Garden"}, headers=BROWSER)).json()["id"]
            answer = await client.post(f"/hub/api/conversations/{one}/move", json={"project": garden}, headers=BROWSER)
            assert answer.status_code == 200, answer.text
            assert not hub.life.held(one)  # a project's files have no time to go, and these are copies in its folder now
    run(scenario())
