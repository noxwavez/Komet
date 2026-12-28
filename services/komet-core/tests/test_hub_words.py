"""Search in what was said: the index of messages, how it is filled, whose words a search finds, and how the page opens one."""
import asyncio
import json
import os
import shutil
import sqlite3
import stat
import subprocess
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, Hub
from test_komet_cli import Bench

import komet.hub
from komet.hub.engine import EngineError
from komet.hub.words import Reader, Words, excerpt_of, query_of, spoken

STATIC = Path(komet.hub.__file__).resolve().parent / "static"
STAND_IN = Path(__file__).parent / "page" / "stand_in.js"
SCRIPT = (STATIC / "hub.js").read_text(encoding="utf-8")
HOSTILE = '<img src=x onerror="alert(1)">'


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def words(tmp_path):
    made = Words(tmp_path / "words.sqlite")
    yield made
    made.close()


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, words=True)
    yield made
    made.words.close()
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


def put(words, conversation, *said, account="a1", day=1):
    words.put(account, conversation, [(f"{conversation}-{n}", "you" if n % 2 == 0 else "komet", f"2026-12-{day:02d}T10:00:{n:02d}", text)
                                      for n, text in enumerate(said)], "2026-12-01", 1.0, True)


def found(words, text, account="a1", **more):
    return [hit["event"] for hit in words.find(account, text, **more)[0]]


def plain(hit):
    return "".join(piece["text"] for piece in hit["excerpt"])


# --- what a search finds

def test_a_word_finds_longer_ones_without_regard_to_capitals_and_accents(words):
    put(words, "c1", "Where do I plant the Gärten?", "In the café, facing Über-Straße.")
    for typed in ("garten", "GÄRT", "plant garten", "ga\u0308rten"):
        assert found(words, typed) == ["c1-0"], typed
    for typed in ("cafe", "uber", "straße", "facing caf"):
        assert found(words, typed) == ["c1-1"], typed
    assert found(words, "arten") == [] and found(words, "plant cafe") == []  # not from the middle; every word in one message


def test_no_sign_in_a_search_means_anything_to_the_index(words):
    put(words, "c1", "plain words OR NOT near", "C++ costs 100% of snake_case")
    for typed in ('"', "*", "^", "()", "%", "' OR 1=1 --", 'text:"', "{a b}: x", "a AND", "NEAR(", "\x00", "-", "\ud800", "+", None, 5, ""):
        words.find("a1", typed)  # no error, whatever it is
    assert found(words, "%") == [] and found(words, '"') == []
    assert found(words, "or not") == ["c1-0"] and found(words, "NEAR") == ["c1-0"]
    assert found(words, "text:plain") == []  # no column is named: both are words
    assert found(words, "snake_case") == ["c1-1"] and found(words, "100%") == ["c1-1"]
    assert query_of('a" OR "b') == '"a"* "OR"* "b"*' and query_of("x " * 500).count('"x"*') == 8


def test_only_the_accounts_own_messages_are_found(words):
    put(words, "c1", "the secret garden")
    put(words, "c2", "my secret", account="a2")
    assert found(words, "secret") == ["c1-0"] and found(words, "secret", "a2") == ["c2-0"] and found(words, "secret", "a3") == []


def test_a_conversation_is_told_once_with_its_newest_message_and_the_newest_first(words):
    put(words, "c1", "garden one", "garden two", "garden three", day=1)
    put(words, "c2", "garden four", day=2)
    hits, more = words.find("a1", "garden")
    assert [(hit["event"], hit["hits"], hit["who"]) for hit in hits] == [("c2-0", 1, "you"), ("c1-2", 3, "you")] and more is False
    assert found(words, "garden", limit=1) == ["c2-0"] and words.find("a1", "garden", limit=1)[1] is True


def test_the_first_message_of_one_found_by_its_name_is_not_told_again(words):
    put(words, "c1", "Plan the garden", "Here it is.")
    put(words, "c2", "Plan the garden", "The garden is planned.")
    assert found(words, "garden", named=["c1", "c2"]) == ["c2-1"] and len(found(words, "garden")) == 2


def test_an_excerpt_is_plain_pieces_around_the_found_words(words):
    put(words, "c1", "lead " * 60 + "## The **garden** `" + HOSTILE + "` " + "tail " * 60, "x" * 3000 + " garden " + "y" * 3000)
    first = words.find("a1", "onerror", named=[])[0][0]
    assert HOSTILE in plain(first) and [piece["text"] for piece in first["excerpt"] if piece["hit"]] == ["onerror"]
    long = words.find("a1", "garden")[0][0]
    assert len(plain(long)) < 300 and [piece["text"] for piece in long["excerpt"] if piece["hit"]] == ["garden"]
    assert excerpt_of("a \x02b\x03 **c**\n\n# d") == [{"text": "a ", "hit": False}, {"text": "b", "hit": True}, {"text": " c d", "hit": False}]


def test_names_are_found_without_their_accents_too(hub):
    async def scenario():
        async with hub.signed() as owner:
            mine = await begin(hub, owner, "Behind the café")
            for typed in ("cafe", "CAFÉ", "cafe\u0301"):
                assert [row["id"] for row in (await search(owner, typed))["conversations"]] == [mine], typed

    run(scenario())


# --- what is kept

def test_only_messages_and_answers_go_in_and_no_engine_path_with_them():
    def message(source, text, **more):
        return {"id": source + text[:3], "kind": "MessageEvent", "source": source, "timestamp": "t",
                "llm_message": {"content": [{"type": "text", "text": text}]}, **more}
    events = [message("user", "Hello"), message("agent", "Saved as /workspace/hub/a/c/report.docx."), message("environment", "a reminder"),
              message("user", "a report", sender="another"),
              {"id": "e1", "kind": "ActionEvent", "tool_name": "terminal", "action": {"command": "cat secret"}, "thought": [{"text": "a thought"}]},
              {"id": "e2", "kind": "ObservationEvent", "tool_name": "terminal", "observation": {"content": "what it printed"}},
              {"id": "e3", "kind": "ActionEvent", "tool_name": "finish", "action": {"message": "All done."}},
              {"kind": "MessageEvent", "source": "user", "llm_message": {"content": "no id"}}]
    assert [(who, text) for _, who, _, text in spoken(events, "/workspace/hub/a/c")] == \
        [("you", "Hello"), ("komet", "Saved as report.docx."), ("komet", "All done.")]


def test_reading_twice_writes_nothing_twice_and_forgetting_leaves_nothing_on_the_disk(tmp_path):
    index = Words(tmp_path / "words.sqlite")
    for _ in range(2):
        put(index, "c1", "the zanzibar plan")
        put(index, "c2", "kept")
    assert index.find("a1", "zanzibar")[0][0]["hits"] == 1
    index.forget("c1")
    assert found(index, "zanzibar") == [] and found(index, "kept") == ["c2-0"] and set(index.read()) == {"c2"}
    index.close()
    assert all(b"zanzibar" not in path.read_bytes() for path in tmp_path.iterdir())


def test_an_index_that_is_broken_or_of_another_version_is_made_again(tmp_path):
    path = tmp_path / "words.sqlite"
    path.write_bytes(b"this is no database" * 100)
    index = Words(path)
    put(index, "c1", "garden")
    index.close()
    index = Words(path)  # komet-core started again, or was rebuilt: what was read is there
    assert found(index, "garden") == ["c1-0"]
    index.close()
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA user_version=99")
    index = Words(path)
    assert found(index, "garden") == [] and index.read() == {}
    index.close()


# --- how it is filled

async def begin(hub, client, text="Hello."):
    made = await client.post("/hub/api/conversations", json={"text": text}, headers=BROWSER)
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def read_all(hub):
    while hub.hub.state.words.waiting or (hub.hub.state.words._task and not hub.hub.state.words._task.done()):
        await asyncio.sleep(0)


async def search(client, text):
    return (await client.get("/hub/api/search", params={"q": text})).json()


def test_a_turn_that_ended_can_be_found_by_its_owner_and_opened_at_the_message(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            mine = await begin(hub, owner, "Count them please")
            assert (await search(owner, "three files"))["said"] == []
            hub.engine.agent_works(mine)
            page = (await owner.get(f"/hub/api/conversations/{mine}/events?after=0")).json()
            await read_all(hub)
            asked = len(hub.engine.calls)
            answer = await search(owner, "files three")
            assert len(hub.engine.calls) == asked  # the engine is not asked by a search
            (hit,) = answer["said"]
            assert (hit["id"], hit["title"], hit["who"], hit["project"]) == (mine, "Count them please", "komet", None) and "account" not in hit
            assert hit["event"] in [item.get("event") for item in page["items"] if item["kind"] == "assistant"]
            assert all("event" not in item for item in page["items"] if item["kind"] not in ("user", "assistant"))
            assert (await search(guest, "files three"))["said"] == [] and (await search(owner, "Traceback"))["said"] == []
            assert (await owner.delete(f"/hub/api/conversations/{mine}", headers=BROWSER)).status_code == 200
            assert (await search(owner, "files"))["said"] == [] and hub.words.held() == []

    run(scenario())


def test_a_start_reads_only_what_was_not_read_yet_and_carries_nothing_out(hub):
    async def scenario():
        async with hub.signed() as owner:
            one, two = await begin(hub, owner, "First thing"), await begin(hub, owner, "Second thing")
            for each in (one, two):
                hub.engine.agent_remembers(each, "remember likes tea")
            hub.words.put("a1", "gone", [("e", "you", "t", "deleted while komet-core was away")], "t", 1.0, True)
            reader = hub.hub.state.words
            assert reader.old == 0
            hub.engine.calls.clear()
            await reader.start()
            assert set(hub.words.read()) == {one, two} and found(hub.words, "first", hub.conversations.whose(one)["account"]) != []
            assert hub.engine.calls and all(method == "GET" for method, _, _ in hub.engine.calls)  # it reads, and nothing else
            hub.engine.calls.clear()
            await reader.start()
            assert hub.engine.calls == []  # nothing is new: the engine is not asked at all
            hub.conversations.turn_begins(two)
            await reader.start()
            assert {path.split("/")[3] for _, path, _ in hub.engine.calls if "conversations/" in path} == {two}

    run(scenario())


def test_a_turn_still_running_is_read_again_later(hub):
    async def scenario():
        async with hub.signed() as owner:
            mine = await begin(hub, owner, "Working on it")
            await hub.hub.state.words.read(mine)  # komet-core started in the middle of the turn
            assert hub.words.read() == {}
            hub.engine.agent_works(mine)
            await hub.hub.state.words.start()
            assert (await search(owner, "done three"))["said"][0]["id"] == mine

    run(scenario())


def test_a_conversation_deleted_while_it_is_read_leaves_nothing(hub):
    async def scenario():
        async with hub.signed() as owner:
            mine = await begin(hub, owner, "Soon gone")
            hub.engine.agent_works(mine)
            real = hub.engine_client.events

            async def slow(conversation, **more):
                events = await real(conversation, **more)
                assert (await owner.delete(f"/hub/api/conversations/{mine}?working=stop", headers=BROWSER)).status_code == 200
                return events
            hub.engine_client.events = slow
            await hub.hub.state.words.read(mine)
            assert hub.words.held() == [] and mine not in hub.engine.conversations

    run(scenario())


def test_an_engine_that_does_not_answer_stops_neither_the_start_nor_the_search(hub, monkeypatch):
    monkeypatch.setattr("komet.hub.words.PAUSE", 0)

    async def scenario():
        async with hub.signed() as owner:
            await begin(hub, owner, "Garden")

            async def dead(*_, **__):
                raise EngineError("down")
            hub.engine_client.status = dead
            reader = Reader(hub.words, hub.conversations, hub.engine_client, lambda *_: "")
            await reader.start()
            assert reader.old == 0 and hub.words.read() == {}
            assert [row["title"] for row in (await search(owner, "garden"))["conversations"]] == ["Garden"]

    run(scenario())


def test_the_index_lies_in_the_hubs_own_folder_which_nobody_else_can_open(tmp_path):
    from komet.hub.mount import build_hub
    hub = build_hub(enabled=True, env={"KOMET_ENGINE_KEY": "k" * 40}, data=tmp_path)
    assert hub.state.words is not None and (tmp_path / "hub" / "words.sqlite").is_file()
    assert stat.S_IMODE((tmp_path / "hub").stat().st_mode) == 0o700


# --- the terminal command

def test_komet_finds_a_conversation_by_what_was_said(tmp_path):
    bench = _with_words(Bench(tmp_path), tmp_path)
    bench.login()
    bench.run("exec", "count the files")
    mine = bench.state()["last"]
    run(bench.hub.hub.state.words.read(mine))
    code, out, _ = bench.run("session", "find", "three", "FILES")
    assert code == 0 and mine[:8] in out and "In what was said" in out and "Done: three files." in out and "KOMET" in out
    assert json.loads(bench.run("session", "find", "three files", "--json")[1])["said"][0]["id"] == mine
    assert "Nothing has that" in bench.run("session", "find", "zebra")[1]
    assert bench.run("session", "find")[0] == 2 and bench.run("session", "show", "1", "2")[0] == 2
    assert bench.run("session", "show", mine)[0] == 0


def _with_words(bench, tmp_path):
    from fastapi.testclient import TestClient
    bench.hub.accounts.close()
    bench.hub = Hub(tmp_path, words=True)
    bench.client = TestClient(bench.hub.app, base_url=str(bench.client.base_url))
    return bench


# --- the page

node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on this computer")
OPENED = """const {page,settle,$,begin,key}=kit;
const events=[{kind:"user",at:"2026-12-27T10:00:00",text:"Hello",event:"e1"},
  {kind:"assistant",at:"2026-12-27T10:00:01",text:"The garden.",event:"e2"}];
await begin({"api/me":{name:"owner",role:"admin",listen:false},"api/projects":{projects:[]},"api/conversations":{conversations:[]},
  "api/turns":{working:[],new:[]},
  "api/search":{conversations:[],projects:[],more:false,reading:true,
   said:[{id:"c1",title:"Plan",project:null,who:"komet",at:events[1].at,event:"e2",hits:1,
    excerpt:[{text:"The <b>",hit:false},{text:"garden",hit:true}]}]},
  "api/conversations/c1/events":{items:events,next:2,status:"idle",working:false}});
key("k",{ctrlKey:true});await settle();
$("find-text").value="gard";$("find-text").fire("input");for(const t of kit.world.timers.splice(0))if(t&&t.wait===90)t.does();await settle();
const row=$("find-list").querySelector(".find-row"),marks=row.querySelectorAll("mark").map(node=>node.textContent);
const note=$("find-note").textContent,said=row.textContent;
row.click();await settle();
const sought=$("transcript").children.filter(node=>node.classList.contains("sought"));
return {marks,said,note,sought:sought.map(node=>node.dataset.event)};
"""


@node
def test_the_page_shows_the_excerpt_as_text_and_opens_the_conversation_at_the_message():
    done = subprocess.run(["node", str(STAND_IN), str(STATIC / "hub.js"), OPENED], capture_output=True, text=True, timeout=60,
                          env={**os.environ, "TZ": "UTC"})
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    assert seen["marks"] == ["garden"] and "The <b>" in seen["said"] and "KOMET · Dec 27" in seen["said"]
    assert "still reading" in seen["note"] and seen["sought"] == ["e2"]


def test_the_found_words_are_put_in_the_page_as_text():
    code = SCRIPT[SCRIPT.index("async function findNow"):SCRIPT.index("function findChoose")]
    assert "node.textContent=typeof piece.text" in code and "innerHTML" not in code
