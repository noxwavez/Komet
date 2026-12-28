"""Settings, "Delete everything": KOMET off this computer, komet-core's side of it.

komet-core deletes nothing and could not: it asks the service on the computer, over the same two folders as the switches
(komet/hub/switches.py), first for the list of what goes and stays, then for the removal. Asked for by an administrator,
at this computer, who was shown a list, typed the phrase and gave the password; the other side trusts none of that and
puts its own question on the desktop (scripts/hub/komet_switch.py, komet-remove.sh)."""
from __future__ import annotations

import asyncio
import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .switches import REMOVAL, Switches

PHRASE = "DELETE KOMET"
LIST_BYTES = 256 * 1024
LIST_SECONDS = 1800.0  # a list older than this is made again before anything is asked for
WAITS = {"asking": "KOMET is waiting for an answer on the computer's screen. Give it there first.",
         "working": "Another change is being made. Wait until it has ended."}


def _rows(rows) -> list[dict]:
    out = []
    for row in rows if isinstance(rows, list) else []:
        size = row.get("size") if isinstance(row, dict) else None
        if isinstance(row, dict) and all(isinstance(row.get(key), str) for key in ("kind", "name", "words")):
            out.append({"kind": row["kind"], "name": row["name"], "words": row["words"], "size": size if type(size) is int and size >= 0 else None})
    return out


def listed(switches: Switches) -> dict | None:
    """The newest list the computer's side made, or None."""
    try:
        with switches.listed.open("rb") as handle:
            data = json.loads(handle.read(LIST_BYTES))
        return {"at": int(data["at"]), "home": str(data["home"]), "kept": str(data["kept"]), "goes": _rows(data["goes"]), "stays": _rows(data["stays"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def routes(hub: FastAPI, switches: Switches | None, accounts, *, account_of, body_of, remote, refuse, clock=time.time) -> None:
    def answer(status: int, body: dict) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    @hub.get("/api/removal")
    async def removal_state(request: Request):
        """Whether it can be asked for here, the list, and what became of the last request. Only an administrator at this
        computer is told more than "no": the list names folders of this computer."""
        account = await account_of(request, change=False, quiet=True)
        if not account.is_admin or remote(request.scope):
            return answer(200, {"may": False, "on": False, "here": False, "last": None, "list": None})
        if switches is None:
            return answer(200, {"may": True, "on": False, "here": False, "last": None, "list": None})
        state = await asyncio.to_thread(switches.state)
        last = state["last"] if state["last"] and state["last"]["word"] in REMOVAL else None
        return answer(200, {"may": True, "on": True, "here": state["here"], "last": last, "list": await asyncio.to_thread(listed, switches)})

    @hub.post("/api/removal")
    async def ask_removal(request: Request):
        account = await account_of(request, change=True)
        if remote(request.scope):
            raise refuse(403, "KOMET is deleted at the computer it runs on, never from another device.")
        if not account.is_admin:
            raise refuse(403, "Only an administrator can delete KOMET.")
        if switches is None:
            raise refuse(404, "This KOMET cannot do it from the page. At the computer: komet-hub.sh remove-everything")
        data = await body_of(request)
        value, halt = data.get("do"), data.get("stop", False)
        if not isinstance(value, str) or value not in REMOVAL["remove"] or not isinstance(halt, bool):
            raise refuse(400, "`do` is list, all or keep.")
        state = await asyncio.to_thread(switches.state)
        if not state["here"]:
            raise refuse(503, "The service that does this is not running on this computer. There: komet-hub.sh remove-everything")
        going = "working" if state["waiting"] else (state["last"] or {}).get("state")
        if going in WAITS:
            raise refuse(409, WAITS[going])
        if value != "list":
            shown = await asyncio.to_thread(listed, switches)
            if shown is None or data.get("list") != shown["at"] or not 0 <= clock() - shown["at"] < LIST_SECONDS:
                raise refuse(409, "Look at the list of what goes once more first. Nothing was deleted.")
            if data.get("phrase") != PHRASE:
                raise refuse(400, f"Type {PHRASE} to go on. Nothing was deleted.")
            if await asyncio.to_thread(lambda: accounts.sign_in(account.name, data.get("password"), keep=False)) is None:
                raise refuse(403, "The password was not accepted. Nothing was deleted.")
        try:
            return answer(202, {"id": await asyncio.to_thread(lambda: switches.ask("remove", value, stop=halt and value != "list"))})
        except OSError:
            raise refuse(503, "It could not be asked for. Nothing was deleted.") from None
