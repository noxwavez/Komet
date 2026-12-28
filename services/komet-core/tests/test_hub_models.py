"""Settings, Advanced and Support, and the welcome: the models on this computer, what holds for every account, and who sees what."""
import asyncio
import json
import re
import subprocess
import time

import httpx
import pytest
from test_hub_gateway import BROWSER, PASSWORD, Hub, cheap_hash, run  # noqa: F401  (cheap_hash is a fixture)
from test_hub_install import REPO
from test_hub_remote import REMOTE

from komet.hub.advanced import Advanced
from komet.hub.agent import agent_spec
from komet.hub.app import create_hub
from komet.hub.door import RemoteDoor
from komet.hub.models import ModelRefused, Models, alias, named
from komet.hub.support import details
from komet.hub.warm import Warm

OWN = "gemma4:26b-a4b-it-qat"
GIB = 1024**3


class Server:
    """A model server with files: `pull` says what the real one says, as far as `until` layers."""
    def __init__(self):
        self.has = {OWN: (15 * GIB, 262144, ["completion", "tools"]), "komet-gemma-128k:latest": (15 * GIB, 262144, ["completion", "tools"]),
                    "small:1b": (GIB, 40960, ["completion", "tools"]),
                    alias("small:1b", 32, OWN) + ":latest": (GIB, 40960, ["completion", "tools"]),
                    "talker:1b": (GIB, 131072, ["completion"]), "short:1b": (GIB, 8192, ["completion", "tools"])}
        self.asked, self.hold, self.end, self.lines = [], None, True, None

    async def answer(self, request):
        path, body = request.url.path, json.loads(request.content or b"{}")
        self.asked.append((path, body.get("model")))
        if path == "/api/tags":
            rows = [{"name": name, "size": size, "capabilities": able, "details": {"context_length": reads}}
                    for name, (size, reads, able) in self.has.items()]
            return httpx.Response(200, json={"models": rows})
        if path == "/api/delete":
            return httpx.Response(200 if self.has.pop(body["model"], None) else 404)
        if path == "/api/pull":
            return httpx.Response(200, content=self.pull(body["model"]))
        return httpx.Response(200, json={})

    async def pull(self, name):
        for line in self.lines or [{"status": "pulling manifest"}, {"status": "pulling a", "digest": "a", "total": 3 * GIB, "completed": GIB},
                                   {"status": "pulling b", "digest": "b", "total": GIB, "completed": GIB}]:
            yield json.dumps(line).encode() + b"\n"
        if self.hold:
            await self.hold.wait()
        if self.end and not self.lines:
            self.has[name] = (4 * GIB, 65536, ["completion", "tools"])
            yield b'{"status": "success"}\n'


@pytest.fixture
def made(tmp_path):
    server, notes = Server(), Advanced(tmp_path / "settings.sqlite")
    models = Models("http://models", base=OWN, own=OWN, notes=notes, computer=lambda: {"card_mib": 12 * 1024},
                    transport=httpx.MockTransport(server.answer), memory=lambda: 128 * GIB)
    models.room = lambda: 100 * GIB
    yield models, server, notes
    notes.close()


@pytest.mark.parametrize("text", ["", "a b", "gpt-oss:20b;id", "$(id)", "../etc", "a..b", "-x", "komet-gemma-128k", "komet-use-x", "host.example/a/b",
                                  "http://evil/a", "hf.co/a",
                                  "hf.co/a/b/c", "a/b/c", "x:y:z", "Gpt-oss:20b", "a" * 151,
                                  "gpt-oss:20b\n;", None, 5, ["a"], "gpt-oss:120b-cloud", "kimi:cloud"])
def test_only_names_are_names(text):
    with pytest.raises(ModelRefused):
        named(text)


def test_a_name_is_read_as_the_model_server_reads_it():
    assert named(" gpt-oss ") == "gpt-oss:latest" and named("gpt-oss:20b") == "gpt-oss:20b" and named("someone/thing:q4") == "someone/thing:q4"
    assert named("https://huggingface.co/User/Repo-GGUF:Q4_K_M") == "hf.co/User/Repo-GGUF:Q4_K_M"


def test_the_gateway_and_the_script_give_a_model_the_same_name():
    script = (REPO / "scripts/hub/komet-hub.sh").read_text(encoding="utf-8")
    functions = "\n".join(re.search(rf"^{name}\(\) \{{.*?^\}}", script, re.S | re.M)[0] for name in ("model_name", "alias_of"))
    for name in (OWN, "granite4:350m", "hf.co/User/Some-Repo_GGUF:Q4_K_M", "someone/" + "very-long.name_" * 6 + ":x", "a.b:c", "a-b:c", "x_:y-"):
        words = ["bash", "-c", f'MODEL_OWN="{OWN}"\n{functions}\nmodel_name "$1" && alias_of "$1" 32', "x", name]
        done = subprocess.run(words, capture_output=True, text=True, check=True)
        assert done.stdout == alias(named(name), 32, OWN), name


def test_the_list_says_what_each_model_can_do_and_hides_komets_own_names(made):
    models, _, _ = made
    by = {one["name"]: one for one in asyncio.run(models.here())}
    assert list(by) == [OWN, "short:1b", "small:1b", "talker:1b"] and by[OWN]["used"] and by[OWN]["own"]
    assert by["small:1b"]["sizes"] == [32] and not by["small:1b"]["why"]
    assert "cannot use tools" in by["talker:1b"]["why"] and "only 8K" in by["short:1b"]["why"]
    assert "graphics card" in models.heavy(20 * GIB) and "larger than this computer's memory" in models.heavy(200 * GIB) and models.heavy(GIB) == ""


def test_a_model_is_chosen_only_when_it_is_here_and_can_do_the_work(made):
    models, _, _ = made
    assert asyncio.run(models.may_use("small:1b 32k")) == "small:1b 32k" and asyncio.run(models.may_use(f"{OWN} 256k")) == "own 256k"
    for wish in ("small:1b 64k", "small:1b 48k", "small:1b", "talker:1b 32k", "short:1b 32k", "missing:1b 32k", "x; id 32k", None):
        with pytest.raises(ModelRefused):
            asyncio.run(models.may_use(wish))


def test_the_size_is_known_before_anything_is_fetched_and_a_full_disk_is_refused(made):
    models, server, _ = made

    async def scenario():
        told = await models.look("new:4b")
        assert told["download"]["state"] == "asked" and told["download"]["size"] == 3 * GIB and "new:4b" not in server.has
        models.room = lambda: 7 * GIB
        with pytest.raises(ModelRefused, match="not enough room"):
            models.fetch()
        assert not models.fetching() and models.state()["download"]["state"] == "asked"
        with pytest.raises(ModelRefused, match="already"):
            await models.look("small:1b")
        server.lines = [{"error": "pull model manifest: file does not exist"}]
        with pytest.raises(ModelRefused, match="no model of that name"):
            await models.look("nothing:4b")

    asyncio.run(scenario())


def test_a_download_is_canceled_goes_on_and_is_noted_for_the_next_start(made):
    models, server, notes = made

    async def scenario():
        server.hold = asyncio.Event()
        await models.look("new:4b")
        models.fetch()
        for _ in range(100):
            await asyncio.sleep(0)
        half = models.state()["download"]
        assert half["state"] == "fetching" and (half["done"], half["size"]) == (2 * GIB, 4 * GIB)
        with pytest.raises(ModelRefused):
            models.fetch()
        with pytest.raises(ModelRefused):
            models.forget()
        # as after a start of komet-core in the middle of it
        assert Models("http://models", base=OWN, own=OWN, notes=notes).state()["download"]["state"] == "stopped"
        assert (await models.cancel())["download"]["state"] == "stopped" and "new:4b" not in server.has
        server.hold = None
        models.fetch()
        await models.task
        assert models.state()["download"]["state"] == "done" and "new:4b" in server.has
        assert models.forget()["download"] is None and notes.kept("download") is None

    asyncio.run(scenario())


def test_a_download_that_ends_without_a_word_is_not_called_done(made):
    models, server, _ = made

    async def scenario():
        server.end = False
        await models.look("new:4b")
        models.fetch()
        await models.task
        assert models.state()["download"]["state"] == "stopped"

    asyncio.run(scenario())


def test_removing_takes_the_model_with_its_aliases_and_never_the_one_in_use(made):
    models, server, _ = made

    async def scenario():
        before = set(server.has)
        for name in (OWN, "komet-gemma-128k:latest", "komet-gemma-128k", "missing:1b", "small", None, "*"):
            with pytest.raises(ModelRefused):
                await models.remove(name)
        assert set(server.has) == before
        assert (await models.remove("small:1b"))["removed"] == "small:1b"
        assert before - set(server.has) == {"small:1b", alias("small:1b", 32, OWN) + ":latest"}
        models.base = "short:1b"  # another is in use: now the own one may go, with its alias
        await models.remove(OWN)
        assert set(server.has) == {"talker:1b", "short:1b"}

    asyncio.run(scenario())


# ---- what holds for every account ---------------------------------------------------------------------------------------
def test_only_the_listed_values_are_kept_and_they_outlive_a_restart(tmp_path):
    kept = Advanced(tmp_path / "s.sqlite")
    assert kept.tuned == {"steps": 60, "creativity": "model"} and kept.temperature is None
    for wrong in ({"steps": 61}, {"steps": "60"}, {"steps": True}, {"creativity": 1}, {"steps": 30, "x": 1}, [], None):
        with pytest.raises(ValueError):
            kept.tune(wrong)
    assert kept.tune({"steps": 100, "creativity": "low"}) and kept.steps == 100
    kept.close()
    again = Advanced(tmp_path / "s.sqlite")
    assert again.steps == 100 and again.temperature == 0.2 and again.tune({}) == {"steps": 60, "creativity": "model"}
    again.close()


def test_creativity_goes_to_the_agent_and_not_to_what_makes_its_summaries():
    spec = agent_spec(model="m", model_url="http://x/v1", temperature=0.2)
    assert spec["llm"]["temperature"] == 0.2 and "temperature" not in spec["condenser"]["llm"]
    assert "temperature" not in agent_spec(model="m", model_url="u")["llm"]


def test_a_model_that_left_on_purpose_is_not_loaded_again_by_a_look():
    async def scenario():
        for keep, state in ((-1, "loading"), ("1h", "away")):
            now = [0.0]
            served = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
            warm = Warm("http://x", "m", keep=keep, clock=lambda now=now: now[0], transport=served)
            warm.nudge([{"name": "m"}])
            warm.nudge([], wait=10)
            now[0] = 1000.0
            assert warm.nudge([], wait=10) == state
            if warm.task:
                await warm.task

    asyncio.run(scenario())


def test_the_details_for_support_hold_no_place_and_no_address():
    says = "All in /home/somebody/KOMET is well, see http://10.0.0.1/x or a@b.example."  # a made-up path: allow-personal-scan
    line = {"name": "Disk", "state": "good", "says": says, "do": "Type rm /home/somebody"}
    text = details(version={"commit": "abc1234", "date": "2026-12-28", "installed": True}, lines=[line], model=OWN, context=262144,
                   computer={"system": "Linux 6", "card": "A card", "driver": "600.1", "card_mib": 12282}, parts={"internet": True, "team": False})
    assert "abc1234" in text and "A card 12 GB" in text and "Reads at a time: 256K" in text
    assert "internet on, team off" in text and "Disk: good." in text
    assert not re.search(r"somebody|10\.0\.0\.1|b\.example|Type rm", text)


# ---- the routes -----------------------------------------------------------------------------------------------------------
class House(Hub):
    def __init__(self, tmp_path, model="m", context=32768):
        super().__init__(tmp_path)
        self.server, self.advanced = Server(), Advanced(tmp_path / "settings.sqlite")
        self.models = Models("http://models", base=OWN, own=OWN, notes=self.advanced, memory=lambda: 0,
                             transport=httpx.MockTransport(self.server.answer))
        self.app.router.routes.clear()
        self.app.mount("/hub", self.build(model, context))

    def build(self, model, context):
        return create_hub(accounts=self.accounts, conversations=self.conversations, engine=self.engine_client,
                          origin=BROWSER["origin"], context=context,
                          model=model, model_url="http://komet-ollama:11434/v1", remote=REMOTE, advanced=self.advanced,
                          models=self.models)


@pytest.fixture
def house(tmp_path):
    made = House(tmp_path)
    yield made
    for one in (made.accounts, made.conversations, made.advanced):
        one.close()


def test_the_welcome_is_for_accounts_made_from_now_on_and_only_until_it_was_closed(house):
    async def scenario():
        async with house.signed() as client:
            assert (await client.get("/hub/api/me")).json()["welcome"] is False  # made before this KOMET knew of a welcome
            house.accounts._db.execute("UPDATE accounts SET created=?", (time.time() + 5,))
            assert (await client.get("/hub/api/me")).json()["welcome"] is True
            assert (await client.post("/hub/api/welcome", json={})).status_code == 403  # not from the page
            assert (await client.get("/hub/api/me")).json()["welcome"] is True
            assert (await client.post("/hub/api/welcome", json={}, headers=BROWSER)).json() == {"welcome": False}
            assert (await client.get("/hub/api/me")).json()["welcome"] is False

    run(scenario())


def test_the_advanced_settings_are_the_administrators_and_models_are_changed_at_the_computer_only(house):
    async def scenario():
        async with house.signed() as client:
            assert (await client.put("/hub/api/advanced", json={"steps": 100}, headers=BROWSER)).json()["values"]["steps"] == 100
            assert (await client.put("/hub/api/advanced", json={"steps": 1000}, headers=BROWSER)).status_code == 400
            assert (await client.get("/hub/api/models")).json()["may"] is True
            assert (await client.post("/hub/api/models", json={"do": "remove", "name": OWN}, headers=BROWSER)).status_code == 409
            assert (await client.post("/hub/api/models", json={"do": "wipe"}, headers=BROWSER)).status_code == 400
            assert (await client.post("/hub/api/models", json={"do": "remove", "name": "talker:1b"})).status_code == 403
            house.accounts._db.execute("UPDATE accounts SET role='user'")
            for ask in (client.get("/hub/api/models"), client.get("/hub/api/advanced"), client.put("/hub/api/advanced", json={}, headers=BROWSER),
                        client.post("/hub/api/models", json={"do": "remove", "name": "talker:1b"}, headers=BROWSER)):
                assert (await ask).status_code == 403
            assert (await client.get("/hub/api/support")).status_code == 200  # the way to help is everybody's
            house.accounts._db.execute("UPDATE accounts SET role='admin'")
        far = httpx.AsyncClient(transport=httpx.ASGITransport(app=RemoteDoor(house.app)), base_url=REMOTE)
        page = {"origin": REMOTE, "sec-fetch-site": "same-origin"}
        async with far as client:
            assert (await client.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=page)).status_code == 200
            assert (await client.get("/hub/api/models")).json()["may"] is False
            for body in ({"do": "look", "name": "new:4b"}, {"do": "fetch"}, {"do": "remove", "name": "talker:1b"}):
                assert (await client.post("/hub/api/models", json=body, headers=page)).status_code == 403
        assert "talker:1b" in house.server.has and not [one for one in house.server.asked if one[0] in ("/api/pull", "/api/delete")]

    run(scenario())


def test_a_conversation_goes_on_with_the_model_that_was_chosen_since_unless_it_reads_less(house):
    """As after a choice: another hub over the same conversations, with another model."""
    async def scenario():
        async with house.signed() as client:
            one = (await client.post("/hub/api/conversations", json={"text": "Hello"}, headers=BROWSER)).json()["id"]
            place = f"/hub/api/conversations/{one}/messages"

            def become(model, context):
                house.engine.conversations[one]["status"] = "finished"
                house.app.router.routes.clear()
                house.app.mount("/hub", house.build(model, context))
                house.engine.calls.clear()

            def switched():
                return [body["llm"]["model"] for _, path, body in house.engine.calls if path.endswith("/switch_llm")]

            become("komet-use-a-12345678-64k", 65536)
            assert (await client.post(place, json={"text": "Go on"}, headers=BROWSER)).status_code < 300
            assert switched() == ["openai/komet-use-a-12345678-64k"]
            become("komet-use-a-12345678-32k", 32768)  # the same model with another context: it keeps its own, as before
            assert (await client.post(place, json={"text": "Go on"}, headers=BROWSER)).status_code < 300 and switched() == []
            become("komet-use-b-12345678-32k", 32768)
            refused = await client.post(place, json={"text": "Go on"}, headers=BROWSER)
            assert refused.status_code == 409 and "reads 64K at a time" in refused.text and switched() == []
            assert not [path for method, path, _ in house.engine.calls if method == "POST" and path.endswith("/events")]  # nothing was sent

    run(scenario())
