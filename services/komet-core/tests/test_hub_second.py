"""KOMET checks a program it wrote a second time: when it does, that it does so once, and that nobody's words are mistaken.

What the engine does is a stand-in here; the hub's part is what is held."""
import asyncio
import base64
import time

import pytest
from test_hub_gateway import BROWSER, PASSWORD
from test_hub_team import TeamHub, begin, handed, quiet, read, run, texts, until

from komet.hub import accounts as accounts_module
from komet.hub import app as app_module
from komet.hub import second, team
from komet.hub.second import ASK, DONE, NOTE, PAPER, UNCERTAIN, Work, look_of, written_by
from komet.hub.settings import SettingsStore
from komet.hub.words import spoken


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)
    monkeypatch.setattr(app_module, "EVERY", 0.005)
    monkeypatch.setattr(team, "APART", 0.005)


class LookHub(TeamHub):
    """The gateway as komet-core mounts it, with the accounts' settings."""

    def __init__(self, tmp_path, engine=None, **options):
        real = app_module.create_hub
        import test_hub_team
        self.settings = SettingsStore(tmp_path / "hub" / "settings.sqlite")
        test_hub_team.create_hub = lambda **given: real(**given, settings=self.settings)
        try:
            super().__init__(tmp_path, engine=engine, **options)
        finally:
            test_hub_team.create_hub = real

    def again(self):
        self.close()
        return LookHub(self.tmp_path, engine=self.engine)

    def looks(self, name):
        """The requests for a second look that reached the engine."""
        return [body for body in self.engine.sent(name) if ASK in (text := body["content"][0]["text"]) or text.startswith(PAPER.split("{")[0])]


@pytest.fixture
def hub(tmp_path):
    made = LookHub(tmp_path)
    yield made
    made.close()


def works(hub, name, *, steps=8, path="{here}/sum.py", error=False, wrote="print(1)"):
    """KOMET writes one file and runs commands until it has taken so many steps."""
    engine, held = hub.engine, hub.engine.conversations[name]
    here = held["start"]["workspace"]["working_dir"]
    step = engine._event("ActionEvent", "agent", thought=[], tool_name="file_editor",
                         action={"command": "create", "path": path.format(here=here), "file_text": wrote})
    held["events"] += [step, engine._event("ObservationEvent", "environment", tool_name="file_editor", action_id=step["id"],
                                           observation={"content": [{"type": "text", "text": "File created"}], "is_error": error})]
    for _ in range(steps - 1):
        engine.runs(name, "python3 sum.py", "1")


async def program(hub, client, text="Write a program that adds.", **how):
    """A turn in which KOMET wrote a program and answered."""
    name = await begin(client, text)
    works(hub, name, **how)
    hub.engine.ends(name, answer="The program is written.")
    return name


async def looked(hub, client, **how):
    name = await program(hub, client, **how)
    await until(lambda: hub.looks(name), "the second look")
    return name


async def none_came(hub, name):
    await quiet(hub, name)
    assert hub.looks(name) == []


def test_a_program_is_checked_once_and_the_first_answer_stands(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await looked(hub, client)
            data = await read(client, name)
            assert data["working"] and data["checking"] and not data["check"]
            assert texts(data, "assistant") == ["The program is written."]
            assert [(item["kind"], item["text"]) for item in data["items"] if item.get("check")] == [("note", NOTE)]
            works(hub, name, steps=12)  # it corrects the program, in more steps than earn a look
            hub.engine.ends(name, answer="I found one mistake and corrected it.")
            await quiet(hub, name)
            data = await read(client, name)
            assert not data["working"] and not data["checking"] and data["check"]
            assert texts(data, "assistant") == ["The program is written.", "I found one mistake and corrected it."]
            assert texts(data, "user") == ["Write a program that adds."], "its own request is never the person's words"
            assert len(hub.looks(name)) == 1, "never a look at a look"
    run(scenario())


def test_nobody_is_told_that_komet_is_done_between_the_answer_and_the_check(hub, monkeypatch):
    """Otherwise `komet exec` leaves at that moment and never shows the check."""
    get = hub.settings.get
    monkeypatch.setattr(hub.settings, "get", lambda account: (time.sleep(0.1), get(account))[1])  # a moment long enough to be seen

    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            works(hub, name)
            await until(lambda: hub.conversations.open_look(name), "the mark")
            await asyncio.sleep(0.05)
            hub.engine.ends(name, answer="The program is written.")
            told = []
            while not hub.looks(name):
                told.append((await read(client, name))["working"])
            told += [(await read(client, name))["working"] for _ in range(5)]
            assert len(told) > 6 and all(told)
    run(scenario())


def test_the_next_message_is_checked_for_itself(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await looked(hub, client)
            hub.engine.ends(name, answer="All is well.")
            await quiet(hub, name)
            for steps, looks in ((8, 2), (7, 2)):
                await client.post(f"/hub/api/conversations/{name}/messages", json={"text": "Now one that subtracts."}, headers=BROWSER)
                works(hub, name, steps=steps)
                hub.engine.ends(name, answer="Done.")
                await until(lambda looks=looks: len(hub.looks(name)) == looks, "the look")
                if steps == 8:
                    hub.engine.ends(name, answer="All is well.")
                await quiet(hub, name)
            assert len(hub.looks(name)) == 2
            assert len({body["message_id"] for body in hub.looks(name)}) == 2
    run(scenario())


@pytest.mark.parametrize("how", [{"steps": 7}, {"path": "{here}/notes.md"}, {"path": "/tmp/try.py"}, {"path": "{here}/../x.py"}, {"error": True},
                                 {"wrote": "from docx import Document\nDocument().save('a.docx')"}])  # the last: a document was made, not a program
def test_small_work_and_work_without_a_program_is_not_checked(hub, how):
    async def scenario():
        async with hub.signed() as client:
            name = await program(hub, client, **how)
            await none_came(hub, name)
            assert not (await read(client, name))["working"]
    run(scenario())


@pytest.mark.parametrize("status", ["error", "stuck", "paused"])
def test_a_turn_that_did_not_end_as_it_should_is_not_checked(hub, status):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            works(hub, name)
            hub.engine.ends(name, status)
            await none_came(hub, name)
    run(scenario())


def test_the_accounts_switch_turns_it_off_and_another_accounts_does_not(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            assert (await client.put("/hub/api/settings", json={"recheck": False}, headers=BROWSER)).status_code == 200
            await none_came(hub, await program(hub, client))
            await looked(hub, guest)
    run(scenario())


def test_what_a_task_sent_is_not_checked_and_ends_the_watch_for_the_turn_before(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            owner = hub.accounts.sign_in("owner@example.org", PASSWORD)[0]
            await hub.hub.state.tell(owner, name, "Write the weekly program.", check=False)  # as `run_task` sends it
            works(hub, name)
            hub.engine.ends(name, answer="Done.")
            await none_came(hub, name)
    run(scenario())


def test_a_message_that_waits_with_the_client_goes_first(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            assert (await client.get(f"/hub/api/conversations/{name}/events?waiting=1")).status_code == 200
            works(hub, name)
            hub.engine.ends(name, answer="Done.")
            await none_came(hub, name)
    run(scenario())


def test_stop_during_the_turn_or_the_look_leaves_it_at_that(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            works(hub, name)
            await client.post(f"/hub/api/conversations/{name}/stop", json={}, headers=BROWSER)
            await none_came(hub, name)
            other = await looked(hub, client)
            await client.post(f"/hub/api/conversations/{other}/stop", json={}, headers=BROWSER)
            await quiet(hub, other)
            data = await read(client, other)
            assert not data["working"] and texts(data, "assistant") == ["The program is written."] and len(hub.looks(other)) == 1
    run(scenario())


def test_no_look_while_a_specialist_works_and_its_steps_count(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            works(hub, name)
            _, _, child = await handed(hub, client, who="coder", task="Write it.", parent=name)
            works(hub, child)
            assert hub.looks(name) == []
            hub.engine.ends(child, answer="Written.")
            await until(lambda: len(hub.engine.sent(name)) == 2, "the report")
            assert hub.looks(name) == [] and hub.looks(child) == []
            hub.engine.ends(name, answer="The coder wrote it.")
            await until(lambda: hub.looks(name), "the look")
            assert hub.looks(child) == []
    run(scenario())


def test_a_restart_during_the_turn_keeps_the_mark_and_one_look_goes(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
        works(hub, name)
        hub.hub.state.following[name].cancel()
        await asyncio.sleep(0.01)
        fresh = hub.again()
        await fresh.hub.state.resume()
        hub.engine.ends(name, answer="Done.")
        await until(lambda: fresh.looks(name), "the look")
        hub.engine.ends(name, answer="All is well.")
        await quiet(fresh, name)
        last = fresh.again()  # and none after another start
        await last.hub.state.resume()
        await quiet(last, name)
        assert len(last.looks(name)) == 1
        last.close()
    run(scenario())


@pytest.mark.parametrize("arrived", [True, False])
def test_a_restart_in_the_middle_of_sending_never_sends_again(hub, arrived):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
        works(hub, name)
        hub.hub.state.following[name].cancel()
        await asyncio.sleep(0.01)
        look = hub.conversations.open_look(name)["id"]
        assert hub.conversations.move_look(name, look, "watch", "sending")
        hub.engine.ends(name, answer="Done.")
        if arrived:
            hub.engine._message(name, {"content": [{"type": "text", "text": ASK}], "message_id": look})
            hub.engine.ends(name, answer="All is well.")
        fresh = hub.again()
        await fresh.hub.state.resume()
        await quiet(fresh, name)
        assert fresh.looks(name) == [] and fresh.conversations.looks(name)[0]["state"] == ("sent" if arrived else "uncertain")
        async with fresh.signed() as client:
            data = await read(client, name)
        assert (UNCERTAIN in texts(data, "note")) is not arrived
        assert len(texts(data, "user")) == 1
        fresh.close()
    run(scenario())


@pytest.mark.parametrize("taken", [True, False])
def test_an_answer_of_the_engine_that_was_lost_is_not_followed_by_a_second_request(hub, taken):
    async def scenario():
        async with hub.signed() as client:
            name = await begin(client)
            works(hub, name)
            hub.engine.taken = taken
            hub.engine.fail[("POST", "events")] = "timeout"
            hub.engine.ends(name, answer="Done.")
            await until(lambda: hub.looks(name), "the request")
            hub.engine.fail.clear()
            if taken:
                await asyncio.sleep(0.02)
                hub.engine.ends(name, answer="All is well.")
            await quiet(hub, name)
            data = await read(client, name)
            assert len(hub.looks(name)) == 1 and UNCERTAIN in texts(data, "note") and texts(data, "user") == ["Find out and write it up."]
    run(scenario())


def test_check_again_is_the_persons_to_ask_when_files_were_made(hub):
    async def scenario():
        async with hub.signed() as client, hub.signed("guest@example.org") as guest:
            def ask(who, name):
                return who.post(f"/hub/api/conversations/{name}/check", json={}, headers=BROWSER)
            name = await program(hub, client, steps=2, path="{here}/notes.md")
            await none_came(hub, name)
            assert (await read(client, name))["check"]
            assert (await ask(guest, name)).status_code == 404 and (await ask(client, name)).status_code == 202
            assert (await ask(client, name)).status_code == 409, "it is at work"
            hub.engine.ends(name, answer="All is well.")
            await quiet(hub, name)
            assert (await ask(client, name)).status_code == 202
            hub.engine.ends(name, answer="Still well.")
            await quiet(hub, name)
            assert len(hub.looks(name)) == 2 and len({body["message_id"] for body in hub.looks(name)}) == 2
            empty = await begin(client, "Hello")
            hub.engine.ends(empty, answer="Hello.")
            await quiet(hub, empty)
            assert not (await read(client, empty))["check"] and (await ask(client, empty)).status_code == 409 and hub.looks(empty) == []
    run(scenario())


def test_the_persons_own_words_are_theirs_even_when_they_are_the_same(hub):
    async def scenario():
        async with hub.signed() as client:
            data = await read(client, await begin(client, ASK))
            assert texts(data, "user") == [ASK] and texts(data, "note") == []
    run(scenario())


def test_a_fork_the_exported_file_and_search_know_it_for_komets_own(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await looked(hub, client)
            hub.engine.ends(name, answer="All is well.")
            await quiet(hub, name)
            items = (await read(client, name))["items"]
            made = (await client.post(f"/hub/api/conversations/{name}/fork", json={}, headers=BROWSER)).json()
            there = (await read(client, made["id"]))["items"]
            assert [(item["kind"], item["text"]) for item in there][:len(items)] == [(item["kind"], item["text"]) for item in items]
            assert any(item.get("check") for item in there) and not any("Take a second look" in item["text"] for item in items + there)
            whole = await client.get(f"/hub/api/conversations/{name}/export")
            assert f"({DONE}.)" in whole.text and "Take a second look" not in whole.text
            events = hub.engine.conversations[name]["events"]
            said = spoken(events, "", None, {row["id"] for row in hub.conversations.looks(name)})
            assert [who for _, who, _, _ in said] == ["you", "komet", "komet"]
            await client.delete(f"/hub/api/conversations/{name}?force=1", headers=BROWSER)
    run(scenario())


def test_what_a_command_line_writes_is_read_without_the_text_it_hands_on():
    assert written_by("cat > a.py <<'EOF'\nif a > b.py: pass\nEOF\npython3 a.py 2>/dev/null >> log.txt") == ["a.py", "log.txt"]
    assert written_by("echo 1 | tee -a run.sh && sed -i 's/a/b/' lib.js") == ["run.sh", "lib.js"]
    assert written_by("grep -n '=>' a.js 2>&1") == [] and written_by("python3 a.py") == []


def test_a_throwaway_script_elsewhere_is_nothing_made():
    def made(command):
        work = Work("/work/c1")
        work.request(False)
        work.saw({"kind": "ActionEvent", "id": "s", "tool_name": "terminal", "action": {"command": command}})
        work.saw({"kind": "ObservationEvent", "action_id": "s", "observation": {"is_error": False}})
        return work.program
    assert made("cat > a.py <<E\n1\nE") and made("cd /work/c1/src && cat > a.py <<E\n1\nE") and made("echo 1 > /work/c1/a.py")
    assert not made("cat > /tmp/a.py <<E\n1\nE") and not made("cd /tmp && cat > a.py <<E\n1\nE") and not made("echo 1 > /work/c10/a.py")


def test_the_one_look_of_a_message_has_one_id():
    assert look_of("a") == look_of("a") != look_of("b") and second.LEAST == 8


FOUND = "essay.docx\n- PROBLEM: Words, without the title page and the list of sources: 750, and 1,500 was asked for: 750 too few."
MAKER = "from docx import Document\nDocument().save('essay.docx')"


@pytest.mark.parametrize("how", [{"path": "{here}/make.py", "wrote": MAKER}, {"path": "make.py", "wrote": MAKER},
                                 {"path": "{here}/essay.md", "wrote": "The sky"}])
def test_a_document_is_measured_and_checked_however_short_the_work_was(hub, how):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.measured = FOUND
            name = await looked(hub, client, text="Write an essay of 1,500 words.", steps=2, **how)
            asked = hub.looks(name)[0]["content"][0]["text"]
            assert asked == PAPER.replace("{found}", FOUND) and ASK not in asked
            words = hub.engine.measures[0]
            assert base64.b64decode(words[words.index("--asked") + 1]).decode() == "Write an essay of 1,500 words." and "--office" not in words
            wrote = next(event for event in hub.engine.conversations[name]["events"] if event.get("source") == "user")
            assert words[words.index("--since") + 1] == wrote["timestamp"]
            data = await read(client, name)
            assert data["checking"] and "PROBLEM" not in str(data["items"])  # the page is told that it checks, not the words
            hub.engine.ends(name, answer="It has 1,512 words now.")
            await quiet(hub, name)
            assert len(hub.looks(name)) == 1
    run(scenario())


def test_a_document_nothing_was_measured_in_is_not_checked_and_nor_is_a_note(hub):
    async def scenario():
        async with hub.signed() as client:
            name = await program(hub, client, steps=2, path="{here}/make.py", wrote=MAKER)  # it made no document after all
            await none_came(hub, name)
            hub.engine.measured = FOUND
            name = await program(hub, client, steps=2, path="{here}/AGENTS.md", wrote="Decided: blue.")
            await none_came(hub, name)
    run(scenario())


def test_a_program_that_comes_with_a_document_is_checked_for_both(hub):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.measured = FOUND
            name = await looked(hub, client)
            assert hub.looks(name)[0]["content"][0]["text"] == ASK + "\n\n" + PAPER.replace("{found}", FOUND)
            assert "--office" in hub.engine.measures[0]  # a program's own notes are no document
    run(scenario())


def test_the_switch_off_measures_nothing(hub):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.measured = FOUND
            await client.put("/hub/api/settings", json={"recheck": False}, headers=BROWSER)
            name = await program(hub, client, steps=2, path="{here}/make.py", wrote=MAKER)
            await none_came(hub, name)
            assert not getattr(hub.engine, "measures", [])
    run(scenario())


CLEAN = "essay.docx\n- Words, without the title page and the list of sources: 1,480, and 1,500 was asked for: met.\n- TO FILL IN by the person: [Name]"


def test_a_document_that_measures_right_is_left_as_it_is_unless_the_person_asks(hub):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.measured = CLEAN
            name = await program(hub, client, steps=2, path="{here}/make.py", wrote=MAKER)
            await none_came(hub, name)
            assert (await client.post(f"/hub/api/conversations/{name}/check", headers=BROWSER)).status_code == 202
            assert hub.looks(name)[0]["content"][0]["text"] == PAPER.replace("{found}", CLEAN)
    run(scenario())


@pytest.mark.parametrize("after, says", [(CLEAN, None), (FOUND, "Measured after the check, and still not right. essay.docx: Words, without")])
def test_what_is_still_wrong_after_the_check_is_told_from_the_measuring_and_once(hub, after, says):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.measured = FOUND
            name = await looked(hub, client, steps=2, path="{here}/make.py", wrote=MAKER)
            hub.engine.measured = after
            hub.engine.ends(name, answer="It meets all requirements.")
            await quiet(hub, name)
            for again in (False, True):
                data = await read(client, name)
                notes = [item["text"] for item in data["items"] if item["kind"] == "note" and not item.get("check")]
                assert not data["working"] and len(notes) == (1 if says else 0) and all(note.startswith(says) for note in notes), again
                assert data["items"][-1]["text"].startswith(says or "It meets all")
            assert len(hub.looks(name)) == 1
    run(scenario())


def test_only_a_few_of_many_faults_are_told_by_name():
    told = second.still_wrong("a.docx\n" + "\n".join(f"- PROBLEM: Fault {n}." for n in range(6)) + "\nMeasure again: x")
    assert told.endswith("a.docx: Fault 3. And 2 more.") and second.still_wrong(CLEAN) == ""
    assert "exists: Smith, J. A book." in second.still_wrong("a.docx\n- NOT SHOWN TO EXIST: no address. Find it, or take it out: Smith, J. A book.")


def test_a_document_it_got_stuck_at_is_taken_up_again_once(hub):
    async def scenario():
        async with hub.signed() as client:
            hub.engine.measured = FOUND
            name = await begin(client, "Write an essay of 1,500 words.")
            works(hub, name, steps=2, path="{here}/make.py", wrote=MAKER)
            hub.engine.ends(name, status="stuck")
            await until(lambda: hub.looks(name), "the check")
            hub.engine.ends(name, status="stuck")
            await quiet(hub, name)
            assert len(hub.looks(name)) == 1 and (await read(client, name))["items"][-1]["text"].startswith("Measured after the check")
    run(scenario())
