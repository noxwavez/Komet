"""The hub's own copies of a conversation's files: taken when a turn ends, kept out of the agent's reach, put back on request."""
import asyncio
import io
import tarfile

import pytest
from test_hub_gateway import BROWSER, KEY, Hub

from komet.hub.keep import KEPT, KeepError, describe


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


async def settle(hub):
    for task in list(hub.keeper._busy.values()):
        await task


async def turn(hub, client, conversation, text="Go on."):
    """One message and its answer, read to the end the way the page does."""
    await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": text}, headers=BROWSER)
    hub.engine.agent_works(conversation)
    await client.get(f"/hub/api/conversations/{conversation}/events")
    await settle(hub)


async def begin(hub, client):
    conversation = (await client.post("/hub/api/conversations", json={"text": "Write the report."}, headers=BROWSER)).json()["id"]
    return conversation, hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]


def test_a_copy_is_taken_when_a_turn_ends_and_only_when_the_files_changed(hub, tmp_path):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            address = f"/hub/api/conversations/{conversation}/files/copies"
            hub.engine.agent_works(conversation)
            await client.get(f"/hub/api/conversations/{conversation}/events")
            await settle(hub)
            assert (await client.get(address)).json() == {"copies": []}  # a folder that holds nothing is not kept
            hub.engine.files = {f"{folder}/report.md": b"# One", f"{folder}/data/t.csv": b"a,b\n", "/workspace/hub/other/x/secret": b"no"}
            await turn(hub, client, conversation)
            first = (await client.get(address)).json()["copies"]
            assert [(c["files"], c["size"]) for c in first] == [(2, 9)] and set(first[0]) == {"id", "at", "files", "size"}
            await turn(hub, client, conversation)
            assert (await client.get(address)).json()["copies"] == first  # the same files: no second copy
            hub.engine.files[f"{folder}/report.md"] = b"# Two"
            await turn(hub, client, conversation)
            assert len((await client.get(address)).json()["copies"]) == 2
            stored = sorted(p.name for p in (tmp_path / "hub" / "keep").rglob("*") if p.is_file())
            assert len(stored) == 4 and all(name.endswith((".tar.gz", ".json")) for name in stored)
            asked = [request for request in hub.engine.calls if request[1] == "/api/file/archive"]
            assert len(asked) == 4  # once at the end of each turn

    run(scenario())


def test_an_emptied_folder_does_not_push_out_what_was_kept_and_a_copy_puts_the_files_back(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            hub.engine.files = {f"{folder}/report.md": b"# Final", f"{folder}/out/chart.png": b"\x89PNG"}
            await turn(hub, client, conversation)
            hub.engine.files = {}  # the agent removed everything
            for _ in range(KEPT + 2):
                await turn(hub, client, conversation)
            copies = (await client.get(f"/hub/api/conversations/{conversation}/files/copies")).json()["copies"]
            assert [c["files"] for c in copies] == [2]
            done = await client.post(f"/hub/api/conversations/{conversation}/files/restore", json={"copy": copies[0]["id"]}, headers=BROWSER)
            assert done.status_code == 200 and done.json() == {"restored": 2}
            assert hub.engine.files == {f"{folder}/report.md": b"# Final", f"{folder}/out/chart.png": b"\x89PNG"}

    run(scenario())


def test_only_the_newest_copies_are_kept(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            for n in range(KEPT + 3):
                hub.engine.files = {f"{folder}/n.txt": str(n).encode()}
                await turn(hub, client, conversation)
            copies = (await client.get(f"/hub/api/conversations/{conversation}/files/copies")).json()["copies"]
            assert len(copies) == KEPT and copies == sorted(copies, key=lambda c: c["id"], reverse=True)
            await client.post(f"/hub/api/conversations/{conversation}/files/restore", json={"copy": copies[-1]["id"]}, headers=BROWSER)
            assert hub.engine.files[f"{folder}/n.txt"] == b"3"  # the oldest still kept

    run(scenario())


def test_copies_are_the_owners_and_restoring_waits_for_the_agent_and_needs_a_real_copy(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            hub.engine.files = {f"{folder}/a.txt": b"x"}
            await turn(hub, client, conversation)
            copy = (await client.get(f"/hub/api/conversations/{conversation}/files/copies")).json()["copies"][0]["id"]
            address = f"/hub/api/conversations/{conversation}/files/restore"
            for bad in ("0000000000000", "../x", "", None, 5, copy + "/../x"):
                assert (await client.post(address, json={"copy": bad}, headers=BROWSER)).status_code == 404
            assert (await client.post(address, json={"copy": copy}, headers={"content-type": "application/json"})).status_code == 403
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "More."}, headers=BROWSER)
            busy = await client.post(address, json={"copy": copy}, headers=BROWSER)
            assert busy.status_code == 409 and "working" in busy.json()["error"]
            uploads = len([1 for _, path, _ in hub.engine.calls if path == "/api/file/upload"])
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get(f"/hub/api/conversations/{conversation}/files/copies")).status_code == 404
            assert (await guest.post(address, json={"copy": copy}, headers=BROWSER)).status_code == 404
        assert len([1 for _, path, _ in hub.engine.calls if path == "/api/file/upload"]) == uploads == 0

    run(scenario())


def test_removing_a_conversation_removes_its_copies_and_a_failed_copy_does_not_break_reading(hub, tmp_path):
    async def scenario():
        async with hub.signed() as client:
            conversation, folder = await begin(hub, client)
            hub.engine.files = {f"{folder}/a.txt": b"x"}
            hub.engine.fail[("GET", "archive")] = 500
            await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": "Go."}, headers=BROWSER)
            hub.engine.agent_works(conversation)
            read = await client.get(f"/hub/api/conversations/{conversation}/events")
            await settle(hub)
            assert read.status_code == 200 and KEY not in read.text
            assert (await client.get(f"/hub/api/conversations/{conversation}/files/copies")).json() == {"copies": []}
            hub.engine.fail.clear()
            await turn(hub, client, conversation)
            assert list((tmp_path / "hub" / "keep").rglob("*.tar.gz"))
            assert (await client.delete(f"/hub/api/conversations/{conversation}", headers=BROWSER)).status_code == 200
            assert not list((tmp_path / "hub" / "keep").rglob("*.tar.gz"))

    run(scenario())


def test_only_plain_files_inside_the_folder_are_read_from_an_archive(tmp_path):
    path = tmp_path / "odd.tar.gz"
    with tarfile.open(path, mode="w:gz") as archive:
        for name, data in (("c1/good.txt", b"ok"), ("c1/sub/also.txt", b"fine"), ("c1/archive_manifest.json", b"{}"), ("c1/../../escape.txt", b"no"),
                           ("/abs.txt", b"no"), ("c1/.git/config", b"no")):
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        link = tarfile.TarInfo("c1/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(link)
        device = tarfile.TarInfo("c1/dev")
        device.type = tarfile.CHRTYPE
        archive.addfile(device)
    assert describe(path)["files"] == 2 and describe(path)["size"] == 6
    assert KeepError("x").args == ("x",)
