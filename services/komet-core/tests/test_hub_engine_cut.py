"""An engine that was killed holds its conversations for a moment: that is not the same as having lost them."""

import asyncio

import httpx
import pytest

from komet.hub.engine import Engine, EngineError

ONE = "11111111-2222-4333-8444-555555555555"


def asked(there: int, events: int, call):
    """The error of `call` when the engine answers 404 to it, `there` for the conversation and `events` for its events."""
    def answer(request):
        if request.method == "GET":
            return httpx.Response(events if request.url.path.endswith("/events/search") else there, json={})
        return httpx.Response(404, json={"detail": "Not Found"})

    async def scenario():
        engine = Engine("http://engine:8000", "k" * 40, transport=httpx.MockTransport(answer))
        try:
            with pytest.raises(EngineError) as caught:
                await call(engine)
            return caught.value
        finally:
            await engine.close()

    return asyncio.run(scenario())


@pytest.mark.parametrize("call", [lambda e: e.delete(ONE), lambda e: e.use_model(ONE, {"model": "m"})])
def test_a_conversation_the_engine_still_holds_is_not_called_missing(call):
    error = asked(200, 404, call)
    assert not error.missing and not error.uncertain and "Try again in a minute" in str(error)


@pytest.mark.parametrize("there, events", [(404, 404), (200, 200)])
def test_one_that_is_gone_or_a_part_that_is_not_there_is_missing_as_before(there, events):
    assert asked(there, events, lambda e: e.delete(ONE)).missing


def test_reading_a_conversation_that_is_gone_does_not_ask_twice():
    assert asked(404, 404, lambda e: e.info(ONE)).missing
