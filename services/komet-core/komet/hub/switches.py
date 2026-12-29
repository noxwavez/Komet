"""The install's switches in Settings, komet-core's side: it can ask for a change and read what came of it, nothing more.

The change is made on the computer by scripts/hub/komet_switch.py, which has the list of what may be changed and does
not trust this side; for what WIDER names it asks on the computer's desktop first. Who may ask (an administrator, at
this computer, with the password for what widens the agent's reach) is decided in komet/hub/app.py."""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

ON_OFF = ("on", "off")
CHOICES = {"internet": ON_OFF, "browser": ON_OFF, "team": ON_OFF, "tasks": ON_OFF, "context": ("32k", "64k", "128k", "256k"),
           "loaded": ("always", "1h", "10m")}  # and "model", whose values are the models that are here (komet/hub/models.py `may_use`)
RELEASE = {"release": ("look", "go")}  # a newer KOMET (komet/hub/release.py), asked for the same way
REMOVAL = {"remove": ("list", "all", "keep")}  # "Delete everything" (komet/hub/removal.py): not a switch, asked for the same way
WIDER = (("internet", "on"), ("browser", "on"))  # the agent reaches more afterwards: the password is typed again, and the
# computer's side asks on its own desktop (komet_switch.QUESTIONS), which this side can neither see nor answer
STATES = ("asking", "working", "busy", "done", "refused", "failed")
ALIVE = 30.0  # seconds since the computer's side last wrote; while it asks on the desktop it goes on writing, while it makes a change it does not
CHANGING, UPDATING = 1800.0, 5400.0


class Switches:
    def __init__(self, folder, *, clock=time.time):
        self._ask, self._said, self._clock = Path(folder) / "ask" / "request.json", Path(folder) / "said" / "status.json", clock
        self.released = Path(folder) / "said" / "release.json"  # the newest release, written by the computer's side
        self.listed = Path(folder) / "said" / "removal.json"  # what "Delete everything" would delete, written by the computer's side

    def state(self) -> dict:
        """`here`: the computer's side is running. `last`: the newest change asked for, by whoever asked."""
        try:
            with self._said.open("rb") as handle:
                data = json.loads(handle.read(4096))
            alive, last = float(data["alive"]), data["last"]
        except (OSError, ValueError, KeyError, TypeError):
            return {"here": False, "last": None, "waiting": False}
        if not isinstance(last, dict) or last.get("state") not in STATES:
            last = None
        else:
            last = {key: last.get(key) for key in ("id", "word", "value", "state", "text", "at")}
        age = self._clock() - alive
        here = age < (UPDATING if last and last["word"] in RELEASE and last["state"] == "working" else CHANGING if last
                      and last["state"] == "working" else ALIVE)
        return {"here": here, "last": last, "waiting": here and self._ask.exists()}

    def ask(self, word: str, value: str, *, stop: bool) -> str:
        """Leave the request: written aside and moved into place, so half of one is never read. Gives its id."""
        made = secrets.token_hex(16)
        aside = self._ask.with_name(f".{made}")
        try:
            handle = os.open(aside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                os.fchmod(out.fileno(), 0o644)
                json.dump({"id": made, "word": word, "value": value, "stop": stop}, out)
            aside.replace(self._ask)
        except OSError:
            aside.unlink(missing_ok=True)
            raise
        return made
