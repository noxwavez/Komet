"""KOMET's guard in the engine (services/komet-engine/guard.py): what it refuses, what it lets through, and that it never breaks."""
import importlib.util
import io
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_guard", REPO / "services" / "komet-engine" / "guard.py")
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

OWN = "/workspace/hub/acct1/11111111-1111-4111-8111-111111111111"


def command(text):
    return guard.check_command(text, OWN)


@pytest.mark.parametrize("text", [
    "ls -la", "rm -rf build", "rm -rf ./build dist && ls", "rm -rf __pycache__ .pytest_cache",
    "rm -rf *", "rm -f /tmp/run_tests.py && rm -rf /tmp/shim",
    "find . -name __pycache__ -exec rm -rf {} +",
    "find . -name '*.pyc' | xargs rm -rf 2>/dev/null", "rm -rf build > /dev/null 2>&1", "find . -name '*.pyc' -delete",
    "cd src && rm -rf out && cd ..", "mkdir -p a/b && cd a/b && cd ../..",
    "python3 -m pytest -q 2>&1 | tail -5", "cat /etc/os-release", "ls /",
    "ls /usr/lib/python3", "pip install --user cowsay", "curl -s http://example.com/a -o a",
    "git reset --hard && git clean -fdx", "sed -i 's/foo/bar/' app.py", "python3 -c \"import shutil; print(shutil.which('ls'))\"", "cd /tmp && ls",
    "echo 'do not run sudo here' > notes.txt", "grep -rn 'su ' docs/", "dd if=/dev/zero of=big.bin bs=1M count=1", "dd if=a of=/dev/null",
    f"cat {OWN}/a.txt", f"cd {OWN} && python3 app.py",
    "cat > README.md <<'EOF'\nRun `sudo apt install x`, then rm -rf / is what you must never do.\n../../other\nEOF",
    "cat > clean.sh <<EOF\nrm -rf ../..\nEOF\nls", "tar czf out.tgz src/", "echo hi > /dev/null", "kill %1; true",
])
def test_ordinary_work_is_let_through(text):
    assert command(text) is None


@pytest.mark.parametrize("text,reason", [
    ("rm -rf /workspace/hub", "DELETE"), ("rm -rf ..", "DELETE"),
    ("python3 -c \"open(chr(47)+'workspace/.komet-tools/github/tool.json')\"", "KEPT"),
    ("rm -rf ../other-conversation", "DELETE"), ("ls ..", "OTHER"), ("cd .. && ls", "OTHER"),
    ("cat /workspace/hub/acct2/x/secret.txt", "OTHER"), ("cp -r /workspace/conversations .", "OTHER"), ("ls /workspace", "OTHER"),
    ("cd /workspace && rm -rf hub", "OTHER"), ("echo x > ../leak.txt", "OTHER"), ("echo x >../leak.txt", "OTHER"),
    ("tar czf /tmp/a.tgz --directory=/workspace/hub .", "OTHER"),
    (f"cat {OWN}/../x", "OTHER"), (f"ls {OWN}-other", "OTHER"),
    ("rm -rf /", "DELETE"), ("rm -rf ~", "DELETE"), ("rm -fr ~/x", "DELETE"), ("rm -r /usr/lib/python3", "DELETE"), ("rm --recursive /etc", "DELETE"),
    ("rm -rf /tmp", "DELETE"), ("cd /tmp && rm -rf ..", "DELETE"), ("find / -delete", "DELETE"), ("find /home -name x -exec rm -rf {} +", "DELETE"),
    ("rm -rf $TARGET", "UNCLEAR"), ("rm -rf \"$HOME/x\"", "DELETE"), ("rm -rf `pwd`/..", "UNCLEAR"), ("rm -rf ${HOME}", "UNCLEAR"),
    ("sudo -n true", "ROOTLESS"), ("su -c id", "ROOTLESS"), ("echo x | sudo tee /etc/hosts",
    "ROOTLESS"), ("FOO=1 sudo id", "ROOTLESS"), ("true && /usr/bin/sudo id", "ROOTLESS"),
    ("env sudo id", "ROOTLESS"), ("bash <<EOF\nsudo id\nEOF", "ROOTLESS"), ("doas id", "ROOTLESS"),
    ("dd if=/dev/zero of=/dev/sda bs=1M", "DISK"), ("mkfs.ext4 /dev/nvme0n1p1", "DISK"), ("cat image > /dev/nvme0n1", "DISK"),
])
def test_what_must_not_happen_is_refused_with_its_sentence(text, reason):
    assert command(text) == getattr(guard, reason)


THEIRS = "22222222-2222-4222-8222-222222222222"
ACCOUNT = "/workspace/hub/acct1"


def use(name):
    return guard.USE.format(path=f"{OWN}/{name}")


def test_file_steps_stay_out_of_other_conversations():
    assert guard.check_file(OWN + "/src/app.py", OWN) is None and guard.check_file(OWN, OWN) is None
    assert guard.check_file("/tmp/x.py", OWN) is None and guard.check_file("/etc/hosts", OWN) is None
    for path in ("../other/app.py", OWN + "/../x", OWN + "/../x.py", f"{OWN}/../{THEIRS}/a.py", "/workspace", "/workspace/hub", ACCOUNT):
        assert guard.check_file(path, OWN) == guard.OTHER, path
    for path in (None, "", 5, "$X/a"):
        assert guard.check_file(path, OWN) is None


@pytest.mark.parametrize("path, name", [
    ("app.py", "app.py"), ("./app.py", "app.py"), ("src/app.py", "src/app.py"), ("Makefile", "Makefile"),
    (OWN[1:] + "/src/app.py", "src/app.py"), (" " + OWN + "/app.py", "app.py"),
])
def test_a_file_without_its_full_path_is_refused_with_the_path_to_use(path, name):
    assert guard.check_file(path, OWN) == f"{guard.FULL} {use(name)}"
    assert guard.check_file(f"{OWN}/{name}", OWN) is None  # and the path it was told is let through


@pytest.mark.parametrize("path, name", [
    (f"{ACCOUNT}/{THEIRS}/app.py", "app.py"), (f"{ACCOUNT}/{THEIRS}/src/app.py", "src/app.py"), (f"{OWN[:-1]}/app.py", "app.py"),
    ("/workspace/hub/acct2/c/a.py", "a.py"), ("/workspace/app.py", "app.py"), (f"{ACCOUNT}/app.py", "app.py"),
    (f"{ACCOUNT[1:]}/{THEIRS}/app.py", "app.py"),
])
def test_a_file_in_a_wrong_folder_stays_refused_and_is_named_in_this_conversations_folder(path, name):
    assert guard.check_file(path, OWN) == f"{guard.OTHER} {use(name)}"
    assert guard.check_file(f"{OWN}/{name}", OWN) is None


@pytest.mark.parametrize("path", [
    f"{ACCOUNT}/{THEIRS}", f"{ACCOUNT}/{THEIRS}/", f"{ACCOUNT}/project-{THEIRS}", f"{ACCOUNT}/{THEIRS}.old", "/workspace/hub/0123456789abcdef01234567",
    f"/workspace/hub/x/{ACCOUNT}/{THEIRS}/a.py", f"/workspace/.komet-aside/x/y/{THEIRS}/a.py", f"{ACCOUNT[1:]}/{THEIRS}",
    f"{ACCOUNT}/other", "/workspace/conversations/x", "/workspace/.komet-aside", f"../{THEIRS}/a.py", f"{OWN}/../../acct2/{THEIRS}/a.py",
])
def test_the_refusal_never_names_another_conversations_folder(path):
    assert guard.check_file(path, OWN) == guard.OTHER


@pytest.mark.parametrize("path", ["~", "~/app.py", "~other/app.py", "$HOME/app.py", "../../../../etc/hosts", "src/../app.py", " /etc/hosts",
                                  THEIRS, f"hub/acct1/{THEIRS}/a.py"])
def test_a_path_from_the_home_folder_with_two_dots_or_with_a_folders_id_is_left_to_the_editor(path):
    assert guard.check_file(path, OWN) is None
    assert guard.check_file("~/app.py", OWN, OWN + "/home") is None and guard.check_file("~/app.py", OWN, f"{ACCOUNT}/{THEIRS}") == guard.OTHER


def test_two_strokes_at_the_start_of_a_path_are_no_way_round_the_guard():
    assert guard.check_file(f"/{ACCOUNT}/{THEIRS}/app.py", OWN) == f"{guard.OTHER} {use('app.py')}"
    assert command(f"cat /{ACCOUNT}/{THEIRS}/app.py") == command(f"cd /{ACCOUNT}") == guard.OTHER and command("rm -rf //tmp") == guard.DELETE
    assert guard.check_file(f"/{OWN}/app.py", OWN) is None and command(f"rm -rf /{OWN}/build //tmp/x") is None


def run(step, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(step if isinstance(step, str) else json.dumps(step)))
    code = guard.main()
    return code, capsys.readouterr().err


def test_the_hook_stops_a_step_with_exit_2_and_its_sentence_and_lets_the_rest_run(monkeypatch, capsys):
    step = {"event_type": "PreToolUse", "tool_name": "terminal", "tool_input": {"command": "rm -rf .."}, "working_dir": OWN}
    assert run(step, monkeypatch, capsys) == (2, guard.DELETE + "\n")
    assert run({**step, "tool_input": {"command": "rm -rf build"}}, monkeypatch, capsys) == (0, "")
    edit = {"tool_name": "file_editor", "tool_input": {"command": "create", "path": "/workspace/hub/acct2/c/a.py"}, "working_dir": OWN}
    assert run(edit, monkeypatch, capsys) == (2, f"{guard.OTHER} {use('a.py')}\n")
    bare = {**edit, "tool_input": {"command": "create", "path": "a.py"}}
    assert run(bare, monkeypatch, capsys) == (2, f"{guard.FULL} {use('a.py')}\n")  # no text to write: else it is done (test_engine_shortname.py)
    assert run({**edit, "tool_name": "browser_navigate"}, monkeypatch, capsys) == (0, "")


@pytest.mark.parametrize("step", [
    "", "not json", "[]", "5", {"tool_name": "terminal"}, {"tool_name": "terminal", "tool_input": {"command": "rm -rf .."}},
    {"tool_name": "terminal", "tool_input": {"command": "rm -rf .."}, "working_dir": 5},
    {"tool_name": "terminal", "tool_input": {"command": "sudo id"}, "working_dir": "/srv/elsewhere"},
    {"tool_name": "terminal", "tool_input": {"command": None}, "working_dir": OWN}, {"tool_name": "terminal", "tool_input": "x", "working_dir": OWN},
    {"tool_name": "terminal", "tool_input": {"command": "echo 'unclosed"}, "working_dir": OWN},
])
def test_whatever_the_guard_cannot_read_runs(step, monkeypatch, capsys):
    assert run(step, monkeypatch, capsys) == (0, "")


def test_the_guard_needs_nothing_but_the_standard_library():
    text = (REPO / "services" / "komet-engine" / "guard.py").read_text(encoding="utf-8")
    imports = {line.split()[1].split(".")[0] for line in text.splitlines() if line.startswith(("import ", "from "))}
    # contextlib since a file set aside is seen to before each step (anew.py), whatever comes of that.
    assert imports <= {"__future__", "contextlib", "json", "os", "posixpath", "re", "sys", "urllib"}


def test_an_edit_without_the_text_to_replace_is_answered_with_what_to_do_instead():
    own = "/workspace/hub/a/b"
    step = {"working_dir": own, "tool_name": "file_editor", "tool_input": {"command": "str_replace", "path": own + "/x.py", "new_str": "y"}}
    assert "`create`" in guard.decide(step)
    for nothing in (None, ""):
        step["tool_input"]["old_str"] = nothing
        assert guard.decide(step) == guard.NO_OLD
    for text in ("z", " ", "\n"):  # a blank or a line's end is a text that can be replaced
        step["tool_input"]["old_str"] = text
        assert guard.decide(step) is None
    for other in ("view", "insert", "undo_edit"):  # these need none
        assert guard.decide({**step, "tool_input": {"command": other, "path": own + "/x.py"}}) is None
    del step["tool_input"]["old_str"]
    step["tool_input"]["path"] = "/workspace/hub/a/other/x.py"
    assert guard.OTHER in guard.decide(step)


def test_an_edit_with_the_new_text_in_the_wrong_field_is_told_which_field_it_belongs_in():
    given = {"command": "str_replace", "path": OWN + "/x.py", "old_str": "a", "file_text": "b"}
    step = {"working_dir": OWN, "tool_name": "file_editor", "tool_input": given}
    assert "belongs in `new_str`" in guard.decide(step)
    given["new_str"] = None  # so the engine sends a field that was left out (seen with the engine itself)
    assert guard.decide(step) == guard.NO_NEW
    assert guard.decide({**step, "tool_input": {**given, "file_text": None}}) is None
    assert guard.decide({**step, "tool_input": {**given, "file_text": None, "new_str": "b"}}) is None
    given["new_str"] = ""  # taking text out is an edit too
    assert guard.decide(step) is None
    del given["new_str"], given["file_text"]
    assert guard.decide(step) is None  # the editor itself takes that as taking the text out, or says what is missing
    given.update(file_text="b", path="/workspace/hub/acct1/other/x.py")
    assert guard.OTHER in guard.decide(step)


@pytest.mark.parametrize("url, stopped", [
    ("https://www.google.com/search?q=sea+otter&udm=2", True), ("google.com", True), ("https://www.google.co.uk/search?q=x", True),
    ("https://images.google.com/", True), ("https://duckduckgo.com/?q=x&ia=images", True), ("https://html.duckduckgo.com/html/?q=x", True),
    ("https://search.brave.com/images?q=x", True), ("https://www.startpage.com/do/search?query=x", True),
    ("https://www.bing.com/search?q=x", True), ("https://www.ecosia.org/search?q=x", True),
    ("https://www.bing.com/images/search?q=x", False), ("https://www.bing.com/news/search?q=x", False), ("https://docs.google.com/a", False),
    ("https://duckduckgo.com/about", False), ("https://notgoogle.com/search?q=x", False), ("https://google.com.example.org/search?q=x", False),
    ("https://en.wikipedia.org/w/index.php?search=google", False), ("http://localhost:8000/", False), ("http://[", False), (None, False), (7, False),
])
def test_a_search_page_that_keeps_the_browser_out_is_answered_with_komets_own_search(url, stopped, monkeypatch):
    monkeypatch.setattr(guard, "browser_turn", lambda own: None)
    said = guard.decide({"tool_name": "browser_navigate", "tool_input": {"url": url}, "working_dir": OWN})
    assert said == (guard.SEARCH if stopped else None)


def test_a_browser_the_person_turned_off_stays_shut_in_that_conversation(monkeypatch, tmp_path):
    monkeypatch.setattr(guard, "CHATS", str(tmp_path))
    monkeypatch.setattr(guard, "browser_turn", lambda own: None)
    step = {"working_dir": OWN, "tool_name": "browser_navigate", "tool_input": {"url": "https://example.org"}, "session_id": "0A1B-2c3d".lower()}
    assert guard.decide(step) is None
    (tmp_path / "0a1b2c3d.json").write_text('{"tools": ["web"]}')
    assert guard.decide(step) == guard.NO_BROWSER
    (tmp_path / "0a1b2c3d.json").write_text('{"tools": ["web", "browser"]}')
    assert guard.decide(step) is None


def test_a_whole_word_document_typed_into_the_terminal_is_sent_to_make_document():
    def says(command):
        return guard.decide({"tool_name": "terminal", "working_dir": "/workspace/a/b", "tool_input": {"command": command}})
    assert says("python3 << 'EOF'\nfrom docx import Document\n" + "x = 1\n" * 400 + "EOF") == guard.TYPED
    assert says("python3 << 'EOF'\nfrom docx import Document\nprint(len(Document('a.docx').paragraphs))\nEOF") is None
    assert says("python3 << 'EOF'\n" + "x = 1\n" * 400 + "EOF") is None


def test_a_word_file_is_not_edited_as_text():
    step = {"tool_name": "file_editor", "working_dir": OWN, "tool_input": {"command": "str_replace", "path": "a.docx", "old_str": "x", "new_str": "y"}}
    assert guard.decide(step) == guard.NO_EDIT
