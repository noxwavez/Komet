"""Giving KOMET a file from the komet terminal (cli/komet.py): /attach with the folder's files to choose from, an @ and
a path with a space in it, a file dragged into the terminal or its path pasted, taking a file off again, and --attach
on the command line. Against the hub's own gateway with the engine stood in for; the keys come from a list."""
import pytest
from test_komet_cli import Bench, cli
from test_komet_discovery import labels, said, see, under
from test_komet_live import live

PASTE, PASTED = "\x1b[200~", "\x1b[201~"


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


@pytest.fixture
def desk(tmp_path):
    """A folder of this computer with a few files in it."""
    folder = tmp_path / "desk"
    (folder / "Numbers").mkdir(parents=True)
    (folder / "plan.md").write_text("the plan\n")
    (folder / "my notes.txt").write_text("a note\n")
    (folder / "Numbers" / "table.csv").write_text("a,b\n1,2\n")
    return folder


def pasted(text):
    return PASTE + text + PASTED


def uploads(bench):
    """The names of the files the hub was given, in order."""
    return [url.split("/files?name=")[1] for method, url, _, _ in bench.sent if method == "POST" and "/files?name=" in url]


def names(made):
    return [name for name, _ in made.chat.attached]


# ---------------------------------------------------------------- what is typed

def test_after_attach_the_files_of_a_folder_are_listed_and_a_name_with_a_space_stays_whole(desk):
    typed = f"/attach {desk}/"
    assert [(label, what, text, ready) for label, what, text, ready in cli.choices(typed, len(typed))] == [
        ("my notes.txt", "file", f"/attach {desk}/my notes.txt", True),  # Enter may send it: it is a file
        ("Numbers/", "folder", f"/attach {desk}/Numbers/", False),  # Enter goes into a folder
        ("plan.md", "file", f"/attach {desk}/plan.md", True)]
    typed = f"/attach {desk}/my n"  # the rest of the line is the path, so the space is part of the name
    assert [text for _, _, text, _ in cli.choices(typed, len(typed))] == [f"/attach {desk}/my notes.txt"]
    assert cli.choices("/attach /no/such/folder/x", 25) == []
    assert cli.choices(f"/detach {desk}/", 30) == []  # only /attach names files of this computer


def test_a_path_with_a_space_after_an_at_sign_is_held_together_by_quotes(desk):
    typed = f"read @{desk}/my"
    assert [text for _, _, text, _ in cli.choices(typed, len(typed))] == [f'read @"{desk}/my notes.txt" ']
    typed = f'read @"{desk}/my n'  # still typing inside the quotes
    assert [text for _, _, text, _ in cli.choices(typed, len(typed))] == [f'read @"{desk}/my notes.txt" ']
    typed = f"read @{desk}/pl"  # a name without a space gets no quotes, as before
    assert [text for _, _, text, _ in cli.choices(typed, len(typed))] == [f"read @{desk}/plan.md "]
    text, paths = cli.attachments(f'sum up @"{desk}/my notes.txt" and @{desk}/plan.md')
    assert text == "sum up my notes.txt and plan.md" and paths == [f"{desk}/my notes.txt", f"{desk}/plan.md"]
    # quotes around what is no file, and quotes that are not closed, are left as they were typed
    assert cli.attachments('he said @"no such file" twice') == ('he said @"no such file" twice', [])
    assert cli.attachments(f'read @"{desk}/my notes.txt') == (f'read @"{desk}/my notes.txt', [])


def test_what_is_pasted_is_files_only_when_it_is_whole_paths_of_files_and_nothing_else(desk, monkeypatch):
    monkeypatch.chdir(desk)  # so that the bare name below is a file that is there, and still is not taken for one
    plan, notes = f"{desk}/plan.md", f"{desk}/my notes.txt"
    assert cli.dropped(plan) == [plan] and cli.dropped(f"  {plan}\n") == [plan]
    assert cli.dropped(notes) == [notes]  # the whole of it is one path, space and all
    assert cli.dropped(f"'{notes}'") == [notes] and cli.dropped(f'"{notes}"') == [notes]  # as a file manager quotes it
    assert cli.dropped(notes.replace(" ", "\\ ")) == [notes]  # as a terminal escapes it
    assert cli.dropped("file://" + notes.replace(" ", "%20")) == [notes]  # as a desktop hands it over
    assert cli.dropped(f"{plan} '{notes}'") == [plan, notes]
    # not files: a sentence with a path in it, a name without its folder, a folder, a file that is not there,
    # two paths of which one is missing, a quote that is not closed, nothing
    for text in (f"read {plan} please", "plan.md", str(desk), f"{desk}/missing.md", f"{plan} {desk}/missing.md", f"'{plan}", "", "   "):
        assert cli.dropped(text) == [], text


def test_a_file_is_refused_when_it_is_a_folder_missing_or_too_large(desk, monkeypatch):
    assert cli.load(f"{desk}/plan.md") == ("plan.md", b"the plan\n")
    with pytest.raises(cli.Problem, match="is a folder"):
        cli.load(str(desk / "Numbers"))
    with pytest.raises(cli.Problem, match="No such file"):
        cli.load(f"{desk}/missing.md")
    monkeypatch.setattr(cli, "MAX_FILE", 4)
    with pytest.raises(cli.Problem, match="larger than"):
        cli.load(f"{desk}/plan.md")


# ---------------------------------------------------------------- in the live message box

def test_a_pasted_path_is_attached_and_goes_with_the_next_message(bench, desk):
    seen = {}
    code, out, _, _ = live(bench, pasted(f"{desk}/plan.md"), see(seen, "box", lambda made: made.editor.text), see(seen, "under", under),
                           see(seen, "note", lambda made: made.note), "sum it up\r", "idle", see(seen, "after", names))
    assert code == 0 and seen["box"] == ""  # the path was not typed into the message
    assert "  + plan.md (9 B) with your next message · backspace takes the last off" in seen["under"]
    assert seen["note"].startswith("Attached plan.md")
    assert uploads(bench) == ["plan.md"] and said(bench) == ["sum it up\n\n[Files added to your folder: plan.md]"]
    assert "  + plan.md (9 B)" in out and seen["after"] == []  # said under the message, and not sent a second time


def test_a_pasted_text_that_is_no_file_stays_a_text(bench, desk):
    seen = {}
    code, _, _, _ = live(bench, pasted(f"read {desk}/plan.md please"), see(seen, "box", lambda made: made.editor.text), see(seen, "files", names),
                         "\x15", pasted(f"{desk}/missing.md"), see(seen, "missing", lambda made: made.editor.text), see(seen, "none", names), "\x15")
    assert code == 0 and seen == {"box": f"read {desk}/plan.md please", "files": [], "missing": f"{desk}/missing.md", "none": []}
    assert uploads(bench) == []


def test_a_file_dropped_in_the_middle_of_a_message_is_named_where_it_was_dropped(bench, desk):
    seen = {}
    code, _, _, _ = live(bench, "compare ", pasted(f"'{desk}/my notes.txt'"), see(seen, "box", lambda made: made.editor.text),
                         "with last week\r", "idle")
    assert code == 0 and seen["box"] == "compare my notes.txt "
    assert uploads(bench) == ["my%20notes.txt"]
    assert said(bench) == ["compare my notes.txt with last week\n\n[Files added to your folder: my notes.txt]"]


def test_backspace_on_an_empty_box_takes_the_newest_file_off_and_with_text_in_the_box_it_does_not(bench, desk):
    seen = {}
    code, _, _, _ = live(bench, pasted(f"{desk}/plan.md '{desk}/my notes.txt'"), see(seen, "both", names),
                         "ab\x7f", see(seen, "typing", lambda made: (made.editor.text, names(made))), see(seen, "line", under),
                         "\x7f", see(seen, "emptied", lambda made: (made.editor.text, names(made))),
                         "\x7f", see(seen, "one", names), see(seen, "note", lambda made: made.note),
                         "\x7f\x7f", see(seen, "gone", names))
    assert code == 0 and seen["both"] == ["plan.md", "my notes.txt"]
    assert seen["typing"] == ("a", ["plan.md", "my notes.txt"])  # a letter went, not a file
    assert "with your next message" in seen["line"] and "backspace" not in seen["line"].split("\n")[0]  # not offered while it would not do it
    assert seen["emptied"] == ("", ["plan.md", "my notes.txt"])  # the key that emptied the box took no file with it
    assert seen["one"] == ["plan.md"] and seen["note"] == "my notes.txt does not go with your next message any more"
    assert seen["gone"] == [] and uploads(bench) == []  # and once more with nothing attached is only a backspace


def test_attach_is_finished_from_the_list_and_detach_takes_all_off(bench, desk):
    seen = {}
    code, out, _, _ = live(bench, f"/attach {desk}/", see(seen, "list", labels), "N", see(seen, "narrowed", labels),
                           "\r", see(seen, "inside", lambda made: (made.editor.text, labels(made), names(made))),
                           "\r", see(seen, "attached", lambda made: (made.editor.text, names(made))),
                           f"/attach {desk}/pl\t", see(seen, "tab", lambda made: made.editor.text), "\r", see(seen, "two", names),
                           "/detach\r", see(seen, "none", names), "/detach\r", "/attach\r")
    assert code == 0 and seen["list"] == ["my notes.txt", "Numbers/", "plan.md"] and seen["narrowed"] == ["Numbers/"]
    assert seen["inside"] == (f"/attach {desk}/Numbers/", ["table.csv"], [])  # Enter on a folder goes into it and attaches nothing
    assert seen["attached"] == ("", ["table.csv"])  # Enter on a file attaches it
    assert seen["tab"] == f"/attach {desk}/plan.md" and seen["two"] == ["table.csv", "plan.md"]
    assert "With your next message: table.csv (8 B), plan.md (9 B)." in out
    assert "Taken off: table.csv (8 B), plan.md (9 B)." in out and seen["none"] == []
    assert "No file was attached." in out and "With your next message: no files." in out
    assert uploads(bench) == []  # nothing was sent: no message was


def test_a_file_that_cannot_be_given_is_said_and_nothing_is_attached(bench, desk, monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "MAX_FILE", 8)  # table.csv (8 bytes) fits, plan.md (9 bytes) does not
    code, out, _, _ = live(bench, f"/attach {desk}/missing.md\r", pasted(f"{desk}/plan.md"),
                           see(seen, "pasted", lambda made: (made.editor.text, names(made))),
                           f"read @{desk}/Numbers/table.csv and @{desk}/plan.md\r",
                           see(seen, "kept", lambda made: (made.editor.text, names(made))), "\x15")
    assert code == 0 and "missing.md: No such file or directory." in out and out.count("plan.md is larger than 0 MB.") == 2
    assert seen["pasted"] == ("", [])  # a file too large is said, and its path is not left in the box as a text either
    # The message was not sent, the box has it as it was typed, and the file that did fit is not left attached.
    assert seen["kept"] == (f"read @{desk}/Numbers/table.csv and @{desk}/plan.md", [])
    assert uploads(bench) == [] and said(bench) == []


def test_at_the_plain_prompt_a_file_is_attached_and_taken_off_by_its_commands(bench, desk, monkeypatch):
    typed = iter([f"/attach {desk}/Numbers", f"/attach {desk}/missing.md", f"/attach '{desk}/my notes.txt'", f"/attach {desk}/plan.md", "/detach",
                  "/detach", f"/attach {desk}/plan.md", "read it", "/attach", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code, out, err = bench.run()
    assert code == 0 and err == ""
    assert "Numbers is a folder. Name a file in it." in out and "missing.md: No such file or directory." in out
    assert "With your next message: my notes.txt (7 B), plan.md (9 B)." in out and "Taken off: my notes.txt (7 B), plan.md (9 B)." in out
    assert "No file was attached." in out and "With your next message: no files." in out  # the last /attach: it went with the message
    assert uploads(bench) == ["plan.md"] and said(bench) == ["read it\n\n[Files added to your folder: plan.md]"]


def test_a_file_of_the_same_name_takes_the_earlier_ones_place(bench, desk):
    (desk / "Numbers" / "plan.md").write_text("another plan\n")
    seen = {}
    code, _, _, _ = live(bench, pasted(f"{desk}/plan.md"), f"/attach {desk}/my notes.txt\r", f"/attach {desk}/Numbers/plan.md\r",
                         see(seen, "files", lambda made: list(made.chat.attached)))
    assert code == 0 and seen["files"] == [("my notes.txt", b"a note\n"), ("plan.md", b"another plan\n")]


def test_the_help_says_how_a_file_is_given_and_taken_off(bench):
    look = cli.Look(None, color=False, width=100)
    about = "\n".join(cli.help_lines(look, 1, "attach"))
    assert "/attach <file>" in about and "dragged into the terminal" in about and "Backspace on an empty box" in about and "50 MB" in about
    assert "/detach" in "\n".join(cli.help_lines(look, 1))
    assert ("Backspace", "on an empty box: take the newest attached file off again") in cli.KEYS


# ---------------------------------------------------------------- on the command line

def test_exec_takes_attach_more_than_once_and_file_still_means_the_same(bench, desk):
    code, _, err = bench.run("exec", "--attach", f"{desk}/plan.md", "--file", f"{desk}/my notes.txt", "--attach", f"{desk}/Numbers/table.csv",
                             "read them")
    assert code == 0, err
    assert uploads(bench) == ["plan.md", "my%20notes.txt", "table.csv"]
    assert said(bench) == ["read them\n\n[Files added to your folder: plan.md, my notes.txt, table.csv]"]
    before = len(bench.hub.engine.conversations)
    code, _, err = bench.run("exec", "--attach", f"{desk}/missing.md", "read it")
    # nothing was begun for a file that is not there (0.7.0: 2, not 1: the command names a file that cannot be read)
    assert code == 2 and "missing.md" in err and len(bench.hub.engine.conversations) == before


def test_attach_before_a_conversation_goes_with_its_first_message_only(bench, desk, monkeypatch):
    typed = iter(["and again", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code, out, err = bench.run("--attach", f"{desk}/plan.md", "--attach", f"{desk}/my notes.txt", "-p", "read them")
    assert code == 0, err
    assert "With your next message: plan.md (9 B), my notes.txt (7 B)." in out
    assert uploads(bench) == ["plan.md", "my%20notes.txt"]
    assert said(bench) == ["read them\n\n[Files added to your folder: plan.md, my notes.txt]", "and again"]


def test_attach_of_a_file_that_is_not_there_ends_before_anything_is_begun(bench, desk):
    code, out, err = bench.run("--attach", f"{desk}/missing.md", "-p", "read it")
    assert code == 2 and "missing.md: No such file or directory." in err  # 0.7.0: 2, not 1, as for exec above
    assert bench.hub.engine.conversations == {} and uploads(bench) == [] and "›" not in out


def test_in_the_live_terminal_attach_goes_with_the_prompt_given_on_the_command_line(bench, desk):
    seen = {}
    code, out, _, _ = live(bench, "idle", see(seen, "left", names), argv=("--attach", f"{desk}/plan.md", "-p", "read it"))
    assert code == 0 and "  + plan.md (9 B)" in out and seen["left"] == []
    assert uploads(bench) == ["plan.md"] and said(bench) == ["read it\n\n[Files added to your folder: plan.md]"]


def test_in_the_live_terminal_attach_without_a_prompt_waits_for_the_first_message(bench, desk):
    seen = {}
    code, _, _, _ = live(bench, see(seen, "waiting", names), see(seen, "under", under), "read it\r", "idle",
                         argv=("--attach", f"{desk}/plan.md"))
    assert code == 0 and seen["waiting"] == ["plan.md"] and "+ plan.md (9 B) with your next message" in seen["under"]
    assert uploads(bench) == ["plan.md"]
