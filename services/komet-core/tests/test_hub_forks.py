"""Fork chat (komet/hub/forks.py): a copy to go on from, with files of its own, in which nothing of the past is done again."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, Hub, run
from test_hub_team import TeamHub, begin, handed, quiet, texts, until
from test_komet_cli import Bench

from komet.hub.engine import in_folder
from komet.hub.forks import COPIED, COPIED_WAS, fork_title
from komet.hub.moves import lifted

API = "/hub/api/conversations"
STAND_IN = Path(__file__).parent / "page" / "stand_in.js"
STATIC = Path(__file__).resolve().parents[1] / "komet" / "hub" / "static"


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    from komet.hub import accounts, app, team
    monkeypatch.setitem(accounts.SCRYPT, "n", 2**4)
    monkeypatch.setattr(app, "EVERY", 0.005)
    monkeypatch.setattr(team, "APART", 0.005)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


@pytest.fixture
def crew(tmp_path):
    made = TeamHub(tmp_path)
    yield made
    made.close()


async def talk(hub, client, text="Make a file", **more):
    one = (await client.post(API, json={"text": text, **more}, headers=BROWSER)).json()["id"]
    hub.engine.agent_works(one)
    return one


async def fork(client, one, **body):
    return await client.post(f"{API}/{one}/fork", json=body, headers=BROWSER)


async def read(client, one):
    return (await client.get(f"{API}/{one}/events")).json()


def folder(hub, one):
    return hub.engine.conversations[one]["start"]["workspace"]["working_dir"]


def test_the_whole_conversation_is_copied_with_files_of_its_own_and_the_original_stays(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            hub.engine.files = {folder(hub, one) + "/c.py": b"print(1)"}
            before = json.dumps(hub.engine.conversations[one], sort_keys=True)
            answer = await fork(client, one)
            assert answer.status_code == 201 and answer.json()["files"] == "copied", answer.text
            two = answer.json()["id"]
            first, second = await read(client, one), await read(client, two)
            assert json.dumps(hub.engine.conversations[one], sort_keys=True) == before
            assert second["title"] == "Make a file (fork)" and second["forked"] == {"title": "Make a file", "part": False, "id": one}
            assert first["forked"] is None and [i["text"] for i in second["items"]] == [i["text"] for i in first["items"]]
            assert folder(hub, two).endswith("/" + two) and folder(hub, one).endswith("/" + one)
            assert hub.engine.files[folder(hub, two) + "/c.py"] == b"print(1)"
            assert set(hub.engine.conversations) == {one, two}  # the engine's passing copy is gone
            began, again = (hub.engine.conversations[each]["start"] for each in (one, two))
            assert again["hook_config"] == began["hook_config"]
            assert again["agent"] == in_folder(began["agent"], again["workspace"]["working_dir"])  # the guard, the key and the tools
            await client.post(f"{API}/{two}/messages", json={"text": "Go on"}, headers=BROWSER)
            sent = [body for method, path, body in hub.engine.calls if method == "POST" and path == f"/api/conversations/{two}/events"]
            assert sent[-1]["content"][0]["text"] == "Go on"  # nothing to add: talk and files are of the same moment
    run(scenario())


def test_a_fork_at_an_answer_ends_there_and_komet_is_told_once_that_the_files_may_be_newer(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            at = next(i["event"] for i in (await read(client, one))["items"] if i["kind"] == "assistant")
            await client.post(f"{API}/{one}/messages", json={"text": "Now another"}, headers=BROWSER)
            hub.engine.agent_works(one)
            two = (await fork(client, one, event=at)).json()["id"]
            page = await read(client, two)
            assert page["forked"]["part"] is True and page["items"][-1]["event"] == at
            assert "Now another" not in json.dumps(page["items"])
            for text in ("First", "Second"):
                await client.post(f"{API}/{two}/messages", json={"text": text}, headers=BROWSER)
            said = [body["content"][0]["text"] for method, path, body in hub.engine.calls
                    if method == "POST" and path == f"/api/conversations/{two}/events"]
            assert said == [f"First\n\n{COPIED}", "Second"]
            page = await read(client, two)  # that line is KOMET's, so the page shows it as a note and not as the person's words
            assert texts(page, "user")[-2:] == ["First", "Second"]
            assert texts(page, "note") == ["KOMET was told that the files may be newer than what was said so far."]
    run(scenario())


def test_an_answer_given_as_a_step_is_copied_with_its_end_or_the_model_would_not_see_it(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            held, make = hub.engine.conversations[one]["events"], hub.engine._event
            step = make("ActionEvent", "agent", tool_name="finish", action={"message": "All done."})
            held += [step, make("ObservationEvent", "environment", tool_name="finish", action_id=step["id"], observation={"content": []}),
                     make("MessageEvent", "agent", llm_message={"content": [{"type": "text", "text": "Later."}]})]
            two = (await fork(client, one, event=step["id"])).json()["id"]
            assert hub.engine.conversations[two]["events"][-1].get("action_id") == step["id"]
    run(scenario())


def test_what_was_remembered_in_the_copied_part_is_shown_and_not_remembered_again(tmp_path):
    hub = Hub(tmp_path, memory=True)

    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            hub.engine.agent_remembers(one, 'remember "The person likes tea."')
            notes = [i["text"] for i in (await read(client, one))["items"] if i["kind"] == "note"]
            assert len(notes) == 1
            for number in (await client.get("/hub/api/memory")).json()["notes"]:
                await client.delete(f"/hub/api/memory/{number['id']}", headers=BROWSER)
            two = (await fork(client, one)).json()["id"]
            await client.delete(f"{API}/{one}", headers=BROWSER)
            three = (await fork(client, two)).json()["id"]  # a fork of the fork, after the original is gone
            for each in (two, three):
                page = await read(client, each)
                assert [i["text"] for i in page["items"] if i["kind"] == "note"] == notes
            assert "id" not in (await read(client, two))["forked"] and (await read(client, two))["forked"]["title"] == "Make a file"
            assert (await client.get("/hub/api/memory")).json()["notes"] == []
            hub.engine.agent_remembers(three, 'remember "The person likes coffee."')  # said in the fork itself: carried out
            await read(client, three)
            assert [n["text"] for n in (await client.get("/hub/api/memory")).json()["notes"]] == ["The person likes coffee."]
    run(scenario())


def test_a_handoff_in_the_copied_part_starts_nobody_again_even_when_the_original_is_gone(crew):
    async def scenario():
        async with crew.signed() as client:
            one, _, child = await handed(crew, client)
            assert (await fork(client, one)).status_code == 409  # a specialist at work is KOMET at work
            crew.engine.ends(child, answer="Found them.")
            await until(lambda: len(crew.engine.sent(one)) == 2, "the report")
            crew.engine.ends(one, answer="Here they are.")
            await quiet(crew, one)
            notes = texts(await read(client, one), "note")
            two = (await fork(client, one)).json()["id"]
            assert (await client.delete(f"{API}/{one}", headers=BROWSER)).status_code == 200
            began = len(crew.engine.started())
            page = await read(client, two)
            await quiet(crew, two)
            assert crew.rows(two) == [] and len(crew.engine.started()) == began
            assert [note for note in texts(page, "note")] == notes and "Here they are." in texts(page, "assistant")
            assert "Found them." not in "".join(texts(page, "user"))
            await client.post(f"{API}/{two}/messages", json={"text": "Once more"}, headers=BROWSER)
            await handed(crew, client, parent=two, task="Find a fourth.")  # asked for in the fork itself: carried out
            assert [row["task"] for row in crew.rows(two)] == ["Find a fourth."]
    run(scenario())


def test_in_a_project_the_folder_is_shared_as_always_and_no_file_is_copied(hub):
    async def scenario():
        async with hub.signed() as client:
            project = (await client.post("/hub/api/projects", json={"name": "Garden", "about": "Beds"}, headers=BROWSER)).json()["id"]
            one = await talk(hub, client, project=project)
            answer = (await fork(client, one)).json()
            assert answer["files"] == "project" and folder(hub, answer["id"]) == folder(hub, one)
            assert len([words for words in hub.engine.copier if words[0] != "--drop"][0]) == 4
            assert (await read(client, answer["id"]))["project"] == project
    run(scenario())


@pytest.mark.parametrize("state", ["running", "nothing there", "not an answer", "another person", "not begun"])
def test_a_fork_is_refused_and_nothing_is_made(hub, state):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            one = await talk(hub, client)
            mine = (await read(client, one))["items"][0]["event"]
            if state == "running":
                hub.engine.conversations[one]["status"] = "running"
            if state == "not begun":
                hub.conversations.mark(one, "uncertain")
            answer = await fork(guest if state == "another person" else client, "nope" if state == "nothing there" else one,
                                **({"event": mine} if state == "not an answer" else {}))
            assert answer.status_code == {"running": 409, "not begun": 409}.get(state, 404)
            assert not [path for method, path, _ in hub.engine.calls if path.endswith("/fork")]
            assert len((await client.get(API)).json()["conversations"]) == 1
    run(scenario())


@pytest.mark.parametrize("fault", ["fork", "copy", "start"])
def test_a_fork_that_fails_leaves_the_original_and_nothing_else(hub, fault):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            if fault == "fork":
                hub.engine.fail[("POST", "fork")] = 500
            elif fault == "copy":
                hub.engine.copier_fails = True
            else:
                hub.engine.fail[("POST", "conversations")] = "timeout"
            answer = await fork(client, one)
            assert answer.status_code == 502 and "as it was" in answer.json()["error"]
            assert set(hub.engine.conversations) == {one}
            assert [row["id"] for row in (await client.get(API)).json()["conversations"]] == [one]
            assert hub.conversations.half_forks() == [] and (fault == "fork" or hub.engine.copier[-1][0] == "--drop")
    run(scenario())


def test_a_copy_komet_core_was_making_when_it_stopped_is_cleared_away(crew):
    async def scenario():
        async with crew.signed() as client:
            one = await begin(client)
            account = crew.conversations.whose(one)["account"]
            half = crew.conversations.create(account, "Half")
            crew.conversations.add_fork(half, one, "Make a file", None)
            passing = crew.engine_client._passing(half)
            crew.engine.conversations[passing] = {"events": [], "status": "idle", "start": {}}
            crew.engine.ends(one, answer="Done.")
            await crew.hub.state.resume()
            assert crew.engine.copier[-1][:2] == ["--drop", half] and crew.engine.copier[-1][2].endswith(half)
            assert passing not in crew.engine.conversations and crew.conversations.owned(account, half) is None
            assert crew.conversations.owned(account, one)
    run(scenario())


def test_the_name_of_a_fork_fits_a_name():
    assert fork_title("Tea", 80) == "Tea (fork)"
    assert len(fork_title("x" * 80, 80)) == 80 and fork_title("x" * 80, 80).endswith("… (fork)")


def test_a_task_asked_for_in_the_copied_part_is_not_made_again(tmp_path):
    from test_hub_tasks_team import Both
    hub = Both(tmp_path)

    async def scenario():
        async with hub.signed() as client:
            one = await begin(client)
            hub.engine.runs(one, 'task-add "every day at 7:30" "Say it."', "Passed to KOMET's tasks: every day at 7:30 | Say it.")
            hub.engine.ends(one, answer="Made.")
            await read(client, one)
            await quiet(hub, one)
            made = (await client.get("/hub/api/tasks")).json()["tasks"]
            assert len(made) == 1
            await client.delete(f"/hub/api/tasks/{made[0]['id']}", headers=BROWSER)
            two = (await fork(client, one)).json()["id"]
            await client.delete(f"{API}/{one}", headers=BROWSER)
            assert any("made a task" in note for note in texts(await read(client, two), "note"))
            assert (await client.get("/hub/api/tasks")).json()["tasks"] == []
    run(scenario())
    hub.close()


# --- the terminal command

def test_komet_forks_a_conversation_and_goes_on_in_the_fork(tmp_path):
    bench = Bench(tmp_path)
    bench.login()
    bench.run("exec", "count the files")
    one = bench.state()["last"]
    code, out, _ = bench.run("session", "fork", "last")
    two = bench.state()["last"]
    assert code == 0 and two != one and one[:8] in out and two[:8] in out and "own copy of the files" in out
    assert "count the files (fork)" in bench.run("session", "list")[1]
    code, out, _ = bench.run("session", "fork", one, "--json")
    assert code == 0 and json.loads(out)["files"] == "copied"
    assert bench.run("session", "fork", "nothing-like-it")[0] == 2 and bench.run("session", "fork", "1", "2")[0] == 2


# --- the page

FORKED = """const {page,settle,$,begin}=kit;
const items=[{kind:"user",at:"",text:"Hello",event:"e1"},{kind:"assistant",at:"",text:"Hi.",event:"e2"},
  {kind:"assistant",at:"",text:"A specialist's.",who:"coder"}];
await begin({"api/me":{name:"owner",role:"admin",listen:false},"api/projects":{projects:[]},"api/turns":{working:[],new:[]},
  "api/conversations":{conversations:[{id:"c1",title:"Plan",created:1,state:"ready",project:null}]},
  "api/conversations/c1/events":{items,next:3,status:"idle",working:false,forked:null},
  "api/conversations/c1/fork":{id:"c2",files:"copied",left:0},
  "api/conversations/c2/events":{items:items.slice(0,2),next:2,status:"idle",working:false,forked:{title:"<b>Plan</b>",part:true,id:"c1"}}});
page.querySelectorAll(".talks button[data-id]")[0].click();await settle();
const here=$("transcript").querySelectorAll(".fork-here"),before=$("forked").hidden;
here[0].click();await settle();await settle();
const line=$("forked"),asked=kit.world.asked;
return {here:here.length,before,line:line.textContent,back:line.querySelectorAll("button").map(node=>node.textContent),hidden:line.hidden,asked};
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on this computer")
def test_the_page_forks_at_an_answer_opens_the_fork_and_says_where_it_came_from():
    done = subprocess.run(["node", str(STAND_IN), str(STATIC / "hub.js"), FORKED], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    assert seen["here"] == 1 and seen["before"] is True and seen["hidden"] is False
    assert seen["back"] == ["<b>Plan</b>"] and "The files are as they were when it was forked" in seen["line"]


def test_both_places_offer_a_fork():
    page, code = (STATIC / "index.html").read_text(encoding="utf-8"), (STATIC / "hub.js").read_text(encoding="utf-8")
    assert 'id="row-fork">Fork chat</button>' in page and '["row-fork",at=>fork(at.row.id)]' in code


def test_in_a_project_a_fork_has_the_originals_rules_and_goes_without_the_same_things(hub):
    """Its switches are enforced by the guard and the tools the conversation began with: a fork must not be the way round them."""
    async def scenario():
        async with hub.signed() as client:
            made = (await client.post("/hub/api/projects", json={"name": "Quiet"}, headers=BROWSER)).json()["id"]
            put = await client.put(f"/hub/api/projects/{made}", json={"settings": {"internet": False, "goal": "Answer in French."}}, headers=BROWSER)
            assert put.status_code == 200, put.text
            one = await talk(hub, client, project=made)
            two = (await fork(client, one)).json()["id"]
            began, now = (hub.engine.conversations[each]["start"] for each in (one, two))
            assert "--without internet" in json.dumps(now["hook_config"])
            assert now["hook_config"] == began["hook_config"] and now["agent"] == began["agent"]
            assert hub.conversations.given(two) == hub.conversations.given(one) and "internet" in hub.conversations.given(two)["without"]
            answer = next(item["event"] for item in (await read(client, one))["items"] if item["kind"] == "assistant")
            cut = await fork(client, one, event=answer)
            assert cut.status_code == 201, cut.text
            assert hub.conversations.given(cut.json()["id"])["stamp"] == ""  # what it was told may lie after the cut: once more
            assert (await client.put(f"/hub/api/projects/{made}", json={"settings": {"archived": True}}, headers=BROWSER)).status_code == 200
            assert (await fork(client, one)).status_code == 409
    run(scenario())


# --- Try again, Edit: a fork that ends before one of the person's messages

def test_a_fork_before_a_message_ends_where_that_message_began_and_the_original_keeps_it(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            await client.post(f"{API}/{one}/messages", json={"text": "Now another"}, headers=BROWSER)
            hub.engine.agent_works(one)
            was = await read(client, one)
            mine = [i["event"] for i in was["items"] if i["kind"] == "user"]
            answer = [i["event"] for i in was["items"] if i["kind"] == "assistant"][0]
            made = await fork(client, one, before=mine[1])
            assert made.status_code == 201, made.text
            page = await read(client, made.json()["id"])
            assert texts(page, "user") == ["Make a file"] and page["items"][-1]["event"] == answer and page["forked"]["part"] is True
            assert (await read(client, one))["items"] == was["items"]
    run(scenario())


def test_the_first_message_is_asked_anew_with_the_same_tools_and_rules_and_nothing_before_it(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            first = next(i["event"] for i in (await read(client, one))["items"] if i["kind"] == "user")
            two = (await fork(client, one, before=first)).json()["id"]
            assert (await read(client, two))["items"] == []
            assert [event["kind"] for event in hub.engine.conversations[two]["events"]] == ["SystemPromptEvent"]
            await client.post(f"{API}/{two}/messages", json={"text": "Make two files"}, headers=BROWSER)
            page = await read(client, two)
            assert texts(page, "user") == ["Make two files"]
            assert texts(page, "note") == ["KOMET was told that the files may be newer than what was said so far."]
            mine = next(i["event"] for i in page["items"] if i["kind"] == "user")
            hub.engine.agent_works(two)
            assert (await fork(client, two, before=mine)).status_code == 201  # and once more, from the fork
    run(scenario())


def test_the_line_a_fork_was_told_at_first_is_still_shown_as_a_note():
    for line in (COPIED, COPIED_WAS):
        assert lifted(f"Go on.\n\n{line}") == ("Go on.", ["KOMET was told that the files may be newer than what was said so far."])


def test_a_fork_before_what_is_no_message_of_the_persons_is_refused(hub):
    async def scenario():
        async with hub.signed() as client:
            one = await talk(hub, client)
            answer = next(i["event"] for i in (await read(client, one))["items"] if i["kind"] == "assistant")
            count = len(hub.engine.conversations)
            for body, status in (({"before": answer}, 404),
                                 ({"before": "nothing"}, 404), ({"before": 7}, 404), ({"before": answer, "event": answer}, 400)):
                assert (await fork(client, one, **body)).status_code == status
            assert len(hub.engine.conversations) == count
    run(scenario())


AGAIN = """const {page,settle,$,begin}=kit;
const items=[{kind:"user",at:"",text:"Hello",event:"e1"},{kind:"assistant",at:"",text:"Hi.",event:"e2"},
  {kind:"user",at:"",text:"Count",event:"e3"},{kind:"assistant",at:"",text:"Three.",event:"e4"}];
const talk=(items,more)=>Object.assign({items,next:items.length,status:"idle",working:false,forked:null},more);
await begin({"api/me":{name:"owner",role:"admin",listen:false},"api/projects":{projects:[]},"api/turns":{working:[],new:[]},
  "api/conversations":{conversations:[{id:"c1",title:"Plan",created:1,state:"ready",project:null}]},
  "api/conversations/c1/events":talk(items),"api/conversations/c1/fork":{id:"c2",files:"copied",left:0},
  "api/conversations/c2/events":talk(items.slice(0,2),{forked:{title:"Plan",part:true,id:"c1"}}),"api/conversations/c2/messages":{sent:true}});
const bodies=[],plain=kit.world.fetch;kit.world.fetch=(path,init)=>{if(init.method==="POST")bodies.push([path,init.body]);return plain(path,init)};
const openIt=async()=>{page.querySelectorAll(".talks button[data-id]")[0].click();await settle();await settle()};
await openIt();
const found=()=>({edit:$("transcript").querySelectorAll(".mine").length,again:$("transcript").querySelectorAll(".try-again").length});
const first=found();
$("transcript").querySelectorAll(".try-again")[0].click();for(let n=0;n<6;n++)await settle();
const tried=bodies.splice(0);
await openIt();
$("text").value="half a thought";$("transcript").querySelectorAll(".mine")[0].children[0].click();
const kept=[$("text").value,$("editing").hidden];
$("text").value="";$("transcript").querySelectorAll(".mine")[0].children[0].click();
const editing=[$("text").value,$("editing").hidden];
$("text").value="Count again";$("bar").fire("submit");for(let n=0;n<6;n++)await settle();
return {first,tried,kept,editing,edited:bodies,after:[$("text").value,$("editing").hidden]};
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on this computer")
def test_try_again_and_edit_stand_under_the_last_turn_alone_and_ask_in_a_fork():
    done = subprocess.run(["node", str(STAND_IN), str(STATIC / "hub.js"), AGAIN], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)

    def sent(text):
        return [["api/conversations/c1/fork", {"before": "e3"}], ["api/conversations/c2/messages", {"text": text}]]
    assert seen["first"] == {"edit": 1, "again": 1}
    assert [[path, json.loads(body)] for path, body in seen["tried"]] == sent("Count")
    assert seen["kept"] == ["half a thought", True]  # what is in the box is not written over
    assert seen["editing"] == ["Count", False]
    assert [[path, json.loads(body)] for path, body in seen["edited"]] == sent("Count again") and seen["after"] == ["", True]
