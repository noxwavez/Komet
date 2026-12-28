"""What holds for this KOMET as a whole and not for one account: Settings, Advanced, and who still gets the welcome.

A few named values in the same file as the accounts' choices (settings.sqlite), so a backup has them and an update or a
way back leaves them alone. An administrator changes them (`routes`); the lists below are all there is to choose from.

    steps       the most steps KOMET takes in one turn before the engine stops it; for conversations begun afterwards
    creativity  the model's temperature; "model" sends none, so what the model's maker set holds. From the next message
                of a conversation begun afterwards

How much the model reads at a time, how long it stays loaded and which model it is belong to the computer's side
(komet/hub/switches.py): they restart KOMET's parts and are kept in komet-hub.env.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

CHOICES: dict[str, tuple] = {"steps": (60, 30, 100, 200), "creativity": ("model", "low", "medium", "high")}  # the first is the default
TEMPERATURE = {"model": None, "low": 0.2, "medium": 0.7, "high": 1.1}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS install (name TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS welcomed (account TEXT PRIMARY KEY, at REAL NOT NULL);
"""


class Advanced:
    def __init__(self, path, *, clock=time.time):
        self._lock, self._clock = threading.Lock(), clock
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None, timeout=10)
        self._db.executescript(_SCHEMA)
        # From this moment on a new account gets the welcome. Those made before it knew KOMET already.
        self._db.execute("INSERT OR IGNORE INTO install (name, value) VALUES ('welcome_since', ?)", (json.dumps(clock()),))
        self._tuned = {key: self._fit(key, self.kept(key)) for key in CHOICES}

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @staticmethod
    def _fit(key: str, value):
        return value if any(value == one and type(value) is type(one) for one in CHOICES[key]) else CHOICES[key][0]

    def kept(self, name: str):
        with self._lock:
            row = self._db.execute("SELECT value FROM install WHERE name=?", (name,)).fetchone()
        try:
            return json.loads(row[0]) if row else None
        except ValueError:
            return None

    def keep(self, name: str, value) -> None:
        with self._lock:
            self._db.execute("INSERT INTO install (name, value) VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value",
                             (name, json.dumps(value)))

    # ---- what KOMET is told ------------------------------------------------------------------------------------------
    @property
    def tuned(self) -> dict:
        return dict(self._tuned)

    @property
    def steps(self) -> int:
        return self._tuned["steps"]

    @property
    def temperature(self) -> float | None:
        return TEMPERATURE[self._tuned["creativity"]]

    def tune(self, change) -> dict:
        """All of a change or none of it. {} is back to the defaults."""
        if not isinstance(change, dict) or any(
                key not in CHOICES or not any(value == one and type(value) is type(one) for one in CHOICES[key]) for key, value in change.items()):
            raise ValueError("That cannot be set to that.")
        for key, value in (change or {key: values[0] for key, values in CHOICES.items()}).items():
            self.keep(key, value)
            self._tuned[key] = value
        return self.tuned

    # ---- the welcome -------------------------------------------------------------------------------------------------
    def welcome(self, account: str, made: float | None) -> bool:
        """Whether this account, made at `made`, is still to be shown the welcome."""
        since = self.kept("welcome_since")
        with self._lock:
            seen = self._db.execute("SELECT 1 FROM welcomed WHERE account=?", (account,)).fetchone()
        return seen is None and made is not None and isinstance(since, (int, float)) and made >= since

    def welcomed(self, account: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR IGNORE INTO welcomed (account, at) VALUES (?,?)", (account, self._clock()))


def routes(hub: FastAPI, advanced: Advanced | None, *, account_of, body_of, refuse) -> None:
    def answer(body: dict) -> JSONResponse:
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    async def administrator(request: Request, *, change: bool):
        account = await account_of(request, change=change)
        if not account.is_admin:
            raise refuse(403, "The advanced settings are the administrator's.")
        if advanced is None:
            raise refuse(404, "This KOMET keeps no advanced settings.")

    @hub.get("/api/advanced")
    async def read_advanced(request: Request):
        await administrator(request, change=False)
        return answer({"values": advanced.tuned, "choices": {key: list(values) for key, values in CHOICES.items()}})

    @hub.put("/api/advanced")
    async def change_advanced(request: Request):
        await administrator(request, change=True)
        try:
            return answer({"values": advanced.tune(await body_of(request))})
        except ValueError as exc:
            raise refuse(400, str(exc)) from None

    @hub.post("/api/welcome")
    async def welcome_seen(request: Request):
        """The account closed the welcome, by Skip or Done: it does not come by itself again."""
        account = await account_of(request, change=True)
        if advanced is not None:
            advanced.welcomed(account.id)
        return answer({"welcome": False})
