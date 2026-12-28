"""Finding conversations and projects, and a conversation's name, pin and deletion: the account's own and no other's."""
import asyncio
import json
import re
import sqlite3
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, Hub

import komet.hub
from komet.hub.store import ASKED, PINNED, TITLE, WORDS, ConversationRefused, ConversationStore, words_of

STATIC = Path(komet.hub.__file__).resolve().parent / "static"
PAGE = (STATIC / "index.html").read_text(encoding="utf-8")
SCRIPT = (STATIC / "hub.js").read_text(encoding="utf-8")
STYLE = (STATIC / "hub.css").read_text(encoding="utf-8")
HOSTILE = '<img src=x onerror="alert(1)">'


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path, keep=True)
    yield made
    made.accounts.close()
    made.conversations.close()


@pytest.fixture
def store(tmp_path):
    times = iter(range(1, 10_000))
    made = ConversationStore(tmp_path / "c.sqlite", clock=lambda: float(next(times)))
    yield made
    made.close()


def run(coroutine):
    return asyncio.run(coroutine)


def titles(found):
    return [row["title"] for row in found["conversations"]]


async def begin(hub, client, text="Hello.", **more):
    made = await client.post("/hub/api/conversations", json={"text": text, **more}, headers=BROWSER)
    assert made.status_code == 201, made.text
    return made.json()["id"]


# --- finding

def test_a_search_finds_titles_that_hold_every_word_newest_first(store):
    for text in ("Plan the garden", "Garden shed: a plan", "Taxes", "ÜBER the garden"):
        store.create("a1", text)
    assert titles(store.find("a1", "GARDEN plan")) == ["Garden shed: a plan", "Plan the garden"]
    assert titles(store.find("a1", "über")) == ["ÜBER the garden"]  # capitals beyond A to Z too
    assert titles(store.find("a1", "garden taxes")) == []
    assert titles(store.find("a1", "  ")) == ["ÜBER the garden", "Taxes", "Garden shed: a plan", "Plan the garden"]


def test_signs_that_mean_something_to_a_database_are_only_letters_in_a_search(store):
    for text in ("100% done", "snake_case", "O'Brien; DROP TABLE conversations", "plain"):
        store.create("a1", text)
    assert titles(store.find("a1", "%")) == ["100% done"] and titles(store.find("a1", "_")) == ["snake_case"]
    assert titles(store.find("a1", "o'brien;")) == ["O'Brien; DROP TABLE conversations"] and titles(store.find("a1", "' OR 1=1 --")) == []
    assert len(store.list("a1")) == 4


def test_a_search_finds_projects_by_name_and_only_when_something_was_typed(store):
    made = store.add_project("a1", "House move", "Has the word garden in its lines.")
    assert store.find("a1", "house")["projects"] == [{"id": made["id"], "name": "House move"}]
    assert store.find("a1", "")["projects"] == [] and store.find("a1", "garden")["projects"] == []  # its lines are not looked at


def test_another_accounts_conversations_and_projects_are_never_found(store):
    store.create("a1", "Secret garden")
    store.add_project("a1", "Secret project")
    for text in ("secret", "", "garden"):
        assert store.find("a2", text) == {"conversations": [], "projects": [], "more": False}


def test_a_search_reads_and_gives_only_so_much(store):
    for number in range(25):
        store.create("a1", f"Note {number}")
    found = store.find("a1", "note")
    assert len(found["conversations"]) == 20 and found["more"] is True and titles(found)[0] == "Note 24"
    assert store.find("a1", "note 7")["more"] is False
    assert words_of("a b " * 100) == ["a", "b"] * (WORDS // 2) and words_of("x" * (ASKED + 50)) == ["x" * ASKED]
    assert words_of(None) == [] and words_of(5) == []


# --- names

def test_a_new_name_is_one_line_and_the_first_title_is_kept_for_the_folder(store):
    made = store.create("a1", "First words")
    assert store.rename("a1", made, "  Trip \n to\tthe   sea ")["title"] == "Trip to the sea"
    assert store.rename("a1", made, "Again")["first"] == "First words" and store.find("a1", "first")["conversations"] == []
    assert store.rename("a1", made, "x" * TITLE)["title"] == "x" * TITLE


@pytest.mark.parametrize("bad", ["", "   ", "\n\t", "\x00\x1b", "x" * (TITLE + 1), None, 5, ["a"], "\u202e\u2066", "\u200b", "\ud800"])
def test_a_name_that_shows_nothing_or_is_too_long_is_refused(store, bad):
    made = store.create("a1", "Kept")
    with pytest.raises(ConversationRefused, match=str(TITLE)):
        store.rename("a1", made, bad)
    assert store.owned("a1", made)["title"] == "Kept"


def test_a_name_cannot_turn_the_text_around_it(store):
    made = store.create("a1", "Kept")
    assert store.rename("a1", made, "a\u202egnp.exe")["title"] == "a gnp.exe"
    assert store.rename("a1", made, "\U0001f469\u200d\U0001f52c notes")["title"] == "\U0001f469\u200d\U0001f52c notes"  # a joined character stays whole


# --- pins

def test_twenty_conversations_can_be_pinned_and_the_next_only_when_one_is_let_go(store):
    made = [store.create("a1", f"Note {number}") for number in range(PINNED + 1)]
    other = store.create("a2", "Theirs")
    assert PINNED == 20
    for one in made[:PINNED]:
        assert store.pin("a1", one, True)["pinned"] is True
    with pytest.raises(ConversationRefused, match="Up to 20"):
        store.pin("a1", made[PINNED], True)
    assert store.owned("a1", made[PINNED])["pinned"] is False
    assert store.pin("a1", made[0], True)["pinned"] is True  # pinned already: no refusal
    assert store.pin("a2", other, True)["pinned"] is True  # each account has its own twenty
    store.pin("a1", made[0], False)
    assert store.pin("a1", made[PINNED], True)["pinned"] is True


def test_a_pinned_conversation_is_listed_however_old_and_the_order_stays_by_age(store):
    old = store.create("a1", "Old")
    for number in range(5):
        store.create("a1", f"New {number}")
    assert [row["title"] for row in store.list("a1", limit=2)] == ["New 4", "New 3"]
    store.pin("a1", old, True)
    assert [(row["title"], row["pinned"]) for row in store.list("a1", limit=2)] == [("New 4", False), ("New 3", False), ("Old", True)]
    made = store.add_project("a1", "House")
    assert store.list("a1", project=made["id"]) == [] and store.list("a2") == []  # a pin brings nothing into another list


def test_another_accounts_conversation_is_neither_renamed_nor_pinned(store):
    made = store.create("a1", "Mine")
    assert store.rename("a2", made, "Stolen") is None and store.pin("a2", made, True) is None and store.pin("a2", None, True) is None
    row = store.owned("a1", made)
    assert row["title"] == "Mine" and row["pinned"] is False


# --- stores from before

@pytest.mark.parametrize("columns", ["", ", project TEXT", ", project TEXT, pinned REAL"])
def test_a_store_from_before_names_and_pins_is_carried_over(tmp_path, columns):
    """The third is one whose first start with this version was cut off between the two new columns."""
    path = tmp_path / "c.sqlite"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE conversations (id TEXT PRIMARY KEY, account TEXT NOT NULL, title TEXT NOT NULL, created REAL NOT NULL, "
                      f"state TEXT NOT NULL CHECK (state IN ('starting', 'ready', 'uncertain')){columns});"
                      "INSERT INTO conversations (id, account, title, created, state) VALUES ('c1', 'a1', 'Old one', 1.0, 'ready');")
    old.commit()
    old.close()
    for _ in range(2):  # and a second start changes nothing
        store = ConversationStore(path)
        row = store.owned("a1", "c1")
        assert (row["title"], row["first"], row["pinned"]) == ("Old one", "Old one", False) and titles(store.find("a1", "old")) == ["Old one"]
        store.close()
    store = ConversationStore(path)
    store.rename("a1", "c1", "New name")
    store.pin("a1", "c1", True)
    store.close()
    store = ConversationStore(path)
    row = store.owned("a1", "c1")
    assert (row["title"], row["first"], row["pinned"]) == ("New name", "Old one", True)
    # What the version before this one asks for still works, so `komet-hub.sh back` finds its list.
    assert store._db.execute("SELECT id, title, created, state, project FROM conversations").fetchall() == [("c1", "New name", 1.0, "ready", None)]
    store.close()


# --- the gateway

def test_search_gives_the_accounts_own_and_nobody_elses_through_the_gateway(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest, hub.client() as nobody:
            mine = await begin(hub, owner, "Garden plan")
            await owner.post("/hub/api/projects", json={"name": "Garden", "about": ""}, headers=BROWSER)
            asked = len(hub.engine.calls)
            found = (await owner.get("/hub/api/search", params={"q": "garden"})).json()
            assert [row["id"] for row in found["conversations"]] == [mine] and [row["name"] for row in found["projects"]] == ["Garden"]
            assert "account" not in found["conversations"][0] and "first" not in found["conversations"][0]
            # the answer now has what was said too (tests/test_hub_words.py), and that of another account is as empty
            assert (await guest.get("/hub/api/search", params={"q": "garden"})).json() == {
                "conversations": [], "projects": [], "more": False, "said": [], "said_more": False, "reading": False}
            assert (await guest.get("/hub/api/search")).json()["conversations"] == []
            assert (await nobody.get("/hub/api/search", params={"q": "garden"})).status_code == 401
            assert (await owner.get("/hub/api/search", params={"q": "garden"}, headers={"host": "evil.example"})).status_code in (400, 403, 421)
            assert len(hub.engine.calls) == asked  # the engine is not asked

    run(scenario())


def test_a_conversation_is_renamed_and_pinned_by_its_owner_alone(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest, hub.client() as nobody:
            mine = await begin(hub, owner, "First words")
            address = f"/hub/api/conversations/{mine}"
            assert (await owner.put(address, json={"title": " Trip  plan "}, headers=BROWSER)).json() == \
                {"id": mine, "title": "Trip plan", "pinned": False}
            assert (await owner.put(address, json={"pinned": True}, headers=BROWSER)).json() == {"id": mine, "title": "Trip plan", "pinned": True}
            for body in ({"title": "Stolen"}, {"pinned": False}):
                assert (await guest.put(address, json=body, headers=BROWSER)).status_code == 404
                assert (await nobody.put(address, json=body, headers=BROWSER)).status_code == 401
                assert (await owner.put(address, json=body, headers={**BROWSER, "origin": "http://evil.example"})).status_code == 403
            for body in ({}, {"pinned": "yes"}, {"pinned": 1}, {"title": ""}, {"title": 5}, {"title": "x" * 81}, {"title": "Both", "pinned": False}):
                assert (await owner.put(address, json=body, headers=BROWSER)).status_code == 400, body
            row = (await owner.get("/hub/api/conversations")).json()["conversations"][0]
            assert (row["title"], row["pinned"]) == ("Trip plan", True)
            assert (await owner.get(address + "/files")).json()["folder"] == f"First words ({mine[:6]})"  # its folder on the computer keeps its name

    run(scenario())


def test_the_twenty_first_pin_is_refused_in_words(hub):
    async def scenario():
        async with hub.signed() as owner:
            made = [await begin(hub, owner, f"Note {number}") for number in range(PINNED + 1)]
            answers = [await owner.put(f"/hub/api/conversations/{one}", json={"pinned": True}, headers=BROWSER) for one in made]
            assert [answer.status_code for answer in answers] == [200] * PINNED + [400]
            assert answers[-1].json()["error"] == "Up to 20 conversations can be pinned. Unpin one first."

    run(scenario())


def test_a_hostile_title_is_kept_and_given_as_it_is_written(hub):
    async def scenario():
        async with hub.signed() as owner:
            mine = await begin(hub, owner)
            assert (await owner.put(f"/hub/api/conversations/{mine}", json={"title": HOSTILE}, headers=BROWSER)).json()["title"] == HOSTILE
            answer = await owner.get("/hub/api/search", params={"q": "onerror"})
            assert answer.headers["content-type"].startswith("application/json") and answer.json()["conversations"][0]["title"] == HOSTILE

    run(scenario())


def test_a_conversation_at_work_is_deleted_only_when_the_request_says_to_stop_it(hub):
    async def scenario():
        async with hub.signed() as owner, hub.signed("guest@example.org") as guest:
            mine = await begin(hub, owner)
            address = f"/hub/api/conversations/{mine}"
            hub.engine.conversations[mine]["status"] = "running"
            for more in ("", "?working=", "?working=yes", "?working=true"):
                answer = await owner.delete(address + more, headers=BROWSER)
                assert answer.status_code == 409
                assert answer.json() == {"error": "KOMET is working in that conversation. Stop it first.", "working": True}
            assert mine in hub.engine.conversations and "removed" not in hub.engine.__dict__
            assert (await guest.delete(address + "?working=stop", headers=BROWSER)).status_code == 404 and mine in hub.engine.conversations
            assert (await owner.delete(address + "?working=stop", headers=BROWSER)).json()["removed"] is True
            assert mine not in hub.engine.conversations and (await owner.get("/hub/api/conversations")).json()["conversations"] == []

    run(scenario())


def test_a_conversation_the_engine_has_lost_can_be_deleted_and_one_it_cannot_say_about_stays(hub):
    async def scenario():
        async with hub.signed() as owner:
            lost, unsure = await begin(hub, owner, "Lost"), await begin(hub, owner, "Unsure")
            del hub.engine.conversations[lost]
            assert (await owner.delete(f"/hub/api/conversations/{lost}", headers=BROWSER)).status_code == 200
            hub.engine.fail[("GET", unsure)] = "down"
            assert (await owner.delete(f"/hub/api/conversations/{unsure}", headers=BROWSER)).status_code >= 500
            assert [row["title"] for row in (await owner.get("/hub/api/conversations")).json()["conversations"]] == ["Unsure"]

    run(scenario())


# --- the page

def part(start, end):
    return SCRIPT[SCRIPT.index(start):SCRIPT.index(end, SCRIPT.index(start))]


def test_the_palette_is_a_dialog_with_a_field_that_says_which_row_is_chosen():
    dialog = PAGE[PAGE.index('<dialog id="find"'):PAGE.index("</dialog>", PAGE.index('<dialog id="find"'))]
    for word in ('aria-label="', 'role="combobox"',
                 'aria-controls="find-list"', 'aria-autocomplete="list"', 'id="find-list" role="listbox"', 'role="status"'):
        assert word in dialog, word
    assert 'id="find-open" aria-haspopup="dialog"' in PAGE and 'id="row-menu" role="menu"' in PAGE
    assert PAGE.count('role="menuitem" id="row-') == 7  # Rename, Pin, Delete, and asked for since: Fork chat, Move, Take out, Export
    code = part("async function findNow", "function findOpen")
    for word in ('setAttribute("role","group")', 'setAttribute("role","option")', '"aria-selected"', '"aria-activedescendant"', '"aria-expanded"'):
        assert word in code, word


def test_titles_reach_the_page_as_text_only():
    code = part("function listRow", "async function submit") + part("let rowAt=null", "const mac=")
    assert "label.textContent=row.label" in code and "button.textContent=name" in code and "box.value=row.title" in code
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                   "DOMParser", "createContextualFragment", "confirm(", "prompt("):
        assert banned not in code, banned


def test_the_page_stops_the_work_only_after_a_second_question():
    code = part("async function deleteRow", "for(const [id,does]")
    first, second = code.index('!=="delete")return'), code.index('!=="stop")return')
    assert first < code.index('call("DELETE",address)}') < second < code.index('"?working=stop"') and SCRIPT.count("working=stop") == 1


def test_the_menu_offers_a_move_only_where_there_is_somewhere_to_go():  # it offered none until a move could be done safely (moves.py)
    menu = PAGE[PAGE.index('<div id="row-menu"'):PAGE.index("</div>", PAGE.index('<div id="row-menu"'))]
    assert re.findall(r">([^<>]+)</button>", menu) == ["Rename", "Pin to top", "Fork chat", "Move to project…", "Take out of the project…",
                                                       "Export as Markdown", "Delete"]  # Export: the terminal had it, the page did not
    assert '$("row-move").hidden=!movesTo(at.row).length;$("row-out").hidden=!at.row.project;' in SCRIPT
    assert "!one.archived&&one.id!==row.project" in SCRIPT and 'querySelectorAll("button:not([hidden])")' in SCRIPT  # the arrow keys pass over them


def test_every_shortcut_needs_a_key_that_typing_does_not_use():
    code = SCRIPT[SCRIPT.index("const mac="):]
    code = code[:code.index("\n});\n")]
    assert "event.ctrlKey" in code and "event.metaKey" in code and "event.altKey)return" in code and "event.isComposing" in code
    assert set(re.findall(r'key==="(.)"', code)) == {"k", "o", ","}
    assert code.index("if(!does)return;") < code.index("event.preventDefault();")  # any other key goes where it went before
    listed = PAGE[PAGE.index('<dl id="keys"'):PAGE.index("</dl>", PAGE.index('<dl id="keys"'))]
    for keys in ("<kbd>Ctrl</kbd> <kbd>K</kbd>", "<kbd>Ctrl</kbd> <kbd>Shift</kbd> <kbd>O</kbd>", "<kbd>Ctrl</kbd> <kbd>,</kbd>", "<kbd>Esc</kbd>"):
        assert keys in listed, keys
    assert 'data-part="shortcuts">Shortcuts</button>' in PAGE


def test_the_palette_and_the_menu_take_their_colours_from_the_look():
    rules = [line for line in STYLE.splitlines() if line.startswith(("#find", ".find-", "#row-", "kbd", "#keys", "#list button.more", "#list .rename"))]
    assert len(rules) >= 25
    for rule in rules:
        assert not re.search(r"#[0-9a-f]{3,8}\b|rgba?\(|url\(", rule.split("{", 1)[1]), rule


def test_a_search_is_not_written_into_the_page_address_or_kept_by_the_browser():
    assert json.dumps("api/search?q=")[1:-1] in SCRIPT and "history.pushState" not in SCRIPT and "localStorage" not in SCRIPT
