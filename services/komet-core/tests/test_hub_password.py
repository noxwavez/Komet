"""The account's own password change: by giving the one it has, counted like a sign-in, and every sign-in ends."""
import asyncio
from pathlib import Path

import pytest
from test_hub_gateway import BROWSER, PASSWORD, Hub

from komet.hub import accounts as accounts_module
from komet.hub.accounts import AccountError, AccountStore

NEW = "a new long password 9"
STATIC = Path(accounts_module.__file__).parent / "static"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def hub(tmp_path):
    made = Hub(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def test_the_store_changes_it_only_for_the_right_current_password_and_ends_every_session(tmp_path):
    store = AccountStore(tmp_path / "accounts.sqlite")
    store.add("owner@example.org", PASSWORD)
    _, token = store.sign_in("owner@example.org", PASSWORD)
    assert store.change_password("owner@example.org", "wrong password 1", NEW) is False
    assert store.session(token) is not None and store.sign_in("owner@example.org", NEW) is None
    with pytest.raises(AccountError) as refused:
        store.change_password("owner@example.org", PASSWORD, "short")
    assert "short" not in str(refused.value)
    assert store.change_password("owner@example.org", PASSWORD, NEW) is True
    assert store.session(token) is None and store.sign_in("owner@example.org", PASSWORD) is None
    assert store.sign_in("owner@example.org", NEW) is not None
    store.close()


def test_wrong_guesses_of_the_current_password_lock_like_wrong_sign_ins(tmp_path):
    store = AccountStore(tmp_path / "accounts.sqlite")
    store.add("owner@example.org", PASSWORD)
    for _ in range(accounts_module.NAME_FAILURES):
        assert store.change_password("owner@example.org", "wrong password 1", NEW) is False
    assert store.change_password("owner@example.org", PASSWORD, NEW) is False  # closed for a while, even for the right one
    assert store.sign_in("owner@example.org", NEW) is None
    store.close()


def test_the_page_changes_the_password_and_is_signed_out_everywhere(hub):
    async def run():
        async with hub.signed() as other, hub.signed() as client:
            wrong = await client.post("/hub/api/password", json={"current": "wrong password 1", "new": NEW}, headers=BROWSER)
            same = await client.post("/hub/api/password", json={"current": PASSWORD, "new": PASSWORD}, headers=BROWSER)
            short = await client.post("/hub/api/password", json={"current": PASSWORD, "new": "short"}, headers=BROWSER)
            assert (wrong.status_code, same.status_code, short.status_code) == (403, 400, 400)
            assert wrong.json()["error"] == "The current password was not accepted." and "short" not in short.text
            assert (await client.get("/hub/api/me")).status_code == 200  # nothing changed so far
            done = await client.post("/hub/api/password", json={"current": PASSWORD, "new": NEW}, headers=BROWSER)
            assert done.status_code == 200 and done.json() == {"changed": True} and NEW not in done.text
            assert (await client.get("/hub/api/me")).status_code == 401 and (await other.get("/hub/api/me")).status_code == 401
            old = await client.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=BROWSER)
            new = await client.post("/hub/api/login", json={"name": "owner@example.org", "password": NEW}, headers=BROWSER)
            assert (old.status_code, new.status_code) == (401, 200)
    asyncio.run(run())


def test_only_a_signed_in_page_of_this_hub_may_ask(hub):
    async def run():
        async with hub.client() as stranger:
            asked = await stranger.post("/hub/api/password", json={"current": PASSWORD, "new": NEW}, headers=BROWSER)
            assert asked.status_code == 401
        async with hub.signed() as client:
            elsewhere = {"origin": "http://evil.example", "content-type": "application/json"}
            assert (await client.post("/hub/api/password", json={"current": PASSWORD, "new": NEW}, headers=elsewhere)).status_code == 403
            assert (await client.get("/hub/api/me")).status_code == 200
    asyncio.run(run())


def test_the_page_has_the_form_and_sends_the_passwords_once():
    page, script = (STATIC / "index.html").read_text(encoding="utf-8"), (STATIC / "hub.js").read_text(encoding="utf-8")
    for marker in ('<form id="password-form">', 'id="pw-current" autocomplete="current-password"',
                   'id="pw-new" autocomplete="new-password" minlength="10"', 'id="pw-again"', 'id="pw-go"'):
        assert marker in page, marker
    assert 'await call("POST","api/password",{current:$("pw-current").value,new:$("pw-new").value});' in script
    assert 'event.target.reset();$("settings").close();' in script and "The two new passwords differ." in script
