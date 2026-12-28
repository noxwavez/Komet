"""Files in the hub: KOMET's files as downloads, the person's files into the conversation's own folder, nothing else."""
import asyncio

import pytest
from test_hub_gateway import BROWSER, KEY, Hub

from komet.hub import engine as engine_module
from komet.hub.app import MAX_UPLOAD
from komet.hub.engine import MAX_FILES, EngineError, relative

RAW = {"origin": BROWSER["origin"], "content-type": "application/octet-stream"}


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


async def begin(hub, client, **more):
    made = await client.post("/hub/api/conversations", json={"text": "Make a report.", **more}, headers=BROWSER)
    assert made.status_code == 201, made.text
    conversation = made.json()["id"]
    return conversation, hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]


@pytest.mark.parametrize("path", ["", "/etc/passwd", "../x", "a/../b", "a//b", "./a", "a/.", ".git/config", "a\\b", "a\nb", "a\x00b", "x" * 401,
                                  None, 5, ["a"]])
def test_only_a_plain_path_inside_the_folder_is_a_file(path):
    with pytest.raises(EngineError):
        relative(path)
    assert relative("out/report v2.docx") == "out/report v2.docx" and relative(".gitignore") == ".gitignore"


def test_the_files_of_a_conversation_are_listed_by_path_and_only_for_its_owner(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            # `folder` since a conversation's files can be saved on the person's computer: the name of their folder there
            # (komet/hub/place.py). The list was {"files": [], "more": False} before.
            place = f"Make a report ({conversation[:6]})"
            assert (await client.get(f"/hub/api/conversations/{conversation}/files")).json() == {"files": [], "more": False, "folder": place}
            hub.engine.files = {f"{folder}/out/report.docx": b"docx", f"{folder}/Notes.txt": b"hello", "/workspace/hub/other/x/secret.txt": b"no"}
            hub.engine.odd_lines = ["", "junk", "5\tnot-a-time\tb.txt", "5\t1.0\t../up.txt", "5\t1.0\t/abs.txt"]
            data = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()
            # `look` since files can be looked at in the page: how (text here), or None for a file that is only a download
            # report.docx is looked at as a document since documents have a reader; it was a download only (None) before.
            assert data == {"more": False, "folder": place, "files": [{"path": "Notes.txt", "size": 5, "modified": 1798280948.5, "look": "text"},
                                                     {"path": "out/report.docx", "size": 4, "modified": 1798280948.5, "look": "document"}]}
            command = [body for _, path, body in hub.engine.calls if path == "/api/bash/execute_bash_command"][-1]
            assert command["cwd"] == folder and "-type f" in command["command"] and ".git" in command["command"]
            hub.engine.files.update({f"{folder}/f{n:04d}": b"" for n in range(MAX_FILES + 5)})
            many = (await client.get(f"/hub/api/conversations/{conversation}/files")).json()
            assert many["more"] is True and len(many["files"]) == MAX_FILES
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get(f"/hub/api/conversations/{conversation}/files")).status_code == 404
            assert (await guest.get(f"/hub/api/conversations/{conversation}/files/content?path=Notes.txt")).status_code == 404
            assert (await guest.post(f"/hub/api/conversations/{conversation}/files?name=a.txt", content=b"x", headers=RAW)).status_code == 404
        async with hub.client() as nobody:
            assert (await nobody.get(f"/hub/api/conversations/{conversation}/files")).status_code == 401

    run(scenario())


def test_a_file_comes_as_a_download_and_a_link_that_leads_out_of_the_folder_is_refused(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            hub.engine.files = {f"{folder}/out/report v2.html": b"<script>alert(1)</script>", "/workspace/conversations/other.json": b"theirs",
                                f"{folder}/real.txt": b"mine"}
            hub.engine.links = {f"{folder}/way-out": "/workspace/conversations/other.json", f"{folder}/inside": f"{folder}/real.txt",
                                f"{folder}/sibling": folder + "-other/x"}
            got = await client.get(f"/hub/api/conversations/{conversation}/files/content", params={"path": "out/report v2.html"})
            assert got.status_code == 200 and got.content == b"<script>alert(1)</script>"
            assert got.headers["content-type"] == "application/octet-stream" and got.headers["x-content-type-options"] == "nosniff"
            assert got.headers["content-disposition"] == "attachment; filename*=utf-8''report%20v2.html" and got.headers["content-length"] == "25"
            assert (await client.get(f"/hub/api/conversations/{conversation}/files/content", params={"path": "inside"})).content == b"mine"
            for path in ("way-out", "sibling", "missing.txt"):
                answer = await client.get(f"/hub/api/conversations/{conversation}/files/content", params={"path": path})
                assert answer.status_code == 404 and "theirs" not in answer.text and KEY not in answer.text
            downloads = len([1 for _, path, _ in hub.engine.calls if path == "/api/file/download"])
            for path in ("../x", "/etc/passwd", ".git/config", ""):
                assert (await client.get(f"/hub/api/conversations/{conversation}/files/content", params={"path": path})).status_code == 400
            assert len([1 for _, path, _ in hub.engine.calls if path == "/api/file/download"]) == downloads  # the engine was not asked
            hub.engine.fail[("POST", "execute_bash_command")] = "down"
            assert (await client.get(f"/hub/api/conversations/{conversation}/files/content", params={"path": "real.txt"})).status_code == 502
            other = await client.get(f"/hub/api/conversations/{conversation}/files/content", params={"path": "real.txt"},
                                     headers={"sec-fetch-site": "cross-site"})
            assert other.status_code == 403

    run(scenario())


def test_a_persons_file_goes_into_the_folder_and_the_agent_is_told_its_name_with_the_next_message_once(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client, send=False)
            assert [path for _, path, _ in hub.engine.calls if path.endswith("/events")] == []  # made, and nothing sent yet
            for name, data in (("table.csv", b"a,b\n1,2\n"), ("photo one.png", b"\x89PNG\r\n\r\n--x\r\n")):
                put = await client.post(f"/hub/api/conversations/{conversation}/files", params={"name": name}, content=data, headers=RAW)
                assert put.status_code == 201 and put.json() == {"name": name, "size": len(data)}
                assert hub.engine.files[f"{folder}/{name}"] == data
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Chart this."}, headers=BROWSER)
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "And again."}, headers=BROWSER)
            sent = [body["content"][0]["text"] for _, path, body in hub.engine.calls if path.endswith("/events")]
            assert sent == ["Chart this.\n\n[Files added to your folder: table.csv, photo one.png]", "And again."]

    run(scenario())


def test_a_message_that_did_not_go_keeps_the_names_for_the_next_one(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, _ = await begin(hub, client)
            await client.post(f"/hub/api/conversations/{conversation}/files", params={"name": "a.txt"}, content=b"x", headers=RAW)
            hub.engine.fail[("POST", "events")] = "down"
            assert (await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Read it."}, headers=BROWSER)).status_code == 502
            hub.engine.fail.clear()
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Read it."}, headers=BROWSER)
            last = [body["content"][0]["text"] for _, path, body in hub.engine.calls if path.endswith("/events")][-1]
            assert last == "Read it.\n\n[Files added to your folder: a.txt]"

    run(scenario())


def test_what_is_not_a_plain_file_from_the_hub_page_is_refused_before_the_engine_is_asked(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            address = f"/hub/api/conversations/{conversation}/files"
            for name in ("", "../a.txt", "sub/a.txt", "/abs", ".git", "a\nb"):
                assert (await client.post(address, params={"name": name}, content=b"x", headers=RAW)).status_code == 400
            assert (await client.post(address, params={"name": "a.txt"}, content=b"{}", headers=BROWSER)).status_code == 415
            no_origin = {"content-type": "application/octet-stream"}
            assert (await client.post(address, params={"name": "a.txt"}, content=b"x", headers=no_origin)).status_code == 403
            assert (await client.post(address, params={"name": "a.txt"}, content=b"x",
                                      headers={**RAW, "origin": "http://evil.example"})).status_code == 403
            big = await client.post(address, params={"name": "a.txt"}, content=b"x", headers={**RAW, "content-length": str(MAX_UPLOAD + 1)})
            assert big.status_code == 413
            assert getattr(hub.engine, "files", {}) == {} and not [1 for _, path, _ in hub.engine.calls if path == "/api/file/upload"]
            hub.engine.fail[("POST", "upload")] = 500
            refused = await client.post(address, params={"name": "a.txt"}, content=b"x", headers=RAW)
            assert refused.status_code == 502 and KEY not in refused.text
            hub.engine.fail[("POST", "upload")] = "timeout"
            unsure = await client.post(address, params={"name": "a.txt"}, content=b"x", headers=RAW)
            assert unsure.status_code == 502 and unsure.json()["uncertain"] is True
            assert len([1 for _, path, _ in hub.engine.calls if path == "/api/file/upload"]) == 2  # each asked once, never again
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Go on."}, headers=BROWSER)
            assert [body["content"][0]["text"] for _, path, body in hub.engine.calls if path.endswith("/events")][-1] == "Go on."

    run(scenario())


def test_deleting_a_conversation_takes_its_folder_with_it(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            mine, folder = await begin(hub, client)
            other, kept = await begin(hub, client)
            hub.engine.files = {f"{folder}/report.docx": b"report", f"{folder}/out/chart.png": b"png", f"{kept}/notes.md": b"notes"}
            assert (await guest.delete(f"/hub/api/conversations/{mine}", headers=BROWSER)).status_code == 404
            assert "removed" not in hub.engine.__dict__  # another account's request removes nothing
            # A conversation KOMET is working in is not deleted unless the request says to stop it
            # (test_hub_find.py), so the two here have finished first.
            for conversation in (mine, other):
                hub.engine.conversations[conversation]["status"] = "finished"
            assert (await client.delete(f"/hub/api/conversations/{mine}", headers=BROWSER)).json() == {"removed": True, "files": "removed"}
            assert hub.engine.removed == [folder] and hub.engine.files == {f"{kept}/notes.md": b"notes"}  # that folder, no other
            # When the engine cannot remove the folder the conversation still goes, and the answer says the files were left.
            hub.engine.rm_fails = True
            assert (await client.delete(f"/hub/api/conversations/{other}", headers=BROWSER)).json() == {"removed": True, "files": "left"}
            assert (await client.get("/hub/api/conversations")).json()["conversations"] == []

    run(scenario())


@pytest.mark.parametrize("folder", [
    "/workspace/hub", "/workspace/hub/", "/workspace/hub/acc0unt", "/workspace/hub/acc0unt/", "/workspace/hub/acc0unt/c1/sub",
    "/workspace/hub/../etc/x", "/workspace/hub/acc0unt/..", "/workspace/hub/./c1", "/workspace/hub/acc0unt/c 1", "/workspace/hub/acc0unt/c1;id",
    "/workspace/hub/acc0unt/$HOME", "/workspace/hubx/acc0unt/c1", "/etc/acc0unt/c1", "/", "", "workspace/hub/acc0unt/c1", None, 5])
def test_only_a_conversations_or_projects_own_folder_is_ever_removed(hub, folder):
    async def scenario():
        with pytest.raises(EngineError, match="not a folder KOMET removes"):
            await hub.engine_client.remove_folder("/workspace/hub", folder)
        assert hub.engine.calls == []  # refused before the engine is asked anything

    run(scenario())


def test_the_removal_names_the_one_folder_quoted_and_checks_that_it_is_gone(hub):
    async def scenario():
        hub.engine.files = {"/workspace/hub/acc0unt/project-1a2b/plan.md": b"x", "/workspace/hub/acc0unt/project-1a2b-other/keep.md": b"y"}
        assert await hub.engine_client.remove_folder("/workspace/hub", "/workspace/hub/acc0unt/project-1a2b") is True
        assert hub.engine.files == {"/workspace/hub/acc0unt/project-1a2b-other/keep.md": b"y"}
        assert hub.engine.calls[-1][2] == {"command": "rm -rf -- /workspace/hub/acc0unt/project-1a2b && [ ! -e /workspace/hub/acc0unt/project-1a2b ] "
                                   "&& [ ! -L /workspace/hub/acc0unt/project-1a2b ]", "cwd": "/workspace/hub", "timeout": 20}
        with pytest.raises(EngineError):
            await hub.engine_client.remove_folder("relative/root", "relative/root/a/b")

    run(scenario())


def test_the_engines_records_of_the_hubs_own_commands_are_cleared_at_the_start_and_after_so_many(hub, monkeypatch):
    async def scenario():
        monkeypatch.setattr(engine_module, "RECORDS", 3)
        engine, calls = hub.engine_client, hub.engine.calls
        cleared = lambda: [n for n, call in enumerate(calls) if call[:2] == ("DELETE", "/api/bash/bash_events")]  # noqa: E731
        for _ in range(4):
            await engine.files("/workspace/hub/a/b")
        assert cleared() == [0] and len(calls) == 5  # before the first command, what an earlier run left; then three more
        await engine.files("/workspace/hub/a/b")
        assert cleared() == [0, 5] and calls[6][1] == "/api/bash/execute_bash_command"  # the fifth command waited for it
    run(scenario())


def test_records_are_not_cleared_under_a_command_and_a_clear_that_fails_does_not_fail_the_command(hub, monkeypatch):
    async def scenario():
        monkeypatch.setattr(engine_module, "RECORDS", 1)
        engine, calls = hub.engine_client, hub.engine.calls
        hub.engine.fail[("DELETE", "bash_events")] = 500
        assert await engine.files("/workspace/hub/a/b") == ([], False)  # the clear was refused; the listing came all the same
        assert [call[0] for call in calls] == ["DELETE", "POST"]
        del hub.engine.fail[("DELETE", "bash_events")]
        engine._running = 1  # a command of komet-core's is under way
        await engine.files("/workspace/hub/a/b")
        await engine.files("/workspace/hub/a/b")
        assert [call[0] for call in calls] == ["DELETE", "POST", "POST", "POST"]
        engine._running = 0
        await engine.files("/workspace/hub/a/b")
        assert [call[0] for call in calls][-2:] == ["DELETE", "POST"]
    run(scenario())
