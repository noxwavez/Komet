"""The folder on the person's computer for a conversation's files: its name is the hub's, and only the hub's is taken."""
import asyncio

import pytest
from test_hub_gateway import BROWSER, Hub

from komet.hub.place import LENGTH, folder_name

ID = "00ebd214-0eb3-44d6-9a0c-4c79f9d81f76"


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


def test_a_folder_is_named_after_the_title_and_the_start_of_the_id():
    assert folder_name("Make a Word document about my trip budget", ID) == "Make a Word document about my trip budget (00ebd2)"
    assert folder_name("Q3 report, v2 (final) & notes", ID) == "Q3 report, v2 (final) & notes (00ebd2)"
    assert folder_name("Übersicht für März", ID) == "Übersicht für März (00ebd2)"
    assert folder_name("same title", ID) != folder_name("same title", "11ebd214-0eb3-44d6-9a0c-4c79f9d81f76")


@pytest.mark.parametrize("title", [
    "../../etc/passwd", "..", ".", "/", "a/b\\c", ".hidden", "~/.ssh/id", "$(reboot)", "`id`", "a\nb\x00c\x7f", "con:", "x" * 500, "  spaced   out  ",
    "trailing dots...", "*?<>|\"", "", None, 5, ["a"], "\u202eexe.txt", "name;rm -rf ~", "%2e%2e%2f", "-rf --no-preserve-root /", "--help", " . - .",
])
def test_no_title_makes_more_than_one_plain_name(title):
    name = folder_name(title, ID)
    assert name.endswith(" (00ebd2)") and len(name) <= LENGTH + 9
    assert not name.startswith((".", " ", "~", "-")) or name.startswith("Conversation")
    for bad in ("/", "\\", "\n", "\x00", "\x7f", "$", "`", ";", "*", "?", "<", ">", "|", '"', ":", "%", "~", "\u202e", ".."):
        assert bad not in name, (title, name)
    assert name == name.strip() and "  " not in name


def test_a_title_with_nothing_usable_is_called_conversation_and_no_id_is_refused():
    assert folder_name("///", ID) == "Conversation (00ebd2)" and folder_name(None, ID) == "Conversation (00ebd2)"
    for ident in ("", None, "zzzz", 7):
        with pytest.raises(ValueError):
            folder_name("A title", ident)


def test_only_the_folder_the_hub_named_is_taken_on_a_download(hub):
    async def scenario():
        async with hub.signed() as client:
            made = await client.post("/hub/api/conversations", json={"text": "Make a report."}, headers=BROWSER)
            conversation = made.json()["id"]
            folder = hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
            hub.engine.files = {f"{folder}/report.docx": b"docx"}
            address = f"/hub/api/conversations/{conversation}/files/content"
            place = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()["folder"]
            assert place == f"Make a report ({conversation[:6]})"
            got = await client.get(address, params={"path": "report.docx", "into": place, "open": "1"})
            assert got.status_code == 200 and got.content == b"docx" and got.headers["content-disposition"].startswith("attachment")
            downloads = len([1 for _, path, _ in hub.engine.calls if path == "/api/file/download"])
            # a folder of the page's own choosing, a way out, a path, an empty name, another conversation's name
            for into in ("Elsewhere", "../" + place, place + "/..", "/home", "..", "", place + " ", place.lower(), "Make a report (000000)",
                         "~/.config/autostart", place + "/sub"):
                answer = await client.get(address, params={"path": "report.docx", "into": into})
                assert answer.status_code == 400 and answer.json()["error"] == "That is not this conversation's folder.", into
                assert b"docx" not in answer.content
            assert len([1 for _, path, _ in hub.engine.calls if path == "/api/file/download"]) == downloads  # the engine was not asked
            # the right folder does not let a path out of the conversation's files
            for path in ("../x", "/etc/passwd", ".git/config", "a/../../b"):
                assert (await client.get(address, params={"path": path, "into": place})).status_code == 400
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get(address, params={"path": "report.docx", "into": place})).status_code == 404
            theirs = (await guest.post("/hub/api/conversations", json={"text": "Make a report."}, headers=BROWSER)).json()["id"]
            other = (await guest.get(f"/hub/api/conversations/{theirs}/files")).json()["folder"]
            assert other != place
        async with hub.signed() as client:  # the other account's folder name is not this conversation's
            assert (await client.get(address, params={"path": "report.docx", "into": other})).status_code == 400

    asyncio.run(scenario())


def test_a_projects_conversations_share_one_folder_named_after_the_project(hub):
    async def scenario():
        async with hub.signed() as client:
            project = (await client.post("/hub/api/projects", json={"name": "Trip to Lisbon"}, headers=BROWSER)).json()
            async def begin(text, **more):
                return (await client.post("/hub/api/conversations", json={"text": text, **more}, headers=BROWSER)).json()["id"]
            first, second = await begin("Make a budget.", project=project["id"]), await begin("Now the plan.", project=project["id"])
            alone = await begin("Something else.")
            names = [(await client.get(f"/hub/api/conversations/{one}/files")).json()["folder"] for one in (first, second, alone)]
            mark = "".join(ch for ch in str(project["id"]).lower() if ch in "0123456789abcdef")[:6]
            assert names[0] == names[1] == f"Trip to Lisbon ({mark})" and names[2] == f"Something else ({alone[:6]})"
            got = await client.get(f"/hub/api/conversations/{second}/files/content", params={"path": "x.txt", "into": names[2]})
            assert got.status_code == 400  # a conversation in a project has the project's folder, not one of its own

    asyncio.run(scenario())


def test_the_hub_has_no_address_under_window(hub):
    """The page's requests to KOMET's window are stopped by the window; in a browser there is no window, and the hub has nothing there."""
    async def scenario():
        async with hub.signed() as client:
            for what in ("open", "show"):
                answer = await client.post(f"/hub/window/{what}?saved=" + "a" * 32, headers=BROWSER)
                assert answer.status_code in (404, 405), answer.status_code

    asyncio.run(scenario())


def test_the_page_gives_every_file_open_and_download_and_says_only_what_the_window_told_it_as_text(hub):
    async def scenario():
        async with hub.client() as client:
            page, script, look = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text, (await client.get("/hub/hub.css")).text
        # the actions of a file's row and of the preview
        assert 'act(started(file.path)?"Open":"Show in folder",openAddress(id,file.path,true),file.path,true)' in script
        assert 'act("Download",fileAddress(id,file.path,"content"),file.path,false)' in script and 'look.textContent="Preview"' in script
        assert 'id="preview-open" class="act open" download>Open</a>' in page and 'id="preview-save" class="act" download>Download</a>' in page
        assert 'id="files-saved" class="saved" role="status" hidden' in page and 'id="preview-saved" class="saved" role="status" hidden' in page
        # the folder is named only in the window, and only with the name the hub gave with the list
        assert 'const folder=inWindow&&place.id===id?place.folder:"";' in script and '"&into="+encodeURIComponent(folder)' in script
        assert 'place={id,folder:typeof data.folder==="string"?data.folder:"",paths:[]}' in script
        # what the window says arrives as data and is put on the screen as text; the page asks back with a token only, by POST
        assert 'document.addEventListener("komet-window"' in script and "detail=JSON.parse(event.detail)" in script
        assert "where.textContent=path" in script and "box.appendChild(document.createTextNode(line" in script
        assert 'fetch("window/"+what+"?saved="+encodeURIComponent(token),{method:"POST"})' in script
        for banned in ("innerHTML", "insertAdjacentHTML", "outerHTML", "document.write", "eval(", "new Function", "window.open("):
            assert banned not in script, banned
        assert ".act.open{background:var(--accent);border-color:var(--accent);color:var(--on-accent)" in look  # the looks' own colours
        assert "The copies stay there when the conversation is deleted." in script and "Open it from your browser's downloads." in script

    asyncio.run(scenario())
