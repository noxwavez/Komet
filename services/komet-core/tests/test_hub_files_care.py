"""Looking after files from the page: removing one, a name that is taken, the project the page was showing,
and what the page says about a project's files."""
import asyncio
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, Hub

import komet.hub
from komet.hub.engine import FREE, REMOVE

STATIC = Path(komet.hub.__file__).resolve().parent / "static"
STYLE = (STATIC / "hub.css").read_text(encoding="utf-8")
SCRIPT = (STATIC / "hub.js").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")

RAW = {"origin": BROWSER["origin"], "content-type": "application/octet-stream"}
ELSEWHERE = {**BROWSER, "origin": "http://evil.example"}
TRICKS = ["", "/etc/passwd", "../x", "a/../b", "a//b", "./a", ".git/config", "a\\b", "a\nb", "x" * 401]
needs_sh = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("sh"), reason="the engine's shell is a POSIX sh")


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, keep=True)
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def begin(hub, client, **more):
    made = await client.post("/hub/api/conversations", json={"text": "Make a report.", **more}, headers=BROWSER)
    assert made.status_code == 201, made.text
    conversation = made.json()["id"]
    return conversation, hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"], f"/hub/api/conversations/{conversation}/files"


async def project(client, name="House move"):
    made = await client.post("/hub/api/projects", json={"name": name, "about": "Plan the move."}, headers=BROWSER)
    assert made.status_code == 201, made.text
    return made.json()["id"], f"/hub/api/projects/{made.json()['id']}/files"


def commands(hub) -> list[str]:
    return [body["command"] for _, path, body in hub.engine.calls if path == "/api/bash/execute_bash_command"]


def sent(hub) -> list[str]:
    return [body["content"][0]["text"] for _, path, body in hub.engine.calls if path.endswith("/events")]


async def settle(hub):
    for task in list(hub.keeper._busy.values()):
        await task


# Removing a file

def test_the_owner_removes_one_file_of_a_conversation_and_the_others_stay(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client)
            hub.engine.files = {f"{folder}/report.md": b"# One", f"{folder}/out/chart.png": b"\x89PNG", f"{folder}/out/notes.txt": b"n"}
            gone = await client.delete(address, params={"path": "out/chart.png"}, headers=BROWSER)
            assert gone.status_code == 200 and gone.json() == {"removed": "out/chart.png"}
            assert set(hub.engine.files) == {f"{folder}/report.md", f"{folder}/out/notes.txt"}
            assert sorted(file["path"] for file in (await client.get(address)).json()["files"]) == ["out/notes.txt", "report.md"]
            # the engine was given the file's directory, the folder and the name as arguments of a fixed script
            asked = [command for command in commands(hub) if " komet-remove " in command]
            assert asked == [f"sh -c {shlex.quote(REMOVE)} komet-remove {folder}/out {folder} ./chart.png"]
            again = await client.delete(address, params={"path": "out/chart.png"}, headers=BROWSER)
            assert again.status_code == 404 and again.json() == {"error": "There is no such file."}

    run(scenario())


def test_another_account_and_no_account_remove_nothing_and_the_engine_is_not_asked(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client)
            mine, shelf = await project(client)
            hub.engine.files = {f"{folder}/report.md": b"# One"}
            await client.post(shelf, params={"name": "plan.txt"}, content=b"p", headers=RAW)
            before, held = len(hub.engine.calls), dict(hub.engine.files)
            # a change comes from the hub page or not at all
            assert (await client.delete(address, params={"path": "report.md"}, headers=ELSEWHERE)).status_code == 403
            assert (await client.delete(address, params={"path": "report.md"}, headers={"sec-fetch-site": "cross-site"})).status_code == 403
            assert (await client.delete(shelf, params={"path": "plan.txt"}, headers=ELSEWHERE)).status_code == 403
        async with hub.signed("guest@example.org") as guest:
            theirs = await guest.delete(address, params={"path": "report.md"}, headers=BROWSER)
            assert theirs.status_code == 404 and theirs.json() == {"error": "No such conversation."}
            theirs = await guest.delete(shelf, params={"path": "plan.txt"}, headers=BROWSER)
            assert theirs.status_code == 404 and theirs.json() == {"error": "No such project."}
        async with hub.client() as nobody:
            assert (await nobody.delete(address, params={"path": "report.md"}, headers=BROWSER)).status_code == 401
            assert (await nobody.delete(shelf, params={"path": "plan.txt"}, headers=BROWSER)).status_code == 401
        assert len(hub.engine.calls) == before and hub.engine.files == held and "removed_files" not in hub.engine.__dict__

    run(scenario())


@pytest.mark.parametrize("path", TRICKS)
def test_a_path_that_is_not_a_plain_one_inside_the_folder_removes_nothing(hub, path):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client)
            mine, shelf = await project(client)
            hub.engine.files = {f"{folder}/a": b"1", f"{folder}/b": b"2", "/workspace/hub/x": b"3"}
            before = len(hub.engine.calls)
            for where in (address, shelf):
                refused = await client.delete(where, params={"path": path}, headers=BROWSER)
                assert refused.status_code == 400 and refused.json() == {"error": "That is not a file in this conversation."}, path
            assert len(hub.engine.calls) == before and len(hub.engine.files) == 3  # refused before the engine is asked

    run(scenario())


def test_a_link_a_way_through_a_link_and_a_failed_removal_remove_nothing(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client)
            other = "/workspace/hub/someone-else/their-conversation"
            hub.engine.files = {f"{folder}/kept.txt": b"k", f"{other}/secret.txt": b"s", f"{folder}/out/secret.txt": b"shown through the link"}
            hub.engine.links = {f"{folder}/link.txt": f"{other}/secret.txt", f"{folder}/out": other}
            for path in ("link.txt", "out/secret.txt", "nothing.txt", "kept.txt/inside"):
                refused = await client.delete(address, params={"path": path}, headers=BROWSER)
                assert refused.status_code == 404 and refused.json() == {"error": "There is no such file."}, path
            hub.engine.rm_fails = True
            failed = await client.delete(address, params={"path": "kept.txt"}, headers=BROWSER)
            assert failed.status_code == 502 and failed.json() == {"error": "The agent engine did not remove the file."}
            assert len(hub.engine.files) == 3 and f"{other}/secret.txt" in hub.engine.files

    run(scenario())


def test_a_projects_file_is_removed_for_all_its_conversations_and_no_other_folder_is_touched(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, shelf = await project(client)
            other, other_shelf = await project(client, "Garden")
            for where in (shelf, other_shelf):
                await client.post(where, params={"name": "plan.txt"}, content=b"p", headers=RAW)
            conversation, folder, address = await begin(hub, client, project=mine)
            assert folder.endswith(f"/project-{mine}") and [f["path"] for f in (await client.get(address)).json()["files"]] == ["plan.txt"]
            gone = await client.delete(shelf, params={"path": "plan.txt"}, headers=BROWSER)
            assert gone.status_code == 200 and gone.json() == {"removed": "plan.txt"}
            assert (await client.get(address)).json()["files"] == [] and (await client.get(shelf)).json()["files"] == []
            assert [f["path"] for f in (await client.get(other_shelf)).json()["files"]] == ["plan.txt"]
            # a conversation of the project removes the project's file too: they are the same folder
            await client.post(shelf, params={"name": "list.txt"}, content=b"l", headers=RAW)
            assert (await client.delete(address, params={"path": "list.txt"}, headers=BROWSER)).status_code == 200
            assert (await client.get(shelf)).json()["files"] == []

    run(scenario())


def test_removing_a_file_leaves_the_kept_copies_and_a_copy_brings_it_back(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client)
            hub.engine.files = {f"{folder}/report.md": b"# Final", f"{folder}/data.csv": b"a,b\n"}
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Go on."}, headers=BROWSER)
            hub.engine.agent_works(conversation)
            await client.get(f"/hub/api/conversations/{conversation}/events")
            await settle(hub)
            before = (await client.get(address + "/copies")).json()["copies"]
            assert [copy["files"] for copy in before] == [2]
            assert (await client.delete(address, params={"path": "report.md"}, headers=BROWSER)).status_code == 200
            await settle(hub)
            assert (await client.get(address + "/copies")).json()["copies"] == before and set(hub.engine.files) == {f"{folder}/data.csv"}
            done = await client.post(address + "/restore", json={"copy": before[0]["id"]}, headers=BROWSER)
            assert done.status_code == 200 and hub.engine.files[f"{folder}/report.md"] == b"# Final"

    run(scenario())


def test_a_removed_file_is_not_named_to_the_agent_with_the_next_message(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client, send=False)
            for name in ("a.txt", "b.txt"):
                await client.post(address, params={"name": name}, content=b"x", headers=RAW)
            assert (await client.delete(address, params={"path": "a.txt"}, headers=BROWSER)).status_code == 200
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Read them."}, headers=BROWSER)
            assert sent(hub) == ["Read them.\n\n[Files added to your folder: b.txt]"]

    run(scenario())


# A name that is taken

def test_asking_first_writes_nothing_when_the_name_is_taken_and_keeping_both_gives_the_next_free_name(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client, send=False)
            mine, shelf = await project(client)
            for where, top in ((address, folder), (shelf, f"{folder.rsplit('/', 1)[0]}/project-{mine}")):
                first = await client.post(where, params={"name": "plan.txt", "taken": "ask"}, content=b"one", headers=RAW)
                assert first.status_code == 201 and first.json() == {"name": "plan.txt", "size": 3}  # free: put in as it is
                asked = await client.post(where, params={"name": "plan.txt", "taken": "ask"}, content=b"two", headers=RAW)
                assert asked.status_code == 409 and asked.json() == {"error": "There is already a file with that name.", "taken": True}
                assert hub.engine.files[f"{top}/plan.txt"] == b"one" and len([name for name in hub.engine.files if name.startswith(top + "/")]) == 1
                both = await client.post(where, params={"name": "plan.txt", "taken": "both"}, content=b"two", headers=RAW)
                assert both.status_code == 201 and both.json() == {"name": "plan (2).txt", "size": 3}
                third = await client.post(where, params={"name": "plan.txt", "taken": "both"}, content=b"three", headers=RAW)
                assert third.json() == {"name": "plan (3).txt", "size": 5}
                assert {name[len(top) + 1:]: data for name, data in hub.engine.files.items() if name.startswith(top + "/")} == {
                    "plan.txt": b"one", "plan (2).txt": b"two", "plan (3).txt": b"three"}
                over = await client.post(where, params={"name": "plan.txt", "taken": "replace"}, content=b"new", headers=RAW)
                assert over.status_code == 201 and over.json()["name"] == "plan.txt" and hub.engine.files[f"{top}/plan.txt"] == b"new"
                # no word at all is what it always was (and what the komet command sends): the file is written over
                plain = await client.post(where, params={"name": "plan.txt"}, content=b"newest", headers=RAW)
                assert plain.status_code == 201 and hub.engine.files[f"{top}/plan.txt"] == b"newest"
            # the agent is told the names the files have in the folder, each once
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Read them."}, headers=BROWSER)
            assert sent(hub) == ["Read them.\n\n[Files added to your folder: plan.txt, plan (2).txt, plan (3).txt]"]

    run(scenario())


def test_names_without_an_ending_and_with_dots_get_their_number_before_the_last_ending(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, shelf = await project(client)
            for name, second in (("notes", "notes (2)"), ("a.tar.gz", "a.tar (2).gz"), (".env", ".env (2)"), ("plan (2).txt", "plan (2) (2).txt")):
                assert (await client.post(shelf, params={"name": name, "taken": "both"}, content=b"1", headers=RAW)).json()["name"] == name
                assert (await client.post(shelf, params={"name": name, "taken": "both"}, content=b"2", headers=RAW)).json()["name"] == second

    run(scenario())


def test_an_unknown_word_for_a_taken_name_and_a_name_with_a_folder_are_refused_before_the_engine_is_asked(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder, address = await begin(hub, client)
            mine, shelf = await project(client)
            before = len(hub.engine.calls)
            for where in (address, shelf):
                bad = await client.post(where, params={"name": "a.txt", "taken": "overwrite"}, content=b"x", headers=RAW)
                assert bad.status_code == 400 and bad.json() == {"error": "A file whose name is taken is put in with replace, both or ask."}
                for name in ("../a.txt", "out/a.txt", ""):
                    assert (await client.post(where, params={"name": name, "taken": "both"}, content=b"x", headers=RAW)).status_code == 400, name
            assert len(hub.engine.calls) == before and getattr(hub.engine, "files", {}) == {}
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.post(address, params={"name": "a.txt", "taken": "both"}, content=b"x", headers=RAW)).status_code == 404
            assert (await guest.post(shelf, params={"name": "a.txt", "taken": "ask"}, content=b"x", headers=RAW)).status_code == 404

    run(scenario())


# The engine's two small scripts, run for real in a folder of the test's own

def sh(script, where, *words):
    return subprocess.run(["sh", "-c", script, "komet", *map(str, words)], cwd=where, capture_output=True, text=True, timeout=20)


@needs_sh
def test_the_script_removes_a_plain_file_whatever_its_name_and_nothing_else(tmp_path):
    folder, outside = tmp_path / "mine", tmp_path / "theirs"
    (folder / "out").mkdir(parents=True)
    outside.mkdir()
    for name in ("plain.txt", "-rf", "a b.txt", "$(touch hit).txt", "it's \"quoted\".md", "*"):
        (folder / name).write_text("x")
        (folder / "beside.txt").write_text("stays")
        done = sh(REMOVE, folder, folder, folder, "./" + name)
        assert done.returncode == 0 and not (folder / name).exists() and (folder / "beside.txt").exists(), name
    assert not (folder / "hit").exists() and not (tmp_path / "hit").exists()  # a name is never read as a command
    (folder / "out" / "deep.txt").write_text("x")
    assert sh(REMOVE, folder, folder / "out", folder, "./deep.txt").returncode == 0 and not (folder / "out" / "deep.txt").exists()
    assert (folder / "out").is_dir() and (folder / "beside.txt").read_text() == "stays"


@needs_sh
def test_the_script_refuses_what_is_not_a_plain_file_inside_the_folder(tmp_path):
    folder, outside = tmp_path / "mine", tmp_path / "theirs"
    (folder / "out").mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.txt").write_text("theirs")
    (folder / "way").symlink_to(outside)                        # a link on the way that leads out of the folder
    (folder / "link.txt").symlink_to(outside / "secret.txt")    # a link standing at the name
    (folder / "inside.txt").write_text("mine")
    (folder / "to-inside.txt").symlink_to(folder / "inside.txt")
    for parent, name in ((folder / "way", "secret.txt"), (folder, "link.txt"), (folder, "to-inside.txt"), (folder, "out"),
                         (folder, "nothing.txt"), (folder / "nowhere", "a.txt"), (outside, "secret.txt"), (tmp_path, "mine")):
        assert sh(REMOVE, folder, parent, folder, "./" + name).returncode == 3, (parent, name)
    assert (outside / "secret.txt").read_text() == "theirs" and (folder / "inside.txt").read_text() == "mine"
    assert (folder / "link.txt").is_symlink() and (folder / "to-inside.txt").is_symlink() and (folder / "out").is_dir()


@needs_sh
def test_the_script_gives_the_first_name_nothing_has_and_stops_after_999(tmp_path):
    assert sh(FREE, tmp_path, "plan", ".txt").stdout == "plan.txt"
    (tmp_path / "plan.txt").write_text("1")
    assert sh(FREE, tmp_path, "plan", ".txt").stdout == "plan (2).txt"
    (tmp_path / "plan (2).txt").mkdir()                       # a directory holds a name too
    (tmp_path / "plan (3).txt").symlink_to(tmp_path / "gone")  # and so does a link that leads nowhere
    assert sh(FREE, tmp_path, "plan", ".txt").stdout == "plan (4).txt"
    (tmp_path / "-n").write_text("1")
    assert sh(FREE, tmp_path, "-n", "").stdout == "-n (2)"
    (tmp_path / "full").write_text("1")
    for n in range(2, 1000):
        (tmp_path / f"full ({n})").write_text("1")
    crowded = sh(FREE, tmp_path, "full", "")
    assert crowded.returncode == 3 and crowded.stdout == ""


# The project the page was showing

def test_the_project_the_page_showed_is_kept_for_the_account_and_only_its_own_project(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, _ = await project(client)
            assert (await client.get("/hub/api/settings")).json()["settings"]["project"] == ""
            kept = await client.put("/hub/api/settings", json={"project": mine}, headers=BROWSER)
            assert kept.status_code == 200 and kept.json()["settings"]["project"] == mine
            assert (await client.get("/hub/api/settings")).json()["settings"]["project"] == mine
            assert "project" not in (await client.get("/hub/api/settings")).json()["choices"]  # not a choice from a list
            for bad in ("11111111-1111-4111-8111-111111111111", "house move", "../x", mine.upper(), mine + "/files", 5, None, [mine], {"id": mine}):
                refused = await client.put("/hub/api/settings", json={"project": bad, "theme": "light"}, headers=BROWSER)
                assert refused.status_code == 400 and refused.json() == {"error": "That setting cannot be set to that."}, bad
            now = (await client.get("/hub/api/settings")).json()["settings"]
            assert now["project"] == mine and now["theme"] == "dark"  # all of a change or none of it
            assert (await client.put("/hub/api/settings", json={"project": mine}, headers=ELSEWHERE)).status_code == 403
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get("/hub/api/settings")).json()["settings"]["project"] == ""
            theirs = await guest.put("/hub/api/settings", json={"project": mine}, headers=BROWSER)
            assert theirs.status_code == 400  # another account's project is not one to come back to
            assert (await guest.get("/hub/api/settings")).json()["settings"]["project"] == ""

    run(scenario())


def test_a_project_that_is_gone_reads_as_none_and_choosing_none_is_kept(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, _ = await project(client)
            other, _ = await project(client, "Garden")
            await client.put("/hub/api/settings", json={"project": mine}, headers=BROWSER)
            assert (await client.delete(f"/hub/api/projects/{mine}", headers=BROWSER)).status_code == 200
            assert (await client.get("/hub/api/settings")).json()["settings"]["project"] == ""
            changed = await client.put("/hub/api/settings", json={"text": "large"}, headers=BROWSER)
            assert changed.status_code == 200 and changed.json()["settings"]["project"] == ""  # another change does not bring it back
            await client.put("/hub/api/settings", json={"project": other}, headers=BROWSER)
            none = await client.put("/hub/api/settings", json={"project": ""}, headers=BROWSER)
            assert none.status_code == 200 and (await client.get("/hub/api/settings")).json()["settings"]["project"] == ""

    run(scenario())


# The page

def body_of(name: str) -> str:
    """The text of one of the page's functions, to its closing brace at the start of a line."""
    start = SCRIPT.index(f"function {name}(")
    return SCRIPT[start:SCRIPT.index("\n}", start)]


def test_the_page_asks_before_it_removes_a_file_and_names_the_file(hub):
    remove = body_of("removeFile")
    assert remove.index("await ask(") < remove.index('call("DELETE",filesBase(id)+"/files?path="+encodeURIComponent(path))')
    assert '"Remove "+fileName(path)+"?"' in remove and 'if(sure!=="remove")return;' in remove
    assert "A kept copy that has it can still be restored." in remove  # the person is told what stays
    assert '{key:null,label:"Cancel"}]' in remove  # the last answer has the focus (see ask), and it removes nothing
    for rows in (body_of("loadFiles"), body_of("homeFiles")):  # the Files panel and a project's home both offer it
        assert 'drop.setAttribute("aria-label","Remove "+file.path)' in rows and "removeFile(id,file.path," in rows
    question = body_of("ask")
    assert "textContent=title" in question and "textContent=words" in question and "row.lastChild.focus()" in question
    assert "innerHTML" not in SCRIPT and "confirm(" not in SCRIPT
    dialog = PAGE.split('<dialog id="ask"')[1].split("</dialog>")[0]
    assert 'aria-labelledby="ask-title"' in dialog and 'id="ask-text"' in dialog and 'id="ask-acts"' in dialog and "<button" not in dialog


def test_the_page_asks_what_to_do_with_a_taken_name_and_a_file_left_out_stops_the_message(hub):
    upload = body_of("upload")
    assert 'fetch(filesBase(id)+"/files?name="+encodeURIComponent(file.name)+"&taken="+(taken||"ask")' in upload
    assert "response.status===409&&data.taken===true&&!taken" in upload  # asked once: the second try says what to do
    for answer in ('{key:"replace",label:"Replace",kind:"danger"}', '{key:"both",label:"Keep both",kind:"go"}', '{key:null,label:"Cancel"}'):
        assert answer in upload
    assert "return what?upload(id,file,what):null;" in upload
    assert 'if(await upload(current,chosen[0])===null)throw new Error("Nothing was sent: "' in SCRIPT
    adding = body_of("addToProject")
    assert "if(name===null)left++" in adding and '" was added as "+name+"."' in adding


def test_the_page_comes_back_to_the_project_it_showed_and_forgets_one_that_is_gone(hub):
    assert 'project=prefs.project||"";' in body_of("start")
    assert 'call("PUT","api/settings",{project}).catch(()=>{})' in body_of("keepProject")
    assert "project=id;shown=null;keepProject();" in body_of("chooseProject")
    assert 'if(project&&!projects.some(row=>row.id===project)){project="";keepProject()}' in body_of("loadProjects")
    for banned in ("localStorage", "sessionStorage", "document.cookie"):  # kept by the hub for the account, not in the browser
        assert banned not in SCRIPT


def test_the_files_panel_speaks_of_the_project_when_the_files_are_a_projects(hub):
    assert 'function ofProject(id){return id.startsWith("p:")||!!owners.get(id)}' in SCRIPT
    assert 'owners.set(row.id,row.project||"")' in body_of("loadList")
    files = body_of("loadFiles")
    assert "const shared=ofProject(id);" in files
    assert 'ofProject(id)?"Files KOMET makes in this project appear here.":"Files KOMET makes in this conversation appear here."' in files
    assert '(shared?"The copies stay there when the project is deleted.":"The copies stay there when the conversation is deleted.")' in files
    assert 'in a folder for this "+(shared?"project":"conversation")+" on this computer' in files


def test_on_a_small_window_choosing_a_project_closes_the_side_list(hub):
    assert "if(id&&small.matches)side(false);" in body_of("chooseProject")  # choosing none keeps it open: the list is what is wanted then
    assert 'const small=matchMedia("(max-width:760px)")' in SCRIPT


def test_projects_and_conversations_are_two_lists_and_a_project_is_left_by_going_to_a_conversation(hub):
    choosing = body_of("chooseProject")
    again = choosing[choosing.index("if(id&&id===project&&!current){"):choosing.index("project=id;shown=null;")]
    assert "return;" in again and "keepProject" not in again and "loadList" not in again and 'project=""' not in again  # nothing is left or reloaded
    assert 'button.addEventListener("click",()=>chooseProject(row.id))' in body_of("loadProjects")  # never "" for a project's own row
    # "All conversations" does not stand among the projects: that made conversations look like one.
    assert "All conversations" not in SCRIPT and "All conversations" not in PAGE
    projects_part, talks_part = PAGE.split('id="side-projects"')[1].split("</section>")[0], PAGE.split('id="side-talks"')[1].split("</section>")[0]
    assert 'id="project"' in projects_part and 'id="project-add"' in projects_part and 'id="list"' not in projects_part
    assert 'id="list"' in talks_part and ">Conversations</h2>" in talks_part
    assert '[list,free],[$("ph-list"),its]' in body_of("loadList") and "all.filter(row=>!row.project)" in body_of("loadList")
    assert '$("new").addEventListener("click",()=>{if(project){project="";shown=null;keepProject()}begin();' in SCRIPT
    assert 'querySelectorAll("button[data-id]"))button.setAttribute("aria-current",String(button.dataset.id===project))' in body_of("projectChosen")


def test_a_row_pointed_at_a_row_chosen_and_a_row_with_the_keyboard_on_it_look_different(hub):
    lines = [line for line in STYLE.splitlines() if line.startswith(("#project button", ".talks button"))]
    rules = {line.split("{", 1)[0]: line.split("{", 1)[1].rstrip("}") for line in lines}
    hover, chosen = rules["#project button:hover,.talks button:hover"], rules['#project button[aria-current="true"],.talks button[aria-current="true"]']
    ring = rules["#project button:focus-visible,.talks button:focus-visible"]
    assert "background" in chosen and "background" not in hover and "background" not in ring  # only the chosen row is filled
    assert ring == "outline:2px solid var(--accent);outline-offset:-2px" and "outline" not in chosen and "outline" not in hover
    for selector in rules:  # no rule fills a row for being under the pointer or for holding the focus
        if (":hover" in selector or ":focus" in selector) and ".drop" not in selector:
            assert "background" not in rules[selector], selector


def test_the_new_parts_take_their_colours_from_the_look(hub):
    rules = [line for line in STYLE.splitlines() if line.startswith(("#ask", "#files-did", "#files .act.drop", "#ph-files .drop"))]
    assert len(rules) >= 12
    for rule in rules:
        assert "#" not in rule.split("{", 1)[1] and "rgb" not in rule and "url(" not in rule, rule
