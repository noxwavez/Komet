"""What the hub page is given of an engine event, and the System panel's readings."""
import asyncio

import httpx
import pytest

from komet.hub import view as module
from komet.hub.system import host_state, make_system, models_state
from komet.hub.view import usage, view


def event(kind, source="agent", **more):
    return {"id": "e1", "timestamp": "2026-12-26T08:00:00.000000+00:00", "kind": kind, "source": source, **more}


def test_messages_keep_their_side_and_empty_ones_are_dropped():
    said = view(event("MessageEvent", "user", llm_message={"content": [{"type": "text", "text": "hello"}, {"type": "image"}]}))
    assert said == [{"kind": "user", "at": "2026-12-26T08:00:00.000000+00:00", "text": "hello"}]
    assert view(event("MessageEvent", "agent", llm_message={"content": "plain"}))[0]["kind"] == "assistant"
    assert view(event("MessageEvent", "agent", llm_message={"content": [{"type": "text", "text": "  "}]})) == []
    reminder = {"role": "user", "content": [{"type": "text", "text": "Your last response did not include a function call or a message."}]}
    assert view(event("MessageEvent", "environment", llm_message=reminder)) == []  # the engine's reminder to the model


def test_a_terminal_step_gives_the_thought_the_command_and_the_end_of_long_output():
    items = view(event("ActionEvent", thought=[{"text": "Check."}], tool_name="terminal", action={"command": "pytest -q"}))
    assert [(i["kind"], i["text"]) for i in items] == [("thought", "Check."), ("command", "pytest -q")]
    long = "x" * (module.OUTPUT + 500) + "LAST LINE"
    out = view(event("ObservationEvent", "environment", tool_name="terminal", observation={"content": [{"text": long}], "exit_code": 2}))[0]
    assert out["kind"] == "output" and out["failed"] is True and out["exit"] == 2
    assert out["text"].endswith("LAST LINE") and out["text"].startswith(module.CUT) and len(out["text"]) == module.OUTPUT + len(module.CUT)


def test_a_file_step_names_the_file_and_says_what_was_changed_in_it():
    # The text goes to the page: it is the person's own conversation.
    item = view(event("ActionEvent", thought=[], tool_name="file_editor", action={"command": "str_replace", "path": "/work/a.py",
                                                                                 "old_str": "SECRET OLD", "new_str": "SECRET NEW"}))
    assert item == [{"kind": "file", "at": "2026-12-26T08:00:00.000000+00:00", "text": "edit /work/a.py",
                     "was": "SECRET OLD", "now": "SECRET NEW"}]
    made = view(event("ActionEvent", thought=[], tool_name="file_editor", action={"command": "create", "path": "/work/b.py", "file_text": "x = 1"}))
    assert made[0]["made"] == "x = 1" and "was" not in made[0]
    seen = view(event("ActionEvent", thought=[], tool_name="file_editor", action={"command": "view", "path": "/work/b.py"}))
    assert not {"made", "was", "now"} & set(seen[0])


def test_finish_becomes_the_answer_and_other_tools_show_only_their_name():
    assert view(event("ActionEvent", thought=[], tool_name="finish", action={"message": "All done."}))[0] == {
        "kind": "assistant", "at": "2026-12-26T08:00:00.000000+00:00", "text": "All done."}
    assert view(event("ObservationEvent", "environment", tool_name="finish", observation={"content": "x"})) == []
    # Changed with the browser view: a step of the agent's own browser now says what it opens, as a terminal step says
    # its command (tests/test_hub_browser.py). A tool the hub does not know still shows its name and nothing it was given.
    other = event("ActionEvent", thought=[], tool_name="task_tracker", action={"note": "http://a.example/?token=SECRET"})
    assert view(other) == [{"kind": "tool", "at": "2026-12-26T08:00:00.000000+00:00", "text": "task_tracker"}]


def test_errors_are_shown_short_and_unknown_events_are_not_shown():
    assert view(event("AgentErrorEvent", error="boom " * 500))[0]["kind"] == "error"
    assert len(view(event("AgentErrorEvent", error="boom " * 500))[0]["text"]) <= module.LINE + len(module.CUT)
    for raw in (event("SystemPromptEvent", system_prompt={"text": "You are"}), event("PauseEvent"), event("ConversationStateUpdateEvent", key="x"),
                None, "text", 5, [], {}):
        assert view(raw) == []


def test_a_step_that_was_not_run_says_so_with_the_reason_given():
    refused = event("UserRejectObservation", "environment", tool_name="terminal", rejection_source="hook", action_id="a1",
                    rejection_reason="KOMET does not work as the administrator here.")
    assert view(refused) == [{"kind": "result", "at": refused["timestamp"], "failed": True,
                              "text": "Not run. KOMET does not work as the administrator here."}]
    assert view(event("UserRejectObservation", "environment", rejection_reason=None))[0]["text"] == "Not run."
    assert len(view(event("UserRejectObservation", "environment", rejection_reason="x" * 5000))[0]["text"]) <= module.LINE + len(module.CUT)


def test_a_summary_by_the_engine_is_a_fixed_note_and_its_text_stays_in_the_engine():
    items = view(event("Condensation", "environment", summary="USER_CONTEXT: private", forgotten_event_ids=["a", "b"]))
    assert [i["kind"] for i in items] == ["note"] and items[0]["text"] == module.SUMMARISED and "private" not in str(items)


def stats(counts):
    return event("ConversationStateUpdateEvent", "environment", key="stats", value={"usage_to_metrics": {"agent": {"accumulated_token_usage": counts}}})


def test_how_full_the_context_is_comes_from_the_engines_count_of_the_last_call():
    assert usage(stats({"prompt_tokens": 90000, "per_turn_token": 4168, "context_window": 32768})) == {"used": 4168, "of": 32768}
    assert view(stats({"per_turn_token": 4168, "context_window": 32768})) == []  # a reading, not something to show as a line
    for counts in ({"per_turn_token": 5}, {"per_turn_token": "5", "context_window": 32768}, {"per_turn_token": 5, "context_window": 0},
                   {"per_turn_token": -1, "context_window": 32768}, {"per_turn_token": True, "context_window": 32768}, None, "x"):
        assert usage(stats(counts)) is None
    for value in (None, {"usage_to_metrics": []}, {"usage_to_metrics": {"agent": None}}):
        assert usage(event("ConversationStateUpdateEvent", key="stats", value=value)) is None
    for raw in (event("ConversationStateUpdateEvent", key="execution_status", value="running"), event("MessageEvent"), None, 5, {}):
        assert usage(raw) is None


@pytest.mark.parametrize("raw", [
    event("ActionEvent", thought="not a list", tool_name="terminal", action="not a dict"),
    event("ActionEvent", thought=[None, 5, {"text": 7}], tool_name=None, action=None),
    event("ObservationEvent", tool_name="terminal", observation={"content": [None, {"text": None}], "exit_code": True, "is_error": "yes"}),
    event("MessageEvent", "user", llm_message=None), event("MessageEvent", "user", llm_message={"content": {"text": "x"}}),
    {"kind": "MessageEvent", "source": "user", "timestamp": 5, "llm_message": {"content": "hi"}},
])
def test_odd_shapes_never_raise_and_control_characters_are_removed(raw):
    for item in view(raw):
        assert isinstance(item["text"], str) and isinstance(item["at"], str)
    assert view(event("MessageEvent", "agent", llm_message={"content": "a\x1b[31mb\x00c\n\td"}))[0]["text"] == "a[31mbc\n\td"


def test_host_readings_come_from_proc_and_a_missing_file_is_no_error(tmp_path):
    (tmp_path / "loadavg").write_text("2.50 1.00 0.50 3/900 1234\n")
    (tmp_path / "meminfo").write_text("MemTotal:       1000 kB\nMemFree:  100 kB\nMemAvailable:    400 kB\n")
    state = host_state(str(tmp_path))
    assert (state["load"], state["memory_total"], state["memory_used"]) == (2.5, 1024000, 614400)
    assert set(host_state(str(tmp_path / "none"))) == {"cores"}


def test_the_model_line_is_read_from_ollama_and_bad_shapes_are_left_out():
    data = {"models": [{"name": "komet-gemma-32k:latest", "size": 100, "size_vram": 42, "context_length": 32768, "digest": "x"},
                       {"name": 5}, "junk", {"name": "odd", "size": "big", "size_vram": -1}]}
    assert models_state(data) == [{"name": "komet-gemma-32k:latest", "size": 100, "on_graphics_card": 42, "context": 32768},
                                  {"name": "odd", "size": 0, "on_graphics_card": 0, "context": None}]
    assert models_state(None) == [] and models_state({"models": "x"}) == []


def test_the_system_reading_says_when_ollama_is_not_reachable(tmp_path):
    def down(request):
        raise httpx.ConnectError("down", request=request)

    up = httpx.MockTransport(lambda request: httpx.Response(200, json={"models": [{"name": "m", "size": 10, "size_vram": 5}]}))
    assert asyncio.run(make_system("http://komet-ollama:11434", transport=httpx.MockTransport(down), proc=str(tmp_path))())["ollama"] is False
    state = asyncio.run(make_system("http://komet-ollama:11434/", transport=up, proc=str(tmp_path))())
    assert state["ollama"] is True and state["models"][0]["on_graphics_card"] == 5


def test_a_step_carries_its_name_and_the_thinking_before_it_when_the_engine_has_them():
    step = view(event("ActionEvent", thought=[], tool_name="terminal", action={"command": "ls"},
                      summary="Look at  the\nfiles", reasoning_content=" First I look. "))
    assert step[0]["title"] == "Look at the files" and step[0]["why"] == "First I look."
    bare = view(event("ActionEvent", thought=[], tool_name="terminal", action={"command": "ls"}, summary=None, reasoning_content=["x"]))
    assert "title" not in bare[0] and "why" not in bare[0]
    unnamed = view(event("ActionEvent", thought=[], tool_name="terminal", action={"command": "ls"}, summary='terminal: {"command": "ls"}'))
    assert "title" not in unnamed[0]  # what the engine puts there when the model gave the step no name (seen with the real one)
    long = view(event("ActionEvent", thought=[], tool_name="terminal", action={"command": "ls"}, reasoning_content="y" * 50_000))[0]["why"]
    assert len(long) <= module.WHY + len(module.CUT)


SCRIPT = "cat > a.py <<'EOF' && python3 a.py\nimport sys\n\nprint('one')\nEOF"


@pytest.mark.parametrize("printed, left", [
    ("cat > a.py <<'EOF' && python3 a.py\nimport sys\nprint('one')\nEOF\none\ntwo", "one\ntwo"),
    ("ccat > a.py <<'EOF' && python3 a.py\n> import sys\n> print('one')\n> EOF\n\none", "one"),  # a first letter twice, the shell's own "> "
    ("one\ntwo", "one\ntwo"),  # not printed back: nothing is taken
    ("cat > a.py <<'EOF' && python3 a.py\nsomething else", "cat > a.py <<'EOF' && python3 a.py\nsomething else"),  # only its top: left as it is
    ("", ""),
])
def test_a_script_the_terminal_prints_back_is_taken_off_its_output(printed, left):
    out = view(event("ObservationEvent", "environment", tool_name="terminal",
                     observation={"command": SCRIPT, "content": [{"text": printed}], "exit_code": 0}))
    assert out[0]["text"] == left


def test_a_command_of_one_line_never_loses_a_line_of_its_output():
    out = view(event("ObservationEvent", "environment", tool_name="terminal",
                     observation={"command": "echo ls", "content": [{"text": "echo ls\nls"}], "exit_code": 0}))
    assert out[0]["text"] == "echo ls\nls"
