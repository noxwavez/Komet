"""The agent's model is loaded at start and when it is found gone: one request at a time, no storm after a failure."""
import asyncio

import httpx

from komet.hub.warm import PAUSE, Warm

URL = "http://komet-ollama:11434"


class Ollama:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, request):
        self.calls.append((request.method, request.url.path, request.content))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer, json={"done": True, "done_reason": "load"})


def warm(answers, now=None):
    ollama = Ollama(answers)
    return Warm(URL, "komet-gemma-32k", transport=httpx.MockTransport(ollama), clock=(lambda: now[0]) if now else (lambda: 0.0), gap=0), ollama


def run(coro):
    return asyncio.run(coro)


def test_a_nudge_asks_ollama_once_to_load_the_configured_model_and_keep_it():
    async def scenario():
        subject, ollama = warm([200])
        assert subject.nudge() == "loading" and subject.nudge() == "loading" and subject.nudge([]) == "loading"
        await subject.task
        assert subject.state == "ready" and len(ollama.calls) == 1
        method, path, body = ollama.calls[0]
        assert (method, path) == ("POST", "/api/generate") and b'"keep_alive":-1' in body.replace(b" ", b"")
        assert b"komet-gemma-32k" in body and b"prompt" not in body

    run(scenario())


def test_a_model_that_is_already_there_is_not_loaded_again():
    async def scenario():
        subject, ollama = warm([])
        assert subject.nudge([{"name": "komet-gemma-32k:latest"}]) == "ready"
        assert subject.nudge([{"name": "komet-gemma-32k"}]) == "ready" and subject.task is None and ollama.calls == []
        assert not subject.holds([{"name": "another:latest"}, "junk", {"name": 5}]) and not subject.holds(None)

    run(scenario())


def test_ollama_still_starting_is_waited_for_and_a_refusal_is_not_repeated_for_a_minute():
    async def scenario():
        now = [100.0]
        subject, ollama = warm([httpx.ConnectError("starting"), httpx.ConnectError("starting"), 404, 200], now)
        subject.nudge()
        await subject.task
        assert subject.state == "failed" and len(ollama.calls) == 3  # two waits, then the answer: no such model
        now[0] += PAUSE - 1
        assert subject.nudge([]) == "failed" and len(ollama.calls) == 3
        now[0] += 1
        assert subject.nudge([]) == "loading"
        await subject.task
        assert subject.state == "ready" and len(ollama.calls) == 4

    run(scenario())


def test_a_load_that_breaks_is_reported_by_its_kind_only(caplog):
    async def scenario():
        subject, _ = warm([httpx.ReadTimeout("secret-detail")])
        subject.nudge()
        await subject.task
        assert subject.state == "failed"

    run(scenario())
    assert "ReadTimeout" in caplog.text and "secret-detail" not in caplog.text


def test_a_model_that_left_the_card_is_not_loaded_again_at_once_by_the_system_panel():
    async def scenario():
        now, loads = [0.0], []

        async def loaded(request):
            loads.append(now[0])
            return httpx.Response(200, json={})

        warm = Warm("http://komet-ollama:11434", "komet-gemma-128k", transport=httpx.MockTransport(loaded), clock=lambda: now[0])
        here = [{"name": "komet-gemma-128k:latest"}]
        assert warm.nudge(here, wait=120.0) == "ready"
        now[0] = 10.0
        assert warm.nudge([], wait=120.0) == "away" and loads == []  # gone for a moment: left alone
        now[0] = 40.0
        assert warm.nudge([], wait=120.0) == "away" and loads == []
        assert warm.nudge(here, wait=120.0) == "ready"  # it came back with the agent's next step
        now[0] = 50.0
        assert warm.nudge([], wait=120.0) == "away"  # gone again: the time starts again
        now[0] = 169.0
        assert warm.nudge([], wait=120.0) == "away" and loads == []
        now[0] = 171.0
        assert warm.nudge([], wait=120.0) == "loading"  # gone for good (the model server restarted): loaded again
        await warm.task
        assert loads == [171.0] and warm.state == "ready"
        fresh = Warm("http://komet-ollama:11434", "komet-gemma-128k", transport=httpx.MockTransport(loaded), clock=lambda: now[0])
        assert fresh.nudge([], wait=120.0) == "loading"  # never seen ready (komet-core just started): no waiting
        await fresh.task

    asyncio.run(scenario())
