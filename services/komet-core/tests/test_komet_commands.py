"""The komet terminal command (cli/komet.py) as a set of commands: what `komet --help` says, the names of the commands,
how komet ends for a script (its exit status, and one object with --json), a conversation written out as Markdown, and a
file of a conversation saved and opened on this computer by the rules of KOMET's window (desktop/komet_window.py).
Against the hub's own gateway with the engine stood in for; nothing here starts a program of the computer's."""
import importlib.util
import io
import json
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from test_komet_cli import ADDRESS, REPO, Bench, cli
from test_komet_discovery import labels, see
from test_komet_live import live

spec = importlib.util.spec_from_file_location("komet_window_for_cli", REPO / "desktop" / "komet_window.py")
window = importlib.util.module_from_spec(spec)
sys.modules["komet_window_for_cli"] = window
spec.loader.exec_module(window)


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def bench(tmp_path):
    """A hub and a signed-in terminal whose KOMET home is a folder of the test's own, with a desktop that only
    writes down what it was asked to open."""
    made = Bench(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "xdg-open").write_text(f'#!/bin/sh\nprintf "%s\\n" "$1" >> "{tmp_path}/started"\n')
    (tools / "xdg-open").chmod(0o755)
    made.env.update(KOMET_HOME=str(tmp_path / "home"), DISPLAY=":0", PATH=str(tools))
    made.login()
    yield made
    made.hub.accounts.close()


def komet_says(bench, answer, files):
    """From here on KOMET ends a turn with this answer, and these files ({path: bytes}) are in the conversation's folder."""
    works = bench.hub.engine.agent_works

    def agent_works(conversation):
        works(conversation)
        held = bench.hub.engine.conversations[conversation]
        last = [event for event in held["events"] if event.get("llm_message")][-1]
        last["llm_message"]["content"][0]["text"] = answer
        for path, data in files.items():
            bench.hub.engine.__dict__.setdefault("files", {})[f"{held['start']['workspace']['working_dir']}/{path}"] = data
    bench.hub.engine.agent_works = agent_works


def started(tmp_path):
    """What the desktop was asked to open, in order."""
    return (tmp_path / "started").read_text().splitlines() if (tmp_path / "started").exists() else []


def outputs(tmp_path):
    """Every file under the test's Outputs folder, by its path there (the list of what KOMET saved is not one of them)."""
    root = tmp_path / "home" / "Outputs"
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file() and path.name != cli.SAVED) if root.exists() else []


def helped(capsys, *argv):
    """What `komet ... --help` prints."""
    with pytest.raises(SystemExit) as ended:
        cli.main(list(argv))
    assert ended.value.code == 0
    return capsys.readouterr().out


# ---------------------------------------------------------------- the help and the names

def test_the_help_lists_every_command_under_a_heading_and_says_how_komet_ends(capsys):
    out = helped(capsys, "--help")
    assert "Usage: komet [OPTIONS] [COMMAND]" in out and "usage:" not in out
    for heading in ("Work:", "Account:", "This computer:", "Conversation options:", "Global options:"):
        assert f"\n{heading}\n" in out
    assert "More:" not in out  # every command has its heading
    rows = {line.split()[0] for line in out.split("Conversation options:")[0].splitlines() if line.startswith("  ") and line[2] != " "}
    # "task" joined the Work group with scheduled tasks, so the full list has one more command.
    assert rows == {"exec", "session", "files", "projects", "memory", "task", "login", "logout", "account", "status", "doctor"}
    assert "[also: sessions]" in out and "[also: project]" in out
    for option in ("-p, --prompt", "--resume [SESSION]", "--project PROJECT", "--attach FILE", "--plain", "--hub ADDRESS", "--json", "--verbose",
                   "-h, --help", "-V, --version"):
        assert option in out
    assert out.index("--plain") < out.index("Global options:") < out.index("--hub ADDRESS")  # each option under its own heading
    for number in ("0 done", "1 it failed", "2 the command", "3 sign in first", "7 the hub is not answering", "124 the time", "130 interrupted"):
        assert number in " ".join(out.split())
    assert "komet <command> --help" in out and all(len(line) <= 110 for line in out.splitlines())


def test_a_command_that_has_no_heading_is_still_in_the_help(capsys, monkeypatch):
    monkeypatch.setattr(cli, "LAYOUT", (("Work", ("exec",)),))
    out = helped(capsys, "--help")
    assert "\nMore:\n" in out and "  doctor " in out.split("More:")[1] and "  login " in out.split("More:")[1]


def test_every_command_that_can_be_run_is_one_the_help_names():
    top = cli.parser()
    assert set(cli.COMMANDS) == set(top.said) | {other for others in top.also.values() for other in others}
    assert all(what[0].isupper() and not what.endswith(".") for what in top.said.values())  # one manner: a sentence without its full stop


def test_a_commands_own_help_names_its_arguments_and_options(capsys):
    out = helped(capsys, "session", "--help")
    assert out.startswith("Usage: komet session ") and "\nArguments:\n" in out and "\nOptions:\n" in out
    assert "export SESSION writes it as Markdown" in " ".join(out.split()) and "-o, --output PATH" in out
    out = helped(capsys, "files", "--help")
    assert "open PATH saves a file under KOMET's Outputs folder" in " ".join(out.split()) and "positional arguments" not in out


def test_projects_and_sessions_are_listed_by_either_name_and_with_no_word_after(bench):
    bench.run("exec", "count the files")
    assert bench.run("projects", "new", "House move")[0] == 0
    listed = bench.run("projects")[1]
    assert "House move" in listed and listed == bench.run("project")[1] == bench.run("projects", "list")[1]
    listed = bench.run("sessions")[1]
    assert "count the files" in listed and listed == bench.run("session")[1] == bench.run("session", "list")[1]
    assert "komet projects" in bench.run("exec", "--project", "nothing like it", "hello")[2]  # a hint names the command by its first name


def test_a_word_that_is_no_command_ends_with_2_and_asks_nothing_of_the_hub(bench, capsys):
    bench.sent.clear()
    with pytest.raises(SystemExit) as ended:
        bench.run("--json", "sesion", "list")
    assert ended.value.code == 2 and bench.sent == []
    # a mistake in the command line is said to the person, also with --json: in one line, with the nearest command and the way to the help
    assert capsys.readouterr().err == "komet: 'sesion' is not a command. Did you mean session?\nSee: komet --help\n"
    with pytest.raises(SystemExit) as ended:
        bench.run("what is the weather")
    assert ended.value.code == 2 and 'To ask KOMET something: komet exec "..."' in capsys.readouterr().err
    with pytest.raises(SystemExit) as ended:
        bench.run("session", "lst")
    said = capsys.readouterr().err
    assert ended.value.code == 2 and "argument ACTION: invalid choice: 'lst'" in said and said.endswith("See: komet session --help\n")
    assert "sage:" not in said  # the list of options is what --help is for


# ---------------------------------------------------------------- how komet ends

def test_komet_ends_with_a_number_that_says_what_went_wrong(bench, tmp_path):
    bench.run("exec", "count the files")
    assert bench.run("account")[0] == 0
    assert bench.run("exec")[0] == 2  # no prompt
    assert bench.run("session", "show", "nothing-like-it")[0] == 2  # names no conversation
    assert bench.run("files", "get", "nothing.txt")[0] == 2  # names no file: the hub says so, and it is still the command's mistake
    assert bench.run("exec", "--attach", str(tmp_path / "missing.md"), "read it")[0] == 2  # names a file that cannot be read
    assert bench.run("projects", "new", "House move")[0] == 0 and bench.run("exec", "--project", "House move", "plan it")[0] == 0
    code, _, err = bench.run("projects", "delete", "House move")
    assert code == 1 and "still has conversations" in err  # the hub refused it: nothing is wrong with the command
    signed_out = dict(bench.env, KOMET_CLI_STATE=str(tmp_path / "nobody.json"))
    err = io.StringIO()
    assert cli.main(["session", "list"], stdin=io.StringIO(), stdout=io.StringIO(), stderr=err, transport=bench.transport, env=signed_out) == 3
    assert "komet login" in err.getvalue()

    def away(method, url, headers, body, timeout):
        raise ConnectionRefusedError("refused")
    err = io.StringIO()
    assert cli.main(["status"], stdin=io.StringIO(), stdout=io.StringIO(), stderr=err, transport=away, env=bench.env) == 7
    assert "is not answering" in err.getvalue()


def test_a_wrong_password_is_a_failure_and_not_a_missing_sign_in(bench, tmp_path):
    # 3 means "sign in, then run it again"; a script that did just that must not be sent round in a circle
    other = dict(bench.env, KOMET_CLI_STATE=str(tmp_path / "other.json"))
    err = io.StringIO()
    code = cli.main(["login", "--name", "owner@example.org"], stdin=io.StringIO("wrong password 1\n"), stdout=io.StringIO(), stderr=err,
                    transport=bench.transport, env=other)
    assert code == 1 and "were not accepted" in err.getvalue()


def test_with_json_a_failure_is_one_object_on_standard_output(bench, tmp_path):
    bench.run("exec", "count the files")
    code, out, err = bench.run("--json", "session", "show", "nothing-like-it")
    assert code == 2 and err == ""
    assert json.loads(out) == {"error": "No one conversation matches that. See: komet session list", "code": "invalid_arguments"}
    signed_out = dict(bench.env, KOMET_CLI_STATE=str(tmp_path / "nobody.json"))
    out = io.StringIO()
    assert cli.main(["files", "--json"], stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), transport=bench.transport, env=signed_out) == 3
    assert json.loads(out.getvalue()) == {"error": "Sign in first: komet login", "code": "sign_in_required"}
    code, out, _ = bench.run("files", "show", "nothing.txt", "--session", "last", "--json")
    assert code == 2 and json.loads(out)["code"] == "invalid_arguments" and out.count("\n") == 1  # the hub's own sentence, and one line
    bench.run("projects", "new", "House move")
    bench.run("exec", "--project", "House move", "plan it")
    code, out, _ = bench.run("projects", "delete", "House move", "--json")
    assert code == 1 and json.loads(out)["code"] == "failed" and "still has conversations" in json.loads(out)["error"]

    def slow(method, url, headers, body, timeout):
        raise TimeoutError("slow")
    out = io.StringIO()
    code = cli.main(["exec", "--json", "do it once"], stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), transport=slow, env=bench.env)
    said = json.loads(out.getvalue())
    assert code == 7 and said["code"] == "unavailable" and said["uncertain"] is True and "not sent again" in said["error"]


def test_without_json_a_failure_is_said_on_standard_error_and_nothing_is_printed(bench):
    bench.run("exec", "count the files")
    code, out, err = bench.run("session", "show", "nothing-like-it")
    assert code == 2 and out == "" and err == "komet: No one conversation matches that. See: komet session list\n"


def test_exec_that_ran_out_of_time_ends_with_124_and_prints_what_there_is(bench):
    bench.work = False  # KOMET keeps working until it is asked to stop
    code, out, _ = bench.run("--json", "exec", "--timeout", "0", "a long job")
    result = json.loads(out)
    assert code == 124 and result["stopped"] is True and result["status"] == "paused" and result["files"] == []
    assert sum(url.endswith("/stop") for method, url, _, _ in bench.sent if method == "POST") == 1


def test_exec_that_was_interrupted_ends_with_130_and_one_that_ended_without_an_answer_with_1(bench, monkeypatch):
    seen = {"id": "x", "status": "paused", "answer": "", "steps": 0, "seconds": 1.0, "next": 3, "stopped": True, "late": False, "context": None}
    monkeypatch.setattr(cli, "follow", lambda *args, **kwargs: dict(seen))
    assert bench.run("exec", "a long job")[0] == 130
    seen.update(stopped=False, status="error")
    assert bench.run("exec", "a long job")[0] == 1


# ---------------------------------------------------------------- a conversation written out

def test_a_conversation_is_written_out_as_markdown_to_standard_output_or_to_a_file(bench, tmp_path):
    bench.run("exec", "count the files")
    code, out, err = bench.run("session", "export", "last")
    assert code == 0 and err == "" and out.startswith("# ") and "## You\n\ncount the files\n" in out and "## KOMET\n\nDone: three files.\n" in out
    assert "- command: `ls /work`" in out and "Saved the conversation" not in out  # the Markdown and nothing else: it can be piped on
    target = tmp_path / "talk.md"
    code, said, _ = bench.run("session", "export", "1", "-o", str(target))
    assert code == 0 and f"Saved the conversation as {target}." in said and target.read_text() == out
    target.write_text("mine")
    code, _, err = bench.run("session", "export", "1", "-o", str(target))
    assert code == 2 and "already there and was left as it is" in err and target.read_text() == "mine"  # never over a file that is there
    assert bench.run("session", "export", "nothing-like-it")[0] == 2


def test_delete_names_its_conversation_and_never_takes_the_last_one_by_default(bench):
    # before 0.7.0 `komet session delete` alone removed the last conversation; what is deleted is now always named
    bench.run("exec", "count the files")
    code, _, err = bench.run("session", "delete")
    assert code == 2 and "Which conversation?" in err and len(json.loads(bench.run("--json", "session", "list")[1])) == 1
    assert bench.run("session", "delete", "last")[0] == 0 and json.loads(bench.run("--json", "session", "list")[1]) == []


# ---------------------------------------------------------------- the files an answer names

def test_the_files_an_answer_names_are_found_by_path_or_by_a_name_that_is_one_files_only():
    paths = ["plan.docx", "out/chart.png", "data.py", "metadata.py", "a/notes.txt", "b/notes.txt", "notes", "run/log"]
    assert cli.named_in("I made out/chart.png and then plan.docx.", paths) == ["out/chart.png", "plan.docx"]  # in the order it names them
    assert cli.named_in("See chart.png", paths) == ["out/chart.png"]  # the name alone, when one file only has it
    assert cli.named_in("See notes.txt", paths) == []  # two files have that name: only a path says which
    assert cli.named_in("See b/notes.txt", paths) == ["b/notes.txt"]
    assert cli.named_in("I wrote metadata.py", paths) == ["metadata.py"]  # data.py inside a longer name is not data.py
    assert cli.named_in("in /tmp/data.py", paths) == [] and cli.named_in("plan.docx2", paths) == []
    assert cli.named_in("my notes are here", paths) == []  # a file without an ending is also a word
    assert cli.named_in("the run/log says so", paths) == ["run/log"] and cli.named_in("nothing", paths) == [] and cli.named_in("", paths) == []


def test_the_line_under_an_answer_names_three_files_at_most_and_says_what_to_type():
    assert cli.files_line(["plan.docx"]) == "files: plan.docx  (/open plan.docx to save and open it)"
    assert cli.files_line(["plan.docx", "packing.xlsx"]) == "files: plan.docx, packing.xlsx  (/files to list, /open <name> to save and open)"
    assert cli.files_line(["a.md", "b.md", "c.md", "d.md", "e.md"]).startswith("files: a.md, b.md, c.md and 2 more  (")
    assert "komet files open \"my plan.docx\" saves and opens it" in cli.files_line(["my plan.docx"], inside=False)
    assert "\x1b" not in cli.files_line(["plan\x1b[2J.docx"])  # a name is written as text, whatever is in it


def test_under_an_answer_that_names_files_the_terminal_says_which_and_how_to_open_one(bench, tmp_path, monkeypatch):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document", "other.txt": b"not named"})
    code, out, _, _ = live(bench, "write a plan\r", "idle")
    assert code == 0 and "  files: plan.docx  (/open plan.docx to save and open it)" in out and "other.txt" not in out
    assert out.index("─ done ·") < out.index("files: plan.docx")  # under the line that ends the turn
    assert outputs(tmp_path) == [] and started(tmp_path) == []  # said only: nothing is saved or started before it is asked for
    typed = iter(["write it again", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    assert "  files: plan.docx  (/open plan.docx to save and open it)" in bench.run("--plain")[1]  # the plain prompt says it too


def with_a_specialists_report(bench, monkeypatch, text, alone=False):
    """From here on a specialist's report follows KOMET's answer in what the hub gives (or stands there without one)."""
    asked = bench.transport

    def transport(method, url, headers, body, timeout):
        code, raw = asked(method, url, headers, body, timeout)
        if method == "GET" and "/events?" in url and code == 200:
            data = json.loads(raw)
            at = [n for n, item in enumerate(data["items"]) if item["kind"] == "assistant"]
            if at:
                data["items"].insert(at[-1] + 1, {"kind": "assistant", "text": text, "who": "researcher", "at": "", "n": 0})
                if alone:
                    del data["items"][at[-1]]
            raw = json.dumps(data).encode()
        return code, raw
    monkeypatch.setattr(bench, "transport", transport)


@pytest.mark.parametrize("alone", [False, True])
def test_the_files_line_takes_komets_own_answer_and_never_a_specialists(bench, monkeypatch, alone):
    """A specialist's report is for KOMET: a file it names is not one KOMET gave the person, in the live terminal, at the
    plain prompt and in `komet exec` alike. With no answer of KOMET's at all there is nothing to name."""
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document", "notes.md": b"the researcher's"})
    with_a_specialists_report(bench, monkeypatch, "I put what I found in notes.md.", alone)
    code, out, made, _ = live(bench, "write a plan\r", "idle")
    assert code == 0 and "I put what I found in notes.md." in out and "files: notes.md" not in out
    assert ("  files: plan.docx  (" in out) is not alone and "notes.md" not in made.chat.answer
    typed = iter(["write it again", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    out = bench.run("--plain")[1]
    assert "I put what I found in notes.md." in out and "files: notes.md" not in out and ("  files: plan.docx  (" in out) is not alone
    code, out, _ = bench.run("exec", "--json", "write a plan")
    said = json.loads(out)
    assert (code, said["answer"], said["files"]) == ((1, "", []) if alone else (0, "I wrote plan.docx for you.", ["plan.docx"]))


def test_an_answer_that_names_no_file_of_the_conversation_gets_no_line(bench):
    komet_says(bench, "I wrote report.docx for you.", {"plan.docx": b"a document"})  # it names a file that is not there
    code, out, _, _ = live(bench, "write a plan\r", "idle")
    assert code == 0 and "files:" not in out and "/open" not in out.split("─ done ·")[1]


def test_exec_names_the_files_in_its_json_and_with_its_steps_and_never_in_the_answer(bench):
    komet_says(bench, "I wrote plan.docx and out/chart.png.", {"plan.docx": b"a document", "out/chart.png": b"\x89PNG"})
    code, out, err = bench.run("exec", "write a plan")
    assert code == 0 and out == "I wrote plan.docx and out/chart.png.\n" and "files:" not in err  # quiet by default
    code, out, err = bench.run("exec", "--verbose", "1", "write a plan")
    assert out == "I wrote plan.docx and out/chart.png.\n" and "files: plan.docx, out/chart.png  (komet files open <name> saves and opens it" in err
    code, out, _ = bench.run("exec", "--json", "write a plan")
    assert code == 0 and json.loads(out)["files"] == ["plan.docx", "out/chart.png"]


# ---------------------------------------------------------------- a file opened on this computer

def test_open_saves_the_file_under_outputs_as_the_window_does_and_starts_the_program_for_it(bench, tmp_path):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document"})
    seen = {}
    code, out, made, _ = live(bench, "write a plan\r", "idle", "/open ", "idle", see(seen, "menu", labels), "\r", "idle")
    conversation = made.chat.conversation
    folder = json.loads(bench.run("--json", "files")[1])["folder"]
    place = tmp_path / "home" / "Outputs" / folder / "plan.docx"
    assert code == 0 and seen["menu"] == ["plan.docx"]  # after /open and a space the conversation's files are listed
    assert folder.endswith(f"({conversation[:6]})") and place.read_bytes() == b"a document" and outputs(tmp_path) == [f"{folder}/plan.docx"]
    assert "Opened plan.docx. It is saved here:" in out and str(place) in " ".join(out.split()) and started(tmp_path) == [str(place)]
    asked = [url for _, url, _, _ in bench.sent if "/files/content?" in url]
    assert len(asked) == 1 and asked[0].endswith("path=plan.docx&into=" + cli.quote(folder, safe=""))  # the hub was asked for its own folder's name
    assert stat.S_IMODE((tmp_path / "home" / "Outputs").stat().st_mode) == 0o700 and "/workspace" not in out and "working_dir" not in out
    assert not list((tmp_path / "home" / "Outputs" / cli.INCOMING).iterdir())  # nothing is left where it was fetched to


def test_a_file_komet_does_not_start_is_saved_and_only_its_place_is_said(bench, tmp_path):
    komet_says(bench, "I wrote setup.sh and page.html.", {"setup.sh": b"#!/bin/sh\necho hello\n", "page.html": b"<p>hello</p>"})
    bench.run("exec", "write a script")
    for name in ("setup.sh", "page.html"):
        code, out, err = bench.run("files", "open", name)
        assert code == 0 and f"Saved {name} here:" in out and "KOMET does not start this kind of file" in out, err
    assert started(tmp_path) == [] and [path.rsplit("/", 1)[1] for path in outputs(tmp_path)] == ["page.html", "setup.sh"]
    assert not stat.S_IMODE(next((tmp_path / "home" / "Outputs").rglob("setup.sh")).stat().st_mode) & 0o111  # and it cannot be run as it lies there


def test_a_copy_the_person_changed_is_kept_and_the_new_one_gets_a_name_beside_it(bench, tmp_path):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"first"})
    bench.run("exec", "write a plan")
    said = json.loads(bench.run("--json", "files", "open", "plan.docx")[1])
    place = Path(said["saved"])
    assert said == {"saved": str(place), "how": "new", "started": True} and place.read_bytes() == b"first"
    assert json.loads(bench.run("--json", "files", "open", "plan.docx")[1])["how"] == "same"  # the same file again: not written a second time
    folder = [key for key in bench.hub.engine.files if key.endswith("/plan.docx")][0]
    bench.hub.engine.files[folder] = b"second"
    code, out, _ = bench.run("files", "open", "plan.docx")
    assert code == 0 and place.read_bytes() == b"second" and "It took the place of the copy KOMET saved there before." in out
    place.write_bytes(b"changed by the person")
    bench.hub.engine.files[folder] = b"third"
    code, out, _ = bench.run("files", "open", "plan.docx")
    beside = place.with_name("plan (2).docx")
    assert code == 0 and place.read_bytes() == b"changed by the person" and beside.read_bytes() == b"third"
    assert "this copy has a name of its own" in out and str(beside) in out and started(tmp_path)[-1] == str(beside)


def test_without_a_desktop_or_a_program_the_file_is_saved_and_the_terminal_says_what_was_not_done(bench, tmp_path):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document"})
    bench.run("exec", "write a plan")
    bench.env.pop("DISPLAY")
    code, out, _ = bench.run("files", "open", "plan.docx")
    assert code == 0 and "Saved plan.docx here:" in out and "there is no desktop in this terminal" in out and started(tmp_path) == []
    bench.env.update(DISPLAY=":0", PATH=str(tmp_path / "empty"))
    code, out, _ = bench.run("files", "open", "plan.docx")
    assert code == 0 and "plan.docx is already here:" in out and "no xdg-open" in out and started(tmp_path) == []
    assert json.loads(bench.run("--json", "files", "open", "plan.docx")[1])["started"] is False


def test_a_program_is_started_through_xdg_open_only_and_its_refusal_is_said():
    class Ends:
        def __init__(self, code):
            self.code = code

        def wait(self, timeout):
            if self.code is None:
                raise subprocess.TimeoutExpired("xdg-open", timeout)
            return self.code
    ran, desk = [], {"DISPLAY": ":0", "PATH": "/bin"}

    def popen(code):
        return lambda argv, **how: ran.append((argv, how)) or Ends(code)

    def there(tool, path=None):
        return "/bin/" + tool
    assert cli.start_program(Path("/x/plan.docx"), desk, which=there, popen=popen(0)) == ""
    assert ran[0][0] == ["/bin/xdg-open", "/x/plan.docx"] and "shell" not in ran[0][1]  # the path is one argument, never a line for a shell
    assert cli.start_program(Path("/x/plan.docx"), desk, which=there, popen=popen(None)) == ""  # still in front: it was started
    assert "no program set" in cli.start_program(Path("/x/plan.docx"), desk, which=there, popen=popen(3))
    assert "no xdg-open" in cli.start_program(Path("/x/plan.docx"), desk, which=lambda tool, path=None: None, popen=popen(0))
    assert "no desktop" in cli.start_program(Path("/x/plan.docx"), {"PATH": "/bin"}, which=there, popen=popen(0)) and len(ran) == 3

    def broken(argv, **how):
        raise OSError("no")
    assert "could not be run" in cli.start_program(Path("/x/plan.docx"), {"WAYLAND_DISPLAY": "wayland-0"}, which=there, popen=broken)


def test_a_name_that_is_no_file_of_the_conversation_saves_nothing(bench, tmp_path):
    komet_says(bench, "I wrote a/notes.txt and b/notes.txt.", {"a/notes.txt": b"one", "b/notes.txt": b"two"})
    bench.run("exec", "write notes")
    for name in ("nothing.docx", "notes.txt", "../notes.txt", "/etc/hostname"):  # none, two of that name, and two that lead elsewhere
        code, out, err = bench.run("files", "open", name)
        assert code == 2 and out == "" and "No one file of this conversation is called" in err
    assert bench.run("files", "open")[0] == 2 and not (tmp_path / "home").exists() and started(tmp_path) == []
    assert bench.run("files", "open", "b/notes.txt")[0] == 0 and [path.split("/", 1)[1] for path in outputs(tmp_path)] == ["b/notes.txt"]
    code, out, _, _ = live(bench, "/open plan.docx\r", "idle")
    assert code == 0 and "No conversation yet." in out  # in a conversation that has not begun there is nothing to open


@pytest.mark.parametrize("folder", [None, "", "../elsewhere", "a/b", ".hidden", " padded ", "x" * 121, "two\nlines"])
def test_a_folder_that_is_not_one_plain_name_is_never_written_to(bench, tmp_path, folder):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document"})
    bench.run("exec", "write a plan")
    honest = bench.transport

    def odd(method, url, headers, body, timeout):  # an older hub names no folder; a wrong one must do no harm either
        status, data = honest(method, url, headers, body, timeout)
        if method == "GET" and url.endswith("/files"):
            listing = json.loads(data)
            listing.pop("folder")
            data = json.dumps({**listing, **({} if folder is None else {"folder": folder})}).encode()
        return status, data
    out, err = io.StringIO(), io.StringIO()
    code = cli.main(["files", "open", "plan.docx"], stdin=io.StringIO(), stdout=out, stderr=err, transport=odd, env=bench.env)
    assert code == 1 and "nothing was saved under Outputs" in err.getvalue() and "komet files get plan.docx" in err.getvalue()
    assert not (tmp_path / "home").exists() and not (tmp_path / "elsewhere").exists() and started(tmp_path) == []
    assert not any("/files/content?" in url for _, url, _, _ in bench.sent)  # the file was not even asked for


def test_a_folder_name_the_hub_did_not_make_is_refused_by_the_hub_and_leaves_nothing_behind(bench, tmp_path):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document"})
    bench.run("exec", "write a plan")
    honest = bench.transport

    def other(method, url, headers, body, timeout):
        status, data = honest(method, url, headers, body, timeout)
        if method == "GET" and url.endswith("/files"):
            data = json.dumps({**json.loads(data), "folder": "Somebody else (abc123)"}).encode()
        return status, data
    err = io.StringIO()
    code = cli.main(["files", "open", "plan.docx"], stdin=io.StringIO(), stdout=io.StringIO(), stderr=err, transport=other, env=bench.env)
    assert code == 1 and "not this conversation's folder" in err.getvalue()
    assert outputs(tmp_path) == [] and not (tmp_path / "home" / "Outputs" / "Somebody else (abc123)").exists() and started(tmp_path) == []


def test_a_link_that_leads_out_of_outputs_is_not_written_through(bench, tmp_path):
    komet_says(bench, "I wrote plan.docx for you.", {"plan.docx": b"a document"})
    bench.run("exec", "write a plan")
    folder = json.loads(bench.run("--json", "files")[1])["folder"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (tmp_path / "home" / "Outputs").mkdir(parents=True)
    (tmp_path / "home" / "Outputs" / folder).symlink_to(elsewhere, target_is_directory=True)
    code, _, err = bench.run("files", "open", "plan.docx")
    assert code == 1 and "leads somewhere else; nothing was saved" in err
    assert list(elsewhere.iterdir()) == [] and started(tmp_path) == [] and not list((tmp_path / "home" / "Outputs" / cli.INCOMING).iterdir())


# ---------------------------------------------------------------- the terminal and the window go by the same rules

def test_the_terminal_and_the_window_start_the_same_kinds_and_keep_their_list_in_the_same_place():
    assert cli.STARTS == window.STARTS and (cli.INCOMING, cli.SAVED, cli.ROOM) == (window.INCOMING, window.SAVED, window.ROOM)
    for name in ("plan.docx", "PLAN.DOCX", "table.csv", "run.sh", "page.html", "picture.svg", "macro.docm", ".txt", "txt", "a.tar.gz", "notes",
                 "x.pdf.exe"):
        assert cli.starts(name) is window.starts(name), name
    assert cli.outputs_of({"KOMET_HOME": "/somewhere/Komet"}) == window.outputs_of({"KOMET_HOME": "/somewhere/Komet"})
    assert cli.outputs_of({}) == window.outputs_of({}) == Path.home() / "Komet" / "Outputs"


def test_the_terminal_settles_a_file_exactly_as_the_window_does(tmp_path):
    def walk(rules, root):
        """One file's life, by one set of rules: saved, saved again, a new version, changed by the person, a new version twice."""
        root.mkdir()
        seen, kept = [], {}

        def save(data, name="report.docx"):
            staged = root / "staged"
            staged.write_bytes(data)
            saved = rules.read_saved(root)
            path, how = rules.settle(staged, rules.target_of(root, "Trip (ab12cd)", name), root, saved)
            rules.write_saved(root, saved)
            seen.append((path.relative_to(root).as_posix(), how, staged.exists()))
            return path
        first = save(b"one")
        save(b"one")
        save(b"two")
        first.write_bytes(b"the person's own words")
        save(b"three")
        save(b"three")
        save(b"four")
        save(b"deep", "tables/sum.csv")
        kept = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file() and path.name != rules.SAVED}
        return seen, kept, rules.read_saved(root)
    mine, theirs = walk(cli, tmp_path / "terminal"), walk(window, tmp_path / "window")
    assert mine == theirs
    assert [how for _, how, _ in mine[0]] == ["new", "same", "replaced", "beside", "same", "beside", "new"]  # and it is the life that was meant
    assert mine[1]["Trip (ab12cd)/report.docx"] == b"the person's own words" and mine[1]["Trip (ab12cd)/report (2).docx"] == b"four"


def test_a_file_saved_by_the_window_is_one_the_terminal_may_replace_and_the_other_way_round(tmp_path):
    root = tmp_path / "Outputs"
    root.mkdir()

    def save(rules, data):
        staged = root / "staged"
        staged.write_bytes(data)
        saved = rules.read_saved(root)
        path, how = rules.settle(staged, rules.target_of(root, "Trip (ab12cd)", "report.docx"), root, saved)
        rules.write_saved(root, saved)
        return path.name, how
    assert save(window, b"one") == ("report.docx", "new")
    assert save(cli, b"two") == ("report.docx", "replaced")  # the window's own unchanged copy: one file in one place, whoever opened it
    assert save(window, b"three") == ("report.docx", "replaced")
    assert sorted(path.name for path in (root / "Trip (ab12cd)").iterdir()) == ["report.docx"]


def test_both_refuse_a_folder_that_leads_out_and_check_the_hubs_names_alike(tmp_path):
    for rules, refusal in ((cli, cli.Problem), (window, window.Refused)):
        root = tmp_path / rules.__name__
        (root / "elsewhere").mkdir(parents=True)
        (root / "Trip (ab12cd)").symlink_to(root / "elsewhere", target_is_directory=True)
        with pytest.raises(refusal, match="leads somewhere else"):
            rules.target_of(root, "Trip (ab12cd)", "report.docx")
    for folder, path in (("Trip (ab12cd)", "report.docx"), ("Trip (ab12cd)", "out/chart.png"), ("../x", "a.txt"), ("a/b", "a.txt"), (".x", "a.txt"),
                         ("Trip", "../a.txt"), ("Trip", "/a.txt"), ("Trip", "a//b.txt"), ("Trip", "a\\b.txt"), (" Trip", "a.txt"), ("Trip", "")):
        address = f"{ADDRESS}/hub/api/conversations/{'0' * 8}-0000-0000-0000-{'0' * 12}/files/content?path={cli.quote(path, safe='')}"
        address += f"&into={cli.quote(folder, safe='')}"
        assert cli.placed(folder, path) is (window.wanted(ADDRESS + "/hub/", address) is not None), (folder, path)


def test_a_projects_settings_are_shown_and_its_rules_kept_from_the_terminal(bench):
    assert bench.run("projects", "new", "Biology", "--start", "coursework")[0] == 0
    assert bench.run("projects", "rules", "Biology", "add", "Never", "use a table.")[0] == 0
    code, out, _ = bench.run("projects", "rules", "1")
    assert code == 0 and "  4  Never use a table." in out
    assert "(off)" in bench.run("projects", "rules", "Biology", "off", "4")[1]
    assert "1 rule" not in out and bench.run("projects", "rules", "Biology", "remove", "1")[0] == 0
    left = json.loads(bench.run("projects", "rules", "Biology", "--json")[1])
    assert len(left) == 3 and left[-1] == {"text": "Never use a table.", "on": False}
    for wrong in (["off", "9"], ["remove", "x"], ["add"], ["sell", "1"]):
        assert bench.run("projects", "rules", "Biology", *wrong)[0] != 0
    assert json.loads(bench.run("projects", "rules", "Biology", "--json")[1]) == left  # a mistake changes nothing
    sheet = bench.run("projects", "show", "Biology")[1]
    assert "Never use a table." in sheet and "Does without" in sheet and "nothing" in sheet and "teacher" in sheet and "of 8000 characters" in sheet
    assert bench.run("projects", "brain", "Biology")[0] != 0  # this hub was made without a Brain, and says so
    assert bench.run("projects", "new", "Chemistry", "--like", "Biology")[0] == 0
    assert json.loads(bench.run("projects", "rules", "Chemistry", "--json")[1]) == left
    assert bench.run("projects", "archive", "Chemistry")[0] == 0 and "archived" in bench.run("projects")[1]
    assert bench.run("exec", "--project", "Chemistry", "hello")[0] != 0
    assert bench.run("projects", "unarchive", "Chemistry")[0] == 0 and "archived" not in bench.run("projects")[1]


def test_the_brain_of_a_project_is_listed_by_kind_with_day_and_where_it_came_from():
    page = {"kind": "people", "title": "Lena", "text": "Has the key.", "locked": True, "by": "komet", "at": 1798300000.0, "from": "The move"}
    data = {"on": True, "kinds": {"decisions": "Decisions", "people": "People and things"}, "pages": [page]}
    lines = cli.brain_lines(data, cli.Look(False))
    assert lines[:3] == ["People and things", "  Lena  (locked)", "    Has the key."] and lines[3].endswith(", from The move") and len(lines) == 4
    assert "is off" in cli.brain_lines({**data, "on": False}, cli.Look(False))[0]
    assert "No pages yet" in cli.brain_lines({**data, "pages": []}, cli.Look(False))[0]
