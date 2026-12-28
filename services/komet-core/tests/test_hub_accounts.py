"""KOMET's own sign-in: hashes, sessions, the closed door after failures, and the server-side account command."""
import io
import sqlite3

import pytest

from komet.hub import accounts as module
from komet.hub.accounts import AccountError, AccountStore

PASSWORD = "correct horse 42"


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    monkeypatch.setitem(module.SCRYPT, "n", 2**4)


@pytest.fixture
def store(tmp_path):
    clock = Clock()
    made = AccountStore(tmp_path / "hub" / "accounts.sqlite", clock=clock)
    made.clock = clock
    yield made
    made.close()


def test_sign_in_gives_a_session_and_nothing_secret_is_stored(store, tmp_path):
    account = store.add("Owner@example.org", PASSWORD, admin=True)
    assert (account.name, account.role, account.is_admin) == ("owner@example.org", "admin", True)
    signed = store.sign_in(" OWNER@example.org ", PASSWORD)
    assert signed and signed[0] == account
    token = signed[1]
    assert store.session(token) == account
    raw = b"".join(p.read_bytes() for p in (tmp_path / "hub").iterdir())
    assert PASSWORD.encode() not in raw and token.encode() not in raw


@pytest.mark.parametrize("name, password", [
    ("owner@example.org", "wrong password 1"), ("nobody@example.org", PASSWORD), ("owner@example.org", ""),
    ("owner@example.org", None), ("", PASSWORD), (None, PASSWORD), ("owner@example.org", "x" * 300), ({"name": "owner@example.org"}, PASSWORD)])
def test_a_wrong_name_or_password_is_refused_without_a_reason(store, name, password):
    store.add("owner@example.org", PASSWORD)
    assert store.sign_in(name, password) is None


def test_an_unknown_name_costs_the_same_hash_work(store, monkeypatch):
    store.add("owner@example.org", PASSWORD)
    calls = []
    real = module._hash
    monkeypatch.setattr(module, "_hash", lambda password, salt: calls.append(len(salt)) or real(password, salt))
    store.sign_in("owner@example.org", "wrong password 1")
    store.sign_in("nobody@example.org", "wrong password 1")
    assert calls == [16, 16]


def test_five_failures_close_the_name_even_for_the_right_password_and_time_opens_it(store):
    store.add("owner@example.org", PASSWORD)
    store.add("other@example.org", PASSWORD)
    for _ in range(module.NAME_FAILURES):
        assert store.sign_in("owner@example.org", "wrong password 1") is None
    assert store.sign_in("owner@example.org", PASSWORD) is None
    assert store.sign_in("other@example.org", PASSWORD) is not None  # another name is not closed by it
    store.clock.now += module.WINDOW_SECONDS + 1
    assert store.sign_in("owner@example.org", PASSWORD) is not None


def test_many_failures_over_many_names_close_the_install(store):
    store.add("owner@example.org", PASSWORD)
    for index in range(module.INSTALL_FAILURES):
        store.sign_in(f"guess{index}@example.org", "wrong password 1")
    assert store.sign_in("owner@example.org", PASSWORD) is None


def test_a_session_ends_when_idle_when_old_at_sign_out_and_when_the_account_is_disabled(store):
    store.add("owner@example.org", PASSWORD)
    # A sign-in lasts seven days whether it is used or not.
    assert module.IDLE_SECONDS == module.LIFE_SECONDS == 7 * 24 * 3600
    _, idle = store.sign_in("owner@example.org", PASSWORD)
    store.clock.now += module.LIFE_SECONDS - 60
    assert store.session(idle) is not None  # six days and more without a visit: still signed in
    store.clock.now += 61
    assert store.session(idle) is None
    _, old = store.sign_in("owner@example.org", PASSWORD)
    for _ in range(module.LIFE_SECONDS // 3600 + 1):
        store.clock.now += 3600
        seen = store.session(old)
    assert seen is None
    _, out = store.sign_in("owner@example.org", PASSWORD)
    store.sign_out(out)
    assert store.session(out) is None
    _, live = store.sign_in("owner@example.org", PASSWORD)
    store.set_disabled("owner@example.org", True)
    assert store.session(live) is None and store.sign_in("owner@example.org", PASSWORD) is None
    store.set_disabled("owner@example.org", False)
    assert store.sign_in("owner@example.org", PASSWORD) is not None


def test_a_new_password_ends_every_session_and_the_old_one_stops_working(store):
    store.add("owner@example.org", PASSWORD)
    _, token = store.sign_in("owner@example.org", PASSWORD)
    store.set_password("owner@example.org", "another long one 7")
    assert store.session(token) is None
    assert store.sign_in("owner@example.org", PASSWORD) is None
    assert store.sign_in("owner@example.org", "another long one 7") is not None


def test_a_session_in_use_outlives_newer_ones_nobody_uses(store):
    # The terminal's sign-in is made once and used every day; page sign-ins that were never signed out must not push it out.
    store.add("owner@example.org", PASSWORD)
    store.clock.now += 1
    terminal = store.sign_in("owner@example.org", PASSWORD)[1]
    pages = []
    for _ in range(module.MAX_SESSIONS + 3):
        store.clock.now += 120
        assert store.session(terminal) is not None  # used between the page sign-ins
        store.clock.now += 1
        pages.append(store.sign_in("owner@example.org", PASSWORD)[1])
    assert store.session(terminal) is not None
    assert [store.session(t) is not None for t in pages] == [False] * 4 + [True] * (module.MAX_SESSIONS - 1)


def test_only_the_newest_sessions_of_an_account_are_kept(store):
    store.add("owner@example.org", PASSWORD)
    tokens = []
    for _ in range(module.MAX_SESSIONS + 2):
        store.clock.now += 1
        tokens.append(store.sign_in("owner@example.org", PASSWORD)[1])
    assert [store.session(t) is not None for t in tokens] == [False, False] + [True] * module.MAX_SESSIONS


@pytest.mark.parametrize("token", [None, "", "short", "x" * 200, 7, {"token": "x" * 43}, "A" * 43])
def test_things_that_are_not_a_live_token_are_no_session(store, token):
    store.add("owner@example.org", PASSWORD)
    store.sign_in("owner@example.org", PASSWORD)
    assert store.session(token) is None


@pytest.mark.parametrize("name", ["", " ", "a b", "-lead", "trail.", "x" * 129, "semi;colon", None, 5])
def test_bad_names_are_refused(store, name):
    with pytest.raises(AccountError):
        store.add(name, PASSWORD)


@pytest.mark.parametrize("password", ["short", "", None, "x" * 257, 1234567890])
def test_bad_passwords_are_refused_and_the_error_does_not_repeat_them(store, password):
    with pytest.raises(AccountError) as caught:
        store.add("owner@example.org", password)
    assert str(password) not in str(caught.value) or password in ("", None)


def test_a_name_is_taken_once(store):
    store.add("owner@example.org", PASSWORD)
    with pytest.raises(AccountError):
        store.add("OWNER@example.org", PASSWORD)
    assert store.count() == 1


def test_the_account_command_reads_the_password_from_standard_input_and_never_prints_it(tmp_path, monkeypatch):
    monkeypatch.setenv("KOMET_DATA_DIR", str(tmp_path))
    out = io.StringIO()
    assert module.main(["add", "owner@example.org", "--admin"], stdin=io.StringIO(PASSWORD + "\n"), out=out) == 0
    assert module.main(["add", "owner@example.org"], stdin=io.StringIO(PASSWORD + "\n"), out=out) == 1
    assert module.main(["add", "short@example.org"], stdin=io.StringIO("short\n"), out=out) == 1
    assert module.main(["list"], out=out) == 0
    assert module.main(["nonsense"], out=out) == 2 and module.main(["add"], out=out) == 2
    text = out.getvalue()
    assert PASSWORD not in text and "owner@example.org\tadmin\tactive" in text
    store = AccountStore(tmp_path / "hub" / "accounts.sqlite")
    assert store.sign_in("owner@example.org", PASSWORD) is not None
    store.close()
    rows = sqlite3.connect(tmp_path / "hub" / "accounts.sqlite").execute("SELECT salt, hash FROM accounts").fetchall()
    assert len(rows) == 1 and len(rows[0][0]) == 16 and len(rows[0][1]) == 32


def test_end_all_ends_every_sign_in_and_leaves_the_accounts(tmp_path):
    path = tmp_path / "hub" / "accounts.sqlite"
    store = AccountStore(path)
    for name in ("one@example.org", "two@example.org"):
        store.add(name, PASSWORD)
    tokens = [store.sign_in("one@example.org", PASSWORD)[1], store.sign_in("two@example.org", PASSWORD, remote=True)[1]]
    assert store.end_all() == 2 and store.sessions() == []
    assert store.session(tokens[0]) is None and store.session(tokens[1], remote=True) is None
    assert store.count() == 2 and store.sign_in("one@example.org", PASSWORD) is not None
    store.close()
