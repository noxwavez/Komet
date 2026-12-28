"""The hub mounts only when flag:hub is ON and an engine key is configured, and never stops komet-core from starting."""
import json
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from komet.hub.mount import PREFIX, build_hub, mount_hub

KEY = "k" * 40
ENV = {"KOMET_ENGINE_KEY": KEY, "KOMET_ENGINE_URL": "http://komet-engine:8000", "KOMET_DASHBOARD_PORT": "3090"}


def test_flag_off_or_no_engine_key_mounts_nothing(tmp_path):
    assert build_hub(enabled=False, env=ENV, data=tmp_path) is None
    assert build_hub(enabled=True, env={}, data=tmp_path) is None
    application = FastAPI()
    assert mount_hub(application, enabled=True, env={}, data=tmp_path) is False
    assert TestClient(application).get("/hub/").status_code == 404
    assert not (tmp_path / "hub").exists()  # nothing is created for an install that has no hub


def test_bad_configuration_is_logged_by_its_kind_only_and_the_app_still_starts(tmp_path, caplog):
    application = FastAPI()
    with caplog.at_level(logging.WARNING):
        for env in ({**ENV, "KOMET_ENGINE_KEY": "short-secret"}, {**ENV, "KOMET_HUB_ORIGINS": "http://komet.example"},
                    {**ENV, "KOMET_ENGINE_URL": "komet-engine"}, {**ENV, "KOMET_HUB_CONTEXT": "4096"}, {**ENV, "KOMET_HUB_CONTEXT": "big"}):
            assert mount_hub(application, enabled=True, env=env, data=tmp_path) is False
    assert caplog.text.count("Hub not mounted: ValueError") == 5 and "short-secret" not in caplog.text


def test_with_the_flag_and_a_key_the_page_is_served_on_the_configured_local_host_only(tmp_path):
    application = FastAPI()
    assert mount_hub(application, enabled=True, env=ENV, data=tmp_path) is True and PREFIX == "/hub"
    client = TestClient(application, base_url="http://localhost:3090")
    assert client.get("/hub/").status_code == 200 and client.get("/hub/api/me").status_code == 401
    assert TestClient(application, base_url="http://localhost:3080").get("/hub/").status_code == 403
    assert (tmp_path / "hub" / "accounts.sqlite").exists()


def test_the_hubs_data_folder_is_for_komets_own_user_alone(tmp_path):
    import stat

    (tmp_path / "hub").mkdir(mode=0o755)  # as an install from before this change left it
    (tmp_path / "hub").chmod(0o755)
    assert mount_hub(FastAPI(), enabled=True, env=ENV, data=tmp_path) is True
    assert stat.S_IMODE((tmp_path / "hub").stat().st_mode) == 0o700


def test_the_system_page_is_told_of_the_last_backup_and_of_nothing_when_none_was_noted(tmp_path):
    from komet.hub.accounts import AccountStore

    said, data = tmp_path / "said", tmp_path / "data"
    application = FastAPI()
    assert mount_hub(application, enabled=True, env={**ENV, "KOMET_HUB_SAID_FOLDER": str(said)}, data=data) is True
    store = AccountStore(data / "hub" / "accounts.sqlite")
    store.add("person", "a long password of the test")  # not the administrator: a time is nobody's secret
    store.close()
    client = TestClient(application, base_url="http://localhost:3090", headers={"Origin": "http://localhost:3090"})
    assert client.get("/hub/api/system").status_code == 401
    assert client.post("/hub/api/login", json={"name": "person", "password": "a long password of the test"}).status_code == 200
    assert client.get("/hub/api/system").json()["backup"] is None
    said.mkdir()
    (said / "backup.json").write_text('{"made": 1798300000, "encrypted": true, "folder": "/secret/place"}')
    assert client.get("/hub/api/system").json()["backup"] == {"made": 1798300000, "encrypted": True}


def test_the_version_is_what_the_script_wrote_and_nothing_else_is_passed_on(tmp_path):
    from komet.hub.backups import version

    assert version(tmp_path) is None
    good = {"commit": "abc1234", "date": "2026-12-27", "installed": True}
    file = tmp_path / "version.json"
    file.write_text(json.dumps({**good, "folder": "/secret/place"}))
    assert version(tmp_path) == good
    for wrong in ({"commit": "main; rm"}, {"commit": 1234567}, {"date": "yesterday"}, {"date": None}, {"installed": "yes"}):
        file.write_text(json.dumps({**good, **wrong}))
        assert version(tmp_path) is None, wrong


def test_the_flag_is_on_in_the_repository_and_the_core_app_mounts_the_hub_last():
    from komet.config import feature_on

    assert feature_on("hub") is True
    source = __import__("komet.app", fromlist=["x"]).__file__
    text = open(source, encoding="utf-8").read()
    # Before the hub come the app's own two routes; the hub is still the last thing the app mounts.
    health, bare = text.index('@application.get("/health")'), text.index('@application.get("/", include_in_schema=False)')
    assert health < bare < text.index("mount_hub(application)")
    assert text.rstrip().split("mount_hub(application)")[1].lstrip().startswith("return application")


def hub_app(monkeypatch, tmp_path, **env):
    """komet-core's own app, as the container builds it, with the data in a temporary folder."""
    from komet.app import create_app

    monkeypatch.setenv("KOMET_DATA_DIR", str(tmp_path))
    for name in ("KOMET_ENGINE_KEY", "KOMET_ENGINE_URL", "KOMET_HUB_ORIGINS", "KOMET_HUB_CONTEXT", "KOMET_DASHBOARD_PORT"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return create_app()


def test_the_bare_address_leads_to_the_hub_and_health_answers_without_a_sign_in(monkeypatch, tmp_path):
    # A person types localhost:3090. It sends the browser to the hub, by a relative address so that no host name is made up.
    client = TestClient(hub_app(monkeypatch, tmp_path, **ENV), base_url="http://localhost:3090")
    answer = client.get("/", follow_redirects=False)
    assert answer.status_code == 307 and answer.headers["location"] == "/hub/"
    assert client.get("/").status_code == 200 and client.get("/hub/api/me").status_code == 401
    health = client.get("/health")  # what the container's health check asks; it says nothing about anyone
    assert health.status_code == 200 and set(health.json()) == {"ok", "version"} and health.json()["ok"] is True
    # Nothing else answers beside the hub: the Dashboard's pages and the MCP mounts are gone.
    for path in ("/dashboard", "/api/status", "/mcp", "/mcp/core/", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 404, path


def test_without_an_engine_key_komet_core_still_starts_and_serves_no_hub(monkeypatch, tmp_path):
    client = TestClient(hub_app(monkeypatch, tmp_path), base_url="http://localhost:3090")
    assert client.get("/health").status_code == 200
    assert client.get("/", follow_redirects=False).headers["location"] == "/hub/" and client.get("/").status_code == 404
    assert not (tmp_path / "hub").exists()


def test_starting_komet_core_asks_for_the_model_to_be_loaded(monkeypatch, tmp_path):
    application = hub_app(monkeypatch, tmp_path, **ENV)
    nudged = []
    monkeypatch.setattr(application.state.hub_warm, "nudge", lambda: nudged.append(True))
    with TestClient(application, base_url="http://localhost:3090"):  # entering runs the app's start
        assert nudged == [True]


def test_komet_core_listens_once_and_trusts_no_forwarded_header(monkeypatch):
    import re
    from pathlib import Path

    from komet import main

    monkeypatch.delenv("KOMET_HUB_REMOTE_ORIGIN", raising=False)  # remote access off, as it is unless the owner turned it on
    [config] = main.listeners(object())  # one address
    assert (config.host, config.port, config.lifespan, config.proxy_headers) == ("0.0.0.0", 3090, "on", False)
    source = Path(main.__file__).read_text(encoding="utf-8")
    assert "proxy_headers=True" not in source and "forwarded_allow_ips" not in source
    # The image says the same: one port, and its health check asks that port. 8700 was the MCP listener's.
    repo = Path(__file__).resolve().parents[3]
    dockerfile = (repo / "services/komet-core/Dockerfile").read_text(encoding="utf-8")
    # Changed with remote access: the image names 3091 too, the remote door's port. Naming a port publishes nothing; the
    # case below holds that nothing listens there with the switch off, and test_hub_remote_script.py that only the
    # remote overlay publishes it, to this computer alone.
    assert re.findall(r"^EXPOSE (.*)$", dockerfile, re.M) == ["3090 3091"] and "http://127.0.0.1:3090/health" in dockerfile
    assert re.findall(r"^CMD (.*)$", dockerfile, re.M) == ['["python", "-m", "komet.main"]']
    for file in [repo / "services/komet-core/Dockerfile", *sorted((repo / "compose").glob("*.yml")), repo / "scripts/hub/komet-hub.sh"]:
        assert "8700" not in file.read_text(encoding="utf-8"), file


@pytest.mark.parametrize("value", ["", "   ", "http://laptop.example-net.ts.net", "https://localhost", "https://laptop.example-net.ts.net:8443", "1"])
def test_nothing_listens_for_remote_access_while_the_switch_is_off_or_its_address_is_not_a_tailscale_name(monkeypatch, value):
    from komet import main

    monkeypatch.setenv("KOMET_HUB_REMOTE_ORIGIN", value)
    assert [config.port for config in main.listeners(object())] == [3090]


def test_with_remote_access_on_a_second_listener_serves_the_hub_through_the_remote_door_and_nothing_else(monkeypatch):
    from komet import main
    from komet.hub.door import RemoteDoor

    app = object()
    monkeypatch.setenv("KOMET_HUB_REMOTE_ORIGIN", "https://laptop.example-net.ts.net")
    first, second = main.listeners(app)
    assert first.app is app and (first.port, first.lifespan) == (3090, "on")  # the local listener is what it was
    assert isinstance(second.app, RemoteDoor) and second.app.app is app  # never the bare app: the door is what marks a request remote
    assert (second.port, second.lifespan, second.proxy_headers) == (3091, "off", False)  # start-up runs once; forwarded headers are not trusted
