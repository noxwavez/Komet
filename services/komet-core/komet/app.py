"""komet-core ASGI app: the hub's gateway. One app on one listener (port 3090): /health, and the hub at /hub."""

from __future__ import annotations

import contextlib

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from . import VERSION
from .hub.mount import PREFIX, mount_hub


def create_app() -> FastAPI:
    """Build a fresh app (tests build their own)."""

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI):
        warm = getattr(application.state, "hub_warm", None)
        if warm is not None:  # the hub's model is loaded now, not at the first message
            warm.nudge()
        resume = getattr(application.state, "hub_resume", None)
        if resume is not None:  # hand-offs a stopped komet-core left are taken up again (komet/hub/team.py)
            resume()
        words = getattr(application.state, "hub_words", None)
        if words is not None:  # what was said before the search knew of it is read in the background (komet/hub/words.py)
            words.start()
        tasks = getattr(application.state, "hub_tasks", None)
        if tasks is not None:  # the hub's scheduler of tasks: one, for as long as komet-core runs (komet/hub/tasks.py)
            tasks.start()
        learner = getattr(application.state, "hub_learner", None)
        if learner is not None:  # reads for the projects' Brains while nobody uses KOMET (komet/hub/learn.py)
            learner.start()
        files = getattr(application.state, "hub_files", None)
        if files is not None:  # looks at the files whose owner gave them a time (komet/hub/lifetime.py)
            files.start()
        try:
            yield
        finally:
            if learner is not None:
                await learner.stop()
            if tasks is not None:
                await tasks.stop()
            if files is not None:
                await files.stop()

    application = FastAPI(title="KOMET", version=VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @application.get("/health")
    async def health() -> dict:
        return {"ok": True, "version": VERSION}

    @application.get("/", include_in_schema=False)
    async def index() -> RedirectResponse:
        # A person types localhost:3090, and the address leads to the hub. A relative address: komet-core never has to know its own host or port.
        return RedirectResponse(PREFIX + "/", status_code=307)

    mount_hub(application)
    return application


app = create_app()
