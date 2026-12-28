"""A project's files, reached by the project itself: listed, looked at, downloaded and added before it has a conversation.

These routes reach the folder through the project, with the checks the
conversation's file routes have: the owner only, a plain name, the size limit, and nothing outside the folder.
"""
import asyncio
import re
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, KEY, Hub

import komet.hub
from komet.hub.app import MAX_UPLOAD

STATIC = Path(komet.hub.__file__).resolve().parent / "static"
STYLE = (STATIC / "hub.css").read_text(encoding="utf-8")
SCRIPT = (STATIC / "hub.js").read_text(encoding="utf-8")
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")

RAW = {"origin": BROWSER["origin"], "content-type": "application/octet-stream"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


async def project(client, name="House move"):
    made = await client.post("/hub/api/projects", json={"name": name, "about": "Plan the move."}, headers=BROWSER)
    assert made.status_code == 201, made.text
    return made.json()["id"], f"/hub/api/projects/{made.json()['id']}/files"


def uploads(hub) -> int:
    return len([1 for _, path, _ in hub.engine.calls if path == "/api/file/upload"])


def test_a_project_with_no_conversation_takes_a_file_and_lists_it(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, address = await project(client)
            empty = (await client.get(address)).json()
            assert empty["files"] == [] and empty["more"] is False and empty["folder"].startswith("House move (")
            put = await client.post(address, params={"name": "floor plan.txt"}, content=b"two rooms", headers=RAW)
            assert put.status_code == 201 and put.json() == {"name": "floor plan.txt", "size": 9}
            assert hub.engine.conversations == {}  # no conversation was made to hold the file
            (where,) = hub.engine.files
            assert where.endswith(f"/project-{mine}/floor plan.txt") and where.startswith("/workspace/hub/")
            listed = (await client.get(address)).json()
            assert listed == {"more": False, "folder": empty["folder"],
                              "files": [{"path": "floor plan.txt", "size": 9, "modified": 1798280948.5, "look": "text"}]}

    run(scenario())


def test_a_file_put_into_a_project_is_in_the_folder_its_conversations_work_in(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, address = await project(client)
            await client.post(address, params={"name": "notes.txt"}, content=b"hello", headers=RAW)
            made = await client.post("/hub/api/conversations", json={"text": "Read the notes.", "project": mine}, headers=BROWSER)
            conversation = made.json()["id"]
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            assert hub.engine.files == {f"{folder}/notes.txt": b"hello"}
            # The conversation's own list and the project's are one folder seen two ways.
            assert (await client.get(f"/hub/api/conversations/{conversation}/files")).json() == (await client.get(address)).json()
            # A conversation of no project never sees it.
            loose = (await client.post("/hub/api/conversations", json={"text": "Hello."}, headers=BROWSER)).json()["id"]
            assert (await client.get(f"/hub/api/conversations/{loose}/files")).json()["files"] == []

    run(scenario())


def test_a_projects_file_is_downloaded_and_looked_at_like_a_conversations(hub):
    async def scenario():
        async with hub.signed() as client:
            _, address = await project(client)
            for name, data in (("notes.txt", b"hello"), ("chart.png", PNG), ("page.html", b"<script>alert(1)</script>"), ("data.bin", b"\x00\x01")):
                assert (await client.post(address, params={"name": name}, content=data, headers=RAW)).status_code == 201
            got = await client.get(address + "/content", params={"path": "page.html"})
            assert got.status_code == 200 and got.content == b"<script>alert(1)</script>"
            assert got.headers["content-type"] == "application/octet-stream" and got.headers["x-content-type-options"] == "nosniff"
            assert got.headers["content-disposition"] == "attachment; filename*=utf-8''page.html"
            assert (await client.get(address + "/view", params={"path": "notes.txt"})).json() == {"kind": "text", "text": "hello", "cut": False}
            picture = await client.get(address + "/view", params={"path": "chart.png"})
            assert picture.status_code == 200 and picture.headers["content-type"] == "image/png" and picture.content == PNG
            shown = await client.get(address + "/view", params={"path": "page.html"})
            assert shown.json()["kind"] == "page" and shown.headers["content-type"].startswith("application/json")  # text, not a page
            assert (await client.get(address + "/view", params={"path": "data.bin"})).status_code == 415
            assert (await client.get(address + "/content", params={"path": "missing.txt"})).status_code == 404

    run(scenario())


def test_another_account_and_nobody_get_nothing_of_a_projects_files(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            mine, address = await project(owner)
            await owner.post(address, params={"name": "notes.txt"}, content=b"mine", headers=RAW)
            before = dict(hub.engine.files)
            asked = len(hub.engine.calls)
            assert (await guest.get(address)).status_code == 404
            for what in ("content", "view"):
                answer = await guest.get(f"{address}/{what}", params={"path": "notes.txt"})
                assert answer.status_code == 404 and b"mine" not in answer.content
            assert (await guest.post(address, params={"name": "notes.txt"}, content=b"theirs", headers=RAW)).status_code == 404
            # The same answer as for a project that does not exist, and the engine was never asked.
            for unknown in ("11111111-1111-4111-8111-111111111111", "..", "x"):
                assert (await guest.get(f"/hub/api/projects/{unknown}/files")).status_code == 404
                assert (await owner.post(f"/hub/api/projects/{unknown}/files", params={"name": "a.txt"}, content=b"x", headers=RAW)).status_code == 404
            assert hub.engine.files == before and len(hub.engine.calls) == asked
            # A project of the guest's own with the same file name is another folder.
            _, theirs = await project(guest, "House move")
            await guest.post(theirs, params={"name": "notes.txt"}, content=b"theirs", headers=RAW)
            assert (await owner.get(address + "/content", params={"path": "notes.txt"})).content == b"mine"
            assert (await guest.get(theirs + "/content", params={"path": "notes.txt"})).content == b"theirs"
        async with hub.client() as nobody:
            assert (await nobody.get(address)).status_code == 401
            assert (await nobody.get(address + "/content", params={"path": "notes.txt"})).status_code == 401
            assert (await nobody.post(address, params={"name": "a.txt"}, content=b"x", headers=RAW)).status_code == 401

    run(scenario())


def test_only_a_plain_file_from_the_hub_page_goes_into_a_project_and_the_engine_is_not_asked_otherwise(hub):
    async def scenario():
        async with hub.signed() as client:
            _, address = await project(client)
            for name in ("", "../a.txt", "sub/a.txt", "/abs", ".git", "a\nb", "a\\b", "x" * 401):
                assert (await client.post(address, params={"name": name}, content=b"x", headers=RAW)).status_code == 400, name
            assert (await client.post(address, params={"name": "a.txt"}, content=b"{}", headers=BROWSER)).status_code == 415
            sent = await client.post(address, params={"name": "a.txt"}, content=b"x", headers={"content-type": "application/octet-stream"})
            assert sent.status_code == 403
            sent = await client.post(address, params={"name": "a.txt"}, content=b"x", headers={**RAW, "origin": "http://evil.example"})
            assert sent.status_code == 403
            big = await client.post(address, params={"name": "a.txt"}, content=b"x", headers={**RAW, "content-length": str(MAX_UPLOAD + 1)})
            assert big.status_code == 413 and "50 MB" in big.json()["error"]
            assert getattr(hub.engine, "files", {}) == {} and uploads(hub) == 0
            hub.engine.fail[("POST", "upload")] = 500
            refused = await client.post(address, params={"name": "a.txt"}, content=b"x", headers=RAW)
            assert refused.status_code == 502 and KEY not in refused.text
            hub.engine.fail[("POST", "upload")] = "timeout"
            unsure = await client.post(address, params={"name": "a.txt"}, content=b"x", headers=RAW)
            assert unsure.status_code == 502 and unsure.json()["uncertain"] is True
            assert uploads(hub) == 2  # each asked once, never again

    run(scenario())


def test_nothing_outside_a_projects_folder_is_read_through_it(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, address = await project(client)
            await client.post(address, params={"name": "real.txt"}, content=b"mine", headers=RAW)
            folder = next(iter(hub.engine.files)).rsplit("/", 1)[0]
            hub.engine.files["/workspace/conversations/other.json"] = b"theirs"
            hub.engine.files[folder + "-other/x"] = b"a neighbour"
            hub.engine.links = {f"{folder}/way-out.txt": "/workspace/conversations/other.json", f"{folder}/inside.txt": f"{folder}/real.txt",
                                f"{folder}/sibling.txt": folder + "-other/x"}
            assert (await client.get(address + "/content", params={"path": "inside.txt"})).content == b"mine"
            assert (await client.get(address + "/view", params={"path": "inside.txt"})).json()["text"] == "mine"
            for path in ("way-out.txt", "sibling.txt"):
                for what in ("content", "view"):
                    answer = await client.get(f"{address}/{what}", params={"path": path})
                    assert answer.status_code == 404 and b"theirs" not in answer.content and b"neighbour" not in answer.content
            downloads = len([1 for _, path, _ in hub.engine.calls if path == "/api/file/download"])
            for path in ("../x", "/etc/passwd", ".git/config", "", f"../project-{mine}/real.txt"):
                assert (await client.get(address + "/content", params={"path": path})).status_code == 400, path
            assert len([1 for _, path, _ in hub.engine.calls if path == "/api/file/download"]) == downloads  # the engine was not asked
            assert [f["path"] for f in (await client.get(address)).json()["files"]] == ["real.txt"]  # the neighbour's file is not listed

    run(scenario())


def test_a_file_put_into_a_project_is_not_announced_in_a_message_and_goes_with_the_project(hub):
    async def scenario():
        async with hub.signed() as client:
            mine, address = await project(client)
            await client.post(address, params={"name": "notes.txt"}, content=b"hello", headers=RAW)
            conversation = (await client.post("/hub/api/conversations", json={"text": "Read the notes."}, headers=BROWSER)).json()["id"]
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Go on."}, headers=BROWSER)
            # What the agent is sent is the person's words alone: the project's block already tells it to look in the folder.
            assert [body["content"][0]["text"] for _, path, body in hub.engine.calls if path.endswith("/events")] == ["Read the notes.", "Go on."]
            assert (await client.delete(f"/hub/api/projects/{mine}", headers=BROWSER)).status_code == 200
            assert hub.engine.files == {} and (await client.get(address)).status_code == 404

    run(scenario())


def test_a_projects_list_names_its_folder_on_the_computer_and_a_download_into_another_is_refused(hub):
    """KOMET's window saves an opened file in a folder named by the hub. A project's own routes give the name its
    conversations give, and refuse a download that names any other, as the conversation's route does."""
    async def scenario():
        async with hub.signed() as client:
            mine, address = await project(client, "Trip to Lisbon")
            assert (await client.post(address, params={"name": "x.txt"}, content=b"here", headers=RAW)).status_code == 201
            place = (await client.get(address)).json()["folder"]
            assert place.startswith("Trip to Lisbon (") and "/" not in place
            started = await client.post("/hub/api/conversations", json={"text": "Make a budget.", "project": mine}, headers=BROWSER)
            assert (await client.get(f"/hub/api/conversations/{started.json()['id']}/files")).json()["folder"] == place
            got = await client.get(address + "/content", params={"path": "x.txt", "into": place})
            assert got.status_code == 200 and got.content == b"here"
            for other in ("Elsewhere (000000)", "..", "", place + " "):
                refused = await client.get(address + "/content", params={"path": "x.txt", "into": other})
                assert refused.status_code == 400 and refused.json() == {"error": "That is not this project's folder."}, other
    run(scenario())


def function(name: str) -> str:
    """The text of one top-level function of the page's script: one line, or up to the brace that closes it at the margin."""
    found = re.search(r"^(?:async )?function " + re.escape(name) + r"\(", SCRIPT, re.M)
    if not found:
        return ""
    rest = SCRIPT[found.start():]
    line = rest.split("\n", 1)[0]
    return line if line.endswith("}") else rest[:rest.index("\n}\n") + 2]


def test_the_page_gives_a_chosen_project_a_home_with_its_name_files_and_conversations():
    for part in ('id="ph-head" hidden', 'id="ph-name"', 'id="ph-edit"', 'id="ph-name-in" maxlength="60"',
                 'id="ph-about-in" rows="3" maxlength="2000"', 'id="project-home" hidden', 'id="ph-add"', 'id="ph-pick" type="file" multiple hidden',
                 'id="ph-files"', 'id="ph-drop"', 'id="ph-list"', 'id="ph-new"'):
        assert part in PAGE, part
    assert re.search(r'id="ph-add"[^>]*>\s*<svg[^>]*aria-hidden="true">.*?</svg>\s*Add files</button>', PAGE, re.S), "the button says what it does"
    assert re.search(r'id="ph-new">\s*<svg.*?</svg>\s*New conversation in this project</button>', PAGE, re.S)
    home = function("projectHome")
    assert 'const on=!!project&&!current&&main.classList.contains("home")' in home, "the home is the chosen project's, with no conversation open"
    assert '$("ph-head").hidden=!on;$("project-home").hidden=!on' in home
    assert "projectHome();" in function("home") and "projectHome();" in function("projectChosen")
    assert "#main.home.in-project #greeting{display:none}" in STYLE and "#main.home.in-project #orb{" in STYLE  # the sphere stays, smaller


def test_the_page_puts_files_into_the_project_itself_by_the_button_or_by_dropping():
    assert ('function filesBase(id){return id.startsWith("p:")?"api/projects/"+encodeURIComponent(id.slice(2))'
            ':"api/conversations/"+encodeURIComponent(id)}') in SCRIPT
    assert 'fetch(filesBase(id)+"/files?name="+encodeURIComponent(file.name)' in function("upload")
    adding = function("addToProject")
    assert 'await upload("p:"+id,file)' in adding and "file.size>MAX_FILE" in adding, "a file over the limit is not sent at all"
    assert "catch(error){failed.push(error.message)}" in adding, "one file that does not go must not stop the rest"
    assert '$("ph-add").addEventListener("click",()=>$("ph-pick").click())' in SCRIPT
    assert '$("ph-pick").addEventListener("change",event=>{addToProject(event.target.files);event.target.value=""})' in SCRIPT
    # Dropped on the home the files go to the project; dropped on the message box they go with the message, as before.
    assert 'return main.classList.contains("in-project")&&!(event.target instanceof Element&&event.target.closest("#dock"))' in function("intoProject")
    assert "if(intoProject(event))addToProject(event.dataTransfer.files);else{choose(event.dataTransfer.files);text.focus()}" in SCRIPT
    assert "#main.dropping #ph-drop{" in STYLE


def test_the_homes_file_rows_open_and_download_and_are_built_from_text():
    rows = function("homeFiles")
    assert 'button.addEventListener("click",()=>preview(id,file))' in rows and "button.textContent=file.path" in rows
    assert 'save.href=fileAddress(id,file.path,"content")' in rows and 'save.setAttribute("download",file.path.split("/").pop())' in rows
    assert 'if(!id.startsWith("p:"))return' in rows, "a conversation's files are the Files panel's, not the home's"
    for body in (rows, function("addToProject"), function("projectHome")):
        assert body and "innerHTML" not in body and "insertAdjacentHTML" not in body


def test_the_home_changes_the_projects_name_and_lines_and_starts_a_conversation_in_it():
    # Changed with the project's settings: Edit opens that part of the home, where the name and lines are now, and only
    # what differs is sent (tests/test_hub_project_settings.py runs the form). It was a small form of its own.
    assert '$("ph-edit").addEventListener("click",()=>{parts.show("set")' in SCRIPT
    assert '$("ph-new").addEventListener("click",()=>{$("dock").scrollIntoView({block:"nearest"});text.focus()})' in SCRIPT
    assert "project?{project}:{}" in SCRIPT  # the message written at the home starts the conversation in the project
    choosing = function("chooseProject")
    assert 'if(current)begin();' in choosing, "pressing a project shows its home also when a conversation is open"
    # A project pressed again at its home shows its home again; leaving is a row of its own
    # (tests/test_hub_files_care.py).
    assert 'button.addEventListener("click",()=>chooseProject(row.id))' in SCRIPT and 'project===row.id&&!current?""' not in SCRIPT
    listing = function("loadList")
    # its conversations stand in its home as rows like those of the side list, with the same menu
    assert '[$("ph-list"),its]' in listing and "box.appendChild(listRow(row))" in listing
