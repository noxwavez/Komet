"""Whether KOMET is well, in plain words: Settings, System, "Health", and the part of `komet-hub.sh check` only komet-core can see.

Each line is {"name", "state": "good" | "look" | "wrong", "says", "do"}: what was looked at, how it is, and what a person
can do about it, with the command to type where there is one. Nothing is repaired or changed here. "wrong" is something
that does not work or is about to stop working; "look" is something to see to when there is time.

    python -m komet.hub.health        looks at the databases alone; one line for each that is damaged, or "good <how many>"
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

GB = 1_000_000_000
LOW, FULL = 20 * GB, 5 * GB  # below LOW the page says so; below FULL a backup, a picture or an update may fail at any moment
LATE_DAILY, LATE_BY_HAND = 44 * 3600, 14 * 86400  # 44 hours: what the daily backup itself calls late (komet-backup.sh)
KEPT = 20.0  # an answer is good for this long: opening Settings again and again does not read every database again
SCRIPT = "~/Komet/app/scripts/hub/komet-hub.sh"
WORDS = {"accounts": "the accounts", "conversations": "the list of conversations and projects", "memory": "what KOMET remembers",
         "settings": "the settings", "tasks": "the tasks", "files": "the files' times", "words": "the words for Search",
         "brain": "the projects' Brains"}


def disk(folder) -> dict | None:
    """The room on the disk KOMET's data is on: the computer's own, for komet-core's data folder is a folder of it."""
    try:
        room = shutil.disk_usage(folder)
    except OSError:
        return None
    return {"free": room.free, "total": room.total, "low": room.free < LOW}


def damaged(folder) -> tuple[list[str], int]:
    """The databases SQLite finds a fault in, by name, and how many were looked at. Read only, beside a KOMET at work."""
    bad, seen = [], sorted(path for path in Path(folder).glob("*.sqlite") if path.is_file() and not path.is_symlink())
    for path in seen:
        try:
            with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=10)) as db:
                fine = db.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        except sqlite3.OperationalError as exc:  # busy is not broken; what cannot be opened or read at all is
            fine = "locked" in str(exc) or "busy" in str(exc)
        except sqlite3.DatabaseError:
            fine = False
        if not fine:
            bad.append(path.stem)
    return bad, len(seen)


def _line(name: str, state: str, says: str, do: str = "") -> dict:
    return {"name": name, "state": state, "says": says, "do": do}


def disk_line(room: dict | None) -> dict:
    if room is None:
        return _line("Disk", "look", "The free space could not be read.", "Look yourself: df -h ~")
    free, do = f"{room['free'] / GB:.0f} GB free of {room['total'] / GB:.0f} GB.", (
        "Make room: files you no longer need (Settings, Files), old backups in ~/Komet/backups, the computer's own trash, "
        "and what KOMET's updates left behind: docker image prune")
    if room["free"] >= LOW:
        return _line("Disk", "good", free)
    return _line("Disk", "wrong" if room["free"] < FULL else "look", free + " KOMET needs room for backups and updates.", do)


def data_line(bad: list[str], seen: int) -> dict:
    if not bad:
        return _line("Data", "good", f"All {seen} databases are whole.")
    return _line("Data", "wrong", "Damaged: " + ", ".join(WORDS.get(name, name) for name in bad) + ".",
                 f"Go back to the last backup: {SCRIPT} restore   lists them. If it happens again, the disk may be failing.")


def backup_line(made: dict | None, daily: dict | None, now: float) -> dict:
    """`daily` is what the daily backup last wrote of itself (komet/hub/backups.py); None from a KOMET that has not yet."""
    on, turn_on = bool(daily and daily["on"]), f"Daily backups, encrypted: {SCRIPT} backup daily on"
    if on and daily["failed"]:
        return _line("Backup", "wrong", "The last daily backup failed.", f"Why, and what to do: {SCRIPT} backup daily")
    if made is None:
        return _line("Backup", "look", "None has been made yet.",
                     f"Look again in a quarter of an hour, or see: {SCRIPT} backup daily" if on else turn_on)
    age = max(0.0, now - made["made"])
    hours = int(age // 3600)
    old = "less than an hour" if hours < 1 else "1 hour" if hours == 1 else f"{hours} hours" if hours < 48 else f"{hours // 24} days"
    says = f"The last one is {old} old."
    if age > (LATE_DAILY if on else LATE_BY_HAND):
        return _line("Backup", "look", says, f"Why today's is missing: {SCRIPT} backup daily" if on else turn_on)
    return _line("Backup", "good", says)


def model_line(names: list[str] | None, model: str) -> dict:
    if names is None:
        return _line("Model", "wrong", "The model server does not answer.", f"Start KOMET's parts again: {SCRIPT} up")
    if model in names or f"{model}:latest" in names:
        return _line("Model", "good", f"{model} is there.")
    return _line("Model", "wrong", f"{model} is not there, so KOMET cannot answer.", f"Make it again, or fetch it: {SCRIPT} model")


class Health:
    """`last` and `daily` read what komet-hub.sh wrote; `folder` holds the databases."""

    def __init__(self, folder, *, ollama: str, model: str, last=None, daily=None, transport=None, clock=time.time):
        self.folder, self.ollama, self.model, self.last, self.daily = Path(folder), ollama.rstrip("/"), model, last, daily
        self.transport, self._clock, self._lock, self._kept = transport, clock, asyncio.Lock(), None

    async def models(self) -> list[str] | None:
        try:
            async with httpx.AsyncClient(timeout=5.0, transport=self.transport, trust_env=False) as client:
                answer = await client.get(self.ollama + "/api/tags")
                answer.raise_for_status()
                return [item["name"] for item in answer.json()["models"] if isinstance(item.get("name"), str)]
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return None

    async def look(self, engine) -> dict:
        async with self._lock:  # two pages that ask at once are given the one answer
            now = self._clock()
            if self._kept is None or not 0 <= now - self._kept["at"] < KEPT:
                alive, names, (bad, seen), room = await asyncio.gather(
                    engine.alive(), self.models(), asyncio.to_thread(damaged, self.folder), asyncio.to_thread(disk, self.folder))
                made, daily = await asyncio.to_thread(lambda: (self.last() if self.last else None, self.daily() if self.daily else None))
                self._kept = {"at": now, "lines": [
                    disk_line(room),
                    _line("Engine", "good", "The agent engine answers.") if alive else
                    _line("Engine", "wrong", "The agent engine does not answer.", f"Start KOMET's parts again: {SCRIPT} up"),
                    model_line(names, self.model), data_line(bad, seen), backup_line(made, daily, now)]}
            return self._kept


def routes(hub: FastAPI, health: Health | None, engine, *, account_of) -> None:
    @hub.get("/api/health")
    async def health_state(request: Request):
        """For any account: how the parts are, and nothing of whose data is in them."""
        await account_of(request, change=False)
        body = await health.look(engine) if health is not None else {"at": None, "lines": []}
        return JSONResponse(body, headers={"Cache-Control": "no-store"})


def main() -> int:
    bad, seen = damaged(Path(os.environ.get("KOMET_DATA_DIR", "/data")) / "hub")
    print("\n".join(WORDS.get(name, name) for name in bad) if bad else f"good {seen}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
