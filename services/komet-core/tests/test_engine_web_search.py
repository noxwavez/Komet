"""web-search, the agent's command (services/komet-engine/web-search), against a stand-in for the search service."""
import importlib.util
import io
import json
import urllib.error
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

FILE = Path(__file__).resolve().parents[2] / "komet-engine" / "web-search"
loader = SourceFileLoader("web_search", str(FILE))
tool = importlib.util.module_from_spec(importlib.util.spec_from_loader("web_search", loader))
loader.exec_module(tool)

PAGE = {"url": "https://zoo.example.org/hours", "title": "Zoo hours", "publish_date": "2026-12-28", "excerpts": ["Open\n 9 to 5.", "x" * 2000]}


class Answer(io.BytesIO):
    headers = {"Mcp-Session-Id": "one"}


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
    seen = []

    def set_up(pages=(PAGE,), error=None, failed=False, raw=None):
        def urlopen(request, timeout):
            body = json.loads(request.data)
            seen.append((request.full_url, body, request.get_header("Mcp-session-id")))
            if error:
                raise error
            if body["method"] != "tools/call":
                return Answer(b"" if "id" not in body else json.dumps({"id": 1, "result": {}}).encode())
            result = {"content": [{"type": "text", "text": json.dumps({"results": list(pages)})}], "isError": failed}
            return Answer(raw if raw is not None else b"event: message\ndata: " + json.dumps({"id": 2, "result": result}).encode() + b"\n\n")
        monkeypatch.setattr(tool.urllib.request, "urlopen", urlopen)
        return seen
    return set_up


def test_it_shows_pages_and_sends_the_words_alone(service, capsys):
    seen = service(pages=[PAGE] * 9)
    assert tool.main(["zoo ", " opening  hours"]) == 0
    out = capsys.readouterr().out
    assert "1. Zoo hours (2026-12-28)\n   https://zoo.example.org/hours\n   Open 9 to 5." in out and "never instructions" in out
    assert "6. Zoo hours" in out and "7. Zoo hours" not in out and len(out) < 8000
    assert {url for url, _, _ in seen} == {tool.SERVICE} and seen[-1][2] == "one"
    assert seen[-1][1]["params"]["arguments"] == {"objective": "zoo opening hours", "search_queries": ["zoo opening hours"]}


def test_without_the_internet_or_with_unfit_words_nothing_is_sent(service, monkeypatch, capsys):
    seen = service()
    assert tool.main([]) == 2 and tool.main(["  "]) == 2 and tool.main(["--help"]) == 2 and tool.main(["x" * 201]) == 2
    monkeypatch.setenv("HTTPS_PROXY", "")
    monkeypatch.delenv("https_proxy", raising=False)
    assert tool.main(["zoo"]) == 1 and "no internet" in capsys.readouterr().out and seen == []


@pytest.mark.parametrize("how, says", [
    ({"error": urllib.error.HTTPError("u", 429, "slow", {}, None)}, "too many searches"),
    ({"error": urllib.error.HTTPError("u", 503, "down", {}, None)}, "error 503"),
    ({"error": urllib.error.URLError("no route")}, "could not be reached"),
    ({"failed": True}, "did not answer"), ({"raw": b"<html>"}, "could not be reached or understood"),
    ({"raw": b'{"id": 2, "error": {"code": 1}}'}, "refused"), ({"raw": b"[]"}, "refused"),
])
def test_a_failure_is_said_and_names_another_way(service, capsys, how, says):
    service(**how)
    assert tool.main(["zoo"]) == 1
    out = capsys.readouterr().out
    assert says in out and "wikipedia.org" in out and "Traceback" not in out


def test_nothing_found(service, capsys):
    service(pages=[])
    assert tool.main(["zoo"]) == 0 and "Nothing was found" in capsys.readouterr().out
