"""A project's own settings: whose they are, what they do to a conversation at its start and later, and what they cannot do."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER
from test_hub_list import node, page
from test_hub_projects import cheap_hash, hub, project, run, start  # noqa: F401  the fixtures are used by name

from komet.hub import projects as setting
from komet.hub import team
from komet.hub.agent import BROWSER as BROWSER_TOOL
from komet.hub.agent import GUARD, HOOKS, agent_spec, hooks
from komet.hub.projects import FIRST, ROOM, RULES, ProjectRefused
from komet.hub.store import ConversationStore
from komet.hub.view import view

GUARD_FILE = Path(__file__).resolve().parents[3] / "services" / "komet-engine" / "guard.py"
SPEC = {"model": "m", "model_url": "http://m/v1", "context": 32768}


def made(**settings):
    return {"id": "p1", "name": "House", "about": settings.pop("about", ""), "settings": FIRST | setting.checked(settings)}


def rule(text, on=True):
    return {"text": text, "on": on}


async def put(client, mine, settings, status=200, **more):
    answer = await client.put(f"/hub/api/projects/{mine}", json={"settings": settings, **more}, headers=BROWSER)
    assert answer.status_code == status, answer.text
    return answer.json()


async def say(client, conversation, text="Go on."):
    answer = await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": text}, headers=BROWSER)
    assert answer.status_code == 202, answer.text


def sent(hub, conversation):  # noqa: F811
    """The words of the last message the engine was sent for a conversation."""
    bodies = [body for method, path, body in hub.engine.calls if method == "POST" and path.endswith(f"/{conversation}/events")]
    return bodies[-1]["content"][0]["text"]


@pytest.mark.parametrize("bad", [
    None, [], {"colour": "neon"}, {"icon": "../x"}, {"internet": 1}, {"internet": "false"}, {"unknown": True}, {"goal": 5}, {"goal": "x" * 401},
    {"rules": "Never."}, {"rules": [{"text": ""}]}, {"rules": [{"text": "x" * 301}]}, {"rules": [{"text": "ok", "on": "yes"}]},
    {"rules": ["x"] * (RULES + 1)}, {"sources": ["x"] * 21}, {"sources": ["  "]}, {"length": "endless"}, {"tone": 1}, {"archived": None},
    {"pinned": ["/etc/passwd"]}, {"pinned": ["../other/notes.md"]}, {"pinned": ["a/../../b"]}, {"pinned": ["~/x"]}, {"pinned": ["a\\b"]},
    {"pinned": ["x"] * 9}])
def test_a_setting_that_will_not_do_is_refused(bad):
    with pytest.raises(ProjectRefused):
        setting.checked(bad)


def test_a_rule_is_kept_in_the_persons_own_words_on_one_line_and_in_their_order():
    kept = setting.checked({"rules": ["  Never  use\nred. ", {"text": "always \"cite\" <b>", "on": False}, "Never use red."]})["rules"]
    assert kept == [rule("Never use red."), rule("always \"cite\" <b>", False), rule("Never use red.")]


def test_only_the_rules_that_are_on_are_given_and_they_say_where_they_stand():
    block = setting.rules_block(made(rules=["First.", rule("Not now.", False), "Second."]))
    assert block.endswith("1. First.\n2. Second.") and "Not now." not in block
    for lower in ("AGENTS.md", "remembers", "general wishes"):
        assert lower in block.split("They stand above")[1].split("; only KOMET's own")[0]
    assert setting.rules_block(made(rules=[rule("Off.", False)])) == ""


def test_the_words_of_a_project_have_one_room_and_what_does_not_fit_is_refused_whole(tmp_path):
    store = ConversationStore(tmp_path / "c.sqlite")
    mine = store.add_project("a1", "House", "x" * 2000)["id"]
    full = [f"{n} " + "r" * 290 for n in range(RULES)]
    with pytest.raises(ProjectRefused, match=str(ROOM)):
        store.change_project("a1", mine, about="short", settings={"rules": full, "goal": "g"})
    assert store.project("a1", mine)["about"] == "x" * 2000 and store.project("a1", mine)["settings"]["rules"] == []
    store.change_project("a1", mine, settings={"rules": [rule(text, False) for text in full]})  # what is off takes no room
    with pytest.raises(ProjectRefused):
        store.add_project("a1", "Copy", settings={**FIRST, "rules": [rule(text) for text in full]})
    store.close()


def test_the_store_keeps_only_what_was_set_and_reads_what_it_does_not_know_as_unset(tmp_path):
    store = ConversationStore(tmp_path / "c.sqlite")
    mine = store.add_project("a1", "House")["id"]
    held = lambda: store._db.execute("SELECT settings FROM projects WHERE id=?", (mine,)).fetchone()[0]  # noqa: E731
    assert held() is None and store.project("a1", mine)["settings"] == FIRST
    store.change_project("a1", mine, settings={"goal": "Move."})
    store.change_project("a1", mine, settings={"internet": False})
    assert json.loads(held()) == {"goal": "Move.", "internet": False}  # what was not named stays
    assert store.change_project("a2", mine, settings={"goal": "Mine."}) is None and store.project("a2", mine) is None
    store._db.execute("UPDATE projects SET settings=?", (json.dumps({"goal": "Move.", "internet": "off", "newer": 1, "pinned": ["../x"]}),))
    assert store.project("a1", mine)["settings"] == FIRST | {"goal": "Move."}
    store._db.execute("UPDATE projects SET settings='not json'")
    assert store.project("a1", mine)["settings"] == FIRST
    store.close()


def test_a_store_from_before_these_settings_is_carried_over_and_nothing_is_told_twice(tmp_path):
    old = sqlite3.connect(tmp_path / "c.sqlite")
    old.executescript("CREATE TABLE conversations (id TEXT PRIMARY KEY, account TEXT NOT NULL, title TEXT NOT NULL, created REAL NOT NULL, "
                      "state TEXT NOT NULL CHECK (state IN ('starting', 'ready', 'uncertain')), project TEXT);"
                      "CREATE TABLE projects (id TEXT PRIMARY KEY, account TEXT NOT NULL, name TEXT NOT NULL, about TEXT NOT NULL, "
                      "created REAL NOT NULL);"
                      "INSERT INTO projects VALUES ('p1', 'a1', 'House', 'Plan it.', 1.0);"
                      "INSERT INTO conversations VALUES ('c1', 'a1', 'In it', 1.0, 'ready', 'p1'), ('c2', 'a1', 'Loose', 1.0, 'ready', NULL);")
    old.commit()
    old.close()
    store = ConversationStore(tmp_path / "c.sqlite")
    now = store.project("a1", "p1")
    assert now["settings"] == FIRST and now["about"] == "Plan it."
    assert store.given("c1") == {"project": "p1", "stamp": setting.stamp(now), "without": ()} and store.given("c2") is None
    store._db.execute("UPDATE conversations SET project='p1' WHERE id='c2'")  # moved into it since
    store.close()
    again = ConversationStore(tmp_path / "c.sqlite")
    assert again.given("c2") is None  # a second start does not claim that it was told
    again.remove("c1")
    assert again.given("c1") is None
    again.close()


def test_a_new_conversation_is_given_the_settings_with_the_rules_last(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            await client.put("/hub/api/settings", json={"length": "long", "tone": "warm", "about": "I am a nurse."}, headers=BROWSER)
            mine = await project(client)
            await put(client, mine, {"goal": "Be moved by May.", "belongs": "Boxes.", "outside": "The car.", "sources": ["movers.example"],
                                     "pinned": ["notes/plan.md"], "rules": ["Never call before nine."], "length": "short"})
            _, begun = await start(hub, client, project=mine)
            context = begun["agent"]["agent_context"]
            for words in ("Plan the move to the new house.", "Be moved by May.", "Boxes.", "The car.", "- movers.example", "- notes/plan.md"):
                assert words in context["project_context"], words
            assert "Never call" not in context["project_context"]
            suffix = context["system_message_suffix"]
            assert suffix.index("<KOMET_MEMORY>") < suffix.index("I am a nurse.") < suffix.index("THE PERSON'S RULES")
            assert suffix.endswith("1. Never call before nine.")
            assert "Keep answers short" in suffix and "Give full answers" not in suffix  # the project's over the account's
            assert "Speak warmly" in suffix  # and the account's where the project says nothing
            await put(client, mine, {"notes": False})
            _, begun = await start(hub, client, project=mine)
            assert "<KOMET_MEMORY>" not in begun["agent"]["agent_context"]["system_message_suffix"]
            _, loose = await start(hub, client)
            assert "Never call" not in json.dumps(loose) and "Give full answers" in json.dumps(loose)

    run(scenario())


def test_changed_words_go_along_with_the_next_message_once_and_the_page_does_not_show_them_as_the_persons(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            mine = await project(client)
            conversation, _ = await start(hub, client, project=mine)
            hub.engine.conversations[conversation]["status"] = "finished"
            await say(client, conversation, "Still the same.")
            assert sent(hub, conversation) == "Still the same."
            await put(client, mine, {"internet": False, "colour": "red"})  # nothing that is told in words
            await say(client, conversation, "And now?")
            assert sent(hub, conversation) == "And now?"
            await put(client, mine, {"rules": ["Never use red."], "tone": "formal"})
            await say(client, conversation, "Go on.")
            told = sent(hub, conversation)
            assert told.startswith("Go on.\n\n" + setting.OPEN) and "1. Never use red." in told
            assert "Speak formally" in told and told.endswith(setting.CLOSE)
            await say(client, conversation, "Next.")
            assert sent(hub, conversation) == "Next."
            await put(client, mine, {"rules": [], "tone": ""}, about="")
            await say(client, conversation, "Without.")
            assert "Nothing is set for it any more." in sent(hub, conversation)
            items = (await client.get(f"/hub/api/conversations/{conversation}/events")).json()["items"]
            items = [item for item in items if item["kind"] in ("user", "note")]
            assert "Never use red." not in json.dumps(items) and setting.OPEN not in json.dumps(items)
            assert {"kind": "user", "text": "Go on."}.items() <= next(item for item in items if item["text"] == "Go on.").items()
            assert sum(item["text"] == "KOMET was told this project's settings as they are now." for item in items) == 2

    run(scenario())


def test_what_the_engine_refused_is_told_with_the_next_message(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            mine = await project(client)
            conversation, _ = await start(hub, client, project=mine)
            await put(client, mine, {"rules": ["Never use red."]})
            hub.engine.fail[("POST", "events")] = 500
            assert (await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Hi."}, headers=BROWSER)).status_code == 502
            hub.engine.fail.clear()
            await say(client, conversation, "Again.")
            assert "Never use red." in sent(hub, conversation)

    run(scenario())


def test_a_conversation_that_was_moved_is_told_the_new_projects_words_and_keeps_what_it_began_without(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            first, second = await project(client), await project(client, "Garden", "Plant it.")
            await put(client, first, {"team": False, "rules": ["Old rule."]})
            await put(client, second, {"rules": ["New rule."]})
            conversation, _ = await start(hub, client, project=first)
            hub.conversations._db.execute("UPDATE conversations SET project=? WHERE id=?", (second, conversation))
            await say(client, conversation)
            assert "it was moved into this project" in sent(hub, conversation) and "New rule." in sent(hub, conversation)
            assert hub.conversations.given(conversation)["without"] == ("team",) and hub.conversations.given(conversation)["project"] == second

    run(scenario())


def test_only_a_block_at_the_end_is_taken_off_a_message():
    def event(text):
        return {"kind": "MessageEvent", "source": "user", "llm_message": {"content": [{"type": "text", "text": text}]}}

    block = setting.told_now(made(rules=["Never."]))
    assert [item["kind"] for item in view(event("Hi.\n\n" + block))] == ["note", "user"]
    kept = f"What does this mean?\n\n{block}\nand why?"
    assert [item["text"] for item in view(event(kept))] == [kept]


def test_what_is_switched_off_is_not_given_at_the_start():
    full = agent_spec(**SPEC, internet=True, browser=True, team=team.told())
    assert BROWSER_TOOL in full["tools"] and "params" not in full["tools"][0]
    none = agent_spec(**SPEC, internet=True, browser=True, team=team.told(), without=("internet", "browser", "team"))
    assert [tool["name"] for tool in none["tools"]] == ["terminal", "file_editor"]
    shut = none["tools"][0]["params"]["env"]
    assert set(shut.values()) == {""} and {"HTTP_PROXY", "https_proxy"} <= set(shut)
    assert "no internet access" in none["persona"] and "handoff" not in none["persona"]
    assert "browser_navigate" not in none["persona"]
    # it takes away and never gives: an install without these gets nothing from a project where all is on
    assert agent_spec(**SPEC, without=()) == agent_spec(**SPEC) and "no internet access" in agent_spec(**SPEC)["persona"]


def test_no_internet_means_no_browser_and_the_guard_is_told():
    assert setting.taken(made(internet=False)) == ("internet", "browser") and setting.taken(made()) == () and setting.taken(None) == ()
    told = GUARD + " --without internet,browser"
    assert hooks() == HOOKS and all(entry["hooks"][0]["command"] == told for entry in hooks(("internet", "browser"))["pre_tool_use"])


def test_a_specialist_is_under_the_same_rules_and_without_the_same_things():
    spec = team.spec("researcher", **SPEC, internet=True, browser=True, without=("internet", "browser"), rules="RULES")
    assert [tool["name"] for tool in spec["tools"]] == ["terminal", "file_editor"] and spec["tools"][0]["params"]["env"]["HTTPS_PROXY"] == ""
    assert "no internet access" in spec["persona"] and spec["agent_context"]["system_message_suffix"] == "RULES"
    assert BROWSER_TOOL in team.spec("researcher", **SPEC, internet=True, browser=True)["tools"]


def guard(command, *more, folder="/workspace/hub/a/project-p"):
    step = {"tool_name": "terminal", "tool_input": {"command": command}, "working_dir": folder}
    done = subprocess.run([sys.executable, str(GUARD_FILE), *more], input=json.dumps(step), capture_output=True, text=True, check=False,
                          env={"HTTPS_PROXY": "http://way-out:3128", "HOME": "/home/x"})
    return done.returncode, done.stderr


@pytest.mark.parametrize("command", ["curl -x http://way-out:3128 https://example.org", "export https_proxy=http://komet-egress:3128",
                                     "cat /proc/1/environ", "cat /proc/self/environ | tr '\\0' '\\n'"])
def test_the_guard_refuses_a_way_round_a_project_that_does_without_the_internet(command):
    code, why = guard(command, "--without", "internet,browser")
    assert code == 2 and "the internet" in why
    assert guard(command)[0] == 0  # and only there


def test_the_guard_lets_everything_else_run_in_such_a_project():
    for command in ("python3 -m pytest", "pip list", "echo internet", "curl http://localhost:8000"):
        assert guard(command, "--without", "internet,browser,pictures,team") == (0, "")
    assert guard("rm -rf /workspace/hub/b", "--without", "internet")[0] == 2 and guard("ls", "--without")[0] == 0


def test_settings_are_the_accounts_alone_and_need_the_page_or_a_token(hub):  # noqa: F811
    async def scenario():
        async with hub.client() as nobody:
            assert (await nobody.get("/hub/api/project-starts")).status_code == 401
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            mine = await project(owner)
            whole = (await owner.get(f"/hub/api/projects/{mine}")).json()
            assert whole["settings"] == FIRST and whole["room"] == ROOM
            assert whole["here"] == {"internet": False, "browser": False, "team": False}
            assert (await guest.get(f"/hub/api/projects/{mine}")).status_code == 404
            await put(guest, mine, {"goal": "Theirs."}, 404)
            assert (await guest.post("/hub/api/projects", json={"name": "Copy", "like": mine}, headers=BROWSER)).status_code == 404
            elsewhere = {"content-type": "application/json", "origin": "http://evil.example"}
            assert (await owner.put(f"/hub/api/projects/{mine}", json={"settings": {"goal": "x"}}, headers=elsewhere)).status_code == 403
            for bad in ({"goal": 1}, {"nothing": True}, "x", []):
                await put(owner, mine, bad, 400)
            await put(owner, mine, {"goal": "Good.", "icon": "bad"}, 400)
            assert (await owner.get(f"/hub/api/projects/{mine}")).json()["settings"] == FIRST  # all of a change or none

    run(scenario())


def test_a_project_can_start_from_a_starting_point_or_with_the_settings_of_another(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            keys = [start["key"] for start in (await client.get("/hub/api/project-starts")).json()["starts"]]
            assert keys == ["coursework", "software", "research", "trip"]
            for key in keys:
                made = await client.post("/hub/api/projects", json={"name": key, "start": key}, headers=BROWSER)
                assert made.status_code == 201 and len((await client.get(f"/hub/api/projects/{made.json()['id']}")).json()["settings"]["rules"]) >= 3
            assert (await client.post("/hub/api/projects", json={"name": "x", "start": "nope"}, headers=BROWSER)).status_code == 400
            mine = await project(client)
            await put(client, mine, {"rules": ["Mine."], "pinned": ["plan.md"], "archived": True, "internet": False})
            copy = (await client.post("/hub/api/projects", json={"name": "Second move", "like": mine}, headers=BROWSER)).json()
            now = (await client.get(f"/hub/api/projects/{copy['id']}")).json()
            assert now["about"] == "Plan the move to the new house." and now["settings"]["rules"] == [rule("Mine.")]
            assert now["settings"]["internet"] is False
            assert now["settings"]["pinned"] == [] and now["settings"]["archived"] is False  # its files are not there, and it is not put away

    run(scenario())


def test_nothing_new_begins_in_an_archived_project_and_what_is_there_goes_on(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            mine = await project(client)
            conversation, _ = await start(hub, client, project=mine)
            await put(client, mine, {"archived": True})
            before = len(hub.engine.conversations)
            assert (await client.post("/hub/api/conversations", json={"text": "Hi.", "project": mine}, headers=BROWSER)).status_code == 409
            assert len(hub.engine.conversations) == before and (await client.get("/hub/api/projects")).json()["projects"][0]["archived"] is True
            await say(client, conversation)
            await put(client, mine, {"archived": False})
            await start(hub, client, project=mine)

    run(scenario())


# --- the page: the home's parts and the form, in node with the stand-in document

HOME = """
    const first={id:"p1",name:"Coast",about:"A walk.",used:40,room:8000,rules:3,here:{internet:true,browser:true,team:false},
      settings:{icon:"plane",colour:"teal",goal:"",belongs:"",outside:"",rules:[{text:"Always say the date.",on:true},{text:"Never book.",on:false}],
        sources:["rail.example"],length:"",tone:"",notes:true,internet:true,browser:true,team:true,pinned:[],archived:false}};
    let kept=JSON.parse(JSON.stringify(first)),sent=[];
    answers["api/projects"]=()=>({projects:[{id:"p1",name:kept.name,about:kept.about,conversations:0,icon:kept.settings.icon,colour:kept.settings.colour,archived:kept.settings.archived},
      {id:"p2",name:"Old",about:"",conversations:0,icon:"folder",colour:"",archived:true}]});
    answers["api/projects/p1"]=(path,init)=>{if(init.method==="PUT"){
      const body=JSON.parse(init.body);sent.push(body);
      Object.assign(kept.settings,body.settings||{});for(const key of ["name","about"])if(key in body)kept[key]=body[key]}return kept};
    answers["api/projects/p1/files"]={files:[{path:"plan.md",size:3,look:"text"}],folder:"Coast"};
    answers["api/settings"]={settings:{}};answers["api/tasks/news"]={on:true,auto:true,now:1};
    answers["api/tasks"]={on:true,auto:true,zone:"UTC",now:1,
      tasks:[{id:"t1",text:"Look at the weather",when:"every day",place:"project",target:"p1"},{id:"t2",text:"Other",when:"every day",place:"new"}]};
    await begin(answers);
    const texts=()=>$("ps-rules").children.map(item=>item.children[1]),open=()=>["talks","files","tasks","set"].filter(part=>!$("php-"+part).hidden);
    const names=$("project").querySelectorAll("button[data-id]").map(b=>b.textContent);
    $("project").querySelector("button[data-id]").click();await settle();
"""


@node
def test_the_home_has_parts_and_an_archived_project_is_not_on_the_left():
    found = page(HOME + """
    const out={names,open:open()};$("pht-files").click();out.files=open();$("pht-tasks").click();await settle();
    out.tasks=[$("pht-tasks").hidden,$("ph-tasks").children.map(item=>item.children[0].children[0].textContent),$("ph-tasks").children.length];
    $("ph-edit").click();out.edit=[open(),$("ph-name-in").value,page.activeElement.id];return out;""")
    assert found["names"] == ["Coast"] and found["open"] == ["talks"] and found["files"] == ["files"]
    assert found["tasks"][0] is False and found["tasks"][2] == 1
    assert found["edit"] == [["set"], "Coast", "ph-name-in"]


@node
def test_the_form_sends_only_what_was_changed_and_says_what_counts_when():
    found = page(HOME + """
    const out={first:[$("ps-save").disabled,texts().map(t=>t.value),$("ps-team").disabled,$("ps-team").checked]};
    $("ps-rule-add").click();texts()[2].value="Never use red.";texts()[2].fire("input");out.full=$("ps-rule-add").disabled;
    out.said=$("ps-note").textContent;
    $("ps-form").fire("submit");await settle();out.words=$("ps-note").textContent;
    $("ps-internet").checked=false;$("ps-form").fire("input");  /* not "change": in the flat stand-in document that also reaches Settings */
    out.browser=$("ps-browser").disabled;
    $("ps-form").fire("submit");await settle();out.uses=$("ps-note").textContent;out.sent=sent;out.after=$("ps-save").disabled;return out;""")
    assert found["first"] == [True, ["Always say the date.", "Never book."], True, False]  # specialists: set, but not to be had here
    assert found["full"] is True and found["said"] == "Not saved yet."
    rules = [rule("Always say the date."), rule("Never book.", False), rule("Never use red.")]
    assert found["sent"] == [{"settings": {"rules": rules}}, {"settings": {"internet": False}}]  # nothing of the specialists, nothing of the browser
    assert "told with your next message" in found["words"] and "new conversations" not in found["words"]
    assert "new conversations" in found["uses"] and "next message" not in found["uses"]
    assert found["browser"] is True and found["after"] is True


@node
def test_what_was_written_and_not_saved_is_there_again_and_a_pressed_file_is_kept_at_once():
    found = page(HOME + """
    $("ps-goal").value="See the sea.";$("ps-goal").fire("input");$("new").click();await settle();
    $("project").querySelector("button[data-id]").click();await settle();
    const out={goal:$("ps-goal").value,note:$("ps-note").textContent,sent:sent.length};
    $("ph-files").querySelector("button.pin").click();await settle();
    out.pin=sent;out.on=$("ph-files").querySelector("button.pin").getAttribute("aria-pressed");out.still=$("ps-goal").value;
    $("ps-undo").click();out.undone=$("ps-goal").value;return out;""")
    assert found["goal"] == found["still"] == "See the sea." and "not saved" in found["note"] and found["sent"] == 0
    assert found["pin"] == [{"settings": {"pinned": ["plan.md"]}}] and found["on"] == "true" and found["undone"] == ""


def test_the_projects_part_of_the_page_is_text_and_its_own_address_only(hub):  # noqa: F811
    async def scenario():
        async with hub.client() as client:
            answer = await client.get("/hub/project.js")
            home = (await client.get("/hub/")).text
        assert answer.status_code == 200 and answer.headers["content-type"].startswith("text/javascript")
        for never in ("innerHTML", "insertAdjacentHTML", "eval(", "localStorage", "https://"):
            assert never not in answer.text
        assert home.index("project.js") < home.index("hub.js") and 'style="' not in home
    run(scenario())
