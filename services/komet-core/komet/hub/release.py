"""Settings, "Update KOMET": whether there is a newer release, and moving to it; komet-core's side.

komet-core fetches nothing and changes nothing: it asks the service on the computer, over the same two folders as the
switches (komet/hub/switches.py). It cannot say which version or from where: the other side (scripts/hub/komet_switch.py)
takes the newest release of the place this KOMET was installed from. An administrator, at this computer."""
from __future__ import annotations

import asyncio
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .switches import RELEASE, Switches

BYTES = 64 * 1024
WAITS = {"asking": "KOMET is waiting for an answer on the computer's screen. Give it there first.",
         "working": "Another change is being made. Wait until it has ended."}


def found(switches: Switches) -> dict | None:
    """What the computer's side found when it looked last, or None."""
    try:
        with switches.released.open("rb") as handle:
            data = json.loads(handle.read(BYTES))
        page = str(data["page"])
        return {"at": float(data["at"]), "newer": data["newer"] is True, "page": page if page.startswith("https://github.com/") else "",
                **{key: str(data[key]) for key in ("now", "latest", "title", "notes")}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def routes(hub: FastAPI, switches: Switches | None, *, account_of, body_of, remote, refuse, fetching) -> None:
    """`fetching()`: whether a model is being fetched; the update would cut that off."""
    def answer(status: int, body: dict) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})

    @hub.get("/api/release")
    async def release_state(request: Request):
        account = await account_of(request, change=False, quiet=True)
        if not account.is_admin or remote(request.scope):
            return answer(200, {"may": False, "on": False, "here": False, "last": None, "release": None})
        if switches is None:
            return answer(200, {"may": True, "on": False, "here": False, "last": None, "release": None})
        state = await asyncio.to_thread(switches.state)
        last = state["last"] if state["last"] and state["last"]["word"] in RELEASE else None
        return answer(200, {"may": True, "on": True, "here": state["here"], "last": last, "release": await asyncio.to_thread(found, switches)})

    @hub.post("/api/release")
    async def ask_release(request: Request):
        """{"do": "look"} or {"do": "go", "stop": bool}. 202: asked, not done."""
        account = await account_of(request, change=True)
        if remote(request.scope):
            raise refuse(403, "KOMET is updated at the computer it runs on.")
        if not account.is_admin:
            raise refuse(403, "Only an administrator can update KOMET.")
        if switches is None:
            raise refuse(404, "This KOMET cannot do it from the page. At the computer: komet-hub.sh update")
        data = await body_of(request)
        value, halt = data.get("do"), data.get("stop", False)
        if value not in RELEASE["release"] or not isinstance(halt, bool):
            raise refuse(400, "`do` is look or go.")
        if value == "go" and fetching():
            raise refuse(409, "A model is being fetched. Wait until it is here, or cancel it, and then update.")
        state = await asyncio.to_thread(switches.state)
        if not state["here"]:
            raise refuse(503, "The service that does this is not running on this computer. There: komet-hub.sh update")
        going = "working" if state["waiting"] else (state["last"] or {}).get("state")
        if going in WAITS:
            raise refuse(409, WAITS[going])
        try:
            return answer(202, {"id": await asyncio.to_thread(lambda: switches.ask("release", value, stop=halt and value == "go"))})
        except OSError:
            raise refuse(503, "It could not be asked for. Nothing was changed.") from None
