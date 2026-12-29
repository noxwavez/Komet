"""Move to project and Take out of the project (komet/hub/moves.py): the same conversation in another folder, or nothing changed."""
import asyncio
import json

import pytest
from test_hub_forks import API, crew, folder, hub, quick, read, talk  # noqa: F401  (fixtures)
from test_hub_gateway import BROWSER, FakeEngine, Hub, run
from test_hub_team import handed
from test_komet_cli import Bench

from komet.hub import moves
from komet.hub.engine import in_folder
from komet.hub.moves import OUT, folder_for


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    monkeypatch.setattr(moves, "APART", 0.001)


async def project(client, name="Garden"):
    return (await client.post("/hub/api/projects", json={"name": name}, headers=BROWSER)).json()["id"]


async def move(client, one, where):
    return await client.post(f"{API}/{one}/move", json={"project": where}, headers=BROWSER)


def sent(hub, one):  # noqa: F811
    return [body["content"][0]["text"] for method, path, body in hub.engine.calls if method == "POST" and path == f"/api/conversations/{one}/events"]


async def say(client, one, text="Go on"):
    assert (await client.post(f"{API}/{one}/messages", json={"text": text}, headers=BROWSER)).status_code == 202


def test_into_a_project_the_same_conversation_goes_on_with_a_copy_of_its_files_and_nothing_is_written_over(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client, "Plan the beds"), await project(client)
            old = folder(hub, one)
            theirs = old.rsplit("/", 1)[0] + f"/project-{garden}"
            hub.engine.files = {old + "/c.py": b"print(1)", theirs + "/c.py": b"the project's"}
            await client.put(f"{API}/{one}", json={"pinned": True}, headers=BROWSER)
            before = await read(client, one)
            began = json.loads(json.dumps(hub.engine.conversations[one]["start"]))
            answer = await move(client, one, garden)
            assert answer.status_code == 200 and answer.json() == {"id": one, "project": garden, "files": "Plan the beds"}, answer.text
            after = await read(client, one)
            assert after["project"] == garden
            assert [(item["kind"], item.get("event")) for item in after["items"]] == [(item["kind"], item.get("event")) for item in before["items"]]
            assert folder(hub, one) == theirs and set(hub.engine.conversations) == {one}
            now = hub.engine.conversations[one]["start"]
            assert now["agent"] == in_folder(began["agent"], theirs) and now["hook_config"] == began["hook_config"]  # its tools, the key and the guard
            assert hub.engine.files == {theirs + "/c.py": b"the project's", theirs + "/Plan the beds/c.py": b"print(1)"}
            assert hub.engine.removed == [old]
            row = next(row for row in (await client.get(API)).json()["conversations"] if row["id"] == one)
            assert row["project"] == garden and row["pinned"] is True
            await say(client, one)
            await say(client, one, "And on")
            first, second = sent(hub, one)[-2:]
            assert first.startswith("Go on\n\n[KOMET: ") and '"Plan the beds"' in first and second == "And on"  # told once
            page = (await read(client, one))["items"]
            assert [item["text"] for item in page if item["kind"] == "user"][-2:] == ["Go on", "And on"]  # KOMET's words are not the person's
            assert "KOMET was told that it works in the project's folder now." in [item["text"] for item in page if item["kind"] == "note"]
    run(scenario())


def test_out_of_a_project_it_gets_a_folder_of_its_own_and_the_projects_files_stay(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            garden = await project(client)
            one = await talk(hub, client, project=garden)
            theirs = folder(hub, one)
            hub.engine.files = {theirs + "/c.py": b"print(1)"}
            answer = await move(client, one, None)
            assert answer.status_code == 200 and answer.json()["files"] is None
            assert folder(hub, one).endswith("/" + one) and hub.engine.files == {theirs + "/c.py": b"print(1)"}
            assert not getattr(hub.engine, "removed", [])  # a project's folder is nobody's to remove
            assert (await read(client, one))["project"] is None
            await say(client, one)
            assert sent(hub, one)[-1] == f"Go on\n\n{OUT}"
            assert (await read(client, one))["items"][-1]["text"] == "Go on"
    run(scenario())


def test_from_one_project_to_another_no_file_goes_along(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            garden, house = await project(client), await project(client, "House")
            one = await talk(hub, client, project=garden)
            hub.engine.files = {folder(hub, one) + "/c.py": b"1"}
            kept = dict(hub.engine.files)
            assert (await move(client, one, house)).json() == {"id": one, "project": house, "files": None}
            assert folder(hub, one).endswith("/project-" + house) and hub.engine.files == kept and not getattr(hub.engine, "removed", [])
    run(scenario())


def test_what_cannot_be_moved_is_refused_and_stays(hub):  # noqa: F811
    async def scenario():
        async with hub.signed("guest@example.org") as guest, hub.signed() as client:
            theirs = await project(guest)
            one, garden = await talk(hub, client), await project(client)
            assert (await move(client, one, theirs)).status_code == 404  # another account's project
            assert (await move(guest, one, theirs)).status_code == 404  # another account's conversation
            assert (await move(client, one, None)).status_code == 409  # it is in none
            for body in ({}, {"project": 7}, {"project": [garden]}):
                assert (await client.post(f"{API}/{one}/move", json=body, headers=BROWSER)).status_code == 400
            elsewhere = {"content-type": "application/json", "origin": "https://example.org"}
            assert (await client.post(f"{API}/{one}/move", json={"project": garden}, headers=elsewhere)).status_code == 403
            hub.engine.conversations[one]["status"] = "running"
            calls = len(hub.engine.calls)
            answer = await move(client, one, garden)
            assert answer.status_code == 409 and "working" in answer.json()["error"]
            assert not [call for call in hub.engine.calls[calls:] if call[0] != "GET"]
            hub.engine.conversations[one]["status"] = "idle"
            assert (await move(client, one, garden)).status_code == 200 and (await move(client, one, garden)).status_code == 409  # there already
    run(scenario())


def test_a_conversation_is_not_moved_while_a_specialist_works_in_it(crew):  # noqa: F811
    async def scenario():
        async with crew.signed() as client:
            garden = await project(client)
            parent, _, _ = await handed(crew, client)
            assert (await move(client, parent, garden)).status_code == 409 and crew.conversations.move(parent) is None
    run(scenario())


class Breaks(FakeEngine):
    """The engine with one step of a move going wrong, once: ("before" the engine did it or "after", method, end of the path, which time)."""
    breaks = None

    def __call__(self, request):
        import httpx
        when, method, end, nth = self.breaks or (None, "", "", 0)
        if when and request.method == method and request.url.path.endswith(end):
            self.breaks = (when, method, end, nth - 1) if nth > 1 else None
            if nth == 1:
                if when == "after":
                    super().__call__(request)
                raise httpx.ReadTimeout("slow", request=request)
        return super().__call__(request)


def everything(engine):
    return json.dumps({one: [held["events"], held["start"]] for one, held in sorted(engine.conversations.items())}, sort_keys=True), dict(engine.files)


STEPS = [("move", "--ready"), ("move", "--place"), ("before", "POST", "/fork", 1), ("after", "POST", "/fork", 1), ("before", "DELETE", "{one}", 1),
         ("after", "DELETE", "{one}", 1), ("before", "POST", "/api/conversations", 1), ("after", "POST", "/api/conversations", 1)]


@pytest.mark.parametrize("step", STEPS, ids=lambda step: "-".join(str(part) for part in step))
@pytest.mark.parametrize("out", [False, True])
def test_whichever_step_fails_the_conversation_is_where_it_was_with_its_files(tmp_path, monkeypatch, step, out):
    monkeypatch.setattr("test_hub_gateway.FakeEngine", Breaks)
    hub = Hub(tmp_path)  # noqa: F811

    async def scenario():
        async with hub.signed() as client:
            garden = await project(client)
            one = await talk(hub, client, **({"project": garden} if out else {}))
            hub.engine.files = {folder(hub, one) + "/c.py": b"print(1)"}
            before = everything(hub.engine)
            if step[0] == "move":
                hub.engine.move_fails = (step[1],)
            else:
                hub.engine.breaks = (step[0], step[1], step[2].format(one=one), step[3])
            answer = await move(client, one, None if out else garden)
            assert answer.status_code == 502 and "where it was" in answer.json()["error"], answer.text
            assert everything(hub.engine) == before and hub.conversations.move(one) is None
            assert not getattr(hub.engine, "removed", []) and (await read(client, one))["project"] == (garden if out else None)
            hub.engine.move_fails = ()
            await say(client, one)
            assert sent(hub, one)[-1] == "Go on"  # nothing to tell: nothing was moved
    run(scenario())


def test_a_project_deleted_meanwhile_brings_the_conversation_back(hub, monkeypatch):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client), await project(client)
            hub.engine.files = {folder(hub, one) + "/c.py": b"print(1)"}
            before, moved = everything(hub.engine), hub.conversations.moved

            def gone(conversation, account, goes):
                hub.conversations.remove_project(account, goes)
                return moved(conversation, account, goes)
            monkeypatch.setattr(hub.conversations, "moved", gone)
            assert (await move(client, one, garden)).status_code == 502
            assert everything(hub.engine) == before and (await read(client, one))["project"] is None
    run(scenario())


@pytest.mark.parametrize("stage", ["ready", "placing", "started", "moved"])
def test_a_move_that_komet_core_was_stopped_in_is_finished_or_put_back_when_it_starts(hub, monkeypatch, stage):  # noqa: F811
    class Stopped(BaseException):
        pass

    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client), await project(client)
            hub.engine.files = {folder(hub, one) + "/c.py": b"print(1)"}
            old, before = folder(hub, one), everything(hub.engine)
            engine, store = hub.engine_client, hub.conversations
            account = store.whose(one)["account"]
            kept = hub.engine.conversations[one]["start"]["hook_config"]
            arrived = []

            async def there(conversation, row):
                arrived.append((conversation, row["goes"]))
            mover = moves.Mover(store, engine, arrived=there, emptied=lambda path: engine.remove_folder("/workspace/hub", path), hooks=lambda _: kept,
                                agent=lambda theirs: theirs,
                                folder_at=lambda a, c, p: f"/workspace/hub/{a}/project-{p}" if p else f"/workspace/hub/{a}/{c}")

            async def nothing(*_):
                raise Stopped
            with monkeypatch.context() as patch:  # it stops in the middle: nothing after that point is done, not even putting back
                patch.setattr(mover, "_back", nothing)
                if stage == "ready":
                    patch.setattr(store, "move_stage", lambda *_: (_ for _ in ()).throw(Stopped()))
                elif stage == "placing":
                    patch.setattr(engine, "start", nothing)
                elif stage == "started":
                    patch.setattr(store, "moved", lambda *_: (_ for _ in ()).throw(Stopped()))
                else:
                    patch.setattr(mover, "_finish", nothing)
                with pytest.raises(Stopped):
                    await mover.move(account, one, "Make a file", None, garden)
            assert store.half_moves() == [one]
            await mover.take_up(one)
            assert store.half_moves() == [] and set(hub.engine.conversations) == {one}
            assert arrived == ([(one, garden)] if stage == "moved" else [])
            if stage == "moved":
                assert store.whose(one)["project"] == garden and hub.engine.removed == [old] and store.move(one)["stage"] == "tell"
            else:
                now = everything(hub.engine)
                assert now[1] == before[1]
                assert [e["id"] for e in hub.engine.conversations[one]["events"]] == [e["id"] for e in json.loads(before[0])[one][0]]
                assert folder(hub, one) == old and store.whose(one)["project"] is None and store.move(one) is None
    run(scenario())


@pytest.mark.parametrize("step", [("before", "POST", "/api/conversations", 1), ("before", "GET", "/events/search", 3)])
def test_an_engine_that_stops_in_the_middle_gets_the_conversation_back_when_it_answers_again(tmp_path, monkeypatch, step):
    """No new start of komet-core is needed, and until then nothing is done in a conversation the engine does not have."""
    class Away(FakeEngine):
        breaks, away = None, False

        def __call__(self, request):
            import httpx
            if self.breaks and request.method == self.breaks[1] and request.url.path.endswith(self.breaks[2]):
                self.breaks = (*self.breaks[:3], self.breaks[3] - 1)
                self.away = self.away or self.breaks[3] == 0
            if self.away:
                raise httpx.ConnectError("down", request=request)
            return super().__call__(request)
    monkeypatch.setattr("test_hub_gateway.FakeEngine", Away)
    hub = Hub(tmp_path)  # noqa: F811

    async def scenario():
        async with hub.signed() as client:
            garden, one = await project(client), await talk(hub, client)
            hub.engine.files = {folder(hub, one) + "/c.py": b"print(1)"}
            before = everything(hub.engine)
            hub.engine.breaks = step
            answer = await move(client, one, garden)
            assert answer.status_code == 502 and "as soon as the engine answers" in answer.json()["error"], answer.text
            for asked in (client.get(f"{API}/{one}/events"), client.delete(f"{API}/{one}", headers=BROWSER), move(client, one, garden),
                          client.post(f"{API}/{one}/messages", json={"text": "Go on"}, headers=BROWSER)):
                refused = await asked
                assert refused.status_code == 503 and "putting it back" in refused.json()["error"], refused.text
            hub.engine.breaks, hub.engine.away = None, False
            for _ in range(400):
                if hub.conversations.move(one) is None:
                    break
                await asyncio.sleep(0.01)
            assert everything(hub.engine) == before and (await read(client, one))["project"] is None
            assert (await move(client, one, garden)).status_code == 200
    run(scenario())


def test_the_time_of_every_stage_is_kept_and_an_older_store_gets_the_column(tmp_path):
    import sqlite3
    import time

    from komet.hub.store import ConversationStore
    path = tmp_path / "hub.sqlite"
    with sqlite3.connect(path) as old:
        old.execute("CREATE TABLE moves (conversation TEXT PRIMARY KEY, account TEXT NOT NULL, was TEXT, goes TEXT, stage TEXT NOT NULL, "
                    "files TEXT NOT NULL DEFAULT '')")
        old.execute("INSERT INTO moves VALUES ('a', 'me', NULL, 'p', 'tell', 'Beds')")
    store = ConversationStore(path)

    def at(one):
        with sqlite3.connect(path) as seen:
            return seen.execute("SELECT at, stage, files FROM moves WHERE conversation=?", (one,)).fetchone()
    assert at("a") == (0, "tell", "Beds")
    store.move_news_too("a", "b")
    assert at("b") == (0, "tell", "Beds")
    began = time.time()
    store.move_begins("c", "me", None, "p")
    first = at("c")[0]
    store.move_stage("c", "placing", "Beds")
    assert began <= first < at("c")[0] <= time.time() and at("c")[1:] == ("placing", "Beds")


def test_what_is_asked_of_a_conversation_while_it_moves_waits_and_finds_it_in_its_new_place(hub, monkeypatch):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client), await project(client)
            under, go, delete = asyncio.Event(), asyncio.Event(), hub.engine_client.delete

            async def slow(which):
                await delete(which)
                if which == one:
                    under.set()
                    await go.wait()
            monkeypatch.setattr(hub.engine_client, "delete", slow)
            going = asyncio.create_task(move(client, one, garden))
            await under.wait()  # the engine does not have it at this moment
            asked = [asyncio.create_task(read(client, one)), asyncio.create_task(client.post(
                f"{API}/{one}/files?name=late.txt", content=b"late", headers={**BROWSER, "content-type": "application/octet-stream"}))]
            await asyncio.sleep(0.02)
            assert not any(task.done() for task in asked)
            go.set()
            assert (await going).status_code == 200 and (await asked[0])["project"] == garden and (await asked[1]).status_code == 201
            assert hub.engine.files == {folder(hub, one) + "/late.txt": b"late"} and folder(hub, one).endswith(garden)
    run(scenario())


def test_a_file_put_in_before_the_move_is_named_where_it_is_now(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client, "Beds"), await project(client)
            await client.post(f"{API}/{one}/files?name=plan.txt", content=b"x", headers={**BROWSER, "content-type": "application/octet-stream"})
            assert (await move(client, one, garden)).status_code == 200
            await say(client, one)
            assert "[Files added to your folder: Beds/plan.txt]" in sent(hub, one)[-1]
    run(scenario())


def test_a_note_remembered_before_the_move_is_not_remembered_again(tmp_path):
    hub = Hub(tmp_path, memory=True)  # noqa: F811

    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client), await project(client)
            hub.engine.agent_remembers(one, 'remember "Likes tulips"')
            await read(client, one)
            account = hub.conversations.whose(one)["account"]
            before = hub.memory.notes(account)
            assert (await move(client, one, garden)).status_code == 200
            await read(client, one)
            assert len(before) == 1 and hub.memory.notes(account) == before
    run(scenario())


def test_a_tasks_message_is_still_known_as_the_tasks_when_komet_was_told_something_with_it():
    from komet.hub.app import _Events
    from komet.hub.view import view
    said = {"id": "e1", "kind": "MessageEvent", "source": "user", "llm_message": {"content": [{"type": "text", "text": f"Water them\n\n{OUT}"}]}}
    items = view(said)
    assert [item["kind"] for item in items] == ["note", "user"] and _Events._wrote(items)["text"] == "Water them" and _Events._wrote(items[:1]) is None


def test_a_fork_made_before_komet_was_told_of_the_move_is_told_too(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            one, garden = await talk(hub, client), await project(client)
            await move(client, one, garden)
            two = (await client.post(f"{API}/{one}/fork", json={}, headers=BROWSER)).json()["id"]
            for each in (one, two):
                await say(client, each)
                assert "was moved into a project" in sent(hub, each)[-1]
    run(scenario())


def test_what_a_conversation_began_without_stays_taken_and_a_projects_rules_are_told_where_it_goes(hub):  # noqa: F811
    async def scenario():
        async with hub.signed() as client:
            quiet, garden = await project(client, "Quiet"), await project(client)
            for one, settings in ((quiet, {"internet": False, "goal": "Answer in French."}), (garden, {"goal": "Grow beans."})):
                assert (await client.put(f"/hub/api/projects/{one}", json={"settings": settings}, headers=BROWSER)).status_code == 200
            one = await talk(hub, client, project=quiet)
            for where, words in ((garden, "Grow beans."), (None, None), (quiet, "Answer in French.")):
                assert (await move(client, one, where)).status_code == 200
                assert "--without internet" in json.dumps(hub.engine.conversations[one]["start"]["hook_config"]), where
                assert "internet" in hub.conversations.given(one)["without"]
                await say(client, one)
                told = sent(hub, one)[-1]
                assert (words in told and "moved into this project" in told) if words else told == f"Go on\n\n{OUT}"
                hub.engine.agent_works(one)
            await client.put(f"/hub/api/projects/{garden}", json={"settings": {"archived": True}}, headers=BROWSER)
            answer = await move(client, one, garden)
            assert answer.status_code == 409 and "archived" in answer.json()["error"]
    run(scenario())


@pytest.mark.parametrize("title, name", [("Plan the beds", "Plan the beds"), ("../../etc/passwd", "etc passwd"),
                                         ("Tom's & Ann's $HOME `x`", "Toms and Anns HOME x"),
                                         ("...", "Conversation"), ("-rf", "rf"), ("x" * 200, "x" * 60), ("Budget (2026)", "Budget (2026)")])
def test_the_folder_in_the_project_is_named_after_the_conversation_and_is_one_plain_name(title, name):
    assert folder_for(title, "0123abcd-0000-4000-8000-000000000000") == name


def test_komet_moves_a_conversation_into_a_project_and_out_again_and_both_must_be_named(tmp_path):
    bench = Bench(tmp_path)
    bench.login()
    bench.run("exec", "count the files")
    bench.run("projects", "new", "Garden")
    for wrong in (("move",), ("move", "last"), ("move", "last", "Nowhere"), ("move", "nothing-like-it", "Garden")):
        assert bench.run("session", *wrong)[0] == 2, wrong
    code, out, _ = bench.run("session", "move", "last", "garden")
    assert code == 0 and "into Garden." in out
    assert bench.run("session", "move", "last", "Garden")[0] == 1  # it is there already
    code, out, _ = bench.run("session", "move", "last", "none", "--json")
    assert code == 0 and json.loads(out)["project"] is None
