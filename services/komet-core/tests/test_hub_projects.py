"""Projects in the hub: an account's own, one folder for all of a project's conversations, and what the agent is told."""
import asyncio

import pytest
from test_hub_gateway import BROWSER, Hub

from komet.hub.agent import project_block
from komet.hub.store import ABOUT, NAME, PROJECTS, ConversationStore, ProjectRefused


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, keep=True, memory=True)
    yield made
    made.accounts.close()
    made.conversations.close()
    made.memory.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def project(client, name="House move", about="Plan the move to the new house."):
    made = await client.post("/hub/api/projects", json={"name": name, "about": about}, headers=BROWSER)
    assert made.status_code == 201, made.text
    return made.json()["id"]


async def start(hub, client, text="Hello.", **more):
    made = await client.post("/hub/api/conversations", json={"text": text, **more}, headers=BROWSER)
    assert made.status_code == 201, made.text
    return made.json()["id"], hub.engine.conversations[made.json()["id"]]["start"]


def test_the_store_keeps_projects_by_account_and_removes_only_an_empty_one(tmp_path):
    store = ConversationStore(tmp_path / "c.sqlite")
    made = store.add_project("a1", "  House   move ", "Plan it.\n")
    assert made["name"] == "House move" and made["about"] == "Plan it." and store.project("a2", made["id"]) is None
    for bad in ("", "   ", "x" * (NAME + 1), None, 5):
        with pytest.raises(ProjectRefused):
            store.add_project("a1", bad)
    with pytest.raises(ProjectRefused, match="that name"):
        store.add_project("a1", "house MOVE")
    with pytest.raises(ProjectRefused):
        store.add_project("a1", "Other", "x" * (ABOUT + 1))
    assert store.add_project("a2", "House move")["id"] != made["id"]  # another account may use the name
    conversation = store.create("a1", "First.", made["id"])
    assert store.owned("a1", conversation)["project"] == made["id"] and store.owned("a1", store.create("a1", "Loose."))["project"] is None
    assert [c["title"] for c in store.list("a1", project=made["id"])] == ["First."] and len(store.list("a1")) == 2
    assert store.projects("a1")[0]["conversations"] == 1
    assert store.change_project("a2", made["id"], name="Stolen") is None
    assert store.change_project("a1", made["id"], about="New text.")["about"] == "New text."
    with pytest.raises(ProjectRefused, match="still has conversations"):
        store.remove_project("a1", made["id"])
    assert store.remove_project("a2", made["id"]) is False
    store.remove(conversation)
    assert store.remove_project("a1", made["id"]) is True and store.projects("a1") == []
    for n in range(PROJECTS):
        store.add_project("a3", f"P{n}")
    with pytest.raises(ProjectRefused, match=str(PROJECTS)):
        store.add_project("a3", "One more")
    store.close()


def test_a_store_from_before_projects_is_carried_over(tmp_path):
    import sqlite3
    old = sqlite3.connect(tmp_path / "c.sqlite")
    old.executescript("CREATE TABLE conversations (id TEXT PRIMARY KEY, account TEXT NOT NULL, title TEXT NOT NULL, created REAL NOT NULL, "
                      "state TEXT NOT NULL CHECK (state IN ('starting', 'ready', 'uncertain')));"
                      "INSERT INTO conversations VALUES ('c1', 'a1', 'Old one', 1.0, 'ready');")
    old.commit()
    old.close()
    store = ConversationStore(tmp_path / "c.sqlite")
    # A row also says whether it is pinned and which title it began with (test_hub_find.py).
    assert store.owned("a1", "c1") == {"id": "c1", "title": "Old one", "created": 1.0, "state": "ready", "project": None,
                                       "pinned": False, "first": "Old one"}
    store.close()
    ConversationStore(tmp_path / "c.sqlite").close()  # and a second start changes nothing


def test_what_the_agent_is_told_about_a_project():
    block = project_block("House move", "Plan the move.\nBudget 3,000.")
    assert '"House move"' in block and "shared by all conversations of the project" in block and "AGENTS.md" in block
    assert block.endswith("What the person wrote about the project:\nPlan the move.\nBudget 3,000.")
    assert "What the person wrote" not in project_block("Empty", "  ")


def test_the_conversations_of_a_project_work_in_one_folder_and_are_told_about_it(hub):
    async def scenario():
        async with hub.signed() as client:
            mine = await project(client)
            first, begun = await start(hub, client, "List what we need.", project=mine)
            second, again = await start(hub, client, "Go on.", project=mine)
            loose, alone = await start(hub, client, "Something else.")
            folder = begun["workspace"]["working_dir"]
            assert folder == again["workspace"]["working_dir"] and folder.endswith("/project-" + mine) and "/workspace/hub/" in folder
            assert alone["workspace"]["working_dir"].endswith("/" + loose) and "project-" not in alone["workspace"]["working_dir"]
            context = begun["agent"]["agent_context"]
            assert context["load_project_skills"] is True and "Plan the move to the new house." in context["project_context"]
            assert "<KOMET_MEMORY>" in context["system_message_suffix"]  # the person's notes come along as in any conversation
            assert "project_context" not in alone["agent"]["agent_context"] and "load_project_skills" not in alone["agent"]["agent_context"]
            hub.engine.files = {f"{folder}/plan.md": b"# Plan"}
            for conversation in (first, second):
                listed = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()["files"]
                assert [item["path"] for item in listed] == ["plan.md"]
            assert (await client.get(f"/hub/api/conversations/{loose}/files")).json()["files"] == []
            assert (await client.get(f"/hub/api/conversations/{first}/events")).json()["project"] == mine
            of_project = (await client.get("/hub/api/conversations", params={"project": mine})).json()["conversations"]
            assert [c["id"] for c in of_project] == [second, first] and len((await client.get("/hub/api/conversations")).json()["conversations"]) == 3

    run(scenario())


def test_a_projects_folder_is_found_again_after_komet_core_starts_anew(hub, tmp_path):
    async def before():
        async with hub.signed() as client:
            mine = await project(client)
            conversation, begun = await start(hub, client, "Start.", project=mine)
            return conversation, begun["workspace"]["working_dir"]

    conversation, folder = run(before())
    again = Hub(tmp_path, keep=True)
    again.engine.conversations, again.engine.files = hub.engine.conversations, {f"{folder}/plan.md": b"# Plan"}

    async def after():
        async with again.signed() as client:
            listed = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()["files"]
            assert [item["path"] for item in listed] == ["plan.md"]

    run(after())
    again.accounts.close()
    again.conversations.close()


def test_kept_copies_belong_to_the_project_and_outlive_one_of_its_conversations(hub):
    async def scenario():
        async with hub.signed() as client:
            mine = await project(client)
            first, begun = await start(hub, client, "Make the plan.", project=mine)
            second, _ = await start(hub, client, "Go on.", project=mine)
            folder = begun["workspace"]["working_dir"]
            hub.engine.files = {f"{folder}/plan.md": b"# Plan"}
            hub.engine.agent_works(first)
            await client.get(f"/hub/api/conversations/{first}/events")
            for task in list(hub.keeper._busy.values()):
                await task
            for conversation in (first, second):
                copies = (await client.get(f"/hub/api/conversations/{conversation}/files/copies")).json()["copies"]
                assert len(copies) == 1 and copies[0]["files"] == 1
            assert (await client.delete(f"/hub/api/conversations/{first}", headers=BROWSER)).json() == {"removed": True, "files": "project"}
            assert len((await client.get(f"/hub/api/conversations/{second}/files/copies")).json()["copies"]) == 1
            assert (await client.delete(f"/hub/api/projects/{mine}", headers=BROWSER)).status_code == 409
            # A conversation KOMET is working in is deleted only when told to stop it (test_hub_find.py);
            # the second one's turn has ended here.
            hub.engine.conversations[second]["status"] = "finished"
            assert (await client.delete(f"/hub/api/conversations/{second}", headers=BROWSER)).json() == {"removed": True, "files": "project"}
            # the project's files outlive its conversations
            assert hub.engine.files == {f"{folder}/plan.md": b"# Plan"} and "removed" not in hub.engine.__dict__
            # Deleting the project takes its folder and its kept copies with it. (Before: the folder stayed in the workspace, out of reach.)
            assert (await client.delete(f"/hub/api/projects/{mine}", headers=BROWSER)).json() == {"removed": True, "files": "removed"}
            assert hub.engine.removed == [folder] and hub.engine.files == {}
            assert hub.keeper.copies(hub.accounts._db.execute("SELECT id FROM accounts WHERE name='owner@example.org'").fetchone()[0], mine) == []

    run(scenario())


def test_a_project_is_its_accounts_alone(hub):
    async def scenario():
        async with hub.client() as nobody:
            assert (await nobody.get("/hub/api/projects")).status_code == 401
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            mine = await project(owner)
            assert (await guest.get("/hub/api/projects")).json() == {"projects": []}
            assert (await guest.post("/hub/api/conversations", json={"text": "Hi.", "project": mine}, headers=BROWSER)).status_code == 404
            assert (await guest.get("/hub/api/conversations", params={"project": mine})).status_code == 404
            assert (await guest.put(f"/hub/api/projects/{mine}", json={"name": "Mine now"}, headers=BROWSER)).status_code == 404
            assert (await guest.delete(f"/hub/api/projects/{mine}", headers=BROWSER)).status_code == 404
            assert hub.engine.conversations == {}  # nothing was started for a project that is not the asker's
            for body in ({"text": "Hi.", "project": 5}, {"text": "Hi.", "project": "../../etc"}, {"text": "Hi.", "project": ""}):
                assert (await owner.post("/hub/api/conversations", json=body, headers=BROWSER)).status_code == 404
            for body in ({}, {"name": ""}, {"name": "x" * (NAME + 1)}, {"name": "Ok", "about": 5}, {"name": "house move"}):
                assert (await owner.post("/hub/api/projects", json=body, headers=BROWSER)).status_code == 400, body
            changed = await owner.put(f"/hub/api/projects/{mine}", json={"about": "Changed."}, headers=BROWSER)
            assert changed.json() == {"id": mine, "name": "House move", "about": "Changed."}
            listed = (await owner.get("/hub/api/projects")).json()["projects"]
            assert [(p["name"], p["about"], p["conversations"]) for p in listed] == [("House move", "Changed.", 0)]
            elsewhere = {"content-type": "application/json", "origin": "http://evil.example"}
            assert (await owner.post("/hub/api/projects", json={"name": "X"}, headers=elsewhere)).status_code == 403

    run(scenario())


def test_the_page_has_the_project_chooser_and_a_way_to_delete_a_conversation(hub):
    async def scenario():
        async with hub.client() as client:
            page, script = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text
        assert 'id="project"' in page and 'id="projects-open"' in page and 'id="projects-add"' in page
        assert '"api/conversations?project="+encodeURIComponent(at)' in script and "project?{project}:{}" in script
        # A conversation is deleted from its menu, after a question in a window; what is
        # pressed twice is the deletion of a project and the forgetting of all notes.
        assert 'address="api/conversations/"+encodeURIComponent(row.id)' in script and 'call("DELETE",address)' in script
        assert 'drop.dataset.sure!=="yes"' in script
        # Deleting says what goes with it: a conversation's own files, not a project's; a project's files with the project, asked twice.
        assert "The project's files stay." in script and "with the files KOMET made in it." in script
        assert '"Delete this project and its files"' in script
        assert script.count('dataset.sure!=="yes"') >= 2
        # With a project chosen and no conversation open, the Files panel shows the project's folder. It was reached through
        # the project's newest conversation; since a project has a home it is reached by the project itself ("p:" and its id),
        # so a project with no conversation yet shows its files too. Only the kept copies still go through a conversation.
        assert 'function filesOf(){return current||(project?"p:"+project:null)}' in script and "shown=its.length?its[0].id:null" in script
        assert "const id=filesOf(),mine=++filesAt" in script and "if(mine!==filesAt||id!==filesOf())return" in script
        assert "const kept=current||shown" in script and "if(mine!==filesAt||whose!==filesOf())return" in script

    run(scenario())
