"""The agent's own browser: what the agent is offered and told, how its steps reach the page, the picture of a page
by the event that holds it, the browser's policy file in the engine's image, and the switch."""
import asyncio
import base64
import json
from pathlib import Path

import pytest
import yaml
from test_hub_gateway import BROWSER, KEY, Hub

from komet.hub.agent import BROWSER as BROWSER_TOOLS
from komet.hub.agent import HOOKS, agent_spec, persona
from komet.hub.view import shot, view

REPO = Path(__file__).resolve().parents[3]
PNG = b"\x89PNG\r\n\x1a\n" + b"a picture of a page"
SHOT_ID = "0a1b2c3d-1111-4222-8333-444455556666"
STATE = json.dumps({"url": "https://example.org/", "title": "Example Domain", "tabs": [], "interactive_elements": [{"index": 1}, {"index": 2}]})


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, browser=True)
    yield made
    made.accounts.close()
    made.conversations.close()


def run(coroutine):
    return asyncio.run(coroutine)


def event(kind, source="agent", key="e1", **more):
    return {"id": key, "timestamp": "2026-12-26T08:00:00.000000+00:00", "kind": kind, "source": source, **more}


def result(tool, text, key="e1", failed=False, **more):
    return event("ObservationEvent", "environment", key, tool_name=tool,
                 observation={"content": [{"type": "text", "text": text}], "is_error": failed, **more})


def test_the_browser_is_offered_only_where_it_is_on_without_its_extensions_and_the_guard_stays_on_the_other_two():
    off = agent_spec(model="komet-gemma-128k", model_url="http://komet-ollama:11434/v1")
    on = agent_spec(model="komet-gemma-128k", model_url="http://komet-ollama:11434/v1", browser=True)
    assert [tool["name"] for tool in off["tools"]] == ["terminal", "file_editor"] and "browser_" not in off["persona"]
    # the browser keeps what it stores in the one folder KOMET's own program looks for (services/komet-engine/browsershot.py)
    assert on["tools"] == [{"name": "terminal"}, {"name": "file_editor"},
                           {"name": "browser_tool_set", "params": {"enable_default_extensions": False, "user_data_dir": "/tmp/komet-browser/profile"}}]
    assert on["tools"][2] is not BROWSER_TOOLS  # a copy: one conversation's spec cannot change the next one's
    # every browser step goes through the guard as well: the engine has one browser for all conversations
    assert [hook["matcher"] for hook in HOOKS["pre_tool_use"]] == ["terminal", "file_editor", "browser_.*"]
    assert all(hook["hooks"] == [{"command": "python3 /opt/komet/guard.py", "timeout": 10}] for hook in HOOKS["pre_tool_use"])


def test_komet_is_told_what_its_browser_reaches_and_that_the_person_sees_a_page_only_as_a_picture():
    online, offline = persona(internet=True, browser=True), persona(internet=False, browser=True)
    for text in (online, offline):
        assert "browser_navigate" in text and "include_screenshot" in text and "opens no files from disk" in text
        assert "You do not see that picture yourself" in text and "{reach}" not in text and "{browser}" not in text
        # seen with the real model on the laptop: it tried to copy the picture's file out of the engine's own folder and
        # then linked that path in its answer; KOMET shows the picture itself
        assert "do not copy the picture's file and do not link it in your answer" in text
    assert "public web addresses and pages served on this computer" in online
    assert "only pages you serve yourself" in offline and "public web addresses and pages served" not in offline
    assert "{browser}" not in persona() and "browser_navigate" not in persona(internet=True)


@pytest.mark.parametrize("tool, action, line", [
    ("browser_navigate", {"url": "https://example.org/a", "new_tab": False}, "browser: open https://example.org/a"),
    ("browser_navigate", {"url": "https://example.org/a", "new_tab": True}, "browser: open https://example.org/a in a new tab"),
    ("browser_click", {"index": 14, "new_tab": False}, "browser: click 14"),
    ("browser_type", {"index": 2, "text": "reef"}, 'browser: type "reef" into 2'),
    ("browser_scroll", {"direction": "down"}, "browser: scroll down"),
    ("browser_go_back", {}, "browser: go back"),
    ("browser_get_content", {"extract_links": False, "start_from_char": 0}, "browser: read the page"),
    ("browser_get_state", {"include_screenshot": False}, "browser: look at the page"),
    ("browser_get_state", {"include_screenshot": True}, "browser: take a picture of the page"),
    ("browser_switch_tab", {"tab_id": "B212"}, "browser: switch to tab B212"),
    ("browser_something_new", {"what": {"a": 1}}, "browser: something new"),
])
def test_a_browser_step_is_one_plain_line(tool, action, line):
    assert view(event("ActionEvent", thought=[], tool_name=tool, action=action)) == [
        {"kind": "tool", "at": "2026-12-26T08:00:00.000000+00:00", "text": line, "browser": True}]


def test_a_step_that_is_not_what_the_engine_sends_still_gives_a_line_and_a_long_address_is_cut():
    odd = view(event("ActionEvent", thought=[], tool_name="browser_navigate", action={"url": ["x"], "new_tab": "yes"}))[0]
    assert odd["text"] == "browser: open"
    long = view(event("ActionEvent", thought=[], tool_name="browser_navigate", action={"url": "https://example.org/" + "a" * 5000}))[0]
    assert len(long["text"]) < 500 and "cut" in long["text"]


def test_a_result_says_where_the_browser_is_and_names_the_picture_without_carrying_it():
    data = base64.b64encode(PNG).decode()
    item = view(result("browser_get_state", STATE, key=SHOT_ID, screenshot_data=data))[0]
    assert item == {"kind": "result", "at": "2026-12-26T08:00:00.000000+00:00",
                    "text": "at https://example.org/ (2 things to click or type into); picture taken",
                    "failed": False, "browser": True, "url": "https://example.org/", "title": "Example Domain", "shot": SHOT_ID}
    assert data not in json.dumps(item)
    plain = view(result("browser_get_state", STATE, key=SHOT_ID))[0]
    assert "shot" not in plain and plain["url"] == "https://example.org/"
    read = view(result("browser_get_content", "<url>\nhttps://example.org/b\n</url>\n<content>\n# Words of the page\n</content>"))[0]
    assert read["text"] == "read https://example.org/b" and read["url"] == "https://example.org/b" and "Words of the page" not in json.dumps(read)
    refused = view(result("browser_navigate", "Browser operation failed: Navigation to file:///etc/passwd blocked by security policy", failed=True))[0]
    assert refused["failed"] is True and refused["text"].startswith("Browser operation failed") and "url" not in refused
    assert view(result("browser_click", "Clicked element 1"))[0]["text"] == "Clicked element 1"


def test_a_picture_is_named_only_by_an_event_id_and_only_a_browser_result_holds_one():
    data = base64.b64encode(PNG).decode()
    assert "shot" not in view(result("browser_get_state", STATE, key="../../etc", screenshot_data=data))[0]
    assert "shot" not in view(result("browser_get_state", "not json", key=SHOT_ID, screenshot_data=""))[0]
    assert shot(result("browser_get_state", STATE, key=SHOT_ID, screenshot_data=data)) == data
    assert shot(result("terminal", "x", key=SHOT_ID, screenshot_data=data)) is None  # a terminal step holds no page
    assert shot(event("ActionEvent", key=SHOT_ID, tool_name="browser_get_state", observation={"screenshot_data": data})) is None
    assert shot(result("browser_get_state", STATE, key=SHOT_ID)) is None and shot("x") is None


def start(hub, client):
    return client.post("/hub/api/conversations", json={"text": "Open the page."}, headers=BROWSER)


def add_shot(hub, conversation, data, key=SHOT_ID, tool="browser_get_state"):
    engine = hub.engine
    step = engine._event("ActionEvent", "agent", thought=[], tool_name=tool, action={"include_screenshot": True})
    seen = engine._event("ObservationEvent", "environment", tool_name=tool,
                         observation={"content": [{"type": "text", "text": STATE}], "is_error": False, "screenshot_data": data})
    seen["id"] = key
    engine.conversations[conversation]["events"] += [step, seen]
    engine.conversations[conversation]["status"] = "finished"


def test_the_page_gets_the_picture_of_a_page_as_a_still_png_and_only_its_owner_does(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            conversation = (await start(hub, owner)).json()["id"]
            add_shot(hub, conversation, base64.b64encode(PNG).decode())
            items = (await owner.get(f"/hub/api/conversations/{conversation}/events")).json()["items"]
            assert [(i["kind"], i.get("browser")) for i in items] == [("user", None), ("tool", True), ("result", True)]
            assert items[1]["text"] == "browser: take a picture of the page" and items[2]["shot"] == SHOT_ID
            answer = await owner.get(f"/hub/api/conversations/{conversation}/shots/{SHOT_ID}")
            assert answer.status_code == 200 and answer.content == PNG and answer.headers["content-type"] == "image/png"
            assert "sandbox" in answer.headers["content-security-policy"] and answer.headers["x-content-type-options"] == "nosniff"
            assert answer.headers["cache-control"] == "no-store"
            before = len(hub.engine.calls)
            other = await guest.get(f"/hub/api/conversations/{conversation}/shots/{SHOT_ID}")
            assert other.status_code == 404 and len(hub.engine.calls) == before  # not theirs: the engine is not even asked
            async with hub.client() as nobody:
                assert (await nobody.get(f"/hub/api/conversations/{conversation}/shots/{SHOT_ID}")).status_code == 401

    run(scenario())


@pytest.mark.parametrize("data, key, status", [
    (base64.b64encode(b"<html><script>alert(1)</script>").decode(), SHOT_ID, 415),   # not a PNG: never shown
    (base64.b64encode(b"GIF89a" + b"x" * 20).decode(), SHOT_ID, 415),
    ("not base64 !!", SHOT_ID, 404),
    ("", SHOT_ID, 404),
])
def test_what_is_not_a_png_is_never_given_as_a_picture(hub, data, key, status):
    async def scenario():
        async with hub.signed() as owner:
            conversation = (await start(hub, owner)).json()["id"]
            add_shot(hub, conversation, data, key=key)
            answer = await owner.get(f"/hub/api/conversations/{conversation}/shots/{key}")
            assert answer.status_code == status and b"script" not in answer.content and KEY not in answer.text

    run(scenario())


def test_an_event_that_is_not_there_or_holds_no_page_or_is_not_an_event_id_gives_no_picture(hub):
    async def scenario():
        async with hub.signed() as owner:
            conversation = (await start(hub, owner)).json()["id"]
            add_shot(hub, conversation, base64.b64encode(PNG).decode(), tool="terminal")  # a picture in a step that is not the browser's
            for name in (SHOT_ID, "99999999-9999-4999-8999-999999999999", "e1"):
                assert (await owner.get(f"/hub/api/conversations/{conversation}/shots/{name}")).status_code == 404
            before = len(hub.engine.calls)
            assert (await owner.get(f"/hub/api/conversations/{conversation}/shots/..%2F..%2Falive")).status_code == 404
            assert len(hub.engine.calls) == before  # what is not an event id never reaches the engine
            hub.engine.fail[("GET", SHOT_ID)] = 500
            answer = await owner.get(f"/hub/api/conversations/{conversation}/shots/{SHOT_ID}")
            assert answer.status_code == 502 and KEY not in answer.text and "secret engine detail" not in answer.text

    run(scenario())


def test_the_system_panel_says_whether_the_agent_has_a_browser(hub, tmp_path):
    async def scenario():
        async with hub.signed() as owner:
            assert (await owner.get("/hub/api/system")).json()["browser"] is True
        plain = Hub(tmp_path / "other")
        try:
            async with plain.signed() as owner:
                assert (await owner.get("/hub/api/system")).json()["browser"] is False
        finally:
            plain.accounts.close()
            plain.conversations.close()

    run(scenario())


def test_a_new_conversation_is_started_with_the_browser_when_it_is_on(hub):
    async def scenario():
        async with hub.signed() as owner:
            conversation = (await start(hub, owner)).json()["id"]
            sent = hub.engine.conversations[conversation]["start"]
            assert sent["agent"]["tools"][-1] == {"name": "browser_tool_set",
                                                  "params": {"enable_default_extensions": False, "user_data_dir": "/tmp/komet-browser/profile"}}
            assert "browser_navigate" in sent["agent"]["persona"]

    run(scenario())


def test_the_engines_browser_is_told_by_policy_to_make_no_calls_of_its_own():
    policy = json.loads((REPO / "services/komet-engine/browser-policy.json").read_text(encoding="utf-8"))
    for name in ("ComponentUpdatesEnabled", "MetricsReportingEnabled", "BackgroundModeEnabled", "SearchSuggestEnabled",
                 "AlternateErrorPagesEnabled", "SpellCheckServiceEnabled", "TranslateEnabled", "UrlKeyedAnonymizedDataCollectionEnabled",
                 "PasswordManagerEnabled", "BrowserNetworkTimeQueriesEnabled", "DomainReliabilityAllowed"):
        assert policy[name] is False, name
    assert policy["SyncDisabled"] is True and policy["SafeBrowsingProtectionLevel"] == 0  # that one sends addresses to its maker
    assert policy["BrowserSignin"] == 0 and policy["NetworkPredictionOptions"] == 2 and policy["ExtensionInstallBlocklist"] == ["*"]
    assert policy["NewTabPageLocation"] == "about:blank" and policy["HomepageLocation"] == "about:blank"
    dockerfile = (REPO / "services/komet-engine/Dockerfile").read_text(encoding="utf-8")
    assert "COPY --chown=root:root --chmod=0555 services/komet-engine/browser-policy.json /etc/chromium/policies/managed/komet.json" in dockerfile
    assert dockerfile.rstrip().endswith("USER openhands")  # the policy is not the agent's to change


def test_the_browser_is_off_unless_turned_on_and_its_library_is_told_to_report_nothing():
    stack = yaml.safe_load((REPO / "compose/docker-compose.hub.yml").read_text(encoding="utf-8"))
    core, engine = stack["services"]["komet-core"]["environment"], stack["services"]["komet-engine"]["environment"]
    assert core["KOMET_HUB_BROWSER"] == "${KOMET_HUB_BROWSER:-0}"
    assert engine["ANONYMIZED_TELEMETRY"] == "false" and engine["BROWSER_USE_CLOUD_SYNC"] == "false"
    script = (REPO / "scripts/hub/komet-hub.sh").read_text(encoding="utf-8")
    assert "browser)" in script and "KOMET_HUB_BROWSER=%s" in script and 'die "browser on | off"' in script


def test_the_page_has_a_browser_tab_that_shows_a_picture_by_address_and_puts_nothing_of_a_page_in_as_markup():
    page = (REPO / "services/komet-core/komet/hub/static/index.html").read_text(encoding="utf-8")
    code = (REPO / "services/komet-core/komet/hub/static/hub.js").read_text(encoding="utf-8")
    assert 'id="tab-browser"' in page and 'id="browser-panel"' in page and 'id="sys-browser"' in page
    assert '"/shots/"+encodeURIComponent(item.shot)' in code and "innerHTML" not in code and "insertAdjacentHTML" not in code
    assert 'add(transcript,"msg shot","")' in code  # the picture is also shown in the conversation, where it was asked for
