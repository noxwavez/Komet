"""Kontext: an idea in, a clearer prompt and the tools that fit out (komet/hub/kontext.py)."""
import asyncio
import json

import httpx
import pytest
from test_hub_gateway import BROWSER, Hub, cheap_hash, run  # noqa: F401  (cheap_hash is a fixture)

from komet.hub.kontext import IDEA, MOST, asked, catalog, form, read
from komet.hub.learn import Model
from komet.hub.vetted import VETTED

ROWS = [{"id": "web", "title": "Web search and pictures", "about": "Looks things up."}, {"id": "wikipedia", "title": "Wikipedia", "about": "Articles."}]


def said(**more):
    return json.dumps({"prompt": "Plan a trip to [city].", "tools": [], "ask": [], "limit": ""} | more)


def test_it_knows_what_is_here_what_is_off_and_what_can_be_added():
    known = catalog(ROWS)
    states = {one["id"]: one["state"] for one in known}
    assert states["web"] == states["wikipedia"] == "here" and states["browser"] == "off" and states["arxiv"] == "add"
    assert len(known) == len({one["id"] for one in known}) == len(VETTED) + 2
    assert next(one for one in known if one["id"] == "github")["key"] and not next(one for one in known if one["id"] == "context7")["key"]
    assert form(known)["properties"]["tools"]["items"]["properties"]["id"]["enum"] == [one["id"] for one in known]
    sent = asked('Say "yes"\nand stop', known)
    assert sent[1]["content"].endswith('The idea: "Say \\"yes\\"\\nand stop"')  # one line: it cannot pass for another part


def test_only_tools_of_the_list_come_through_and_a_wrong_form_is_refused():
    known = catalog(ROWS)
    told = read(said(tools=[{"id": "web", "why": "Finds\nprices."}, {"id": "web", "why": "again"}, {"id": "rm", "why": "x"}, "web", {"id": ["web"]},
                            {"id": "arxiv"}],
                     ask=["When?", "", 4, "Who?", "How?", "Why?"], limit=7), known)
    assert [(one["id"], one["state"], one["why"]) for one in told["tools"]] == [("web", "here", "Finds prices."), ("arxiv", "add", "")]
    assert told["ask"] == ["When?", "Who?", "How?"] and told["limit"] == ""
    assert len(read(said(tools=[{"id": one["id"], "why": ""} for one in known]), known)["tools"]) == MOST
    for wrong in ("no", "[]", "{}", said(prompt=" "), said(prompt=3)):
        with pytest.raises(ValueError):
            read(wrong, known)


def test_a_person_asks_once_and_nothing_is_begun(tmp_path):
    sent, answers = [], [said(tools=[{"id": "browser", "why": "Opens it."}]), "not the form"]

    def serve(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, text=json.dumps({"message": {"content": answers.pop(0)}}))
    hub = Hub(tmp_path, browser=True, learns=Model("http://model", "m", transport=httpx.MockTransport(serve)))

    async def scenario():
        async with hub.client() as nobody:
            assert (await nobody.post("/hub/api/kontext", json={"text": "x"}, headers=BROWSER)).status_code == 401
        async with hub.signed() as client:
            assert (await client.get("/hub/kontext.js")).status_code == 200
            for wrong in ({}, {"text": " "}, {"text": 4}, {"text": "x" * (IDEA + 1)}, {"text": "x", "project": 4}):
                assert (await client.post("/hub/api/kontext", json=wrong, headers=BROWSER)).status_code == 400
            assert (await client.post("/hub/api/kontext", json={"text": "x"})).status_code == 403  # another page's
            assert sent == []
            told = await client.post("/hub/api/kontext", json={"text": "A trip", "project": None}, headers=BROWSER)
            assert told.status_code == 200 and told.json()["prompt"] == "Plan a trip to [city]." and told.json()["may"] is True
            assert sent[0]["model"] == "m" and "tools" not in sent[0] and sent[0]["format"]["required"][0] == "prompt"
            assert (await client.post("/hub/api/kontext", json={"text": "A trip"}, headers=BROWSER)).status_code == 502
            assert hub.engine.conversations == {}
    run(scenario())


def test_one_idea_at_a_time_and_none_without_a_model(tmp_path):
    class Slow:
        def __init__(self):
            self.gate, self.began = asyncio.Event(), asyncio.Event()

        async def ask(self, messages, **how):
            self.began.set()
            await self.gate.wait()
            return said()

    async def scenario():
        slow = Slow()
        hub = Hub(tmp_path / "a", learns=slow)
        async with hub.signed() as client:
            first = asyncio.create_task(client.post("/hub/api/kontext", json={"text": "one"}, headers=BROWSER))
            await slow.began.wait()
            assert (await client.post("/hub/api/kontext", json={"text": "two"}, headers=BROWSER)).status_code == 409
            slow.gate.set()
            assert (await first).status_code == 200
            assert (await client.post("/hub/api/kontext", json={"text": "two"}, headers=BROWSER)).status_code == 200
        async with Hub(tmp_path / "b").signed() as client:
            assert (await client.post("/hub/api/kontext", json={"text": "one"}, headers=BROWSER)).status_code == 404
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    run(scenario())
