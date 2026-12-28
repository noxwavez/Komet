"""KOMET does not speak: it has no service, route, setting or control for that. These cases keep it so.

Dictation (the person speaking to KOMET) is tested in test_hub_listen.py.
"""
import asyncio

import pytest
from test_hub_gateway import BROWSER, Hub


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


async def conversation_with_an_answer(hub, client):
    made = await client.post("/hub/api/conversations", json={"text": "List the files."}, headers=BROWSER)
    conversation = made.json()["id"]
    hub.engine.agent_works(conversation)
    items = (await client.get(f"/hub/api/conversations/{conversation}/events")).json()["items"]
    answer = next(item["n"] for item in items if item["kind"] == "assistant")
    command = next(item["n"] for item in items if item["kind"] == "command")
    return conversation, answer, command


def test_there_is_no_route_that_speaks_an_answer(hub):
    async def scenario():
        async with hub.signed() as client:
            conversation, answer, _ = await conversation_with_an_answer(hub, client)
            reply = await client.post(f"/hub/api/conversations/{conversation}/speech", json={"n": answer, "part": 0}, headers=BROWSER)
            assert reply.status_code in (404, 405)
            assert "voice" not in (await client.get("/hub/api/me")).json()
            assert "voice" not in (await client.get("/hub/api/system")).json()

    asyncio.run(scenario())


def test_the_page_has_nothing_that_speaks_and_still_has_dictation(hub):
    async def scenario():
        async with hub.client() as client:
            page, script = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text
        assert 'id="mic"' in page and "Dictate" in page and "api/listen" in script
        for gone in ('id="voice"', "set-speak", "set-voice", "sys-voice", "Speak answers aloud"):
            assert gone not in page, gone
        for gone in ("/speech", "new Audio", "VOICE_NAMES", "button.speak"):
            assert gone not in script, gone

    asyncio.run(scenario())
