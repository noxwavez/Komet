"""web_search and web_pictures as tools of the agent (services/komet-engine/webtools.py), spoken to as the engine does."""
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from komet.hub.agent import agent_spec
from komet.hub.engine import in_folder, web_tools
from komet.hub.view import view

FILE = Path(__file__).resolve().parents[2] / "komet-engine" / "webtools.py"
spec = importlib.util.spec_from_file_location("webtools", FILE)
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


def test_it_speaks_the_protocol_and_survives_what_is_no_request(tmp_path):
    asked = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"}, "not a request", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
             {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}, {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rm"}},
             {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "web_pictures", "arguments": {"what": ""}}}]
    lines = "{broken\n" + "".join(json.dumps(one) + "\n" for one in asked)
    done = subprocess.run([sys.executable, str(FILE), str(tmp_path), "http://127.0.0.1:9"], input=lines, capture_output=True, text=True, timeout=60)
    said = {one["id"]: one for one in map(json.loads, done.stdout.splitlines())}
    assert done.returncode == 0 and list(said) == [1, 2, 3, 4, 5]
    assert [one["name"] for one in said[2]["result"]["tools"]] == ["web_search", "web_pictures", "make_document"]
    assert said[3]["error"]["code"] == -32601 and said[4]["error"]["code"] == -32602 and said[5]["result"]["isError"] is True


@pytest.mark.parametrize("name, given, words", [
    ("web_pictures", {"what": "sea otter", "count": 4}, ["sea otter", "4"]), ("web_pictures", {"what": "sea otter", "count": 99}, ["sea otter", "8"]),
    ("web_pictures", {"query": "sea otter"}, ["sea otter"]), ("web_search", {"query": "spurs score", "count": 4}, ["spurs score"]),
    ("web_search", {}, []), ("web_search", None, [])])
def test_what_the_model_gives_becomes_what_the_command_takes(name, given, words):
    assert tool.words_of(name, given) == words


def test_it_works_in_the_conversations_folder_and_a_fault_is_an_answer(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    here = tmp_path / "chat"
    here.mkdir()

    class Fake:
        @staticmethod
        def main(argv):
            Path("a.jpg").write_text(" ".join(argv))
            print("saved a.jpg")
            return 0
    monkeypatch.setattr(tool, "program", lambda name: Fake)
    assert tool.call("web_pictures", {"what": "sky"}, str(here)) == {"content": [{"type": "text", "text": "saved a.jpg"}], "isError": False}
    assert (here / "a.jpg").read_text() == "sky"
    monkeypatch.setattr(Fake, "main", lambda argv: 1 / 0)
    broken = tool.call("web_search", {"query": "sky"}, str(here))
    assert broken["isError"] and "do not make up a result" in broken["content"][0]["text"]


def test_only_an_agent_with_the_internet_has_them_each_in_its_own_folder():
    def made(**how):
        return agent_spec(model="komet-gemma-32k", model_url="http://k/v1", **how)
    online = made(internet=True)
    assert online["mcp_config"] == web_tools()
    assert in_folder(online, "/workspace/a/b")["mcp_config"]["web"]["args"][1] == "/workspace/a/b"
    assert online["mcp_config"] == web_tools()  # the one all conversations are made from is left as it was
    for without in (made(), made(internet=True, without=("internet",))):
        assert in_folder(without, "/workspace/a")["mcp_config"]["web"]["args"][1:] == ["/workspace/a", "-"]  # documents, and no way out


def test_the_page_says_what_was_looked_for():
    event = {"kind": "ActionEvent", "tool_name": "web_pictures", "action": {"kind": "MCPToolAction", "data": {"what": "sea\notter", "count": 2}}}
    assert [(one["kind"], one["text"]) for one in view(event)] == [("tool", "web pictures: sea otter")]
