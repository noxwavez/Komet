"""The komet terminal command (cli/komet.py) against the hub's own gateway, with the engine stood in for."""
import importlib.util
import io
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_hub_gateway import KEY, PASSWORD, Hub

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_cli", REPO / "cli" / "komet.py")
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)

ADDRESS = "http://localhost:3090"


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


class Bench:
    """One hub, one state file, and a way to run the command as a person would."""

    def __init__(self, tmp_path, keep=False, memory=False):
        self.hub = Hub(tmp_path, keep=keep, memory=memory)
        self.client = TestClient(self.hub.app, base_url=ADDRESS)
        self.env = {"KOMET_CLI_STATE": str(tmp_path / "state" / "cli.json")}
        self.sent, self.work = [], True

    def transport(self, method, url, headers, body, timeout):
        self.sent.append((method, url, dict(headers), body))
        answer = self.client.request(method, url, headers=headers, content=body)
        if self.work and method == "POST" and answer.status_code in (201, 202) and "/conversations" in url and not url.endswith("/stop"):
            for conversation in self.hub.engine.conversations:
                if self.hub.engine.conversations[conversation]["status"] == "running":
                    self.hub.engine.agent_works(conversation)
        return answer.status_code, answer.content

    def run(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        code = cli.main(list(argv), stdin=io.StringIO(stdin), stdout=out, stderr=err, transport=self.transport, env=self.env)
        return code, out.getvalue(), err.getvalue()

    def login(self, name="owner@example.org"):
        code, out, err = self.run("login", "--name", name, stdin=PASSWORD + "\n")
        assert code == 0, err
        return out

    def state(self):
        return json.loads(Path(self.env["KOMET_CLI_STATE"]).read_text())


@pytest.fixture
def bench(tmp_path):
    made = Bench(tmp_path)
    yield made
    made.hub.accounts.close()


def test_login_takes_the_password_from_standard_input_and_keeps_only_the_session(bench):
    out = bench.login()
    assert "Signed in as owner@example.org (admin)" in out and PASSWORD not in out
    path = Path(bench.env["KOMET_CLI_STATE"])
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    kept = path.read_text()
    assert PASSWORD not in kept and set(bench.state()) == {"hub", "token", "name"}
    code, out, _ = bench.run("account", "--json")
    assert code == 0 and json.loads(out) == {"name": "owner@example.org", "role": "admin", "model": "komet-gemma-32k", "hub": ADDRESS}
    assert all("authorization" not in headers for method, url, headers, body in bench.sent if url.endswith("/login"))
    assert all(PASSWORD not in url for _, url, _, _ in bench.sent)


def test_a_wrong_password_signs_nobody_in(bench):
    code, out, err = bench.run("login", "--name", "owner@example.org", stdin="wrong password 1\n")
    assert code == 1 and "were not accepted" in err and not Path(bench.env["KOMET_CLI_STATE"]).exists()
    code, _, err = bench.run("account")
    assert code == 3 and "komet login" in err  # komet 0.7.0 ends with 3, not 1, when nobody is signed in: a script can tell that from a failure


@pytest.mark.parametrize("address", ["http://192.168.1.20:3090", "http://komet.example:3090", "ftp://localhost", "http://user@localhost:3090"])
def test_a_password_is_never_sent_in_the_clear_to_another_computer(bench, address):
    code, _, err = bench.run("--hub", address, "login", "--name", "owner@example.org", stdin=PASSWORD + "\n")
    assert code == 2 and bench.sent == [] and "komet:" in err  # 0.7.0: 2, not 1: an address komet will not use is a mistake in the command


def test_the_kept_session_is_sent_only_to_the_hub_that_gave_it(bench):
    bench.login()
    bench.sent.clear()
    code, _, err = bench.run("--hub", "http://127.0.0.1:3090", "account")
    assert code == 3 and "komet login" in err  # 0.7.0: 3, not 1: to that hub nobody is signed in
    assert bench.sent and all("authorization" not in headers for _, _, headers, _ in bench.sent)


def test_exec_prints_the_answer_alone_and_the_work_only_when_asked(bench):
    bench.login()
    code, out, err = bench.run("exec", "count the files")
    assert (code, out, err) == (0, "Done: three files.\n", "")
    code, out, err = bench.run("exec", "--verbose", "2", "count the files")
    assert code == 0 and out == "Done: three files.\n"
    assert "● Ran      ls /work" in err and "● Wrote    /work/c.py" in err and "✗ failed (exit 1)" in err and "Traceback" in err
    assert KEY not in out + err and "SYSTEM" not in out + err
    code, out, _ = bench.run("--json", "exec", "count the files")
    data = json.loads(out)
    assert code == 0 and data["answer"] == "Done: three files." and data["status"] == "finished" and data["steps"] == 4
    assert bench.state()["last"] == data["id"]


def test_exec_adds_to_a_conversation_and_shows_only_what_is_new(bench):
    bench.login()
    bench.run("exec", "count the files")
    first = bench.state()["last"]
    code, out, err = bench.run("exec", "--resume", "--verbose", "1", "and again")
    assert code == 0 and out == "Done: three files.\n" and bench.state()["last"] == first
    assert err.count("● Ran      ls /work") == 1  # the first turn's work is not shown a second time
    assert len(bench.hub.engine.conversations) == 1


def test_a_message_whose_outcome_is_not_known_is_not_sent_again(bench):
    bench.login()
    bench.hub.engine.fail[("POST", "events")] = "timeout"
    code, out, err = bench.run("exec", "do it once")
    assert code == 1 and out == "" and "not known whether KOMET took that message" in err and "not sent again" in err
    posts = [call for call in bench.hub.engine.calls if call[0] == "POST" and call[1].endswith("/events")]
    assert len(posts) == 1


def test_a_hub_that_does_not_answer_is_said_so_and_a_change_is_not_repeated(bench):
    bench.login()
    calls = []

    def dead(method, url, headers, body, timeout):
        calls.append(method)
        raise TimeoutError("slow")
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["exec", "do it once"], stdin=io.StringIO(), stdout=out, stderr=err, transport=dead, env=bench.env)
    # komet 0.7.0 ends with 7, not 1, when the hub does not answer: a script may try again later, and here must look first
    assert code == 7 and calls == ["POST"] and "not sent again" in err.getvalue()


def test_sessions_are_listed_shown_and_removed_and_only_ones_own(bench):
    bench.login()
    bench.run("exec", "count the files")
    mine = bench.state()["last"]
    code, out, _ = bench.run("session", "list")
    assert code == 0 and mine[:8] in out and "count the files" in out
    code, out, _ = bench.run("session", "show", "1", "--verbose", "2")
    assert code == 0 and "› count the files" in out and "Done: three files." in out and "● Ran      ls /work" in out
    other = dict(bench.env, KOMET_CLI_STATE=bench.env["KOMET_CLI_STATE"] + ".guest")
    out2, err2 = io.StringIO(), io.StringIO()
    assert cli.main(["login", "--name", "guest@example.org"], stdin=io.StringIO(PASSWORD + "\n"), stdout=out2, stderr=err2,
                    transport=bench.transport, env=other) == 0
    for argv in (["session", "show", mine], ["session", "delete", mine], ["exec", "--resume", mine, "mine now"]):
        err2 = io.StringIO()
        # 0.7.0: 2, not 1: for this account the command names a conversation that is not there
        assert cli.main(argv, stdin=io.StringIO(), stdout=io.StringIO(), stderr=err2, transport=bench.transport, env=other) == 2
        assert "no conversation" in err2.getvalue().lower()
    assert bench.run("session", "delete", mine[:8])[0] == 0
    assert "No conversations yet" in bench.run("session", "list")[1] and "last" not in bench.state()


def test_logout_ends_the_session_on_the_hub_too(bench):
    bench.login()
    token = bench.state()["token"]
    assert bench.run("logout")[0] == 0 and "token" not in bench.state()
    answer = bench.client.get("/hub/api/me", headers={"authorization": "Bearer " + token})
    assert answer.status_code == 401


def test_status_and_doctor_say_what_is_ready_and_what_is_not(bench):
    bench.login()
    code, out, _ = bench.run("status")  # this hub reports no model server
    assert code == 1 and "Agent engine   ready" in out and "Model server   not answering" in out
    code, out, _ = bench.run("doctor")
    assert code == 1 and "readable by this user only (600)" in out and "Signed in as owner@example.org" in out
    assert bench.run("--json", "status")[1] == bench.run("status", "--json")[1]
    look = cli.Look(io.StringIO(), color=False, width=100)
    ready = {"engine": True, "ollama": True, "cores": 32, "load": 1.5, "memory_total": 128 * 2**30, "memory_used": 16 * 2**30,
             "models": [{"name": "komet-gemma-32k:latest", "size": 24 * 2**30, "on_graphics_card": 6 * 2**30, "context": 32768}]}
    text = "\n".join(cli.system_lines(ready, look))
    assert "komet-gemma-32k:latest  24.0 GB · 32K context · 25% on the graphics card" in text
    # "RAM", as on the page: Memory is the name of KOMET's notes about the person since the memory change.
    assert "RAM 16.0 GB of 128.0 GB · load 1.5 on 32 cores" in text
    assert "No model is loaded yet" in "\n".join(cli.system_lines({**ready, "models": []}, look))
    assert "Voice" not in text and "Speech input" not in text  # a hub that says nothing about them: no line
    spoken = "\n".join(cli.system_lines({**ready, "voice": True, "listen": False}, look))  # an older hub may still say "voice": not shown
    assert "Voice" not in spoken and "● Speech input   not answering" in spoken
    assert "Speech input" not in "\n".join(cli.system_lines({**ready, "listen": None}, look))  # this hub has none


def test_status_says_when_the_model_is_being_loaded():
    look = cli.Look(io.StringIO(), color=False, width=100)
    state = {"engine": True, "ollama": True, "models": []}
    assert "first message loads it" in cli.system_lines(state, look)[-1]
    assert "being loaded" in cli.system_lines({**state, "model_state": "loading"}, look)[-1]
    assert "did not load" in cli.system_lines({**state, "model_state": "failed"}, look)[-1]


def test_text_from_the_hub_cannot_drive_the_terminal():
    look = cli.Look(io.StringIO(), color=False, width=100)
    nasty = "ok\x1b[2J\x1b]0;title\x07\x1b[31mred\rdone\x08\x00 **b** `c`"
    for item in ({"kind": "assistant", "text": nasty}, {"kind": "command", "text": nasty}, {"kind": "thought", "text": nasty},
                 {"kind": "output", "text": nasty, "failed": True, "exit": 2}, {"kind": "error", "text": nasty},
                 {"kind": "file", "text": "create " + nasty}):
        for verbose in (1, 2, 4):
            text = "\n".join(cli.step_lines(item, look, verbose))
            assert not any(ch < " " and ch != "\n" for ch in text), (item["kind"], verbose, text)
    colored = cli.Look(io.StringIO(), color=True, width=100)
    assert "\x1b[1mb\x1b[0m" in "\n".join(cli.step_lines({"kind": "assistant", "text": "**b**"}, colored, 1))


def test_verbosity_decides_what_of_the_work_is_shown():
    look = cli.Look(io.StringIO(), color=False, width=100)
    output = {"kind": "output", "text": "\n".join(f"line {n}" for n in range(40)), "failed": False, "exit": 0}
    assert cli.step_lines(output, look, 1) == []
    assert len(cli.step_lines(output, look, 2)) == 7 and "34 more lines" in cli.step_lines(output, look, 2)[0]
    assert len(cli.step_lines(output, look, 4)) == 40
    assert cli.step_lines({"kind": "command", "text": "ls"}, look, 0) == []
    assert cli.step_lines({"kind": "assistant", "text": "# Title\n- one"}, look, 0)[2:4] == ["  Title", "  • one"]
    assert cli.step_lines({"kind": "result", "text": "File created", "failed": False}, look, 2) == []
    assert "✗ failed" in cli.step_lines({"kind": "result", "text": "No such file", "failed": True}, look, 1)[0]


def test_files_are_listed_fetched_and_given_and_a_prompt_can_carry_files(bench, tmp_path, monkeypatch):
    bench.login()
    table = tmp_path / "table one.csv"
    table.write_bytes(b"a,b\n1,2\n")
    code, out, err = bench.run("--json", "exec", "--file", str(table), "chart this")
    assert code == 0, err
    conversation = json.loads(out)["id"]
    folder = bench.hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
    assert bench.hub.engine.files == {f"{folder}/table one.csv": b"a,b\n1,2\n"}
    sent = [body["content"][0]["text"] for _, path, body in bench.hub.engine.calls if path.endswith("/events")]
    assert sent == ["chart this\n\n[Files added to your folder: table one.csv]"]  # made first, then the files, then the one message
    bench.hub.engine.files[f"{folder}/out/chart.png"] = b"\x89PNG" + b"\x00" * 2000
    code, out, _ = bench.run("files")
    assert code == 0 and "out/chart.png" in out and "table one.csv" in out and "2.0 KB" in out
    monkeypatch.chdir(tmp_path)
    code, out, _ = bench.run("files", "get", "out/chart.png")
    assert code == 0 and (tmp_path / "chart.png").read_bytes() == bench.hub.engine.files[f"{folder}/out/chart.png"]
    code, _, err = bench.run("files", "get", "out/chart.png")
    assert code == 2 and "already there" in err  # 0.7.0: 2, not 1: the command has to name another place, or say --force
    assert bench.run("files", "get", "out/chart.png", "-o", str(tmp_path / "copy.png"))[0] == 0 and (tmp_path / "copy.png").exists()
    code, _, err = bench.run("files", "get", "../../other")
    assert code == 1 and "not a file" in err
    code, out, _ = bench.run("files", "put", str(table), "--session", "last")
    assert code == 0 and "Put table one.csv" in out
    before = len(bench.sent)
    code, _, err = bench.run("exec", "--file", str(tmp_path / "missing.bin"), "read it")
    # nothing was sent for a file that cannot be read (0.7.0: 2, not 1: the command names a file that is not there)
    assert code == 2 and "missing.bin" in err and len(bench.sent) == before
    upload = [headers for method, url, headers, _ in bench.sent if "/files?name=" in url][0]
    assert upload["content-type"] == "application/octet-stream" and upload["authorization"].startswith("Bearer ")


def test_kept_copies_are_listed_and_put_back(tmp_path):
    bench = Bench(tmp_path, keep=True)
    try:
        bench.login()
        conversation = json.loads(bench.run("--json", "exec", "write the report")[1])["id"]
        folder = bench.hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
        assert "no copy" in bench.run("files", "copies")[1]
        bench.hub.engine.files = {f"{folder}/report.md": b"# Final"}
        bench.hub.keeper_save(conversation)
        code, out, _ = bench.run("files", "copies")
        assert code == 0 and "1 file · 7 B" in out
        bench.hub.engine.files = {}
        code, out, _ = bench.run("files", "restore")
        assert code == 0 and "Put back 1 file" in out and bench.hub.engine.files == {f"{folder}/report.md": b"# Final"}
        code, _, err = bench.run("files", "restore", "4")
        assert code == 2 and "No such copy" in err  # 0.7.0: 2, not 1: the command names a copy that is not there
    finally:
        bench.hub.accounts.close()


def test_projects_are_made_listed_used_and_deleted_from_the_terminal(bench):
    bench.login()
    assert "No project yet" in bench.run("project")[1]
    code, out, _ = bench.run("project", "new", "House", "move", "--about", "Plan the move.")
    assert code == 0 and "Made the project House move" in out
    code, out, _ = bench.run("project")
    assert code == 0 and "  1  House move" in out and "0 conversations" in out and "Plan the move." in out
    made = json.loads(bench.run("--json", "exec", "--project", "house move", "list what we need")[1])["id"]
    start = bench.hub.engine.conversations[made]["start"]
    assert "/project-" in start["workspace"]["working_dir"] and "Plan the move." in start["agent"]["agent_context"]["project_context"]
    again = json.loads(bench.run("--json", "exec", "--project", "1", "go on")[1])["id"]
    assert bench.hub.engine.conversations[again]["start"]["workspace"]["working_dir"] == start["workspace"]["working_dir"]
    loose = json.loads(bench.run("--json", "exec", "something else")[1])["id"]
    assert "/project-" not in bench.hub.engine.conversations[loose]["start"]["workspace"]["working_dir"]
    assert "2 conversations" in bench.run("project")[1]
    code, _, err = bench.run("exec", "--project", "nothing like it", "hello")
    assert code == 2 and "No one project matches" in err  # 0.7.0: 2, not 1: the command names a project that is not there
    assert "Saved" in bench.run("project", "about", "1", "--about", "Plan it well.")[1] and "Plan it well." in bench.run("project")[1]
    code, _, err = bench.run("project", "delete", "House move")
    assert code == 1 and "still has conversations" in err
    for conversation in (made, again):
        code, out, _ = bench.run("session", "delete", conversation)
        assert code == 0 and "its project's files stay" in out
    code, out, _ = bench.run("session", "delete", loose)
    assert code == 0 and f"Removed {loose[:8]} and its files." in out
    code, out, _ = bench.run("project", "delete", "House", "move")
    assert code == 0 and "Deleted the project House move and its files." in out and "No project yet" in bench.run("project")[1]
    assert len(bench.hub.engine.removed) == 2 and bench.hub.engine.removed[1] == start["workspace"]["working_dir"]


def test_memory_is_listed_added_to_forgotten_and_switched_from_the_terminal(tmp_path):
    bench = Bench(tmp_path, memory=True)
    try:
        bench.login()
        code, out, _ = bench.run("memory")
        assert code == 0 and "Memory is on; KOMET may add notes by itself" in out and "Nothing yet" in out
        code, out, _ = bench.run("memory", "add", "Prefers", "metric units.")
        assert code == 0 and out.strip() == "KOMET will remember: Prefers metric units."
        bench.run("memory", "add", "Works at night.")
        code, out, _ = bench.run("memory")
        assert code == 0 and "  1  Works at night." in out and "  2  Prefers metric units." in out and "· you ·" in out
        code, out, _ = bench.run("memory", "forget", "1")
        assert code == 0 and out.strip() == "Forgot: Works at night."
        assert [n["text"] for n in json.loads(bench.run("--json", "memory")[1])["notes"]] == ["Prefers metric units."]
        code, _, err = bench.run("memory", "forget", "7")
        assert code == 2 and "Which note?" in err  # 0.7.0: 2, not 1: the command names a note that is not there
        code, _, err = bench.run("memory", "add", "x" * 301)
        assert code == 1 and "300 characters" in err
        assert "Memory is off" in bench.run("memory", "off")[1] and json.loads(bench.run("--json", "memory")[1])["give"] is False
        assert "KOMET does not add notes by itself" in bench.run("memory", "auto", "off")[1]
        assert "Memory is on; KOMET does not add notes by itself" in bench.run("memory", "on")[1]
        assert bench.run("memory", "forget", "all")[1].strip() == "Forgot 1 note." and "Nothing yet" in bench.run("memory")[1]
    finally:
        bench.hub.accounts.close()


def test_the_closing_line_says_how_full_the_context_is_and_what_stuck_means():
    look = cli.Look(io.StringIO(), color=False, width=100)
    result = {"status": "finished", "seconds": 14.0, "steps": 3, "context": {"used": 4168, "of": 32768}}
    assert cli.footer(result, look).endswith("3 steps · context 13%")
    for odd in (None, {"used": "x", "of": 0}, {"used": 5}):
        assert "context" not in cli.footer({**result, "context": odd}, look)
    assert "stuck" in cli.footer({**result, "status": "stuck"}, look)
    assert cli.step_lines({"kind": "note", "text": "KOMET summarised the earlier part."}, look, 0) == ["● KOMET summarised the earlier part."]


def test_ctrl_c_asks_the_agent_to_stop_once(bench):
    bench.login()
    bench.work = False  # the agent keeps working until it is stopped
    hub = cli.Hub(ADDRESS, bench.state()["token"], transport=bench.transport)
    conversation = cli.send(hub, None, "a long job")
    presses = iter([KeyboardInterrupt])

    def sleep(_):
        press = next(presses, None)
        if press:
            raise press
    out = io.StringIO()
    result = cli.follow(hub, conversation, cli.Look(out, color=False), verbose=1, sleep=sleep)
    assert result["stopped"] is True and result["status"] == "paused" and "Asked KOMET to stop" in out.getvalue()
    assert [call[1].rsplit("/", 1)[-1] for call in bench.hub.engine.calls if call[0] == "POST"].count("interrupt") == 1


def test_a_conversation_in_the_terminal(bench, monkeypatch):
    bench.login()
    typed = iter(["count the files", "/sessions", "/status", "/verbose 0", "and again \\", "please", "/nonsense", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code, out, err = bench.run()
    assert code == 0 and err == ""
    assert "KOMET · komet-gemma-32k" in out and out.count("Done: three files.") == 2 and "● Ran      ls /work" in out
    # A word that is no command is named back now, with the nearest command when there is one.
    assert "done · " in out and "4 steps" in out and "Agent engine   ready" in out and "/nonsense is not a command. /help lists them." in out
    assert len(bench.hub.engine.conversations) == 1  # the second message went to the same conversation
    sent = [call[2]["content"][0]["text"] for call in bench.hub.engine.calls if call[0] == "POST" and call[1].endswith("/events")]
    assert sent == ["count the files", "and again \nplease"]


def test_a_text_or_a_document_is_printed_in_the_terminal_and_a_picture_is_not(bench, monkeypatch):
    bench.login()
    conversation = json.loads(bench.run("--json", "exec", "make the files")[1])["id"]
    folder = bench.hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
    bench.hub.engine.files = {f"{folder}/notes.txt": b"one\n\x1b[31mtwo\n", f"{folder}/list.docx": b"PK", f"{folder}/data.bin": b"\x00\x01",
                              f"{folder}/chart.png": b"\x89PNG\r\n\x1a\n" + b"\x00" * 64}
    bench.hub.engine.documents = {f"{folder}/list.docx": (0, "Shopping List\n\nMilk\t3.50\n")}
    code, out, _ = bench.run("files", "show", "notes.txt")
    assert code == 0 and out == "one\ntwo\n"  # the text, without the sequence in it that would recolor the terminal
    code, out, _ = bench.run("files", "show", "list.docx")
    assert code == 0 and out.startswith("Shopping List\n\nMilk\t3.50\n") and "komet files get list.docx" in out
    code, out, err = bench.run("files", "show", "chart.png")
    assert code == 1 and out == "" and "A picture is not shown in a terminal" in err and "komet files get chart.png" in err
    code, _, err = bench.run("files", "show", "data.bin")
    assert code == 1 and "Download it instead" in err
    code, _, err = bench.run("files", "show", "../other.txt")
    assert code == 1 and "not a file" in err
    assert bench.run("files", "show")[0] == 2  # 0.7.0: 2, not 1: the command does not say which file
    typed = iter(["/show list.docx", "/show", "/show nothing.txt", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code, out, _ = bench.run("--resume", "last")
    assert code == 0 and "Milk\t3.50" in out and "/show <path from /files>" in out and "no such file" in out.lower()


def test_a_second_look_is_marked_and_the_first_answer_stays_in_what_exec_prints():
    note = {"kind": "note", "text": "KOMET is checking its work", "check": True}
    plain = cli.Look(io.StringIO())
    assert "KOMET is checking its work" in "\n".join(cli.step_lines(note, plain, 0))
    assert cli.step_lines({**note, "past": True}, plain, 0) == ["● KOMET's check of its work"], "read later, it is not at work"

    class Answers:
        reads = [{"items": [{"kind": "assistant", "text": "Written: sum.py."}, note],
                  "working": True, "checking": True, "status": "running", "next": 2},
                 {"items": [{"kind": "assistant", "text": "One mistake, corrected."}], "working": False, "status": "finished", "next": 3},
                 {"items": [], "working": False, "status": "finished", "next": 3}]

        def call(self, *_):
            return self.reads.pop(0)

    done = cli.follow(Answers(), "c1", plain, verbose=0, sleep=lambda _: None)
    assert done["answer"] == "Written: sum.py.\n\nOne mistake, corrected." and done["first"] is True
    assert cli.both("", "a") == "a" and cli.both("a", "") == "a"
    assert "(KOMET's check of its work.)" in cli.as_markdown({"title": "t", "items": [note]})


@pytest.mark.skipif(not Path("/proc/self/comm").exists(), reason="Linux names a program in /proc")
def test_the_terminal_shows_komet_as_the_running_program():
    program = "import runpy, sys; runpy.run_path(sys.argv[1])['name_process'](); print(open('/proc/self/comm').read())"
    done = subprocess.run([sys.executable, "-c", program, str(REPO / "cli" / "komet.py")], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "KOMET"
