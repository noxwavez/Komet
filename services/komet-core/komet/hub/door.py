"""The remote door: the second way in to KOMET's page, for the owner's other devices, open only when he turned it on.

KOMET's page is published to this computer alone. Remote access does not change
that: Tailscale's own program on this computer takes the owner's devices' requests and hands them to a second
port of komet-core, also published to this computer alone, and that port is served through this class.

Why a door of its own and not one more name on the list of accepted hosts: Tailscale passes on the Host header
exactly as the far device sent it, so a far device can write `Host: localhost:3090`. Whether a request is
remote must therefore not be read from the request. It is read from where the request arrived: everything that
comes through this class is marked remote in the request's scope, which only the server writes, and nothing
that comes through the other listener is. The hub (komet/hub/app.py) reads the mark and nothing else.

The door lets through the hub's own paths and nothing more of komet-core.
"""
from __future__ import annotations

MARK = "komet.door"
REMOTE = "remote"


def is_remote(scope) -> bool:
    """Whether the request came through the remote door. The scope is the server's; no header reaches it."""
    return scope.get(MARK) == REMOTE


class RemoteDoor:
    def __init__(self, app, prefix: str = "/hub"):
        self.app, self.prefix = app, prefix

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # the hub speaks plain requests only; the listener behind this door runs no start-up of its own
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        path = scope.get("path", "")
        if path != self.prefix and not path.startswith(self.prefix + "/"):
            await send({"type": "http.response.start", "status": 404,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"cache-control", b"no-store")]})
            await send({"type": "http.response.body", "body": b"not found"})
            return
        await self.app({**scope, MARK: REMOTE}, receive, send)
