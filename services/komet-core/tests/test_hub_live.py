"""The words of an answer as they are written: held for the page while KOMET works, never kept, never the record."""
import asyncio
import contextlib
import json

import pytest
from test_hub_gateway import BROWSER, KEY, Hub

from komet.hub import accounts as accounts_module
from komet.hub.agent import agent_spec
from komet.hub.engine import Engine, EngineError
from komet.hub.live import MAX_FOLLOWED, MAX_TEXT, Writing

ID = "11111111-2222-4333-8444-555555555555"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


def delta(text=None, thinking=None):
    return {"kind": "StreamingDeltaEvent", "source": "agent", "content": text, "reasoning_content": thinking}


STATUS = {"kind": "ConversationStateUpdateEvent", "key": "execution_status"}


class Feed:
    """Stands in for Engine.listen: gives the events put into it, in order, and ends when told to."""

    def __init__(self, fail=None):
        self.queues, self.fail, self.opened = {}, fail, []

    def put(self, conversation, *events):
        for event in events:
            self.queues.setdefault(conversation, asyncio.Queue()).put_nowait(event)

    async def __call__(self, conversation):
        self.opened.append(conversation)
        if self.fail:
            raise self.fail
        queue = self.queues.setdefault(conversation, asyncio.Queue())
        while True:
            event = await queue.get()
            if event is None:
                return
            yield event


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


def test_pieces_add_up_until_the_engine_has_the_step_and_are_dropped_then():
    async def scenario():
        feed = Feed()
        writing = Writing(feed)
        assert writing.now(ID) is None and writing.follow(ID) is True and writing.follow(ID) is False  # listened to once
        feed.put(ID, delta(thinking="Let me "), delta(thinking="see."), delta("Done"), delta(". The "), delta("file is there."))
        await settle()
        assert writing.now(ID) == {"text": "Done. The file is there.", "thinking": "Let me see."}
        feed.put(ID, {"kind": "MessageEvent", "source": "user"})  # the person's own message is not the model's step
        await settle()
        assert writing.now(ID)["text"] == "Done. The file is there."
        feed.put(ID, {"kind": "ActionEvent", "source": "agent"})  # the engine holds the step now: read from there
        await settle()
        assert writing.now(ID) is None
        feed.put(ID, delta("All "), delta("eight passed."))
        await settle()
        assert writing.now(ID) == {"text": "All eight passed.", "thinking": ""}
        feed.put(ID, {"kind": "MessageEvent", "source": "agent"}, {**STATUS, "value": "finished"})
        await settle()
        assert writing.now(ID) is None and feed.opened == [ID]
        assert writing.follow(ID) is True  # the next turn is listened to again
        await writing.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("piece", [None, 7, ["x"], {"text": "x"}, ""])
def test_a_piece_that_is_not_text_adds_nothing(piece):
    async def scenario():
        feed = Feed()
        writing = Writing(feed)
        writing.follow(ID)
        feed.put(ID, delta(piece, piece), {"kind": "Other"}, {"no": "kind"})
        await settle()
        assert writing.now(ID) is None
        await writing.close()

    asyncio.run(scenario())


def test_what_is_held_is_bounded_and_so_is_the_number_listened_to():
    async def scenario():
        feed = Feed()
        writing = Writing(feed)
        writing.follow(ID)
        feed.put(ID, delta("x" * (MAX_TEXT - 10)), delta("y" * 100), delta("z"))
        await settle()
        assert len(writing.now(ID)["text"]) == MAX_TEXT
        others = [f"{n:08d}-2222-4333-8444-555555555555" for n in range(MAX_FOLLOWED)]
        assert [writing.follow(other) for other in others] == [True] * (MAX_FOLLOWED - 1) + [False]
        await writing.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("fail", [EngineError("The agent engine's event socket is not reachable.")])
def test_a_socket_that_cannot_be_opened_shows_nothing_early_and_breaks_nothing(fail):
    async def scenario():
        writing = Writing(Feed(fail=fail))
        assert writing.follow(ID) is True
        await settle()
        assert writing.now(ID) is None and writing.follow(ID) is True  # tried again with the next turn
        await writing.close()

    asyncio.run(scenario())


def test_a_socket_that_says_nothing_for_too_long_is_let_go():
    async def scenario():
        feed = Feed()
        writing = Writing(feed, quiet=0.05)
        writing.follow(ID)
        feed.put(ID, delta("Half an ans"))
        await asyncio.sleep(0.2)
        assert writing.now(ID) is None
        await writing.close()

    asyncio.run(scenario())


def test_the_model_is_asked_to_send_its_words_only_when_the_hub_listens():
    quiet = agent_spec(model="komet-gemma-128k", model_url="http://komet-ollama:11434/v1", context=262144)
    live = agent_spec(model="komet-gemma-128k", model_url="http://komet-ollama:11434/v1", context=262144, stream=True)
    assert "stream" not in quiet["llm"] and live["llm"]["stream"] is True
    assert "stream" not in live["condenser"]["llm"]  # the summariser's text is never shown as it is written
    assert {**live["llm"], "stream": None} == {**quiet["llm"], "stream": None} and live["persona"] == quiet["persona"]


class Socket:
    """Stands in for the socket library's connection: an async context manager that gives the frames it was made with."""

    def __init__(self, frames, seen):
        self.frames, self.seen = frames, seen

    def __call__(self, url, **options):
        self.seen.append((url, options))
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self._frames()

    async def _frames(self):
        for frame in self.frames:
            if isinstance(frame, Exception):
                raise frame
            yield frame


def test_the_engine_is_listened_to_with_the_key_in_a_header_and_never_in_the_address():
    async def scenario():
        seen = []
        frames = [json.dumps(delta("Hel")), "not json", json.dumps(["a", "list"]), json.dumps(delta("lo"))]
        engine = Engine("http://komet-engine:8000", KEY, socket=Socket(frames, seen))
        got = [event async for event in engine.listen(ID)]
        assert [event["content"] for event in got] == ["Hel", "lo"]
        url, options = seen[0]
        assert url == f"ws://komet-engine:8000/sockets/events/{ID}" and KEY not in url
        assert options["additional_headers"] == {"X-Session-API-Key": KEY} and options["proxy"] is None
        with pytest.raises(EngineError, match="not a conversation"):
            [event async for event in engine.listen("../../etc")]
        broken = Engine("http://komet-engine:8000", KEY, socket=Socket([json.dumps(delta("a")), OSError("secret detail of the network")], seen))
        with pytest.raises(EngineError) as failed:
            [event async for event in broken.listen(ID)]
        assert "secret" not in str(failed.value) and KEY not in str(failed.value)
        await engine.close()
        await broken.close()

    asyncio.run(scenario())


def test_the_page_is_given_the_words_so_far_and_only_of_its_own_conversation(tmp_path):
    async def scenario():
        feed = Feed()
        hub = Hub(tmp_path, writing=Writing(feed))
        async with hub.signed() as client:
            made = await client.post("/hub/api/conversations", json={"text": "List the files."}, headers=BROWSER)
            conversation = made.json()["id"]
            await settle()
            assert feed.opened == [conversation]  # listened to from the moment the message went
            start = hub.engine.conversations[conversation]["start"]
            assert start["agent"]["llm"]["stream"] is True
            path = f"/hub/api/conversations/{conversation}/writing"
            assert (await client.get(path)).json() == {"writing": None}
            folder = start["workspace"]["working_dir"]
            feed.put(conversation, delta(f"The file is {folder}/notes.txt"), delta(" and it has"))
            await settle()
            assert (await client.get(path)).json() == {"writing": {"text": "The file is notes.txt and it has", "thinking": ""}}
            assert (await client.get(f"/hub/api/conversations/{ID}/writing")).status_code == 404
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get(path)).status_code == 404  # another account's conversation
        async with hub.client() as nobody:
            assert (await nobody.get(path)).status_code == 401
        with contextlib.suppress(Exception):
            hub.accounts.close()
            hub.conversations.close()

    asyncio.run(scenario())


def test_a_hub_that_does_not_listen_asks_for_no_stream_and_says_so(tmp_path):
    async def scenario():
        hub = Hub(tmp_path)
        async with hub.signed() as client:
            made = await client.post("/hub/api/conversations", json={"text": "List the files."}, headers=BROWSER)
            conversation = made.json()["id"]
            assert "stream" not in hub.engine.conversations[conversation]["start"]["agent"]["llm"]
            assert (await client.get(f"/hub/api/conversations/{conversation}/writing")).json() == {"writing": None}
        hub.accounts.close()
        hub.conversations.close()

    asyncio.run(scenario())
