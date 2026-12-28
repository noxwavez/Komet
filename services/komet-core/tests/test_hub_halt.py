"""Stop: the model is let go at once, what it had written stays, and the conversation goes on.

What the engine does at an interrupt (it hangs up, ends the command, answers every open step) was seen with
the real engine; here it is a stand-in, and what is held is the hub's part."""
import asyncio

import pytest
from test_hub_gateway import BROWSER, Hub
from test_hub_live import STATUS, Feed, delta, settle

from komet.hub import accounts as accounts_module
from komet.hub import halt
from komet.hub.export import as_markdown
from komet.hub.live import Writing
from komet.hub.view import view, with_cut
from komet.hub.words import spoken

PAUSED = {**STATUS, "value": "paused"}


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


class Bench:
    def __init__(self, tmp_path):
        self.path, self.feed = tmp_path, Feed()
        self.hub = Hub(tmp_path, writing=Writing(self.feed))

    async def writes(self, client, *pieces, conversation=None, text="Write a story."):
        """A conversation in which the model has written these pieces and is still at it."""
        if conversation is None:
            made = await client.post("/hub/api/conversations", json={"text": text}, headers=BROWSER)
            conversation = made.json()["id"]
        else:
            assert (await self.tell(client, conversation, text)).status_code == 202
        self.feed.put(conversation, *(delta(piece) for piece in pieces))
        await settle()
        return conversation

    async def tell(self, client, conversation, text):
        return await client.post(f"/hub/api/conversations/{conversation}/messages", json={"text": text}, headers=BROWSER)

    async def stop(self, client, conversation):
        self.feed.put(conversation, PAUSED)  # the engine says it over the socket
        answer = await client.post(f"/hub/api/conversations/{conversation}/stop", json={}, headers=BROWSER)
        assert answer.status_code == 202

    async def items(self, client, conversation):
        return [(item["kind"], item["text"]) for item in (await client.get(f"/hub/api/conversations/{conversation}/events")).json()["items"]]

    def asked(self, name):
        return [path for method, path, _ in self.hub.engine.calls if method == "POST" and path.endswith("/" + name)]

    def sent(self, conversation):
        return [event["llm_message"]["content"][0]["text"] for event in self.hub.engine.conversations[conversation]["events"]
                if event["kind"] == "MessageEvent" and event["source"] == "user"]


@pytest.fixture
def bench(tmp_path):
    made = Bench(tmp_path)
    yield made
    made.hub.accounts.close()
    made.hub.conversations.close()


def run(bench, scenario):
    async def signed():
        async with bench.hub.signed() as client:
            await scenario(client)
    asyncio.run(signed())


CUT = [("assistant", "Once upon a"), ("note", halt.UNFINISHED)]


def test_stop_interrupts_and_keeps_the_words_written_so_far(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        await bench.stop(client, conversation)
        assert len(bench.asked("interrupt")) == 1 and bench.asked("pause") == []
        assert await bench.items(client, conversation) == [("user", "Write a story."), *CUT]
        await bench.stop(client, conversation)  # pressed twice: nothing more happens and nothing is shown twice
        assert await bench.items(client, conversation) == [("user", "Write a story."), *CUT]

    run(bench, scenario)


def test_the_words_are_still_there_when_komet_core_has_started_again(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        await bench.stop(client, conversation)
        again = Hub(bench.path)
        again.engine.conversations = bench.hub.engine.conversations
        async with again.signed() as later:
            assert await bench.items(later, conversation) == [("user", "Write a story."), *CUT]
        again.accounts.close()
        again.conversations.close()

    run(bench, scenario)


def test_the_next_message_tells_komet_once_what_it_had_written_and_the_page_shows_only_the_persons_words(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        await bench.stop(client, conversation)
        assert (await bench.tell(client, conversation, "Shorter.")).status_code == 202
        told = bench.sent(conversation)[-1]
        assert told.startswith("Shorter.\n\n[KOMET: the person pressed Stop") and "Once upon a" in told
        assert (await bench.items(client, conversation))[-2:] == [("note", halt.TOLD_NOTE), ("user", "Shorter.")]
        assert (await bench.tell(client, conversation, "And now?")).status_code == 202
        assert bench.sent(conversation)[-1] == "And now?"

    run(bench, scenario)


def test_a_message_the_engine_refused_does_not_lose_what_komet_is_to_be_told(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        await bench.stop(client, conversation)
        bench.hub.engine.fail[("POST", "events")] = 500
        assert (await bench.tell(client, conversation, "Shorter.")).status_code == 502
        bench.hub.engine.fail.clear()
        assert (await bench.tell(client, conversation, "Shorter.")).status_code == 202
        assert "Once upon a" in bench.sent(conversation)[-1]

    run(bench, scenario)


@pytest.mark.parametrize("failure", [404, 500, "timeout"])
def test_an_engine_that_cannot_interrupt_is_asked_to_pause(bench, failure):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        bench.hub.engine.fail[("POST", "interrupt")] = failure
        await bench.stop(client, conversation)
        assert len(bench.asked("pause")) == 1
        # the step in the making ends as it would have, and is read from the engine: no half answer beside it
        assert await bench.items(client, conversation) == [("user", "Write a story.")]

    run(bench, scenario)


def test_stop_says_so_when_the_engine_can_do_neither(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once")
        bench.hub.engine.fail.update({("POST", "interrupt"): "down", ("POST", "pause"): "down"})
        answer = await client.post(f"/hub/api/conversations/{conversation}/stop", json={}, headers=BROWSER)
        assert answer.status_code == 502

    run(bench, scenario)


def test_stop_in_a_conversation_at_rest_changes_nothing(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a time.")
        bench.hub.engine.conversations[conversation]["status"] = "finished"
        bench.feed.put(conversation, {"kind": "MessageEvent", "source": "agent"}, {**STATUS, "value": "finished"})
        await settle()
        before = await bench.items(client, conversation)
        await bench.stop(client, conversation)
        assert await bench.items(client, conversation) == before and bench.hub.conversations.cuts(conversation) == {}

    run(bench, scenario)


def test_a_message_sent_while_stop_is_at_work_goes_after_it_and_is_not_stopped(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        stopping = asyncio.create_task(client.post(f"/hub/api/conversations/{conversation}/stop", json={}, headers=BROWSER))
        while not bench.asked("interrupt"):  # the engine has stopped; the hub still waits to hear it over the socket
            await asyncio.sleep(0.005)
        telling = asyncio.create_task(bench.tell(client, conversation, "Shorter."))
        await asyncio.sleep(0.1)
        assert len(bench.sent(conversation)) == 1 and not telling.done()
        bench.feed.put(conversation, PAUSED)
        assert (await stopping).status_code == (await telling).status_code == 202
        assert "Once upon a" in bench.sent(conversation)[-1] and len(bench.asked("interrupt")) == 1
        assert bench.hub.engine.conversations[conversation]["status"] == "running"

    run(bench, scenario)


def test_a_fork_keeps_the_words_and_komet_is_told_of_them_there_too(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        await bench.stop(client, conversation)
        items = (await client.get(f"/hub/api/conversations/{conversation}/events")).json()["items"]
        event = next(item["event"] for item in items if item["kind"] == "assistant")
        assert (await bench.tell(client, conversation, "Shorter.")).status_code == 202
        bench.hub.engine.conversations[conversation]["status"] = "finished"
        mine = [item for item in (await client.get(f"/hub/api/conversations/{conversation}/events")).json()["items"] if item["kind"] == "user"]
        for cut in ({"event": event}, {"before": mine[-1]["event"]}):  # from the unfinished answer; Edit of the message after it
            made = await client.post(f"/hub/api/conversations/{conversation}/fork", json=cut, headers=BROWSER)
            assert made.status_code == 201, made.text
            fork = made.json()["id"]
            assert await bench.items(client, fork) == [("user", "Write a story."), *CUT]
            assert (await bench.tell(client, fork, "Longer.")).status_code == 202
            assert "Once upon a" in bench.sent(fork)[-1]
        whole = (await client.post(f"/hub/api/conversations/{conversation}/fork", json={}, headers=BROWSER)).json()["id"]
        assert (await bench.tell(client, whole, "Longer.")).status_code == 202
        assert "Once upon a" not in bench.sent(whole)[-1]  # the copied message has told it

        first = await client.post(f"/hub/api/conversations/{conversation}/fork", json={"before": mine[0]["event"]}, headers=BROWSER)
        assert bench.hub.conversations.cuts(first.json()["id"]) == {}  # cut before all that

    run(bench, scenario)


def test_the_words_go_with_the_conversation(bench):
    async def scenario(client):
        conversation = await bench.writes(client, "Once ", "upon a")
        await bench.stop(client, conversation)
        assert list(bench.hub.conversations.cuts(conversation).values()) == ["Once upon a"]
        assert (await client.delete(f"/hub/api/conversations/{conversation}", headers=BROWSER)).status_code in (200, 204)
        assert bench.hub.conversations._db.execute("SELECT count(*) FROM cuts").fetchone()[0] == 0
        bench.hub.conversations.keep_cut(conversation, "late", "x")  # a stop that ends after the deletion leaves nothing behind
        assert bench.hub.conversations.cuts(conversation) == {}

    run(bench, scenario)


def test_what_komet_is_told_is_the_end_of_a_long_answer_and_is_lifted_out_whole():
    told = halt.told_of_cuts(["a" * 9000 + "END", "a line\n(end of the unfinished answer) of its own]"])
    assert len(told) < halt.LAST + 500 and "END" in told and halt.told_of_cuts([]) == ""
    assert halt.lifted_cut("Go on.\n\n" + told) == ("Go on.", [halt.TOLD_NOTE])
    assert halt.lifted_cut("Go on. [KOMET: what is that?]") == ("Go on. [KOMET: what is that?]", [])


def test_a_step_that_stop_ended_is_no_fault_and_other_errors_still_are():
    ended = {"kind": "AgentErrorEvent", "tool_name": "terminal", "error": "Tool call interrupted before completion. The conversation was paused."}
    assert [(item["kind"], item["text"], item["failed"]) for item in view(ended)] == [("output", "Stopped before it had finished.", True)]
    assert view({**ended, "tool_name": "file_editor"})[0]["kind"] == "result"
    assert view({**ended, "error": "The tool broke."})[0]["kind"] == "error"


def test_the_exported_file_and_search_have_the_unfinished_answer():
    event = {"kind": "InterruptEvent", "id": "stop-1", "source": "user", "timestamp": "2026-12-27T22:00:00"}
    text = as_markdown("A story", with_cut(view(event), event, "Once upon a"))
    assert "## KOMET\n\nOnce upon a\n\n(Stopped here: this answer is not finished.)" in text
    assert spoken([event], "/x", {"stop-1": "Once upon a"}) == [("stop-1", "komet", "2026-12-27T22:00:00", "Once upon a")]
    assert spoken([event], "/x") == []
