"""Remote access at the gateway: a second door that the server alone marks, with its own address, cookie, sign-ins and lockout.

The far device's request reaches komet-core through Tailscale's program on this computer, which passes on the Host
header as the far device wrote it. So nothing here may take a header's word for where a request came from: these
cases send every header a far device could send, through each door, and look at what the door decided."""
import asyncio
import io
import sqlite3

import httpx
import pytest
from fastapi import FastAPI
from test_hub_gateway import BROWSER, KEY, ORIGIN, PASSWORD, FakeEngine

from komet.hub import accounts as accounts_module
from komet.hub.accounts import AccountStore
from komet.hub.app import COOKIE, create_hub, origins, remote_origin
from komet.hub.door import MARK, RemoteDoor, is_remote
from komet.hub.engine import Engine
from komet.hub.mount import build_hub
from komet.hub.store import ConversationStore

NAME = "laptop.example-net.ts.net"
REMOTE = "https://" + NAME
PHONE = {"origin": REMOTE, "content-type": "application/json"}
WHO = {"name": "owner@example.org", "password": PASSWORD}


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


class Doors:
    """One hub behind its two doors, as komet/main.py serves it: `local` is the listener of this computer, `remote` the
    same app through RemoteDoor. `on=False` is KOMET with remote access off (the remote listener then does not exist;
    the door is built all the same, to show that the hub itself refuses what would come through it)."""

    def __init__(self, tmp_path, on=True):
        self.accounts = AccountStore(tmp_path / "hub" / "accounts.sqlite")
        self.conversations = ConversationStore(tmp_path / "hub" / "conversations.sqlite")
        self.accounts.add("owner@example.org", PASSWORD, admin=True)
        self.accounts.add("guest@example.org", PASSWORD)

        async def system():
            return {"load": 1.0, "cores": 8, "models": []}

        hub = create_hub(accounts=self.accounts, conversations=self.conversations, origin=ORIGIN + ",http://127.0.0.1:3090",
                         engine=Engine("http://komet-engine:8000", KEY, transport=httpx.MockTransport(FakeEngine())),
                         model="komet-gemma-32k", model_url="http://komet-ollama:11434/v1", system=system, remote=REMOTE if on else None,
                         home="/srv/komet")
        self.app = FastAPI()
        self.app.mount("/hub", hub)

        @self.app.get("/health")
        async def health():
            return {"ok": True}

    def local(self, host="localhost:3090"):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://" + host)

    def remote(self, host=NAME):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=RemoteDoor(self.app)), base_url="https://" + host)

    def close(self):
        self.accounts.close()
        self.conversations.close()


@pytest.fixture
def doors(tmp_path):
    made = Doors(tmp_path)
    yield made
    made.close()


def test_a_remote_address_is_this_computers_tailscale_name_over_https_and_nothing_else():
    assert remote_origin(REMOTE) == REMOTE and remote_origin("") is None and remote_origin(None) is None
    for bad in ("http://" + NAME, REMOTE + ":8443", REMOTE + "/", REMOTE + "/hub", "https://user@" + NAME, "https://LAPTOP.example-net.ts.net",
                "https://ts.net", "https://example-net.ts.net", "https://a.b.c.ts.net", "https://laptop.example-net.ts.net.example.org",
                "https://laptop.example-net-ts.net", "https://laptop.example-net.ts.network", "https://localhost", "https://192.0.2.7",
                "https://laptop.example.org", "https://-laptop.example-net.ts.net", REMOTE + "," + REMOTE, "//" + NAME, NAME):
        with pytest.raises(ValueError):
            remote_origin(bad)


def test_the_local_list_still_takes_local_addresses_only():
    with pytest.raises(ValueError):  # the remote address is not one more name on the old list: it has a door of its own
        origins(ORIGIN + "," + REMOTE)


def test_the_page_comes_through_the_remote_door_under_its_own_name_only(doors):
    async def run():
        async with doors.remote() as far:
            assert (await far.get("/hub/")).status_code == 200
            assert (await far.get("/hub/", headers={"host": NAME + ":443"})).status_code == 200
            # what a far device can write into Host to look like this computer, or like a neighbour of the real name
            for host in ("localhost:3090", "127.0.0.1:3090", "localhost", NAME + ":3090", NAME + ".", "x" + NAME, NAME + ".example.org",
                         "laptop.example-net.ts.net.example.org", "other.example-net.ts.net", ""):
                answer = await far.get("/hub/", headers={"host": host})
                assert (answer.status_code, answer.json()) == (403, {"error": "This address is not the hub's."}), host
        async with doors.local() as near:  # and this computer's door does not answer to the remote name
            assert (await near.get("/hub/")).status_code == 200
            assert (await near.get("/hub/", headers={"host": NAME})).status_code == 403
            assert (await near.post("/hub/api/login", json=WHO, headers={"host": NAME, "origin": REMOTE})).status_code == 403
    asyncio.run(run())


def test_with_remote_access_off_nothing_comes_through_the_remote_door(tmp_path):
    made = Doors(tmp_path, on=False)

    async def run():
        async with made.remote() as far:
            for host in (NAME, "localhost:3090"):
                assert (await far.get("/hub/", headers={"host": host})).status_code == 403
                assert (await far.post("/hub/api/login", json=WHO, headers={"host": host, "origin": REMOTE})).status_code == 403
                assert (await far.post("/hub/api/login", json=WHO, headers={"host": host, "origin": ORIGIN})).status_code == 403
                assert (await far.post("/hub/api/login", json=WHO, headers={"host": host, "x-komet-client": "cli"})).status_code == 403
        async with made.local() as near:
            assert (await near.post("/hub/api/login", json=WHO, headers=BROWSER)).status_code == 200
            assert (await near.get("/hub/api/system")).json()["remote"] == {"on": False, "address": None}
    asyncio.run(run())
    assert made.accounts.sessions()[0]["remote"] is False
    made.close()


def test_the_remote_door_lets_through_the_hub_and_nothing_else_of_komet_core(doors):
    async def run():
        async with doors.local() as near:
            assert (await near.get("/health")).status_code == 200
        async with doors.remote() as far:
            for path in ("/health", "/", "/static/x", "/hubx", "/hub.js", "/mcp/x", "/api/login"):
                answer = await far.get(path)
                assert (answer.status_code, answer.text) == (404, "not found"), path
            assert (await far.get("/hub/hub.js")).status_code == 200
    asyncio.run(run())


def test_no_header_makes_a_remote_request_local(doors):
    """Forwarded and identity headers are what a proxy adds and what a far device can also write itself."""
    claims = {"x-forwarded-for": "127.0.0.1", "x-forwarded-host": "localhost:3090", "x-forwarded-proto": "http",
              "forwarded": "for=127.0.0.1;host=localhost:3090", "x-real-ip": "127.0.0.1", "tailscale-user-login": "owner@example.org",
              MARK: "local", "x-komet-door": "local"}

    async def run():
        async with doors.remote() as far:
            assert (await far.post("/hub/api/login", json=WHO, headers={**PHONE, **claims, "host": "localhost:3090"})).status_code == 403
            assert (await far.post("/hub/api/login", json=WHO, headers={**PHONE, **claims, "origin": ORIGIN})).status_code == 403
            answer = await far.post("/hub/api/login", json=WHO, headers={**PHONE, **claims})
            assert answer.status_code == 200
            assert (await far.get("/hub/api/me", headers=claims)).json()["remote"] is True
        assert [row["remote"] for row in doors.accounts.sessions()] == [True]
        async with doors.local() as near:  # and none makes a request at this computer's door remote, or the other way about
            assert (await near.post("/hub/api/login", json=WHO, headers={**BROWSER, MARK: "remote", "x-forwarded-host": NAME})).status_code == 200
            assert (await near.get("/hub/api/me")).json()["remote"] is False
    asyncio.run(run())


def test_the_mark_is_the_servers_own_and_only_the_door_sets_it():
    assert is_remote({MARK: "remote"}) and not is_remote({}) and not is_remote({"headers": [(MARK.encode(), b"remote")]})
    seen = []

    async def inner(scope, receive, send):
        seen.append(scope)

    scope = {"type": "http", "path": "/hub/api/me", "headers": []}
    asyncio.run(RemoteDoor(inner)(scope, None, None))
    assert is_remote(seen[0]) and MARK not in scope  # the request's own scope is not written on: the door hands on a marked copy


def test_the_remote_sign_in_cookie_is_secure_and_the_local_one_is_as_before(doors):
    async def run():
        async with doors.remote() as far:
            cookie = (await far.post("/hub/api/login", json=WHO, headers=PHONE)).headers["set-cookie"].lower()
            assert all(part in cookie for part in ("secure", "httponly", "samesite=strict", "path=/hub", "max-age=604800"))
        async with doors.local() as near:
            cookie = (await near.post("/hub/api/login", json=WHO, headers=BROWSER)).headers["set-cookie"].lower()
            assert "secure" not in cookie and all(part in cookie for part in ("httponly", "samesite=strict", "path=/hub"))
    asyncio.run(run())


def test_where_komets_folder_is_on_the_disk_is_told_at_this_computer_only(doors):
    async def scenario():
        for client, headers, told in ((doors.local(), {"origin": ORIGIN}, "/srv/komet"), (doors.remote(), {"origin": REMOTE}, None)):
            async with client:
                signed = await client.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=headers)
                assert signed.status_code == 200
                me = await client.get("/hub/api/me")
                assert me.json()["home"] == told and (told is not None or "/srv/komet" not in me.text)

    asyncio.run(scenario())


def test_a_page_of_another_site_cannot_act_through_the_remote_door(doors):
    async def run():
        async with doors.remote() as far:
            assert (await far.post("/hub/api/login", json=WHO, headers=PHONE)).status_code == 200
            for origin in ("https://evil.example", "http://" + NAME, REMOTE + ":8443", "https://x" + NAME, ORIGIN, "null"):
                said = {"origin": origin, "content-type": "application/json"}
                answer = await far.post("/hub/api/conversations", json={"text": "hello"}, headers=said)
                assert answer.status_code == 403, origin
            assert (await far.post("/hub/api/conversations", json={"text": "hello"})).status_code == 403  # no Origin, no token of its own
            assert (await far.get("/hub/api/me", headers={"sec-fetch-site": "cross-site"})).status_code == 403
            assert (await far.get("/hub/api/me", headers={"sec-fetch-site": "same-origin"})).status_code == 200
            assert (await far.post("/hub/api/conversations", json={"text": "hello"}, headers=PHONE)).status_code == 201
    asyncio.run(run())


def test_a_sign_in_is_good_only_at_the_door_it_was_made_at(doors):
    async def run():
        async with doors.remote() as far, doors.local() as near:
            far_token = (await far.post("/hub/api/login", json=WHO, headers={"x-komet-client": "cli"})).json()["token"]
            near_token = (await near.post("/hub/api/login", json=WHO, headers={"x-komet-client": "cli"})).json()["token"]
            far.cookies.clear()
            near.cookies.clear()
            for client, token, good in ((far, far_token, 200), (far, near_token, 401), (near, near_token, 200), (near, far_token, 401)):
                assert (await client.get("/hub/api/me", headers={"authorization": "Bearer " + token})).status_code == good
                client.cookies.set(COOKIE, token)
                assert (await client.get("/hub/api/me")).status_code == good
                client.cookies.clear()
            # being refused at the wrong door does not end the sign-in at its own
            assert (await far.get("/hub/api/me", headers={"authorization": "Bearer " + far_token})).status_code == 200
    asyncio.run(run())


def test_the_password_is_not_changed_from_outside_and_a_guess_there_is_not_even_tried(doors):
    change = {"current": PASSWORD, "new": "a new long password 9"}

    async def run():
        async with doors.remote() as far:
            assert (await far.post("/hub/api/login", json=WHO, headers=PHONE)).status_code == 200
            answer = await far.post("/hub/api/password", json=change, headers=PHONE)
            assert (answer.status_code, answer.json()) == (403, {"error": "The password is changed at the computer KOMET runs on."})
            for _ in range(accounts_module.NAME_FAILURES + 1):
                assert (await far.post("/hub/api/password", json={**change, "current": "wrong password 1"}, headers=PHONE)).status_code == 403
            assert (await far.get("/hub/api/me")).status_code == 200  # still signed in: nothing was changed
        async with doors.local() as near:  # no guess was counted anywhere, and at the computer it works as ever
            assert (await near.post("/hub/api/login", json=WHO, headers=BROWSER)).status_code == 200
            assert (await near.post("/hub/api/password", json=change, headers=BROWSER)).status_code == 200
    asyncio.run(run())
    assert doors.accounts._db.execute("SELECT COUNT(*) FROM failures").fetchone()[0] == 0


def test_wrong_sign_ins_from_outside_close_the_remote_door_and_not_this_computers(doors):
    wrong = {"name": "owner@example.org", "password": "wrong password 1"}

    async def run():
        async with doors.remote() as far, doors.local() as near:
            for _ in range(accounts_module.NAME_FAILURES):
                assert (await far.post("/hub/api/login", json=wrong, headers=PHONE)).status_code == 401
            assert (await far.post("/hub/api/login", json=WHO, headers=PHONE)).status_code == 401  # closed for a while, as at any door
            assert (await near.post("/hub/api/login", json=WHO, headers=BROWSER)).status_code == 200  # the owner at his computer is not shut out
            assert (await far.post("/hub/api/login", json=WHO, headers=PHONE)).status_code == 401  # and signing in here did not open it there
    asyncio.run(run())


def test_wrong_sign_ins_at_this_computer_do_not_close_the_remote_door_and_each_door_keeps_the_old_limits(tmp_path):
    clock = [1_800_000_000.0]
    store = AccountStore(tmp_path / "accounts.sqlite", clock=lambda: clock[0])
    store.add("owner@example.org", PASSWORD)
    for _ in range(accounts_module.NAME_FAILURES):
        assert store.sign_in("owner@example.org", "wrong password 1") is None
    assert store.sign_in("owner@example.org", PASSWORD) is None and store.sign_in("owner@example.org", PASSWORD, remote=True) is not None
    for number in range(accounts_module.INSTALL_FAILURES):  # the limit for the whole install holds at the remote door by itself
        assert store.sign_in(f"nobody{number}@example.org", "wrong password 1", remote=True) is None
    assert store.sign_in("owner@example.org", PASSWORD, remote=True) is None
    clock[0] += accounts_module.WINDOW_SECONDS + 1
    assert store.sign_in("owner@example.org", PASSWORD, remote=True) is not None and store.sign_in("owner@example.org", PASSWORD) is not None
    store.close()


def test_the_accounts_sign_ins_are_listed_with_their_door_and_the_remote_ones_can_be_ended(doors):
    async def run():
        async with doors.remote() as far, doors.remote() as other, doors.local() as near, doors.local() as guest:
            assert (await far.post("/hub/api/login", json=WHO, headers=PHONE)).status_code == 200
            assert (await other.post("/hub/api/login", json={**WHO, "name": "guest@example.org"}, headers=PHONE)).status_code == 200
            assert (await near.post("/hub/api/login", json=WHO, headers=BROWSER)).status_code == 200
            assert (await guest.get("/hub/api/sessions")).status_code == 401
            listed = (await near.get("/hub/api/sessions")).json()["sessions"]
            assert sorted((row["remote"], row["this"]) for row in listed) == [(False, True), (True, False)]  # the owner's two; not the guest's
            assert all(set(row) == {"made", "used", "remote", "this"} for row in listed)  # no token, no digest, no name
            seen = (await far.get("/hub/api/sessions")).json()["sessions"]
            assert sorted((row["remote"], row["this"]) for row in seen) == [(False, False), (True, True)]
            assert (await near.post("/hub/api/sessions/end-remote", headers={"origin": "https://evil.example"})).status_code == 403
            assert (await near.post("/hub/api/sessions/end-remote", headers=BROWSER)).json() == {"ended": 1}
            assert (await far.get("/hub/api/me")).status_code == 401 and (await near.get("/hub/api/me")).status_code == 200
            assert (await other.get("/hub/api/me")).status_code == 200  # another account's remote sign-in is not this account's to end
            ended = await other.post("/hub/api/sessions/end-remote", headers=PHONE)  # from outside too: it only closes, itself included
            assert ended.json() == {"ended": 1} and "max-age=0" in ended.headers["set-cookie"].lower()
            assert (await other.get("/hub/api/me")).status_code == 401
    asyncio.run(run())


def test_the_system_panel_is_told_whether_remote_access_is_on_and_at_which_address(doors):
    async def run():
        async with doors.local() as near:
            assert (await near.post("/hub/api/login", json=WHO, headers=BROWSER)).status_code == 200
            assert (await near.get("/hub/api/system")).json()["remote"] == {"on": True, "address": REMOTE + "/hub/"}
    asyncio.run(run())


def test_a_request_tailscale_marks_as_from_the_public_internet_is_refused(doors):
    async def run():
        async with doors.remote() as far:
            answer = await far.get("/hub/", headers={"tailscale-funnel-request": "?1"})
            assert (answer.status_code, answer.json()) == (403, {"error": "KOMET is not reached from the public internet."})
            assert (await far.post("/hub/api/login", json=WHO, headers={**PHONE, "Tailscale-Funnel-Request": "?1"})).status_code == 403
        async with doors.local() as near:  # at this computer's door the header means nothing either way
            assert (await near.get("/hub/", headers={"tailscale-funnel-request": "?1"})).status_code == 200
    asyncio.run(run())
    assert doors.accounts.sessions() == []


def test_an_accounts_file_from_before_gets_the_door_and_its_sign_ins_are_this_computers(tmp_path):
    path = tmp_path / "accounts.sqlite"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE accounts (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, role TEXT NOT NULL, salt BLOB NOT NULL, hash BLOB NOT NULL,
          created REAL NOT NULL, disabled INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE sessions (digest TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
          created REAL NOT NULL, seen REAL NOT NULL);
        CREATE TABLE failures (name TEXT NOT NULL, at REAL NOT NULL);""")
    old.close()
    first = AccountStore(path)
    first.add("owner@example.org", PASSWORD)
    _, token = first.sign_in("owner@example.org", PASSWORD)
    first.close()
    again = AccountStore(path)  # opened a second time: the column is added once
    assert again.session(token) is not None and again.session(token, remote=True) is None
    assert [row["remote"] for row in again.sessions()] == [False]
    again.close()


def test_the_server_side_command_lists_and_ends_the_remote_sign_ins(tmp_path, monkeypatch):
    monkeypatch.setenv("KOMET_DATA_DIR", str(tmp_path))
    store = AccountStore(tmp_path / "hub" / "accounts.sqlite")
    store.add("owner@example.org", PASSWORD)
    _, here = store.sign_in("owner@example.org", PASSWORD)
    _, far = store.sign_in("owner@example.org", PASSWORD, remote=True)
    out = io.StringIO()
    assert accounts_module.main(["remote"], out=out) == 0
    lines = out.getvalue().splitlines()
    assert len(lines) == 1 and lines[0].startswith("owner@example.org\t") and lines[0].endswith(" UTC") and far not in out.getvalue()
    out = io.StringIO()
    assert accounts_module.main(["end-remote"], out=out) == 0 and out.getvalue().strip() == "1"
    assert store.session(far, remote=True) is None and store.session(here) is not None
    store.close()


def test_a_remote_address_that_is_not_a_tailscale_name_leaves_the_door_shut_and_the_page_working(tmp_path):
    env = {"KOMET_ENGINE_KEY": KEY, "KOMET_HUB_REMOTE_ORIGIN": "https://komet.example.org"}
    hub = build_hub(enabled=True, env=env, data=tmp_path)
    app = FastAPI()
    app.mount("/hub", hub)

    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost:3090") as near:
            assert (await near.get("/hub/")).status_code == 200
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=RemoteDoor(app)), base_url="https://komet.example.org") as far:
            assert (await far.get("/hub/")).status_code == 403
    asyncio.run(run())
