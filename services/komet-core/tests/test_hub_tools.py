"""Settings, Tools: adding, choosing and removing the tools a person gives KOMET (komet/hub/tools.py)."""
import asyncio
import json
import re

import httpx
import pytest
from test_hub_gateway import BROWSER, PASSWORD, Hub, cheap_hash, run  # noqa: F401  (cheap_hash is a fixture)
from test_hub_remote import NAME, REMOTE

from komet.hub.advanced import Advanced
from komet.hub.agent import agent_spec
from komet.hub.app import create_hub
from komet.hub.door import RemoteDoor
from komet.hub.engine import PROXY, in_folder
from komet.hub.tools import MOST_ACTIONS, ToolRefused, Tools, by_hand, slug
from komet.hub.vetted import VETTED


def action(name, changes=False, room=100):
    return {"name": name, "about": name, "changes": changes, "room": room}


class Box:
    """The engine's side: what it was asked and told."""

    def __init__(self):
        self.asked, self.told, self.actions = [], {}, [action("search_wikipedia"), action("get_article"), action("delete_all", True)]
        self.fails, self.found = {}, []

    async def toolbox(self, *words, wait=60):
        self.asked.append(words)
        if words[0] in self.fails:
            return {"ok": False, "why": self.fails[words[0]]}
        return {"ok": True, "actions": self.actions, "found": self.found, "all": len(self.found)}

    async def tool_told(self, tool, told):
        self.told[tool] = json.loads(json.dumps(told))


@pytest.fixture
def notes(tmp_path):
    made = Advanced(tmp_path / "settings.sqlite")
    yield made
    made.close()


def here(tools):
    """(id, title) of the added tools a conversation can have."""
    return tuple((row["id"], row["title"]) for row in tools.offered(browser=False) if row["id"] != "web")


def add(tools, *given, **how):
    async def scenario():
        said = tools.add(*given, **how)
        if tools.task:
            await tools.task
        return said
    return asyncio.run(scenario())


def test_a_tried_tool_is_fetched_tried_and_given_to_new_conversations(notes):
    box = Box()
    tools = Tools(box, notes, internet=True, zone="Asia/Tokyo")
    assert add(tools, "vetted", "wikipedia", {}) == {"added": "wikipedia"}
    assert box.asked == [("install", "wikipedia"), ("check", "wikipedia")] and here(tools) == (("wikipedia", "Wikipedia"),)
    assert box.told["wikipedia"]["zone"] == "Asia/Tokyo"
    assert box.told["wikipedia"]["use"] == ["search_wikipedia", "get_article"]  # of those tried the ones it has
    assert "wikipedia" not in [one["id"] for one in tools.state()["vetted"]]
    spec = agent_spec(model="m", model_url="http://o/v1", internet=True, added=(("web", "Web"), *here(tools)))
    assert "added these tools for you: Wikipedia." in spec["persona"]
    assert in_folder(spec, "/workspace/a", "id-1")["mcp_config"]["tools"]["args"] == [
        "/opt/komet/toolbox.py", "serve", "/workspace/a", PROXY, "@id-1", "web", "wikipedia"]
    assert set(spec["mcp_config"]) == {"tools"}  # KOMET's own web tools come with them: a second server would change every tool's name
    assert set(agent_spec(model="m", model_url="http://o/v1", internet=True)["mcp_config"]) == {"web"}
    shut = in_folder(agent_spec(model="m", model_url="http://o/v1", internet=True, without=("internet",), added=here(tools)), "/workspace/a")
    assert set(shut["mcp_config"]) == {"tools"} and shut["mcp_config"]["tools"]["args"][3] == "-"
    assert here(Tools(box, notes, internet=True)) == here(tools)  # after a restart too
    with pytest.raises(ToolRefused, match="here already"):
        add(tools, "vetted", "wikipedia", {})


def test_a_key_is_asked_for_first_and_never_given_back(notes):
    box = Box()
    tools = Tools(box, notes, internet=True)
    asks = add(tools, "vetted", "github", {})["asks"]
    assert [need["name"] for need in asks["needs"]] == ["GITHUB_TOKEN"] and box.asked == [] and tools.all == {}
    add(tools, "vetted", "github", {"GITHUB_TOKEN": " ghp_secret ", "OTHER": "x"})
    assert box.told["github"]["values"] == {"GITHUB_TOKEN": "ghp_secret"} and "ghp_secret" not in json.dumps(tools.state())
    assert "ghp_secret" not in json.dumps(box.asked)  # the engine writes down what komet-core runs
    assert tools.state()["tools"][0]["needs"][0]["filled"] is True

    async def scenario():
        await tools.change("github", values={"GITHUB_TOKEN": ""})  # left empty: kept, and not tried again
        assert not tools.busy() and tools.all["github"]["values"] == {"GITHUB_TOKEN": "ghp_secret"}
        await tools.change("github", values={"GITHUB_TOKEN": "new"})
        await tools.task
        assert box.asked[-1] == ("check", "github") and box.told["github"]["values"] == {"GITHUB_TOKEN": "new"}
        with pytest.raises(ToolRefused, match="one line"):
            await tools.change("github", values={"GITHUB_TOKEN": "a\nb"})
    asyncio.run(scenario())


def test_what_only_reads_is_on_first_and_there_is_a_limit(notes):
    box = Box()
    box.actions = [action("wipe", True), *(action(f"read_{n}") for n in range(40))]
    tools = Tools(box, notes, context=32768, internet=True)
    add(tools, "hand", "https://mcp.example.org/mcp", {})
    name = next(iter(tools.all))
    assert tools.all[name]["use"] == [f"read_{n}" for n in range(8)]

    async def scenario():
        with pytest.raises(ToolRefused, match="more than the model"):
            await tools.change(name, use=[f"read_{n}" for n in range(21)])  # 2100 of 2048 tokens
        with pytest.raises(ToolRefused, match="cannot do that"):
            await tools.change(name, use=["other"])
        await tools.change(name, use=["wipe"], title=" My  tool ")
        assert tools.all[name]["use"] == ["wipe"] and here(tools) == ((name, "My tool"),)
        assert tools.used() == (0, 0)  # what is no default costs the other conversations nothing
        await tools.change(name, on=True)
        assert tools.used() == (1, 100)
        await tools.change(name, on=False)
        assert box.told[name]["on"] is False and tools.used() == (0, 0)
        await tools.remove(name)
        assert tools.all == {} and box.asked[-1] == ("remove", name)
    asyncio.run(scenario())
    assert MOST_ACTIONS == 30


def test_one_that_does_not_work_says_why_and_is_not_given_to_anybody(notes):
    box = Box()
    box.fails = {"check": "The service wants a key or a sign-in."}
    tools = Tools(box, notes, internet=True)
    add(tools, "hand", "npx -y some-tool", {})
    one = tools.state()["tools"][0]
    assert one["state"] == "failed" and "wants a key" in one["text"] and here(tools) == ()
    box.fails = {}

    async def scenario():
        tools.again(one["id"])
        await tools.task
    asyncio.run(scenario())
    assert here(tools)
    tools.all[one["id"]]["state"] = "installing"
    tools._keep()
    assert Tools(box, notes, internet=True).all[one["id"]]["state"] == "failed"  # KOMET was started again in the middle


def test_a_service_waits_for_the_internet_and_only_what_the_registry_said_can_be_named(notes):
    box = Box()
    box.found = [{"id": "org.x/y", "title": "Y", "about": "", "by": "org.x", "site": "", "run": None, "why": "It comes as a container.",
                  "needs": [], "paid": False}]
    tools = Tools(box, notes, internet=True)
    assert asyncio.run(tools.search("weather map"))["vetted"] == ["weather"]
    for what, why in (("org.x/y", "container"), ("org.x/other", "Search again")):
        with pytest.raises(ToolRefused, match=why):
            tools.add("found", what, {})
    add(tools, "vetted", "deepwiki", {})
    off = Tools(box, notes, internet=False)
    assert here(tools) and here(off) == ()
    with pytest.raises(ToolRefused, match="internet is off"):
        off.add("vetted", "weather", {})


@pytest.mark.parametrize("text, run", [
    ("https://mcp.example.org/mcp", {"kind": "remote", "url": "https://mcp.example.org/mcp", "headers": {}}),
    ("npx -y @a/b@1.2 --mode fast", {"kind": "npm", "package": "@a/b", "version": "1.2", "args": ["--mode", "fast"], "env": {}}),
    ("uvx a-b==1.0", {"kind": "pypi", "package": "a-b", "version": "1.0", "args": [], "env": {}}),
    ("uvx --from a-b tool --x", {"kind": "pypi", "package": "a-b", "version": "", "args": ["--x"], "env": {}}),
    ('{"mcpServers": {"a": {"command": "npx", "args": ["-y", "a@latest"], "env": {"A_KEY": "<your key>", "MODE": "x"}}}}',
     {"kind": "npm", "package": "a", "version": "", "args": [], "env": {"A_KEY": "{A_KEY}", "MODE": "x"}}),
    ('"a": {"url": "https://a.org/mcp", "headers": {"Authorization": "Bearer abc"}}',
     {"kind": "remote", "url": "https://a.org/mcp", "headers": {"Authorization": "Bearer {Authorization}"}})])
def test_what_a_tools_instructions_give_is_understood(text, run):
    made = by_hand(text)
    assert made["run"] == run and "abc" not in json.dumps(made["run"])


@pytest.mark.parametrize("text", ["", "http://a.org/mcp", "docker run x", "rm -rf /", "npx", "npx ../x", "uvx git+https://a", "{", "{}",
                                  '{"a": 1}', 'npx "a',
                                  '{"mcpServers": {"a": {"command": "npx"}, "b": {"command": "npx"}}}', "npx a;b", "x" * 5000])
def test_anything_else_is_refused_with_a_sentence(text):
    with pytest.raises(ToolRefused):
        by_hand(text)


def test_the_list_of_tried_tools_is_whole():
    assert len({one["id"] for one in VETTED}) == len(VETTED) >= 10
    for one in VETTED:
        assert slug(one["id"], ()) == one["id"] and one["site"].startswith("https://") and one["about"] and one["ask"]
        run = one["run"]
        assert run["url"].startswith("https://") if run["kind"] == "remote" else re.fullmatch(r"[\d.]+", run["version"])  # the one that was tried
        given = json.dumps([run.get("headers"), run.get("env"), run.get("args")])
        assert {need["name"] for need in one["needs"]} == set(re.findall(r"\{([A-Z0-9_]+)\}", given))
        assert one.get("key") is True or not any(need["must"] for need in one["needs"])


def test_an_administrator_at_this_computer_adds_tools_and_nobody_else(tmp_path, notes):
    hub, box = Hub(tmp_path), Box()
    try:
        tools = Tools(box, notes, internet=True)
        made = create_hub(accounts=hub.accounts, conversations=hub.conversations, engine=hub.engine_client, origin=BROWSER["origin"], model="m",
                          model_url="http://o/v1", internet=True, tools=tools, remote=REMOTE)
        hub.app.router.routes.clear()
        hub.app.mount("/hub", made)

        chosen = []

        async def choose(conversation, have):
            chosen.append((conversation, list(have)))

        async def reload(conversation):
            chosen.append((conversation, None))
        hub.engine_client.choose, hub.engine_client.reload = choose, reload

        async def scenario():
            async with hub.signed() as client:
                told = (await client.get("/hub/api/tools")).json()
                assert told["may"] and told["tools"] == [] and len(told["vetted"]) == len(VETTED)
                asked = (await client.post("/hub/api/tools", json={"do": "add", "from": "plan", "what": "npx a"}, headers=BROWSER)).json()
                assert asked["asks"]["what"] == "a" and tools.all == {}
                gate, does = asyncio.Event(), box.toolbox

                async def slowly(*words, **more):
                    await gate.wait()
                    return await does(*words, **more)
                box.toolbox = slowly
                answer = await client.post("/hub/api/tools", json={"do": "add", "from": "vetted", "what": "wikipedia", "values": {}}, headers=BROWSER)
                assert answer.status_code == 200 and answer.json()["tools"][0]["state"] == "installing"
                assert (await client.post("/hub/api/tools", json={"do": "add", "from": "vetted", "what": "weather", "values": {}},
                                          headers=BROWSER)).status_code == 409
                gate.set()
                await tools.task
                assert (await client.get("/hub/tools.js")).status_code == 200
                began = await client.post("/hub/api/conversations", json={"text": "Hello"}, headers=BROWSER)
                sent = hub.engine.conversations[began.json()["id"]]["start"]
                words = sent["agent"]["mcp_config"]["tools"]["args"]
                assert words[2] == sent["workspace"]["working_dir"] and words[4:] == ["@" + began.json()["id"], "web", "wikipedia"]
                chat = began.json()["id"]
                told = (await client.get("/hub/api/chat-tools", params={"conversation": chat})).json()
                assert told["settings"] is True and [(one["id"], one["on"], one["default"]) for one in told["tools"]] == [
                    ("web", True, True), ("wikipedia", True, True)]
                hub.engine.conversations[chat]["status"] = "finished"
                said = await client.post(f"/hub/api/conversations/{chat}/tools", json={"tools": ["wikipedia"]}, headers=BROWSER)
                assert said.status_code == 200 and [one["on"] for one in said.json()["tools"]] == [False, True]
                assert chosen == [(chat, ["wikipedia"]), (chat, None)]  # laid down first, then the engine lets go of the conversation
                again = await client.post(f"/hub/api/conversations/{chat}/tools", json={"tools": ["wikipedia"]}, headers=BROWSER)
                assert again.status_code == 200 and len(chosen) == 2  # nothing changed: nothing is done
                await client.post(f"/hub/api/conversations/{chat}/messages", json={"text": "Go on"}, headers=BROWSER)
                assert "you have now: Wikipedia. Every other tool" in str(hub.engine.conversations[chat]["events"][-1])
                hub.engine.conversations[chat]["status"] = "finished"
                await client.post(f"/hub/api/conversations/{chat}/messages", json={"text": "And on"}, headers=BROWSER)
                assert "you have now" not in str(hub.engine.conversations[chat]["events"][-1])
                for wrong in (["nothing"], "web", [1], None):
                    assert (await client.post(f"/hub/api/conversations/{chat}/tools", json={"tools": wrong}, headers=BROWSER)).status_code == 409
                    if wrong is not None:
                        assert (await client.post("/hub/api/conversations", json={"text": "x", "tools": wrong}, headers=BROWSER)).status_code == 409
                bare = await client.post("/hub/api/conversations", json={"text": "Hello", "tools": []}, headers=BROWSER)
                assert hub.engine.conversations[bare.json()["id"]]["start"]["agent"]["mcp_config"]["tools"]["args"][5:] == []
                async with hub.signed("guest@example.org") as guest:
                    assert (await guest.get("/hub/api/chat-tools")).json()["settings"] is False  # everybody chooses, for their own
                    assert (await guest.get("/hub/api/chat-tools", params={"conversation": chat})).status_code == 404
                    assert (await guest.post(f"/hub/api/conversations/{chat}/tools", json={"tools": []}, headers=BROWSER)).status_code == 404
                assert (await client.post("/hub/api/tools", json={"do": "other"}, headers=BROWSER)).status_code == 400
        run(scenario())

        async def others():
            async with hub.signed("guest@example.org") as client:
                assert (await client.get("/hub/api/tools")).status_code == 403
                assert (await client.post("/hub/api/tools", json={"do": "remove", "id": "wikipedia"}, headers=BROWSER)).status_code == 403
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=RemoteDoor(hub.app)), base_url="https://" + NAME) as far:
                here = {**BROWSER, "origin": REMOTE}
                assert (await far.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=here)).status_code == 200
                assert (await far.get("/hub/api/tools")).json()["may"] is False
                assert (await far.post("/hub/api/tools", json={"do": "remove", "id": "wikipedia"}, headers=here)).status_code == 403
        run(others())
    finally:
        hub.accounts.close()
        hub.conversations.close()


def test_the_default_tools_come_by_themselves_once_and_not_after_they_were_removed(notes):
    box, defaults = Box(), [one["id"] for one in VETTED if one.get("default")]

    async def scenario():
        await Tools(box, notes, internet=False).seed(apart=0)
        assert box.asked == []
        box.fails = {"install": "Not online."}
        tools = Tools(box, notes, internet=True)
        await tools.seed(apart=0)
        assert tools.all == {}  # nothing broken is left lying there: the next start tries again
        box.fails = {}
        tools.add("vetted", defaults[0], {})
        await tools.task
        tools.all[defaults[0]]["state"] = "installing"
        tools._keep()
        tools = Tools(box, notes, internet=True)  # started again in the middle of fetching it
        assert tools.all[defaults[0]]["state"] == "failed"
        await tools.seed(apart=0)
        assert all(one["state"] == "ready" for one in tools.all.values())
        assert list(tools.all) == defaults and all(one["on"] for one in tools.all.values())
        await tools.remove(defaults[0])
        later = Tools(box, notes, internet=True)
        await later.seed(apart=0)
        assert list(later.all) == defaults[1:]
        later.add("vetted", "arxiv", {})
        await later.task
        assert later.all["arxiv"]["on"] is False  # any other waits for the plus
        rows = later.offered(browser=True)
        assert [row["id"] for row in rows if row["on"]] == ["web", "browser", *defaults[1:]]
        assert later.pick(["arxiv", "web"], rows) == ["web", "arxiv"]
        assert [row["id"] for row in later.offered(browser=True, without=("internet", "browser"))] == [
            name for name, one in later.all.items() if one["run"]["kind"] != "remote"]
        for row in rows:
            row["room"] = 5000
        with pytest.raises(ToolRefused, match="more than the model"):
            later.pick(["arxiv", "web", "browser"], rows)
        assert later.pick(["arxiv"], rows, ["arxiv", "web"]) == ["arxiv"]  # turning one off is always possible
    asyncio.run(scenario())
