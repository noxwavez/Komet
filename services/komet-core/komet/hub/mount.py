"""Mount point for the hub: nothing unless flag:hub is ON and the engine is configured; never fails app start.

Server-owned inputs only, all from the environment of komet-core: the engine's address and key, the model
and Ollama's addresses, the model's context, the speech service,
whether the engine has its way out to the internet, whether answers are passed on as they are written,
the hub's local origins, the address of the remote door. The page chooses none of them.
"""
from __future__ import annotations

import logging
import os
from functools import partial

from ..config import data_dir, feature_on
from .accounts import AccountStore
from .advanced import Advanced
from .app import create_hub, remote_origin
from .backups import computer, daily_backup, last_backup, version
from .brain import BrainStore
from .engine import Engine
from .health import Health
from .keep import Keeper
from .learn import Model
from .lifetime import LifeStore
from .listen import Listener
from .live import Writing
from .memory import MemoryStore
from .models import Models
from .settings import SettingsStore
from .store import ConversationStore
from .switches import Switches
from .system import make_system
from .tasks import TaskStore
from .tools import Tools
from .warm import Warm
from .words import Words

log = logging.getLogger(__name__)
PREFIX = "/hub"


def build_hub(*, enabled=None, env=None, data=None):
    """The hub app; None while the flag is OFF or no engine key is configured. Raises on invalid configuration."""
    if not (feature_on("hub") if enabled is None else enabled):
        return None
    env = os.environ if env is None else env
    if not env.get("KOMET_ENGINE_KEY"):  # an install without the agent engine: there is nothing to mount
        return None
    port = env.get("KOMET_DASHBOARD_PORT", "3090")
    folder = (data_dir() if data is None else data) / "hub"
    folder.mkdir(parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)  # accounts, the conversation list, the memory and the kept copies: for KOMET's own user alone
    except OSError:
        pass
    engine = Engine(env.get("KOMET_ENGINE_URL", "http://komet-engine:8000"), env.get("KOMET_ENGINE_KEY", ""))
    try:  # set by `komet-hub.sh remote on` alone; a value that is not a Tailscale name leaves the remote door shut, the page as it is
        remote = remote_origin(env.get("KOMET_HUB_REMOTE_ORIGIN"))
    except ValueError:
        log.warning("Remote access stays off: KOMET_HUB_REMOTE_ORIGIN is not a Tailscale address")
        remote = None
    ollama = env.get("KOMET_HUB_OLLAMA_URL", "http://komet-ollama:11434")
    model, said = env.get("KOMET_HUB_MODEL", "komet-gemma-128k"), env.get("KOMET_HUB_SAID_FOLDER", "/said")
    own = env.get("KOMET_HUB_MODEL_OWN", "gemma4:26b-a4b-it-qat")
    loaded = env.get("KOMET_HUB_LOADED") or "-1"  # as Ollama takes it: -1 is always
    keep = -1 if loaded == "-1" else loaded
    advanced = Advanced(folder / "settings.sqlite")
    context, internet = int(env.get("KOMET_HUB_CONTEXT", "131072")), env.get("KOMET_HUB_INTERNET") == "1"
    return create_hub(
        accounts=AccountStore(folder / "accounts.sqlite"), conversations=ConversationStore(folder / "conversations.sqlite"),
        engine=engine, origin=env.get("KOMET_HUB_ORIGINS", f"http://localhost:{port},http://127.0.0.1:{port}"),
        model=model, model_url=ollama.rstrip("/") + "/v1",
        context=context, tools=Tools(engine, advanced, context=context, internet=internet, zone=env.get("KOMET_HUB_TZ") or "UTC"),
        system=make_system(ollama), prefix=PREFIX, keeper=Keeper(folder / "keep", engine), memory=MemoryStore(folder / "memory.sqlite"),
        warm=Warm(ollama, model, keep=keep), advanced=advanced, loaded="always" if keep == -1 else loaded, computer=partial(computer, said),
        models=Models(ollama, base=env.get("KOMET_HUB_MODEL_BASE") or own, own=own, notes=advanced, computer=partial(computer, said), folder=folder),
        internet=internet,
        home=env.get("KOMET_HUB_HOME") or None,  # where KOMET's folder is, for Settings to show
        browser=env.get("KOMET_HUB_BROWSER") == "1",  # the owner turned the agent's browser on (komet-hub.sh browser on)
        remote=remote,  # the owner turned remote access on (komet-hub.sh remote on)
        team=env.get("KOMET_HUB_TEAM") == "1",  # the owner turned KOMET's specialists on (komet-hub.sh team on)
        follow=True,  # komet-core follows the turns it starts, so a hand-off is carried out with no page open
        writing=Writing(engine.listen) if env.get("KOMET_HUB_STREAM", "1") != "0" else None,  # "0": answers arrive whole, as before
        words=Words(folder / "words.sqlite"),  # what was said, for Search; made again from the engine when it is not there
        # A project's Brain: its pages, and the model already there reading for it while nobody uses KOMET (komet/hub/learn.py).
        brain=BrainStore(folder / "brain.sqlite", zone=env.get("KOMET_HUB_TZ") or "UTC"),
        learns=Model(ollama, model, keep=keep),
        settings=SettingsStore(folder / "settings.sqlite"), life=LifeStore(folder / "files.sqlite"),
        # Tasks are kept whatever the switch says; nothing runs unless the owner turned them on (komet-hub.sh tasks on).
        # KOMET_HUB_TZ is the computer's time zone, for an account that has not said its own.
        tasks=TaskStore(folder / "tasks.sqlite", zone=env.get("KOMET_HUB_TZ") or "UTC"), tasks_on=env.get("KOMET_HUB_TASKS") == "1",
        switches=Switches(env.get("KOMET_HUB_SWITCH_FOLDER", "/switch")) if env.get("KOMET_HUB_SWITCHES") == "1" else None,
        last_backup=partial(last_backup, said), version=partial(version, said),  # written by komet-hub.sh, only read here
        health=Health(folder, ollama=ollama, model=model, last=partial(last_backup, said), daily=partial(daily_backup, said)),
        listener=Listener(env["KOMET_HUB_LISTEN_URL"]) if env.get("KOMET_HUB_LISTEN_URL") else None)


def mount_hub(application, **options) -> bool:
    """Mount at /hub when the flag is ON and configuration is complete; report whether it did."""
    try:
        hub = build_hub(**options)
    except Exception as exc:
        log.warning("Hub not mounted: %s", type(exc).__name__)
        return False
    if hub is None:
        return False
    application.mount(PREFIX, hub)
    application.state.hub_warm = hub.state.warm
    application.state.hub_resume = hub.state.resume
    application.state.hub_words = hub.state.words  # reads the old conversations for Search once komet-core has started
    application.state.hub_tasks = hub.state.tasks  # the scheduler of tasks: komet-core starts and stops it (komet/app.py)
    application.state.hub_learner = hub.state.learner  # learns for the projects' Brains while nobody uses KOMET (komet/hub/learn.py)
    application.state.hub_files = hub.state.files  # what deletes files whose time is up (komet/hub/lifetime.py): the same
    log.info("Hub mounted at %s", PREFIX)
    return True
