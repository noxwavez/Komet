"""The live conversation of the komet command (cli/komet.py): keys, the message box, what is drawn, and a turn
followed from a second thread, against the hub's own gateway with the engine stood in for. No terminal is needed:
the keys come from a list."""
import io
import threading
import time

import pytest
from test_komet_cli import Bench, cli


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


class Keys:
    """A terminal whose keys are written down beforehand. A step is what is typed, `idle` (wait until KOMET is done),
    `sent` (wait until the message was taken) or a function that looks at the live conversation. `idle` also waits
    for a list that is being asked of the hub."""

    def __init__(self, *steps, columns=100):
        self.steps, self.live, self.columns, self.entered, self.left = list(steps), None, columns, 0, 0
        self.asked = 0  # how often keys were asked for since the last step: a test that would wait for ever fails instead

    def __enter__(self):
        self.entered += 1
        return self

    def __exit__(self, *problem):
        self.left += 1

    def size(self):
        return self.columns, 30

    def keys(self, timeout):
        time.sleep(0.002)
        live = self.live
        self.asked += 1
        assert self.asked < 5000, f"still waiting at {self.steps[:1] or 'the end'} with {live.editor.text!r} in the box"
        if not self.steps:
            return [("key", "ctrl-d")]  # leaves when the box is empty
        step = self.steps[0]
        if step == "idle":
            if live.working or live.asking or live.waiting or live.fetching or not live.inbox.empty():
                return []
        elif step == "sent":
            if not live.chat.conversation:
                return []
        self.steps.pop(0)
        self.asked = 0
        if callable(step):
            step(live)
            return []
        return [] if step in ("idle", "sent") else cli.keys_of(step, final=True)[0]


def live(bench, *steps, argv=(), transport=None, columns=100, color=False):
    out = io.StringIO()
    args = cli.parser().parse_args(list(argv))
    args.verbose = 1 if args.verbose is None else args.verbose
    session = cli.Session(args, stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), transport=transport or bench.transport, env=bench.env)
    session.look = cli.Look(out, color=color, width=columns)
    session.look.live = True
    source = Keys(*steps, columns=columns)
    made = cli.Live(session, cli.Chat(session), source)
    source.live = made
    code = made.run(session.hub.call("GET", "/me"))
    return code, cli.ANSI.sub("", out.getvalue()), made, source


def posts(bench, ending=""):
    return [url for method, url, _, _ in bench.sent if method == "POST" and "/conversations" in url and url.endswith(ending)]


# ---------------------------------------------------------------- keys

def test_keys_are_told_apart_from_text_and_from_what_is_pasted():
    found, rest = cli.keys_of("hi\x1b[A\x1b[1;5D\x1bOF\x1b[3~\x1b[Z\x7f\r\n\t\x01\x05\x17\x15\x0b")
    assert rest == "" and found == [("text", "hi")] + [("key", name) for name in (
        "up", "word-left", "end", "delete", "shift-tab", "backspace", "enter", "newline", "tab", "home", "end", "word-backspace", "kill-back",
        "kill")]
    # what is pasted is one piece of text: a line end in it is a new line, never Enter
    assert cli.keys_of("\x1b[200~one\r\ntwo\rthree\x1b[201~x") == ([("paste", "one\ntwo\nthree"), ("text", "x")], "")
    assert cli.keys_of("\x1b\r\x1bb\x1bf\x1b\x7f\x1b[13;2u") == ([("key", name) for name in (
        "newline", "word-left", "word-right", "word-backspace", "newline")], "")
    assert cli.keys_of("a\x00\x1b[99x\x1b[9~b") == ([("text", "a"), ("text", "b")], "")  # what it does not know is dropped


def test_a_sequence_that_has_not_ended_waits_and_a_lone_escape_is_the_esc_key():
    assert cli.keys_of("ab\x1b") == ([("text", "ab")], "\x1b")
    assert cli.keys_of("\x1b[1;") == ([], "\x1b[1;")
    assert cli.keys_of("\x1b", final=True) == ([("key", "esc")], "")
    assert cli.keys_of("\x1b\x1b[A") == ([("key", "esc"), ("key", "up")], "")
    # a paste whose end has not come is never cut short, whatever the wait: its line ends would become Enter
    assert cli.keys_of("x\x1b[200~rm -rf\rnow", final=True) == ([("text", "x")], "\x1b[200~rm -rf\rnow")
    assert cli.keys_of("\x1b[20") == ([], "\x1b[20")


# ---------------------------------------------------------------- the message box

def test_the_editor_moves_deletes_and_walks_through_what_was_sent():
    box = cli.Editor()
    box.insert("one two three")
    for name in ("word-left", "word-left", "word-backspace"):
        assert box.key(name)
    assert (box.text, box.cursor) == ("two three", 0)
    box.key("end")
    box.key("newline")
    box.insert("second line")
    box.key("up")
    assert box.cursor == 9  # the end of the shorter first line
    box.key("home")
    box.key("kill")
    assert box.text == "\nsecond line"
    box.key("kill")
    assert box.text == "second line"
    assert box.take() == "second line" and box.text == ""
    box.insert("another")
    assert box.take() == "another"
    box.insert("draft")
    box.key("up")
    assert box.text == "another"
    box.key("up")
    box.key("up")
    assert box.text == "second line"
    box.key("down")
    box.key("down")
    assert box.text == "draft" and not box.key("page-up")


def test_the_editor_lays_its_text_out_in_rows_and_says_where_the_cursor_is():
    box = cli.Editor()
    assert box.layout(10) == ([""], 0, 0)
    box.insert("abcdefghij")
    assert box.layout(10) == (["abcdefghij", ""], 1, 0)  # a full row: the cursor is on the next one
    box.insert("kl\nmn")
    assert box.layout(10) == (["abcdefghij", "kl", "mn"], 2, 2)
    box.cursor = 3
    assert box.layout(10)[1:] == (0, 3)
    box.put("日本語")
    assert box.layout(5) == (["日本", "語"], 1, 2)  # wide characters take two columns


def test_what_is_typed_can_be_finished_a_command_or_a_file(tmp_path):
    # /sessions is another name of /resume now and has no row of its own: both open the same list of conversations.
    # /find stands beside it since a search also looks in what was said.
    # /fork stands with the other ways to a conversation.
    assert [label for label, *_ in cli.choices("/", 1)][:5] == ["/new", "/resume", "/fork", "/find", "/status"]
    found = [(label, text, ready) for label, _, text, ready in cli.choices("/re", 3)]
    # Enter on /resume no longer continues the last conversation unasked: it opens the list to choose from.
    assert found == [("/resume", "/resume ", False), ("/remember", "/remember ", False)]
    assert [label for label, *_ in cli.choices("/sess", 5)] == ["/resume"] and [label for label, *_ in cli.choices("/ex", 3)] == ["/export"]
    assert cli.choices("/status now", 11) == [] and cli.choices("hello /st", 9) == [] and cli.choices("/zzz", 4) == []
    assert cli.choices("//re", 4) == []  # two slashes begin a message, not a command
    # The list and the help name the same commands. The help is made from the list now, where it was a text of its own.
    written = "\n".join(cli.help_lines(cli.Look(io.StringIO(), color=False, width=100), 1))
    assert all("/" + name in written for name, *_ in cli.SLASH)
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "Numbers").mkdir()
    (tmp_path / ".hidden").write_text("x")
    typed = f"read @{tmp_path}/n"
    assert [(label, what, text) for label, what, text, _ in cli.choices(typed, len(typed))] == [
        ("notes.txt", "file", f"read @{tmp_path}/notes.txt "), ("Numbers/", "folder", f"read @{tmp_path}/Numbers/")]
    assert [label for label, *_ in cli.choices(f"@{tmp_path}/.", len(str(tmp_path)) + 3)] == [".hidden"]
    assert cli.choices("@/no/such/folder/x", 18) == [] and cli.choices("mail me@", 7) == []


def test_files_named_with_an_at_sign_go_with_the_message_and_other_at_signs_stay(tmp_path):
    (tmp_path / "plan.md").write_text("x")
    text, paths = cli.attachments(f"sum up @{tmp_path}/plan.md for @alice and @{tmp_path}/missing.md")
    assert text == f"sum up plan.md for @alice and @{tmp_path}/missing.md" and paths == [f"{tmp_path}/plan.md"]


# ---------------------------------------------------------------- how an answer looks

def test_a_table_is_drawn_and_long_lines_are_wrapped_to_the_terminal():
    look = cli.Look(io.StringIO(), color=False, width=60)
    answer = ("| Size | Speed |\n|---|---:|\n| 32K | 42 |\n| 128K | a much longer cell that has to be broken to fit |\n\n"
              "- a point that is long enough to be broken at the edge of a narrow terminal window\n"
              "1. first with **bold** and `code` and a [page](https://example.org/a)\n> quoted\n\n- [x] done\n- [ ] open")
    lines = cli.markdown(answer, look, 40)
    assert all(cli.width_of(line) <= 40 for line in lines), lines
    assert lines[0].startswith("┌") and lines[2].startswith("├") and "│ 32K " in lines[3] and lines[3].rstrip("│ ").endswith("42")
    assert "• a point that is long enough to be" in lines and lines[lines.index("• a point that is long enough to be") + 1].startswith("  broken")
    assert any(line.startswith("1. first with bold and code and a page") for line in lines) and "▌ quoted" in lines
    assert "☑ done" in lines and "☐ open" in lines
    # without a width (a pipe, a file) no line is broken
    plain = cli.markdown("- a point that is long enough to be broken at the edge of a narrow terminal window", look)
    assert plain == ["• a point that is long enough to be broken at the edge of a narrow terminal window"]


def test_a_painted_line_is_measured_and_cut_without_its_colors():
    look = cli.Look(io.StringIO(), color=True, width=80)
    line = look.accent("abcdef") + look.dim("ghijkl")
    assert cli.width_of(line) == 12 and cli.width_of("日本") == 4
    short = cli.cut(line, 8)
    assert cli.width_of(short) == 8 and cli.ANSI.sub("", short) == "abcdefg…" and short.endswith("\x1b[0m")
    assert cli.cut(line, 12) == line


# ---------------------------------------------------------------- the live conversation

def test_a_turn_is_shown_above_the_box_and_the_message_is_sent_once(bench):
    code, out, made, source = live(bench, "count the files\r", "idle")
    assert code == 0 and (source.entered, source.left) == (1, 1)  # the terminal was given back as it was
    assert "› count the files" in out and "Done: three files." in out and "● Ran      ls /work" in out and "─ done ·" in out
    # `komet --resume` alone opens the list of conversations now, so the closing line names the one that was left.
    assert "Ask KOMET anything" in out and "Reply to KOMET" in out and "komet --resume last continues this conversation." in out
    assert len(posts(bench)) == 1 and bench.state()["last"] == made.chat.conversation
    assert "owner@example.org" not in out  # the name is not shown


def test_a_long_message_is_shown_wrapped_and_no_two_empty_lines_follow_each_other(bench):
    long = "please " + "count every single one of the files " * 5 + "now"
    code, out, _, _ = live(bench, long + "\r", "idle", "again\r", "idle", columns=60)
    lines = out.replace("\r", "").split("\n")
    start = next(number for number, line in enumerate(lines) if "› please count" in line)
    lines[start] = lines[start][lines[start].index("› please count"):]  # what was drawn before it on that row was erased
    assert code == 0 and all(len(line) <= 59 for line in lines[start:start + 4]) and lines[start + 1].startswith("  ")
    assert " ".join(line.strip() for line in lines[start:start + 4]).startswith("› " + long)
    written = [line for line in lines if "╭" not in line and "│" not in line and "╰" not in line]  # without the box drawn again and again
    assert not any(not first.strip() and not second.strip() for first, second in zip(written, written[1:], strict=False))


def test_a_message_typed_while_komet_works_waits_and_is_sent_after_the_turn(bench):
    code, out, made, _ = live(bench, "first question\r", "second question\r", "idle")
    sent = posts(bench)
    assert code == 0 and len(sent) == 2 and sent[1].endswith(f"/conversations/{made.chat.conversation}/messages")
    assert out.index("› first question") < out.index("─ done ·") < out.index("› second question")
    assert out.count("─ done ·") == 2


def test_the_hub_is_told_that_a_message_waits_so_that_it_goes_before_a_second_look(bench):
    bench.work = False  # the first turn goes on until the second message has been waiting for a moment
    told = []

    def later(made):
        until = time.monotonic() + 5
        while not told and time.monotonic() < until:
            told.extend(url for _, url, _, _ in bench.sent if url.endswith("&waiting=1"))
            time.sleep(0.01)
        bench.work = True
        bench.hub.engine.agent_works(made.chat.conversation)

    code, _, _, _ = live(bench, "first question\r", "sent", lambda _: told.extend(url for _, url, _, _ in bench.sent if "waiting" in url),
                         "second question\r", later, "idle")
    assert code == 0 and told and not any("waiting" in url for _, url, _, _ in bench.sent[:3]), "said only while one waits"


def test_esc_asks_komet_to_stop_once_and_the_box_is_free_again(bench):
    bench.work = False  # the agent keeps working until it is stopped
    code, out, made, _ = live(bench, "a long task\r", "sent", "\x1b", "\x1b", "idle")
    assert code == 0 and len(posts(bench, "/stop")) == 1 and "Asked KOMET to stop." in out and "─ stopped ·" in out
    assert not made.working and not made.chat.busy


def test_a_message_whose_outcome_is_unknown_is_not_sent_again_and_what_waited_goes_back_into_the_box(bench):
    calls, typed = [], threading.Event()

    def dead(method, url, headers, body, timeout):
        if method == "POST" and url.endswith("/conversations"):
            calls.append(url)
            typed.wait(5)  # the hub is slow: meanwhile the person types the next message
            raise TimeoutError("slow")
        return bench.transport(method, url, headers, body, timeout)
    seen = {}
    code, out, made, _ = live(bench, "do it once\r", "and then this\r", lambda made: typed.set(), "idle",
                              lambda made: seen.update(box=made.editor.text), "\x03", transport=dead)
    assert code == 0 and len(calls) == 1 and "not sent again" in out.replace("\r\n", " ")
    assert seen["box"] == "and then this" and "was not sent; it is back in the box" in out and not posts(bench)


def test_commands_are_chosen_from_the_list_and_ask_the_hub_from_a_thread_of_their_own(bench):
    seen = {}
    code, out, made, _ = live(bench, "/st", lambda made: seen.update(menu=[label for label, *_ in made.menu]), "\r", "idle",
                              "/verb\t", lambda made: seen.update(box=made.editor.text), "3\r", "/quit\r")
    assert code == 0 and seen == {"menu": ["/status", "/stop"], "box": "/verbose "}
    assert "› /status" in out and "Agent engine   ready" in out and "Verbosity 3." in out
    assert "komet --resume" not in out  # no conversation was begun


def test_what_is_drawn_fits_the_terminal_and_the_cursor_is_in_the_box(bench):
    seen = {}

    def look_at(made):
        made.waiting.append(("x" * 300, []))
        made.chat.attached.append(("plan.md", b""))
        made.editor.put("abc")
        seen["idle"] = made.region()
        made.working, made.started = True, made.clock()
        seen["working"] = made.region()
        made.working, made.waiting, made.chat.attached = False, [], []
        made.editor.put("")
    code, _, _, _ = live(bench, look_at, columns=50, color=True)
    lines, row, column = seen["idle"]
    assert code == 0 and all(cli.width_of(line) <= 49 for line in lines + seen["working"][0])
    plain = [cli.ANSI.sub("", line) for line in lines]
    # The attached file is shown with its size now, so that a person sees which file it is and that it was read.
    assert plain[0].startswith("  ↳ next: xxx") and plain[1] == "  + plan.md (0 B) with your next message"
    assert plain[2].startswith("╭") and plain[3].startswith("│ › abc") and plain[4].startswith("╰") and (row, column) == (3, 7)
    assert "esc to stop" in cli.ANSI.sub("", seen["working"][0][0])


def test_the_plain_prompt_stays_when_it_is_not_a_terminal_or_plain_is_asked(bench, monkeypatch):
    typed = iter(["/help", "count the files", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    code, out, _ = bench.run("--plain")
    assert code == 0 and "/copy" in out and "Done: three files." in out and "╭" not in out
    args = cli.parser().parse_args(["--plain"])
    session = cli.Session(args, stdin=io.StringIO(), stdout=io.StringIO(), stderr=io.StringIO(), transport=bench.transport, env=bench.env)
    session.look.live = True
    assert cli.live_terminal(session) is False


# ---------------------------------------------------------------- the words as they are written


class Early:
    """A hub that has words to show before the step is there: the first `calls` questions are answered with a piece each,
    then the agent does its work. `status` other than 200 stands for a hub that is older than the command."""

    def __init__(self, bench, pieces, status=200):
        self.bench, self.pieces, self.status, self.asked = bench, list(pieces), status, 0
        bench.work = False

    def __call__(self, method, url, headers, body, timeout):
        if method == "GET" and url.endswith("/writing"):
            self.asked += 1
            code, raw = self.bench.transport(method, url, headers, body, timeout)
            assert code == 200 and raw == b'{"writing":null}'  # the route is there, and this hub does not listen
            if self.status != 200:
                self._work()
                return self.status, b'{"error":"Not found."}'
            if self.pieces:
                return 200, cli.json.dumps({"writing": self.pieces.pop(0)}).encode()
            self._work()
            return 200, raw
        return self.bench.transport(method, url, headers, body, timeout)

    def _work(self):
        engine = self.bench.hub.engine
        for conversation in engine.conversations:
            if engine.conversations[conversation]["status"] == "running":
                engine.agent_works(conversation)


def test_the_words_of_an_answer_are_shown_under_the_conversation_while_they_are_written(bench):
    drafts = []
    early = Early(bench, [{"text": "", "thinking": "I should list the folder first."}, {"text": "Done: thr\x1b[2Jee", "thinking": "x"}])
    look = lambda made: drafts.append(made.draft)  # noqa: E731
    code, out, made, source = live(bench, "count the files\r", "sent", *[look] * 400, "idle", transport=early)
    assert code == 0 and made.draft is None and early.asked >= 3
    assert ("I should list the folder first.", True) in drafts and ("Done: three", False) in drafts  # control sequences are taken out
    assert "  I should list the folder first." in out and "  Done: three\r\n" in out and "Writing…" in out
    assert out.count("Done: three files.") == 1 and len(posts(bench)) == 1  # the real answer, once, above the box


def test_a_long_piece_shows_only_its_last_lines(bench):
    seen = []
    text = "\n".join(f"line {n}" for n in range(40))
    early = Early(bench, [{"text": text, "thinking": ""}] * 3)
    look = lambda made: seen.append(made.region()[0]) if made.draft else None  # noqa: E731
    code, out, made, source = live(bench, "count the files\r", "sent", *[look] * 400, "idle", transport=early)
    assert code == 0 and seen
    shown = [line.strip() for line in seen[-1] if line.strip().startswith("line ")]
    assert shown == [f"line {n}" for n in range(40 - cli.Live.DRAFT, 40)]


def test_a_hub_without_the_words_is_asked_once_and_the_answer_arrives_whole(bench):
    early = Early(bench, [], status=404)
    code, out, made, source = live(bench, "count the files\r", "idle", transport=early)
    assert code == 0 and early.asked == 1 and out.count("Done: three files.") == 1 and "Writing…" not in out


def test_the_plain_conversation_shows_the_end_of_what_is_written_on_its_status_line(bench):
    out = io.StringIO()
    args = cli.parser().parse_args([])
    early = Early(bench, [{"text": "Done: three files, and the last of them is the longest one by far.", "thinking": ""}] * 2)
    session = cli.Session(args, stdin=io.StringIO(), stdout=out, stderr=io.StringIO(), transport=early, env=bench.env)
    session.look = cli.Look(out, color=False, width=60)
    session.look.live = True
    conversation = cli.send(session.hub, None, "count the files")
    result = cli.follow(session.hub, conversation, session.look, verbose=1, sleep=lambda seconds: None)
    text = out.getvalue()
    assert result["answer"] == "Done: three files." and "Writing… " in text and "…" in text and "longest one by far." in text
    assert all(len(cli.ANSI.sub("", line)) <= 60 for part in text.split("\n") for line in part.split("\r"))
    quiet = io.StringIO()  # not a terminal: nothing is asked, nothing is drawn over itself
    session.look = cli.Look(quiet, color=False, width=60)
    before = early.asked
    early.pieces = [{"text": "never shown", "thinking": ""}]
    conversation = cli.send(session.hub, None, "count the files again")
    early._work()
    cli.follow(session.hub, conversation, session.look, verbose=1, sleep=lambda seconds: None)
    assert early.asked == before and "never shown" not in quiet.getvalue()
