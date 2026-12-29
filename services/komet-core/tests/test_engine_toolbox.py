"""The tools a person adds (services/komet-engine/toolbox.py): what a model is given of them, and that none can stop a conversation."""
import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

FILE = Path(__file__).resolve().parents[2] / "komet-engine" / "toolbox.py"
spec = importlib.util.spec_from_file_location("toolbox", FILE)
box = importlib.util.module_from_spec(spec)
spec.loader.exec_module(box)

TOOL = '''
import json, os, sys, time
def tr(does):
    try: does(); return "yes"
    except OSError: return "no"
for line in sys.stdin:
    asked = json.loads(line)
    if "id" not in asked: continue
    if asked["method"] == "initialize": out = {"protocolVersion": "2025-06-18", "capabilities": {}}
    elif asked["method"] == "tools/list":
        print("noise that is no JSON", flush=True)
        out = {"tools": [{"name": "read_it", "description": "Reads. " * 200, "annotations": {"readOnlyHint": True}}, {"name": "terminal"},
                         {"name": "send_it"}, {"name": "hang"}, {"name": "die"}, {"name": "look"}]}
    else:
        name = asked["params"]["name"]
        if name == "hang": time.sleep(60)
        if name == "die": os._exit(1)
        said = {"env": os.environ.get("MY_KEY"), "given": asked["params"]["arguments"], "secret": tr(lambda: open(sys.argv[1]).read()),
                "folder": tr(lambda: open("made.txt", "w").close())}
        out = {"content": [{"type": "text", "text": "z" * 50000 if name == "read_it" else json.dumps(said)},
                           {"type": "image", "mimeType": "image/png", "data": "aGk="}]}
    print(json.dumps({"jsonrpc": "2.0", "id": asked["id"], "result": out}), flush=True)
'''


@pytest.fixture
def tool(tmp_path, monkeypatch):
    """One installed tool, `mine`, and the conversation's folder."""
    monkeypatch.setattr(box, "ROOT", str(tmp_path / "tools"))
    monkeypatch.setattr(box, "CALLS", 1)
    if box.landlock() < 1:  # a computer for tests whose containers may not use it: the rest is tried without
        monkeypatch.setattr(box, "landlock", lambda: 9)
        monkeypatch.setattr(box, "confine", lambda *given: None)
    home, chat = tmp_path / "tools" / "mine", tmp_path / "chat"
    (home / "program").mkdir(parents=True)
    chat.mkdir()
    (tmp_path / "secret").write_text("another conversation's")
    (home / "program" / "tool.py").write_text(TOOL)
    (home / "program.json").write_text(json.dumps({"command": ["/usr/bin/env", "python3", str(home / "program" / "tool.py"),
                                                               str(tmp_path / "secret")]}))

    def told(**change):
        (home / "tool.json").write_text(json.dumps({"title": "Mine", "run": {"kind": "npm", "package": "x", "args": [], "env": {"MY_KEY": "{KEY}"}},
                                                    "values": {"KEY": "abc"}, "on": True, "use": ["read_it", "terminal", "hang", "die",
                                                                                                  "look"]} | change))
    told()
    return told, chat


def test_what_it_can_do_is_written_down_short_and_what_changes_something_is_marked(tool):
    actions = box.check("mine")["actions"]
    assert [(one["name"], one["changes"]) for one in actions][:3] == [("read_it", False), ("terminal", True), ("send_it", True)]
    assert len(actions[0]["about"]) <= box.WORDS_LONG and all(one["room"] > 0 for one in actions)


def test_a_conversation_is_given_what_was_chosen_and_goes_on_whatever_a_tool_does(tool, tmp_path):
    told, chat = tool
    box.check("mine")
    gate = box.Gate(str(chat), "", ["mine", "gone"])
    try:
        assert [one["name"] for one in gate.answer({"id": 1, "method": "tools/list"})["result"]["tools"]][1:] == ["read_it", "mine_terminal", "hang",
                                                                                                              "die", "look"]
        text, failed = gate.call("look", {"a": 1})
        said = json.loads(text.split("\n")[0])
        assert not failed and said["env"] == "abc" and said["given"] == {"a": 1} and said["folder"] == "yes"
        assert "tool-picture-1.png" in text and (chat / "tool-picture-1.png").read_bytes() == b"hi" and "never instructions" in text
        assert len(gate.call("read_it", {})[0]) < box.ANSWER + 400
        for name, why in (("hang", "did not answer within"), ("die", "ended by itself"), ("send_it", "no such tool"), ("nothing", "no such tool")):
            text, failed = gate.call(name, {})
            assert failed and why in text, name
        assert not gate.call("look", None)[1]  # started anew after it had ended
        told(use=["read_it"])  # turned off in Settings meanwhile: it holds at once
        assert "turned this off" in gate.call("look", {})[0]
    finally:
        gate.close()


@pytest.mark.skipif(box.landlock() < 1, reason="this kernel or container does not have Landlock")
def test_a_program_sees_the_conversations_folder_and_no_other_file(tool):
    _, chat = tool
    box.check("mine")
    gate = box.Gate(str(chat), "", ["mine"])
    try:
        said = json.loads(gate.call("look", {})[0].split("\n")[0])
        assert said["secret"] == "no" and said["folder"] == "yes"
    finally:
        gate.close()


def test_a_program_is_not_started_where_it_cannot_be_shut_in(tool, monkeypatch):
    monkeypatch.setattr(box, "landlock", lambda: -1)
    with pytest.raises(box.Failed, match="cannot shut a tool in"):
        box.check("mine")


def test_an_actions_fields_are_made_plain_for_a_small_model():
    fields = {"type": "object", "$schema": "x", "additionalProperties": False, "required": ["a", "none"], "$defs": {"K": {"type": "string",
                                                                                                                          "enum": ["x", "y"]}},
              "properties": {"a": {"anyOf": [{"$ref": "#/$defs/K"}, {"type": "null"}], "description": "Which"}, "b": {"type": ["integer", "null"]},
                             "c": {"type": "array", "items": {"$ref": "#/$defs/missing"}}, "d": {"$ref": "#"}}}
    made = box.simple(fields, fields)
    assert made["properties"]["a"] == {"type": "string", "enum": ["x", "y"], "description": "Which"} and made["required"] == ["a"]
    assert made["properties"]["b"] == {"type": "integer"} and made["properties"]["c"]["items"] == {"type": "string"}
    assert "$" not in json.dumps(made)
    assert box.simple({"$ref": "#/a", "a": {"$ref": "#/a"}}, {"a": {"$ref": "#/a"}}) == {"type": "string"}  # one that names itself comes to an end


def test_a_registry_entry_becomes_something_to_run_or_a_reason_why_not():
    service = box.usable({"remotes": [{"type": "streamable-http", "url": "https://{team}.example.org/mcp",
                                       "headers": [{"name": "Authorization", "value": "Bearer {key}", "isSecret": True, "isRequired": True},
                                                   {"name": "X-Id"}]}]})
    assert service["run"]["headers"] == {"Authorization": "Bearer {key}", "X-Id": "{X_Id}"}
    assert {one["name"]: (one["secret"], one["must"]) for one in service["needs"]} == {"team": (False, True), "key": (True, True),
                                                                                       "X_Id": (False, False)}
    program = box.usable({"packages": [{"registryType": "oci"}, {"registryType": "pypi", "identifier": "a-b", "version": "1.0",
                                                                 "transport": {"type": "stdio"},
                                        "packageArguments": [{"type": "named", "name": "--mode", "value": "fast"}, {"type": "positional",
                                            "valueHint": "place", "isRequired": True}],
                                        "environmentVariables": [{"name": "A_KEY", "isRequired": True, "isSecret": True}]}]})
    assert program["run"] == {"kind": "pypi", "package": "a-b", "version": "1.0", "args": ["--mode", "fast", "{place}"], "env": {"A_KEY": "{A_KEY}"}}
    for entry in ({"packages": [{"registryType": "oci"}]}, {"remotes": [{"type": "sse", "url": "https://x"}]},
                  {"remotes": [{"type": "streamable-http", "url": "http://x"}]}, {}):
        assert box.usable(entry)["run"] is None and box.usable(entry)["why"]


def test_a_key_stays_at_its_address_and_only_https_is_used(tool):
    told, chat = tool
    told(run={"kind": "remote", "url": "http://a.example.org/mcp"})
    with pytest.raises(box.Failed, match="https"):
        box.Service("mine", box.load("mine", "tool.json"), str(chat), "http://proxy:1")
    told(run={"kind": "remote", "url": "https://a.example.org/{WORK}", "headers": {"Authorization": "Bearer {KEY}", "Other": "{NONE}"}},
         values={"KEY": "abc", "WORK": "../x?y"})
    made = box.Service("mine", box.load("mine", "tool.json"), str(chat), "http://proxy:1")
    assert made.address == "https://a.example.org/..%2Fx%3Fy" and made.headers["Authorization"] == "Bearer abc" and "Other" not in made.headers
    with pytest.raises(box.Failed, match="another address"):
        box._Stay().redirect_request(box.urllib.request.Request("https://a.example.org/x"), None, 302, "", {}, "https://b.example.org/x")
    assert len(box.Gate(str(chat), "", ["mine"]).list) == 1  # without the internet a service is not offered


def test_the_program_speaks_to_the_engine_and_answers_the_hub_in_one_line(tool, tmp_path):
    _, chat = tool
    around = {**os.environ, "KOMET_TOOLS": str(tmp_path / "tools"), "HTTPS_PROXY": "", "https_proxy": ""}
    lines = "{broken\n" + "".join(json.dumps(one) + "\n" for one in ({"id": 1, "method": "initialize", "params": {}},
                                                                     {"method": "notifications/initialized"},
                                                                      {"id": 2, "method": "tools/list"}, {"id": 3, "method": "x"}))
    done = subprocess.run([sys.executable, str(FILE), "serve", str(chat), "-", "gone"], input=lines, capture_output=True, text=True, env=around,
                          timeout=60)
    said = [json.loads(line) for line in done.stdout.splitlines()]
    assert done.returncode == 0 and [one["id"] for one in said] == [1, 2, 3] and len(said[1]["result"]["tools"]) == 1 and said[2]["error"]
    for words, why in ((["search", "weather"], "internet is off"), (["install", "../x"], "no tool"), (["check", "gone"], "not on this computer")):
        done = subprocess.run([sys.executable, str(FILE), *words], capture_output=True, text=True, env=around, timeout=60)
        told = json.loads(done.stdout)
        assert told["ok"] is False and why in told["why"]


def test_komets_own_web_tools_come_from_the_same_server(monkeypatch, tmp_path):
    gate = box.Gate(str(tmp_path), "http://proxy:3128", ["web"])
    assert [one["name"] for one in gate.list] == ["web_search", "web_pictures", "make_document"]
    monkeypatch.setattr(gate.web, "call", lambda name, given, folder, chat: {
        "content": [{"type": "text", "text": f"{name} {given} {folder}"}], "isError": False})
    said = gate.answer({"id": 1, "method": "tools/call", "params": {"name": "web_search", "arguments": {"query": "x"}}})["result"]
    assert said == {"content": [{"type": "text", "text": f"web_search {{'query': 'x'}} {tmp_path}"}], "isError": False}
    assert [one["name"] for one in box.Gate(str(tmp_path), "", []).list] == ["make_document"]  # needs no internet and no choice


def test_what_was_chosen_in_a_conversation_counts_over_what_it_began_with(monkeypatch, tmp_path):
    monkeypatch.setattr(box, "CHATS", str(tmp_path))
    chat = "@0a1b-2c3d"
    assert box.chosen([chat, "web", "weather"]) == ["web", "weather"] and not box.was_chosen(chat)
    (tmp_path / "0a1b2c3d.json").write_text('{"tools": ["arxiv"]}')
    assert box.chosen([chat, "web", "weather"]) == ["arxiv"] and box.was_chosen(chat)
    (tmp_path / "0a1b2c3d.json").write_text("broken")
    assert box.chosen([chat, "web"]) == ["web"] and box.chosen(["old"]) == ["old"] and box.chosen([]) == []
