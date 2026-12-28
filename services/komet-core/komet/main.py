"""Run komet-core: one process, one app, one listener, and a second only while remote access is on (`listeners` is the list).

  :3090  the hub (published to 127.0.0.1 on the host by the compose file)
  :3091  the hub's remote door, only when KOMET_HUB_REMOTE_ORIGIN is set (`komet-hub.sh remote on`); published to
         127.0.0.1 on the host by compose/docker-compose.hub.remote.yml and reached through Tailscale alone
"""

from __future__ import annotations

import asyncio
import faulthandler
import io
import logging
import os
import signal
import sys

import uvicorn

PORT = int(os.environ.get("KOMET_DASHBOARD_PORT", "3090"))  # the name is older than the hub; komet/hub/mount.py reads the same one
REMOTE_PORT = 3091  # inside the container only; the compose overlay decides the port on the host


def setup_logging() -> None:
    """The hub's log lines go to the container log; httpx request lines are noise."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


def dump_state() -> None:
    """SIGUSR1: write every thread's stack and every asyncio task's stack to the container log."""
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
    buf = io.StringIO()
    for task in asyncio.all_tasks():
        task.print_stack(limit=8, file=buf)
    sys.stderr.write("asyncio tasks:\n" + buf.getvalue())
    sys.stderr.flush()


GRACE = 3  # seconds an open answer may still take when komet-core stops: the browser's live feed would never end by itself


def listeners(app) -> list[uvicorn.Config]:
    """Every address komet-core listens on, in the order they are started. There is one, and two with remote access on.

    Forwarded headers are never trusted (proxy_headers off): the hub checks Host and Origin as they arrive. The app's
    own start and stop (its lifespan) run on the first listener; one added after it must say lifespan="off", or
    they would run twice.
    """
    configs = [uvicorn.Config(app, host="0.0.0.0", port=PORT, lifespan="on", log_level="info", proxy_headers=False, timeout_graceful_shutdown=GRACE)]
    # ---- remote access ----
    # The remote door is a listener of its own so that where a request arrived, and no header of it, says that it
    # came from outside (komet/hub/door.py). It exists only while the switch is on: off, nothing listens on 3091.
    from .hub.app import remote_origin
    from .hub.door import RemoteDoor

    try:  # the hub reads the same value the same way (komet/hub/mount.py): one that is not a Tailscale name opens nothing
        remote = remote_origin(os.environ.get("KOMET_HUB_REMOTE_ORIGIN"))
    except ValueError:
        remote = None
    if remote:
        configs.append(uvicorn.Config(RemoteDoor(app), host="0.0.0.0", port=REMOTE_PORT, lifespan="off", log_level="info", proxy_headers=False,
                                      timeout_graceful_shutdown=GRACE))
    # ---- end of remote access ----
    return configs


async def serve() -> None:
    setup_logging()
    asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, dump_state)
    from .app import app

    await asyncio.gather(*(uvicorn.Server(config).serve() for config in listeners(app)))


if __name__ == "__main__":
    asyncio.run(serve())
