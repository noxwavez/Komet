"""What a person chose about the page: kept per account by komet-core, from fixed lists, and nothing else."""
import asyncio
import json
import re
import sqlite3

import pytest
from test_hub_gateway import BROWSER, Hub

from komet.hub import accounts as accounts_module
from komet.hub.settings import CHOICES, PLACES, WORDS, SettingsRefused, SettingsStore, wishes

# `project`: the project the page was showing is kept with the choices, and it starts as none.
FIRST = {"theme": "dark", "text": "normal", "motion": "full", "work": "auto", "steps": "folded", "thoughts": True, "dictate": True, "enter": "send",
         "project": "",
         # more of the look to choose, and how KOMET speaks
         "accent": "theme", "font": "sans", "width": "normal", "spacing": "normal", "bubble": "round", "orb": "sphere", "terminal": "theme",
         "code": "folded", "length": "normal", "tone": "normal", "called": "", "greeting": "", "about": "",
         # a program KOMET wrote is checked a second time unless the person says no
         "recheck": True}


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def test_until_something_is_chosen_the_first_of_each_list_holds(tmp_path):
    store = SettingsStore(tmp_path / "settings.sqlite")
    # Every setting has a first value: the choices from their lists, and the place the page was (not a list, so it is beside them).
    assert store.get("a") == FIRST and set(CHOICES) | set(PLACES) | set(WORDS) == set(FIRST) and not set(CHOICES) & set(PLACES)


def test_a_choice_is_kept_for_its_account_and_is_there_after_a_restart(tmp_path):
    store = SettingsStore(tmp_path / "settings.sqlite")
    assert store.put("a", {"text": "large", "thoughts": False}) == FIRST | {"text": "large", "thoughts": False}
    assert store.put("a", {"enter": "newline"})["text"] == "large"  # one choice does not undo another
    assert store.get("b") == FIRST
    store.close()
    again = SettingsStore(tmp_path / "settings.sqlite")
    assert again.get("a") == FIRST | {"text": "large", "thoughts": False, "enter": "newline"}


def test_a_choice_kept_by_an_earlier_komet_that_is_gone_now_is_passed_over(tmp_path):
    # A choice that KOMET no longer offers may stand in an account's row still: that is not an error and is not given out.
    store = SettingsStore(tmp_path / "settings.sqlite")
    store.put("a", {"text": "large"})
    store.close()
    db = sqlite3.connect(tmp_path / "settings.sqlite")
    db.execute("UPDATE settings SET choices=? WHERE account='a'", (json.dumps({"text": "large", "speak": True, "voice": "bm_george"}),))
    db.commit()
    db.close()
    again = SettingsStore(tmp_path / "settings.sqlite")
    assert again.get("a") == FIRST | {"text": "large"}
    assert again.put("a", {"motion": "calm"}) == FIRST | {"text": "large", "motion": "calm"}
    for gone in ({"speak": True}, {"voice": "any"}):
        with pytest.raises(SettingsRefused):
            again.put("a", gone)


@pytest.mark.parametrize("change", [
    {}, None, [], "text", {"colour": "red"}, {"text": "huge"}, {"text": None}, {"thoughts": 1}, {"thoughts": "true"}, {"thoughts": 0},
    {"dictate": "off"},
    {"voice": "any"}, {"speak": True},
    {"called": "x" * 41}, {"called": "a\nb"}, {"about": 5}, {"about": "x" * 1501}, {"greeting": "\x1b[2J"},
    {"motion": True}, {"text": "large", "work": "sideways"},
])
def test_what_is_not_on_the_lists_is_refused_and_nothing_of_it_is_kept(tmp_path, change):
    store = SettingsStore(tmp_path / "settings.sqlite")
    with pytest.raises(SettingsRefused):
        store.put("a", change)
    assert store.get("a") == FIRST  # all of a change or none: "large" was not kept beside the refused "sideways"


def test_the_look_is_dark_until_chosen_and_one_of_the_list(tmp_path):
    store = SettingsStore(tmp_path / "settings.sqlite")
    assert CHOICES["theme"] == ("dark", "grey", "light", "system", "black", "paper", "forest", "plum") and store.get("a")["theme"] == "dark"
    for look in ("grey", "light", "system", "black", "paper", "forest", "plum", "dark"):
        assert store.put("a", {"theme": look})["theme"] == look
    for refused in ("blue", "Dark", "", None, True, "auto"):
        with pytest.raises(SettingsRefused):
            store.put("a", {"theme": refused})
    assert store.get("a")["theme"] == "dark" and store.get("b")["theme"] == "dark"


def test_a_kept_value_that_is_no_longer_on_the_lists_is_not_given(tmp_path):
    store = SettingsStore(tmp_path / "settings.sqlite")
    store._db.execute("INSERT INTO settings (account, choices) VALUES ('a', '{\"text\": \"giant\", \"motion\": \"calm\", \"old\": 1}')")
    store._db.execute("INSERT INTO settings (account, choices) VALUES ('b', 'not json')")
    assert store.get("a") == FIRST | {"motion": "calm"} and store.get("b") == FIRST
    assert store.put("a", {"enter": "newline"}) == FIRST | {"motion": "calm", "enter": "newline"}


def test_the_page_reads_and_changes_its_accounts_settings_and_no_one_elses(hub):
    async def scenario():
        async with hub.signed() as client:
            data = (await client.get("/hub/api/settings")).json()
            assert data["settings"] == FIRST and "voice" not in data["choices"] and data["choices"]["thoughts"] == [True, False]
            changed = await client.put("/hub/api/settings", json={"motion": "off", "thoughts": False}, headers=BROWSER)
            assert changed.status_code == 200 and changed.json()["settings"] == FIRST | {"motion": "off", "thoughts": False}
            refused = await client.put("/hub/api/settings", json={"motion": "sideways"}, headers=BROWSER)
            assert refused.status_code == 400 and refused.json() == {"error": "That setting cannot be set to that."}
            unknown = await client.put("/hub/api/settings", json={"admin": True}, headers=BROWSER)
            assert unknown.status_code == 400 and unknown.json() == {"error": "That is not one of KOMET's settings."}
            # a change comes from the hub page or not at all, as every other change does
            assert (await client.put("/hub/api/settings", json={"text": "large"}, headers={"content-type": "application/json"})).status_code == 403
            elsewhere = {**BROWSER, "origin": "http://evil.example"}
            assert (await client.put("/hub/api/settings", json={"text": "large"}, headers=elsewhere)).status_code == 403
            assert (await client.get("/hub/api/settings")).json()["settings"] == FIRST | {"motion": "off", "thoughts": False}
        async with hub.signed("guest@example.org") as guest:
            assert (await guest.get("/hub/api/settings")).json()["settings"] == FIRST
        async with hub.client() as nobody:
            assert (await nobody.get("/hub/api/settings")).status_code == 401
            assert (await nobody.put("/hub/api/settings", json={"text": "large"}, headers=BROWSER)).status_code == 401

    asyncio.run(scenario())


def test_the_page_has_one_view_a_menu_under_its_name_and_settings(hub):
    async def scenario():
        async with hub.client() as client:
            page, script = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text
        menu = page.split('id="menu"')[1].split("</div>")[0]
        for item in ("settings-open", "projects-open", "memory-open", "system-open", "signout"):
            assert f'id="{item}"' in menu, item
        assert 'aria-haspopup="menu"' in page and "<header" not in page and "Companion" not in page
        for key in CHOICES:
            assert f'data-key="{key}"' in page or f'data-pick="{key}"' in page, key
        for key, most in WORDS.items():
            assert re.search(rf'data-words="{key}"[^>]*maxlength="{most}"', page), key
        for key, value in CHOICES.items():  # every value can be chosen: an option of the list, or a tile made by hub.js
            for one in value:
                assert isinstance(one, bool) or f'<option value="{one}">' in page or f'["{one}","' in script, (key, one)
        assert 'call("PUT","api/settings",{[key]:value})' in script and "prefs[key]=before" in script  # a refused choice is taken back
        # The terminal opens by itself only while KOMET works. Changed with remote access: on a phone the Work panel is a sheet
        # over the whole page, so there it does not open by itself (it would hide the answer) and the Work button lights up
        # instead. On a wider window nothing changed.
        assert 'if(prefs.work==="auto"&&!workShut&&!small.matches)showWork(true);else $("work-toggle").classList.add("fresh")' in script
        assert 'const small=matchMedia("(max-width:760px)")' in script and 'if(prefs.work==="open"&&!small.matches)showWork(true)' in script

    asyncio.run(scenario())


def test_the_persons_own_words_are_kept_and_what_they_wish_is_told_to_new_conversations_only(hub):
    assert wishes(FIRST) == ""  # nothing chosen, nothing said: the persona is what it was
    said = wishes(FIRST | {"called": "Robin", "length": "short", "tone": "teacher", "about": "I study databases."})
    assert "likes to be called Robin" in said and "Keep answers short" in said and "patient teacher" in said and said.endswith("I study databases.")

    def started():
        return [body for method, path, body in hub.engine.calls if method == "POST" and path == "/api/conversations"]

    async def scenario():
        async with hub.signed() as client:
            async def start():
                assert (await client.post("/hub/api/conversations", json={"text": "Hello"}, headers=BROWSER)).status_code == 201
                return json.dumps(started()[-1]["agent"])
            assert "HOW THE PERSON LIKES IT" not in await start()
            answer = await client.put("/hub/api/settings", json={"about": "I study databases.\nKeep SQL simple.", "tone": "direct"}, headers=BROWSER)
            assert answer.status_code == 200 and answer.json()["settings"]["about"].endswith("Keep SQL simple.")
            told = await start()
            assert "HOW THE PERSON LIKES IT" in told and "Keep SQL simple." in told and "plainly and directly" in told
        async with hub.signed("guest@example.org") as guest:  # another account's words are its own
            await guest.post("/hub/api/conversations", json={"text": "Hello"}, headers=BROWSER)
            assert "databases" not in json.dumps(started()[-1]["agent"])

    asyncio.run(scenario())


def test_the_microphone_is_an_icon_that_can_be_switched_off_and_dictation_can_be_tried(hub):
    async def scenario():
        async with hub.client() as client:
            page, script = (await client.get("/hub/")).text, (await client.get("/hub/hub.js")).text
        mic = page.split('id="mic"')[1].split("</button>")[0]
        assert 'class="icon"' in mic and "<svg" in mic and 'aria-label="Dictate"' in mic and 'aria-pressed="false"' in mic
        part = page.split('data-part="dictation"')[-1].split("</section>")[0]
        for piece in ('data-key="dictate"', 'id="try-mic"', 'id="try-text"', "no dictation service", "in English", "is not kept"):
            assert piece in part, piece
        assert "const on=hears&&prefs.dictate!==false" in script and '$("mic").textContent' not in script  # the icon is never written over
        assert CHOICES["dictate"][0] is True  # on until the person switches it off

    asyncio.run(scenario())


def test_folders_are_asked_for_by_word_or_name_and_never_by_path(hub):
    async def scenario():
        async with hub.client() as client:
            page, more = (await client.get("/hub/")).text, (await client.get("/hub/more.js")).text
        for ident in ("home-open", "outputs-open", "files-folder"):
            assert "hidden" in page.split(f'id="{ident}"')[1].split(">")[0], ident  # no button until it is known to do something
        asked = set(re.findall(r'askFor\(("[^;}]+?)\)[;}]', more))
        assert asked == {'"folder","of="+what', '"folder","into="+encodeURIComponent(name)', '"has","into="+encodeURIComponent(name)'}

    asyncio.run(scenario())
