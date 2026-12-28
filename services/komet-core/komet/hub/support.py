"""The text of "Copy details for support" (Settings, Support), made here so that it holds only what is named below.

Never in it: names of accounts or of the computer, folders, addresses, keys, and anything from a conversation, a project or
the memory. What a health line says to do is left out, because it names a folder. The page shows the text before it is copied.
"""
from __future__ import annotations

import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

STATES = {"good": "good", "look": "look", "wrong": "wrong"}


def _plain(value, most: int = 160) -> str:
    """One line of a fact. A path or an address that found its way into one is not passed on."""
    text = " ".join(str(value).split())[:most]
    text = re.sub(r"\S*://\S+", "[address]", text)
    text = re.sub(r"\S+@\S+", "[address]", text)
    return re.sub(r"(?<![\w.])~?/(?:home|Users|root|mnt|media|run|var|data|workspace)\b\S*", "[folder]", text)


def details(*, version: dict | None, lines: list[dict], model: str, context: int, computer: dict, parts: dict) -> str:
    said = f"{version['commit']} of {version['date']}" + ("" if version["installed"] else ", not the installed copy") if version else "not noted"
    card = " ".join(part for part in (computer.get("card", ""), f"{round(computer['card_mib'] / 1024)} GB" if computer.get("card_mib") else "") if part)
    out = ["KOMET, details for support", f"Version: {said}", f"Model: {_plain(model)}", f"Reads at a time: {context // 1024}K",
           f"System: {_plain(computer.get('system') or 'not noted')}", f"Graphics card: {_plain(card or 'none noted')}",
           f"Driver: {_plain(computer.get('driver') or 'none noted')}",
           "Switches: " + ", ".join(f"{name} {'on' if on else 'off'}" for name, on in parts.items()), "Health:"]
    return "\n".join([*out, *(f"  {_plain(line['name'])}: {STATES.get(line['state'], 'look')}. {_plain(line['says'])}" for line in lines)]) + "\n"


def routes(hub: FastAPI, health, engine, *, account_of, version, computer, model: str, context: int, parts: dict) -> None:
    @hub.get("/api/support")
    async def support(request: Request):
        await account_of(request, change=False)
        lines = (await health.look(engine))["lines"] if health is not None else []
        text = details(version=version() if version else None, lines=lines, model=model, context=context,
                       computer=computer() if computer else {}, parts=parts)
        return JSONResponse({"text": text}, headers={"Cache-Control": "no-store"})
