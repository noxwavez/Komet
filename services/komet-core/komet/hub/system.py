"""What the hub's System panel shows: this computer's load and memory, and the model Ollama holds. Read-only."""
from __future__ import annotations

import os

import httpx


def _meminfo(text: str) -> dict:
    values = {}
    for line in text.splitlines():
        name, _, rest = line.partition(":")
        number = rest.split()[0] if rest.split() else ""
        if number.isdigit():
            values[name] = int(number) * 1024
    total, free = values.get("MemTotal", 0), values.get("MemAvailable", 0)
    return {"memory_total": total, "memory_used": max(0, total - free)} if total else {}


def host_state(proc: str = "/proc") -> dict:
    out = {"cores": os.cpu_count() or 0}
    try:
        with open(f"{proc}/loadavg", encoding="ascii") as handle:
            out["load"] = float(handle.read().split()[0])
        with open(f"{proc}/meminfo", encoding="ascii") as handle:
            out.update(_meminfo(handle.read()))
    except (OSError, ValueError, IndexError):
        pass
    return out


def models_state(data) -> list[dict]:
    out = []
    for item in (data.get("models") if isinstance(data, dict) else None) or []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        size, vram = item.get("size"), item.get("size_vram")
        size = size if isinstance(size, int) and size > 0 else 0
        vram = vram if isinstance(vram, int) and vram >= 0 else 0
        context = item.get("context_length")
        out.append({"name": item["name"][:80], "size": size, "on_graphics_card": vram,
                    "context": context if isinstance(context, int) else None})
    return out[:8]


def make_system(ollama_url: str, *, transport=None, proc: str = "/proc"):
    async def system() -> dict:
        state = host_state(proc)
        try:
            async with httpx.AsyncClient(timeout=3.0, transport=transport, trust_env=False) as client:
                state["models"] = models_state((await client.get(ollama_url.rstrip("/") + "/api/ps")).json())
            state["ollama"] = True
        except (httpx.HTTPError, ValueError):
            state["models"], state["ollama"] = [], False
        return state

    return system
