"""KOMET's own accounts and sign-in sessions for the hub.

Passwords are kept as scrypt hashes with a salt per account; a session is a random token of which only
the SHA-256 is stored. A wrong name costs the same work as a wrong password. Failed sign-ins are counted
per name and for the whole install, and both counts close the door for a while; a correct password
during that time is refused too and is not counted. No password, token or hash is logged or returned.

An account is made on the server only: `python -m komet.hub.accounts add <name> [--admin]` reads the
password from standard input. There is no default account and no default password.

KOMET has two doors (komet/hub/door.py): the one on this computer, and, when the owner has turned remote access
on, one for his other devices. A sign-in is kept with the door it was made at and is good at that door only, so
the list of sign-ins says truly which came from outside, and closing the remote door ends them. Wrong sign-ins
are counted for each door by itself: guesses from outside close the remote door for a while, never this computer's.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"[a-z0-9](?:[a-z0-9._@+-]{0,126}[a-z0-9])?")
MIN_PASSWORD, MAX_PASSWORD = 10, 256
SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 2**26, "dklen": 32}
LIFE_SECONDS = 7 * 24 * 3600  # a sign-in lasts seven days
IDLE_SECONDS = LIFE_SECONDS    # and does not end earlier for being unused
WINDOW_SECONDS = 15 * 60
NAME_FAILURES, INSTALL_FAILURES = 5, 30
MAX_SESSIONS = 8  # per account; the one unused for longest goes

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
  salt BLOB NOT NULL, hash BLOB NOT NULL, created REAL NOT NULL, disabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS sessions (
  digest TEXT PRIMARY KEY, account TEXT NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  created REAL NOT NULL, seen REAL NOT NULL);
CREATE TABLE IF NOT EXISTS failures (name TEXT NOT NULL, at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS failures_at ON failures(at);
"""
# Which door a sign-in or a wrong guess came through: 0 this computer, 1 the remote door. An older
# file gets the column, and everything in it was made at this computer.
_DOORS = ("sessions", "failures")


class AccountError(ValueError):
    """A fixed, public reason. Never carries a password, a hash or a token."""


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def clean_name(name) -> str:
    text = name.strip().lower() if isinstance(name, str) else ""
    if not NAME.fullmatch(text):
        raise AccountError("A name is 1 to 128 of: a-z 0-9 . _ @ + - and begins and ends with a letter or digit.")
    return text


def _check_password(password) -> str:
    if not isinstance(password, str) or not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AccountError(f"A password is {MIN_PASSWORD} to {MAX_PASSWORD} characters.")
    return password


def _hash(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, **SCRYPT)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii", "ignore")).hexdigest()


class AccountStore:
    """One SQLite file. Calls are short and serialised; safe to call from worker threads."""

    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        for table in _DOORS:
            if "remote" not in [row[1] for row in self._db.execute(f"PRAGMA table_info({table})")]:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN remote INTEGER NOT NULL DEFAULT 0")
        self._decoy_salt = secrets.token_bytes(16)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # accounts ---------------------------------------------------------------------------------------
    def add(self, name, password, *, admin: bool = False) -> Account:
        name, password = clean_name(name), _check_password(password)
        salt = secrets.token_bytes(16)
        account = Account(secrets.token_hex(12), name, "admin" if admin else "user")
        with self._lock:
            try:
                self._db.execute("INSERT INTO accounts (id, name, role, salt, hash, created) VALUES (?,?,?,?,?,?)",
                                 (account.id, name, account.role, salt, _hash(password, salt), self._clock()))
            except sqlite3.IntegrityError:
                raise AccountError("That name is taken.") from None
        return account

    def set_password(self, name, password) -> None:
        """Changes the password and ends every session of the account."""
        name, password = clean_name(name), _check_password(password)
        salt = secrets.token_bytes(16)
        with self._lock:
            row = self._db.execute("SELECT id FROM accounts WHERE name=?", (name,)).fetchone()
            if not row:
                raise AccountError("No such account.")
            self._db.execute("UPDATE accounts SET salt=?, hash=? WHERE id=?", (salt, _hash(password, salt), row[0]))
            self._db.execute("DELETE FROM sessions WHERE account=?", (row[0],))

    def change_password(self, name, current, new) -> bool:
        """The account's own change: True when the current password was right and the new one is set, and then every
        sign-in of the account is ended. A wrong current password counts like a wrong sign-in, and locks like one.
        Done at this computer only (the hub refuses it at the remote door), so it counts with this computer's door."""
        _check_password(new)
        if self.sign_in(name, current) is None:
            return False
        self.set_password(name, new)  # ends every session, the one just made among them
        return True

    def set_disabled(self, name, disabled: bool) -> None:
        name = clean_name(name)
        with self._lock:
            row = self._db.execute("SELECT id FROM accounts WHERE name=?", (name,)).fetchone()
            if not row:
                raise AccountError("No such account.")
            self._db.execute("UPDATE accounts SET disabled=? WHERE id=?", (1 if disabled else 0, row[0]))
            if disabled:
                self._db.execute("DELETE FROM sessions WHERE account=?", (row[0],))

    def list(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT name, role, disabled, created FROM accounts ORDER BY created").fetchall()
        return [{"name": n, "role": r, "disabled": bool(d), "created": c} for n, r, d, c in rows]

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]

    # sign-in ----------------------------------------------------------------------------------------
    def _closed(self, name: str, now: float, door: int) -> bool:
        """Whether this door is closed for a while: the same two limits as ever, counted for each door by itself."""
        self._db.execute("DELETE FROM failures WHERE at<?", (now - WINDOW_SECONDS,))
        by_name = self._db.execute("SELECT COUNT(*) FROM failures WHERE name=? AND remote=?", (name, door)).fetchone()[0]
        total = self._db.execute("SELECT COUNT(*) FROM failures WHERE remote=?", (door,)).fetchone()[0]
        return by_name >= NAME_FAILURES or total >= INSTALL_FAILURES

    def sign_in(self, name, password, *, remote: bool = False, keep: bool = True) -> tuple[Account, str] | None:
        """(account, session token) or None. None says nothing about why. `remote` is the door the request came
        through, as the server saw it (komet/hub/door.py); the session is kept with it. `keep=False`
        only looks at the password, counted the same: no session is made and none is ended."""
        door = 1 if remote else 0
        try:
            name = clean_name(name)
        except AccountError:
            name = ""
        usable = isinstance(password, str) and 1 <= len(password) <= MAX_PASSWORD
        now = self._clock()
        with self._lock:
            if self._closed(name, now, door):
                return None
            row = self._db.execute("SELECT id, role, salt, hash, disabled FROM accounts WHERE name=?", (name,)).fetchone()
        salt, expected = (row[2], row[3]) if row else (self._decoy_salt, b"\0" * SCRYPT["dklen"])
        got = _hash(password if usable else "", salt)  # the same work whether or not the name exists
        good = bool(row) and usable and not row[4] and hmac.compare_digest(got, expected)
        with self._lock:
            if not good:
                self._db.execute("INSERT INTO failures (name, at, remote) VALUES (?,?,?)", (name[:128], now, door))
                return None
            if self._closed(name, now, door):  # closed while the hash was being worked out
                return None
            self._db.execute("DELETE FROM failures WHERE name=? AND remote=?", (name, door))
            if not keep:
                return Account(row[0], name, row[1]), ""
            token = secrets.token_urlsafe(32)
            self._db.execute("INSERT INTO sessions (digest, account, created, seen, remote) VALUES (?,?,?,?,?)",
                             (_digest(token), row[0], now, now, door))
            self._db.execute("DELETE FROM sessions WHERE account=? AND digest NOT IN "
                             "(SELECT digest FROM sessions WHERE account=? ORDER BY seen DESC, created DESC LIMIT ?)", (row[0], row[0], MAX_SESSIONS))
        return Account(row[0], name, row[1]), token

    def by_id(self, account) -> Account | None:
        """The account of that id when it exists and is not disabled, else None. For work KOMET does for an account
        with nobody signed in at that moment (a task's run): a disabled or removed account gets none."""
        if not isinstance(account, str):
            return None
        with self._lock:
            row = self._db.execute("SELECT id, name, role, disabled FROM accounts WHERE id=?", (account,)).fetchone()
        return Account(row[0], row[1], row[2]) if row and not row[3] else None

    def made(self, account: str) -> float | None:
        """When an account was made: one from before the welcome was there does not get it unasked (komet/hub/advanced.py)."""
        with self._lock:
            row = self._db.execute("SELECT created FROM accounts WHERE id=?", (account,)).fetchone()
        return row[0] if row else None

    def session(self, token, *, remote: bool = False, touch: bool = True) -> Account | None:
        """The account of a live session, or None. A session is good only at the door it was made at: one made remotely
        says nothing at this computer's door, and one made here says nothing remotely. Marks the session as seen, unless
        `touch` is False: a question the page asks by itself on a timer (has a task ended?) is not the person using KOMET."""
        if not isinstance(token, str) or not 20 <= len(token) <= 128:
            return None
        now = self._clock()
        with self._lock:
            row = self._db.execute(
                "SELECT s.created, s.seen, a.id, a.name, a.role, a.disabled FROM sessions s JOIN accounts a ON a.id=s.account "
                "WHERE s.digest=? AND s.remote=?", (_digest(token), 1 if remote else 0)).fetchone()
            if not row:
                return None
            if row[5] or now - row[0] > LIFE_SECONDS or now - row[1] > IDLE_SECONDS:
                self._db.execute("DELETE FROM sessions WHERE digest=?", (_digest(token),))
                return None
            if touch and now - row[1] > 60:
                self._db.execute("UPDATE sessions SET seen=? WHERE digest=?", (now, _digest(token)))
        return Account(row[2], row[3], row[4])

    def sign_out(self, token) -> None:
        if isinstance(token, str):
            with self._lock:
                self._db.execute("DELETE FROM sessions WHERE digest=?", (_digest(token),))

    # the list of sign-ins -----------------------------------------------------------------------------
    def sessions(self, account: str | None = None, *, token=None) -> list[dict]:
        """The live sign-ins, newest use first: of one account (by its id), or of every account. Never a token or its
        digest: `this` marks the one `token` belongs to, and `remote` the ones made through the remote door."""
        now, mine = self._clock(), _digest(token) if isinstance(token, str) else None
        with self._lock:
            rows = self._db.execute(
                "SELECT s.digest, a.name, s.created, s.seen, s.remote FROM sessions s JOIN accounts a ON a.id=s.account "
                "WHERE a.disabled=0 AND s.created>=? AND s.seen>=? AND (? IS NULL OR s.account=?) ORDER BY s.seen DESC, s.created DESC",
                (now - LIFE_SECONDS, now - IDLE_SECONDS, account, account)).fetchall()
        return [{"name": name, "made": made, "used": used, "remote": bool(remote), "this": digest == mine}
                for digest, name, made, used, remote in rows]

    def end_remote(self, account: str | None = None) -> int:
        """End every sign-in made through the remote door: of one account (by its id), or of all. How many ended."""
        with self._lock:
            return self._db.execute("DELETE FROM sessions WHERE remote=1 AND (? IS NULL OR account=?)", (account, account)).rowcount

    def end_all(self) -> int:
        """End every sign-in of every account: after a restore, ones that were ended since the backup must not come back."""
        with self._lock:
            return self._db.execute("DELETE FROM sessions").rowcount


def _when(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(at))


def main(argv=None, *, stdin=None, out=None) -> int:
    """add <name> [--admin] | password <name> | disable <name> | enable <name> | list | remote | end-remote | end-all.
    Passwords come on standard input. `remote` lists the sign-ins made through the remote door, `end-remote` ends them;
    `end-all` ends every sign-in (komet-hub.sh restore)."""
    from ..config import data_dir

    argv = list(sys.argv[1:] if argv is None else argv)
    stdin, out = stdin or sys.stdin, out or sys.stdout
    if not argv or argv[0] not in ("add", "password", "disable", "enable", "list", "remote", "end-remote", "end-all"):
        print(main.__doc__, file=out)
        return 2
    store = AccountStore(data_dir() / "hub" / "accounts.sqlite")
    try:
        if argv[0] == "list":
            for row in store.list():
                print(f'{row["name"]}\t{row["role"]}\t{"disabled" if row["disabled"] else "active"}', file=out)
            return 0
        if argv[0] == "remote":  # one line each: the account, when it signed in, when it was last used (UTC)
            for row in store.sessions():
                if row["remote"]:
                    print(f'{row["name"]}\t{_when(row["made"])}\t{_when(row["used"])}', file=out)
            return 0
        if argv[0] == "end-remote":
            print(store.end_remote(), file=out)
            return 0
        if argv[0] == "end-all":
            print(store.end_all(), file=out)
            return 0
        if len(argv) < 2:
            print(main.__doc__, file=out)
            return 2
        if argv[0] in ("add", "password"):
            password = stdin.readline().rstrip("\r\n")
            if argv[0] == "add":
                store.add(argv[1], password, admin="--admin" in argv[2:])
            else:
                store.set_password(argv[1], password)
        else:
            store.set_disabled(argv[1], argv[0] == "disable")
        print("done", file=out)
        return 0
    except AccountError as exc:
        print(str(exc), file=out)
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
