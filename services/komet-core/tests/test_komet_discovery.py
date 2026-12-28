"""What a person finds in the komet terminal without reading a manual (cli/komet.py): the help under the message box,
the lists a command chooses from, the messages sent before, the line of hints, a step opened, and a page that is still
whole after the window was made narrower. Against the hub's own gateway with the engine stood in for; the keys come
from a list."""
import io
import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_hub_gateway import PASSWORD
from test_komet_cli import ADDRESS, Bench, cli
from test_komet_live import live, posts


@pytest.fixture(autouse=True)
def cheap_hash(monkeypatch):
    from komet.hub import accounts as accounts_module
    monkeypatch.setitem(accounts_module.SCRYPT, "n", 2**4)


@pytest.fixture
def bench(tmp_path):
    made = Bench(tmp_path)
    made.login()
    yield made
    made.hub.accounts.close()


def see(seen, name, what):
    """A step that writes down something of the live conversation at that moment."""
    return lambda made: seen.update({name: what(made)})


def under(made):
    """What is drawn from the message box down, without its colors."""
    return "\n".join(cli.ANSI.sub("", line) for line in made.region()[0])


def labels(made):
    return [label for label, *_ in made.menu]


def said(bench):
    """The messages the engine was given, in order."""
    return [call[2]["content"][0]["text"] for call in bench.hub.engine.calls if call[0] == "POST" and call[1].endswith("/events")]


def two_conversations(bench):
    bench.run("exec", "count the files")
    first = bench.state()["last"]
    bench.run("exec", "sum the squares")
    return first, bench.state()["last"]


def named(monkeypatch, *ids):
    """The hub gives its next conversations these ids. An id is random otherwise, and one in sixteen begins with a 2:
    a test that types a number or the start of an id into a list has to know what the ids are."""
    from komet.hub import store
    coming = iter(ids)
    monkeypatch.setattr(store, "uuid", SimpleNamespace(uuid4=lambda: next(coming)))


def history_file(bench):
    return Path(bench.env["KOMET_CLI_STATE"]).with_name("cli-history.json")


# ---------------------------------------------------------------- the help

def test_a_question_mark_on_an_empty_box_opens_the_help_and_esc_closes_it(bench):
    seen = {}
    code, out, made, _ = live(bench, "?", see(seen, "first", under), "\t", see(seen, "keys", under), "\t", see(seen, "commands", under),
                              "\t", see(seen, "around", lambda made: list(made.panel)), "\x1b", see(seen, "closed", lambda made: made.panel))
    assert code == 0 and seen["closed"] is None and seen["around"] == [0, 0]
    assert "Essentials   Keys   Commands" in seen["first"] and "ctrl-o" in seen["first"] and "tab next page" in seen["first"]
    assert "ctrl-w, alt-Backspace" in seen["keys"] and "ctrl-w" not in seen["first"]
    assert "/resume [n]" in seen["commands"] and "Projects and memory" in seen["commands"]
    assert not posts(bench) and "?" not in made.editor.sent  # nothing was sent, and the key is not a message


def test_the_help_gives_way_to_what_is_typed_and_a_question_mark_in_a_message_is_a_question_mark(bench):
    seen = {}
    code, _, _, _ = live(bench, "?", "w", see(seen, "typed", lambda made: (made.panel, made.editor.text)),
                         "hy?", see(seen, "text", lambda made: (made.panel, made.editor.text)), "\x15",
                         "?", "?", see(seen, "twice", lambda made: (made.panel, made.editor.text)))
    assert code == 0 and seen["typed"] == (None, "w")  # the letter closed the help and was typed
    assert seen["text"] == (None, "why?")  # not on an empty box: it is what it looks like
    assert seen["twice"] == (None, "")  # the same key closes the help again and types nothing


def test_help_says_more_about_one_command_and_a_word_that_is_none_gets_the_nearest(bench):
    code, out, _, _ = live(bench, "/help resume\r", "idle", "/sesions\r", "idle", "/zzzz\r", "idle", "/help nothing\r", "idle")
    flat = " ".join(out.split())
    assert code == 0 and "/resume [n] continue another conversation" in flat and "shift-Tab on an empty box opens the same list" in flat
    assert "/sesions is not a command. Did you mean /sessions? /help lists them." in flat
    assert "/zzzz is not a command. /help lists them." in flat and "/nothing is not a command." in flat
    assert cli.unknown("statsu") == "/statsu is not a command. Did you mean /status? /help lists them."


def test_help_as_a_text_names_every_key_and_command_and_fits_the_width():
    look = cli.Look(io.StringIO(), color=False, width=64)
    look.sink = lambda text: None  # as in the live terminal
    lines = cli.help_lines(look, 2)
    text = "\n".join(lines)
    assert all(cli.width_of(line) <= 64 for line in lines), [line for line in lines if cli.width_of(line) > 64]
    assert all(row[0] in text for row in cli.KEYS if row) and all("/" + name in text for name, *_ in cli.SLASH)
    assert "/verbose is 2 now." in text and "/sessions" in text and "/exit" in text
    only = "\n".join(cli.help_lines(look, 1, "commands"))
    assert "/export [file]" in only and "ctrl-w" not in only
    look.sink = None  # the plain prompt: the commands, and no key of a message box that is not there
    plain = cli.help_lines(look, 1)
    assert all(cli.width_of(line) <= 64 for line in plain) and "/export [file]" in "\n".join(plain) and "ctrl-w" not in "\n".join(plain)
    assert "a line ending in \\ continues" in " ".join(" ".join(plain).split()) and "ctrl-w" in "\n".join(cli.help_lines(look, 1, "keys"))
    # every other name leads to a command that is there, and no name is given twice
    names = [name for name, *_ in cli.SLASH] + [other for *_, others in cli.SLASH for other in others]
    assert len(names) == len(set(names)) and set(cli.NAMES.values()) == {name for name, *_ in cli.SLASH}


# ---------------------------------------------------------------- lists to choose from

def test_resume_alone_lists_the_conversations_and_the_chosen_one_is_continued(bench):
    first, second = two_conversations(bench)
    seen = {}
    code, out, made, _ = live(bench, "/resume ", "idle", see(seen, "all", lambda made: [text for _, _, text, _ in made.menu]),
                              see(seen, "drawn", under), "squ", see(seen, "narrowed", lambda made: [text for _, _, text, _ in made.menu]),
                              "\r", "idle")
    assert code == 0 and sorted(seen["all"]) == sorted([f"/resume {first}", f"/resume {second}"])
    assert "count the files" in seen["drawn"] and first[:8] in seen["drawn"] and "enter runs" in seen["drawn"]
    assert seen["narrowed"] == [f"/resume {second}"] and made.chat.conversation == second and bench.state()["last"] == second
    assert "› sum the squares" in out and not posts(bench)[2:]  # what was said there is shown; nothing new was sent


def test_sessions_shift_tab_and_resume_with_no_value_open_the_same_list(bench):
    two_conversations(bench)
    seen = {}
    box = lambda made: (made.editor.text, len(made.menu))  # noqa: E731
    code, _, _, _ = live(bench, "/sessions\r", "idle", see(seen, "sessions", box), "\x1b\x1b", "\x1b[Z", "idle", see(seen, "shift", box),
                         "\x1b\x1b", "x\x1b[Z", see(seen, "typed", box), "\x15")
    assert code == 0 and seen["sessions"] == ("/resume ", 2) and seen["shift"] == ("/resume ", 2)
    assert seen["typed"] == ("x", 0)  # shift-Tab leaves a message that is being written alone
    code, _, made, _ = live(bench, "idle", see(seen, "flag", box), "\x15", argv=["--resume"])
    assert code == 0 and seen["flag"] == ("/resume ", 2) and made.chat.conversation is None  # none was opened unasked
    # with a prompt to send there is nothing to choose: it goes to the last conversation, as it did before
    code, _, made, _ = live(bench, "idle", see(seen, "prompt", box), argv=["--resume", "-p", "and again"])
    assert code == 0 and seen["prompt"] == ("", 0) and made.chat.conversation == bench.state()["last"] and len(bench.hub.engine.conversations) == 2


def test_a_conversation_is_named_by_its_number_or_the_start_of_its_id(bench, monkeypatch):
    # The ids were random here at first. The test then failed whenever the newer conversation's id began with a 2
    # (about one run in sixteen): typing 2 rightly listed it as well. Named ids make it say the same every time.
    named(monkeypatch, "aaaa1111-0000-4000-8000-000000000001", "bbbb2222-0000-4000-8000-000000000002")
    first, second = two_conversations(bench)
    seen = {}
    texts = lambda made: [text for _, _, text, _ in made.menu]  # noqa: E731
    code, _, made, _ = live(bench, "/resume ", "idle", see(seen, "all", texts), "2", see(seen, "two", texts), "\x7f" + first[:6],
                            see(seen, "id", texts), "\x7fzzzz", see(seen, "none", lambda made: (made.menu, made.none)), "\x15")
    assert code == 0 and seen["all"] == [f"/resume {second}", f"/resume {first}"]  # the newest first
    assert seen["two"] == [f"/resume {first}"] and seen["id"] == [f"/resume {first}"]
    assert seen["none"] == ([], "Nothing matches.")


def test_a_number_typed_is_the_row_of_that_number_first_and_an_id_that_begins_with_it_after(bench, monkeypatch):
    named(monkeypatch, "1eed78da-0000-4000-8000-000000000001", "2e344c49-0000-4000-8000-000000000002")
    first, second = two_conversations(bench)  # the list: 1 is the second one (2e34...), 2 is the first one (1eed...)
    seen = {}
    texts = lambda made: [text for _, _, text, _ in made.menu]  # noqa: E731
    code, _, made, _ = live(bench, "/resume ", "idle", "2", see(seen, "two", texts), "e", see(seen, "id", texts),
                            "\x7f\r", "idle")
    assert code == 0 and seen["two"] == [f"/resume {first}", f"/resume {second}"]  # row 2, and then the id that begins with a 2
    assert seen["id"] == [f"/resume {second}"]  # 2e is no number: the start of an id only
    assert made.chat.conversation == first  # Enter on "/resume 2" continues row 2, as `komet --resume 2` does
    code, out, _ = bench.run("session", "show", "2")
    assert code == 0 and "count the files" in out and "sum the squares" not in out


def test_ids_that_begin_alike_are_both_listed_and_none_is_picked_for_the_person(bench, monkeypatch):
    named(monkeypatch, "abc00000-0000-4000-8000-000000000001", "abc00000-0000-4000-8000-000000000002")
    first, second = two_conversations(bench)
    seen = {}
    code, _, made, _ = live(bench, "/resume ", "idle", "abc0", see(seen, "alike", lambda made: [text for _, _, text, _ in made.menu]), "\x15")
    assert code == 0 and seen["alike"] == [f"/resume {second}", f"/resume {first}"] and made.chat.conversation is None
    before = len(said(bench))
    code, _, err = bench.run("exec", "and again", "--resume", "abc0")
    # nothing was sent to either (0.7.0: 2, not 1: what was typed names no one conversation)
    assert code == 2 and "No one conversation matches that" in err and len(said(bench)) == before
    code, _, err = bench.run("exec", "and again", "--resume", first)  # the whole id is one conversation
    assert code == 0 and said(bench)[-1] == "and again" and bench.state()["last"] == first


def test_without_a_conversation_the_list_says_so_and_enter_opens_none(bench):
    seen = {}
    code, out, made, _ = live(bench, "/resume ", "idle", see(seen, "empty", lambda made: (made.menu, made.none)), see(seen, "drawn", under),
                              "\r", "idle", see(seen, "entered", lambda made: (made.editor.text, made.none)),
                              "\x15/show ", "idle", see(seen, "show", lambda made: made.none), "\x15")
    assert code == 0 and seen["empty"] == ([], "No conversation yet.") and "No conversation yet." in seen["drawn"]
    assert seen["entered"] == ("/resume ", "No conversation yet.")  # Enter on a list with nothing in it changes nothing
    assert seen["show"] == "No conversation yet." and made.chat.conversation is None and not posts(bench)
    bench.hub.engine.files = {}
    code, _, _, _ = live(bench, "count the files\r", "idle", "/show ", "idle", see(seen, "files", lambda made: (made.menu, made.none)), "\x15")
    assert code == 0 and seen["files"] == ([], "No files in this conversation's folder yet.")


def test_the_plain_prompt_and_exec_still_take_resume_alone_as_the_last_conversation(bench, monkeypatch):
    first, second = two_conversations(bench)
    typed = iter(["/sessions 2", "//not a command", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code, out, _ = bench.run("--plain", "--resume")
    assert code == 0 and out.index("sum the squares") < out.index("count the files")  # the last one first, then the second of the list
    assert said(bench)[-1] == "/not a command"  # two slashes: a message that begins with one
    code, out, _ = bench.run("exec", "and again", "--resume")
    assert code == 0 and bench.state()["last"] == first and len(bench.hub.engine.conversations) == 2


def test_projects_alone_lists_them_with_no_project_first_and_the_chosen_one_is_used(bench):
    bench.run("project", "new", "Trip budget", "--about", "Costs of the spring trip")
    seen = {}
    code, out, made, _ = live(bench, "/projects\r", "idle", see(seen, "list", labels), see(seen, "drawn", under), "\x1b[B\r", "idle",
                              see(seen, "project", lambda made: made.chat.project["name"]), "plan it\r", "idle",
                              "/project none\r", "idle", see(seen, "none", lambda made: made.chat.project))
    assert code == 0 and seen["list"] == ["No project", "Trip budget"] and "Costs of the spring trip" in seen["drawn"]
    assert seen["project"] == "Trip budget" and "New conversation in the project Trip budget." in out
    assert seen["none"] is None and "New conversation, in no project." in out
    listed = json.loads(bench.run("--json", "project")[1])
    assert [row["conversations"] for row in listed] == [1]  # the message went into the project


def test_without_a_project_the_list_has_only_no_project_and_a_wrong_name_is_refused(bench):
    seen = {}
    code, out, made, _ = live(bench, "/projects ", "idle", see(seen, "list", labels), "\x1b\x1b", "/projects Nowhere\r", "idle")
    assert code == 0 and seen["list"] == ["No project"] and "No one project matches that." in out and made.chat.project is None


def test_show_lists_the_folders_files_and_prints_the_chosen_one(bench):
    conversation = json.loads(bench.run("--json", "exec", "make the files")[1])["id"]
    folder = bench.hub.engine.conversations[conversation]["start"]["workspace"]["working_dir"]
    bench.hub.engine.files = {f"{folder}/notes.txt": b"one line of notes\n", f"{folder}/plan.md": b"# Plan\n"}
    seen = {}
    code, out, _, _ = live(bench, "/show ", "idle", see(seen, "all", labels), "no", see(seen, "narrowed", labels), "\r", "idle",
                           argv=["--resume", "last"])
    assert code == 0 and seen["all"] == ["notes.txt", "plan.md"] and seen["narrowed"] == ["notes.txt"]
    assert "› /show notes.txt" in out and "one line of notes" in out and "# Plan" not in out


def test_a_list_the_hub_refuses_says_why_and_the_box_stays_usable(bench):
    def refusing(method, url, headers, body, timeout):
        if method == "GET" and url.endswith("/projects"):
            return 500, b'{"error":"The projects cannot be read."}'
        return bench.transport(method, url, headers, body, timeout)
    seen = {}
    code, out, _, _ = live(bench, "/projects ", "idle", see(seen, "list", labels), "\x15hello\r", "idle", transport=refusing)
    assert code == 0 and "The projects cannot be read." in out and seen["list"] == ["No project"] and "Done: three files." in out


# ---------------------------------------------------------------- the messages sent before

def test_what_was_sent_is_there_again_in_the_next_run_and_kept_for_this_user_only(bench):
    code, _, _, _ = live(bench, "count the files\r", "idle", "/status\r", "idle")
    assert code == 0
    path = history_file(bench)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {f"{ADDRESS} owner@example.org": ["count the files", "/status"]}
    seen = {}
    code, _, _, _ = live(bench, "\x1b[A", see(seen, "newest", lambda made: made.editor.text), "\x1b[A",
                         see(seen, "before", lambda made: made.editor.text), "\x15")
    assert code == 0 and seen == {"newest": "/status", "before": "count the files"}
    assert len(posts(bench)) == 1  # looking at them sent nothing


def test_another_account_never_sees_them_and_signing_out_forgets_them(bench):
    live(bench, "count the files\r", "idle")
    path = history_file(bench)
    assert cli.load_history(path, f"{ADDRESS} guest@example.org") == [] and cli.load_history(path, "owner@example.org") == []
    assert cli.load_history(path, f"{ADDRESS} owner@example.org") == ["count the files"]
    # the same terminal, signed in as someone else: the one before is forgotten, and the new one starts with nothing
    assert bench.run("login", "--name", "guest@example.org", stdin=PASSWORD + "\n")[0] == 0
    assert json.loads(path.read_text()) == {}
    seen = {}
    live(bench, "\x1b[A", see(seen, "box", lambda made: made.editor.text), "mine\r", "idle")
    assert seen["box"] == "" and json.loads(path.read_text()) == {f"{ADDRESS} guest@example.org": ["mine"]}
    assert bench.run("logout")[0] == 0 and json.loads(path.read_text()) == {}


def test_history_is_not_kept_when_switched_off_and_never_a_very_long_message_or_a_chosen_row(bench, tmp_path):
    bench.env["KOMET_HISTORY"] = "0"
    live(bench, "count the files\r", "idle")
    assert not history_file(bench).exists()
    del bench.env["KOMET_HISTORY"]
    first = bench.state()["last"]
    long = "x" * (cli.LONGEST + 1)
    code, _, made, _ = live(bench, "short one\r", "idle", f"\x1b[200~{long}\x1b[201~\r", "idle", "/resume ", "idle", "\r", "idle")
    kept = json.loads(history_file(bench).read_text())[f"{ADDRESS} owner@example.org"]
    assert code == 0 and made.chat.conversation and long in said(bench)  # it was sent
    assert kept == ["short one"] and first not in json.dumps(kept)  # and neither it nor the row that was chosen is kept
    path = tmp_path / "many.json"
    cli.keep_history(path, "a", [f"message {n}" for n in range(cli.KEPT + 50)])
    assert cli.load_history(path, "a")[0] == "message 50" and len(cli.load_history(path, "a")) == cli.KEPT
    path.write_text('{"a": "not a list", "b": [1, "", "kept"]}')
    assert cli.load_history(path, "a") == [] and cli.load_history(path, "b") == ["kept"]  # a file that was changed by hand does no harm


def test_ctrl_r_searches_what_was_sent_and_enter_puts_it_in_the_box_without_sending(bench):
    live(bench, "count the files\r", "idle", "sum the squares\r", "idle")
    before = len(posts(bench))
    seen = {}
    code, _, made, _ = live(bench, "\x12", see(seen, "all", labels), see(seen, "drawn", under), "squ", see(seen, "narrowed", labels),
                            "\r", see(seen, "taken", lambda made: (made.editor.text, made.seek, made.menu)),
                            "\x15\x12zzz", see(seen, "none", lambda made: (made.menu, made.none)), "\x1b",
                            see(seen, "closed", lambda made: (made.seek, made.none)), "\x15")
    assert code == 0 and seen["all"] == ["sum the squares", "count the files"] and seen["narrowed"] == ["sum the squares"]
    assert "Search the messages you sent before" in seen["drawn"] and "enter takes it" in seen["drawn"]
    assert seen["taken"] == ("sum the squares", False, []) and len(posts(bench)) == before
    assert seen["none"] == ([], "Nothing you sent before has that.") and seen["closed"] == (False, "")


def test_ctrl_r_with_nothing_sent_yet_says_so(bench):
    seen = {}
    code, _, _, _ = live(bench, "\x12", see(seen, "none", lambda made: (made.menu, made.none)), "\r", "\x03")
    assert code == 0 and seen["none"] == ([], "Nothing was sent from here yet.") and not posts(bench)


# ---------------------------------------------------------------- the window, the hints, a step

def narrow(columns):
    def step(made):
        made.source.columns = columns
    return step


def test_a_window_made_narrower_is_drawn_again_from_its_top_for_the_new_width(bench):
    long = "please " + "count every single one of the files " * 4 + "now"
    code, _, made, _ = live(bench, long + "\r", "idle", narrow(60), "x", "\x7f", columns=110)
    raw = made.s.stdout.getvalue()
    assert code == 0 and raw.count("\x1b[H\x1b[J") == 1 and made.columns == 60
    again = cli.ANSI.sub("", raw.split("\x1b[H\x1b[J")[1]).replace("\r\n", "\n").split("\n")
    assert all(cli.width_of(part) <= 60 for line in again for part in line.split("\r")), [line for line in again if len(line) > 60]
    text = "\n".join(again)
    assert "Done: three files." in text and "Ran      ls /work" in text and "─ done ·" in text  # the conversation is there again
    assert " ".join(line.strip() for line in again).count("count every single one of the files") == 4  # the message, wrapped anew
    assert "╭" + "─" * 57 + "╮" in text and "╭" + "─" * 58 not in text  # one box, of the new width
    assert "\x1b[3J" not in raw.split("\x1b[H\x1b[J")[1]  # what scrolled away is left alone


def test_a_conversation_that_was_continued_is_wrapped_anew_as_well(bench):
    long = "please " + "count every single one of the files " * 4 + "now"
    bench.run("exec", long)
    code, _, made, _ = live(bench, narrow(60), "x", "\x7f", argv=["--resume", "last"], columns=110)
    raw = made.s.stdout.getvalue()
    assert code == 0 and raw.count("\x1b[H\x1b[J") == 1
    again = cli.ANSI.sub("", raw.split("\x1b[H\x1b[J")[1]).replace("\r\n", "\n").split("\n")
    assert all(cli.width_of(part) <= 60 for line in again for part in line.split("\r")), [line for line in again if len(line) > 60]
    assert "› " + long in " ".join(line.strip() for line in again) and "Done: three files." in "\n".join(again)  # the whole message, in rows
    assert not any(not first.strip() and not second.strip() for first, second in zip(again, again[1:], strict=False))  # no two empty lines


def test_a_window_made_wider_or_left_alone_is_not_drawn_again(bench):
    code, _, made, _ = live(bench, "count the files\r", "idle", narrow(120), "x", "\x7f", columns=80)
    assert code == 0 and "\x1b[H\x1b[J" not in made.s.stdout.getvalue() and made.columns == 120
    code, _, made, _ = live(bench, "count the files\r", "idle", "x", "\x7f", columns=80)
    assert code == 0 and "\x1b[H\x1b[J" not in made.s.stdout.getvalue()


def test_the_line_under_the_box_says_what_the_keys_do_at_that_moment(bench):
    bench.work = False  # the agent works until it is stopped
    seen = {}
    last = lambda made: cli.ANSI.sub("", made.region()[0][-1])  # noqa: E731
    code, _, _, _ = live(bench, see(seen, "idle", last), "abc", see(seen, "typing", last), "\x15/", see(seen, "list", last), "\x15?",
                         see(seen, "help", last), "\x1b", "a long task\r", "sent", see(seen, "working", last), "\x1b", "idle")
    assert code == 0
    assert seen["idle"].endswith("? shortcuts · / commands · @ files") and "komet-gemma-32k" in seen["idle"]
    assert seen["typing"].endswith("enter sends · ctrl-j new line")
    assert seen["list"].endswith("↑↓ choose · tab completes · enter runs · esc closes") and "1 of" in seen["list"]
    assert seen["help"].endswith("tab next page · ↑↓ scroll · esc closes")
    assert seen["working"].endswith("enter queues a message · esc stops · ctrl-o opens a step")


def test_in_a_narrow_window_the_keys_of_a_list_come_before_the_models_name(bench):
    seen = {}
    last = lambda made: cli.ANSI.sub("", made.region()[0][-1])  # noqa: E731
    code, _, _, _ = live(bench, see(seen, "idle", last), "/", see(seen, "list", last), "\x15", columns=44)
    assert code == 0 and "komet-gemma-32k" in seen["idle"] and "shortcuts" not in seen["idle"]
    assert seen["list"].strip().startswith("↑↓ choose") and cli.width_of(seen["list"]) <= 43


def test_ctrl_o_opens_the_newest_step_once_and_shows_the_output_of_the_next_ones(bench):
    seen = {}
    code, out, made, _ = live(bench, "count the files\r", "idle", see(seen, "before", lambda made: made.chat.verbose), "\x0f",
                              see(seen, "opened", lambda made: made.chat.verbose), "\x0f", see(seen, "back", lambda made: made.chat.verbose),
                              "\x0f", see(seen, "again", lambda made: made.chat.verbose))
    assert code == 0 and seen == {"before": 1, "opened": 2, "back": 1, "again": 2}
    # the newest step is the command that failed: it is written once by the turn, and once more, in full, when it is opened
    assert out.count("● Ran      python c.py") == 2 and out.count("● Ran      ls /work") == 1
    assert "The newest step, opened" in out and "Back to one line a step" in out


def test_ctrl_o_before_any_step_opens_nothing(bench):
    code, out, made, _ = live(bench, "\x0f", lambda made: None)
    assert code == 0 and made.chat.verbose == 2 and "● Ran" not in out and "The next steps show their output" in out and not posts(bench)


def test_a_backslash_and_enter_is_a_new_line_and_two_slashes_begin_a_message(bench):
    seen = {}
    code, _, _, _ = live(bench, "one\\", "\r", "two", see(seen, "box", lambda made: made.editor.text),
                         see(seen, "sent", lambda made: len(posts(bench))), "\r", "idle", "//status is a word\r", "idle")
    assert code == 0 and seen == {"box": "one\ntwo", "sent": 0}
    assert said(bench) == ["one\ntwo", "/status is a word"]


# ---------------------------------------------------------------- the commands that were missing

def test_export_writes_the_conversation_as_markdown_and_never_over_a_file(bench, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "talk.md"
    code, out, made, _ = live(bench, "/export\r", "idle", "count the files\r", "idle", f"/export {target}\r", "idle", f"/export {target}\r", "idle",
                              "/export\r", "idle")
    flat = " ".join(out.split())
    assert code == 0 and "No conversation yet." in out and f"Saved the conversation as {target}." in flat
    text = target.read_text()
    assert text.startswith("# ") and "## You\n\ncount the files\n" in text and "## KOMET\n\nDone: three files.\n" in text
    assert "- command: `ls /work`" in text and "SYSTEM" not in text
    assert "is already there and was left as it is" in flat and target.read_text() == text
    default = tmp_path / f"komet-{made.chat.conversation[:8]}.md"
    assert default.read_text() == text  # with no name: a file named after the conversation, in the folder komet was started in


def test_a_conversation_as_markdown_carries_nothing_that_drives_a_terminal():
    text = cli.as_markdown({"title": "A\x1b[2J title\nin two", "items": [
        {"kind": "user", "text": "hello\x1b[31m there"}, {"kind": "command", "text": "echo `date`\nls"}, {"kind": "output", "text": "secret output"},
        {"kind": "assistant", "text": "**Done.**"}, "not an item", {"kind": "assistant", "text": None}]})
    assert text.startswith("# A title in two\n") and "\x1b" not in text and "hello there" in text
    assert "- command: `echo 'date' ls`" in text and "secret output" not in text and text.endswith("\n") and not text.endswith("\n\n")


def test_account_and_doctor_answer_in_the_conversation_and_logout_signs_out_and_leaves(bench):
    code, out, made, _ = live(bench, "count the files\r", "idle", "/account\r", "idle", "/doctor\r", "idle", "/logout\r", "idle", "never typed\r")
    assert code == 0 and "owner@example.org · admin · model komet-gemma-32k" in out and ADDRESS in out
    assert f"✓ komet {cli.VERSION}" in out and "The messages kept for the up arrow are readable by this user only (600)." in out
    assert "Signed out." in out and "token" not in bench.state() and "komet --resume" not in out
    assert said(bench) == ["count the files"]  # what came after the sign-out was not sent
    assert bench.run("account")[0] == 3  # 0.7.0: 3, not 1: nobody is signed in any more


def test_a_command_that_changes_the_conversation_is_refused_while_komet_works(bench):
    bench.work = False
    code, out, made, _ = live(bench, "a long task\r", "sent", "/logout\r", "/new\r", "\x1b", "idle")
    assert code == 0 and out.count("KOMET is still working: /stop first, or wait for it.") == 2 and "token" in bench.state()
