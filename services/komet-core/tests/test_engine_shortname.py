"""The file editor's steps with a file's short name are done, not refused (services/komet-engine/shortname.py)."""
import io
import json
import os
import stat
import sys

import pytest
from test_engine_anew import ME, Work, load

from komet.hub.second import Work as Seen
from komet.hub.view import DONE, view


class Short(Work):
    def step(self, name, command="create", **given):
        """The step as the engine does it: the guard, then what the engine writes into its record. What the agent is told."""
        call = f"s{self.count}"
        given = {"command": command, "path": name, **given}
        step = {"tool_name": "file_editor", "tool_input": given, "working_dir": self.own, "session_id": ME}
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(step)))
        self.monkeypatch.setattr(sys, "argv", ["guard.py"])
        code, said = self.guard.main(), self.capsys.readouterr().err.strip()
        self.record({"kind": "ActionEvent", "tool_name": "file_editor", "tool_call_id": call, "action": given})
        if code:
            self.record({"kind": "UserRejectObservation", "tool_name": "file_editor", "tool_call_id": call, "rejection_reason": said})
        return said

    def text(self, name):
        with open(self.path(name), encoding="utf-8", newline="") as file:
            return file.read()


@pytest.fixture
def work(tmp_path, monkeypatch, capsys):
    made = Short(tmp_path, monkeypatch, capsys)
    load("shortname", monkeypatch)
    return made


def test_the_sentence_is_the_same_for_the_page_and_the_agent(work):
    assert work.anew.DONE == DONE
    shown = view({"id": "1", "kind": "UserRejectObservation", "source": "environment", "rejection_reason": work.step("a.md", file_text="x\n")})[0]
    assert shown["failed"] is False and shown["text"] == "a.md is written, 1 line. It is in the current folder."


def test_a_file_is_written_read_and_changed_by_its_name_alone(work):
    assert work.step("essay.md", file_text="one\ntwo\n").startswith(DONE) and work.text("essay.md") == "one\ntwo\n"
    assert "1\tone\n     2\ttwo" in work.step("essay.md", "view") and "\tone" not in work.step("essay.md", "view", view_range=[2, -1])
    assert work.step("essay.md", "str_replace", old_str="two", new_str="three").startswith(DONE)
    assert work.step("essay.md", "insert", insert_line=0, new_str="zero").startswith(DONE)
    assert work.text("essay.md") == "zero\none\nthree\n"
    assert work.step("./parts/a.md", file_text="x").startswith(DONE) and work.text("parts/a.md") == "x"
    os.chmod(work.path("essay.md"), 0o755)
    assert work.step("essay.md", file_text="anew").startswith(DONE) and work.text("essay.md") == "anew"  # its own, as it left it
    assert stat.S_IMODE(os.stat(work.path("essay.md")).st_mode) == 0o755
    assert not [name for name in os.listdir(work.own) if name.startswith(".komet-")]


def test_a_file_begun_by_its_short_name_can_be_written_anew_by_its_full_one(work):
    work.step("a.py", file_text="1\n")
    work.step("a.py", "str_replace", old_str="1", new_str="2")
    code, why, _ = work.ask("a.py", "3\n")
    assert (code, why) == (0, "") and not os.path.exists(work.path("a.py"))  # set aside for the engine's own `create`


def test_an_edit_that_does_not_fit_changes_nothing(work):
    work.step("a.py", file_text="x\nx\n")
    assert "2 times" in work.step("a.py", "str_replace", old_str="x", new_str="y")
    assert "is not in a.py" in work.step("a.py", "str_replace", old_str="z", new_str="y")
    assert "from 0 to 2" in work.step("a.py", "insert", insert_line=9, new_str="y")
    assert work.step("a.py", "str_replace", new_str="y") == work.guard.NO_OLD
    assert work.step("a.py", "str_replace", old_str="x", file_text="y") == work.guard.NO_NEW
    assert work.step("a.py", "undo_edit").startswith(work.guard.FULL) and work.step("none.py", "view").startswith(work.guard.FULL)
    assert work.text("a.py") == "x\nx\n"


def test_what_the_conversation_did_not_make_is_never_replaced(work):
    with open(work.path("letter.txt"), "w", encoding="utf-8") as file:
        file.write("mine")
    work.step("a.md", file_text="one")
    assert "did not make" in work.step("letter.txt", file_text="other")
    with open(work.path("a.md"), "w", encoding="utf-8") as file:
        file.write("the person's")
    assert "was changed since" in work.step("a.md", file_text="two") and work.text("a.md") == "the person's"
    assert work.text("letter.txt") == "mine"


def test_it_never_leaves_the_folder(work):
    outside = f"{work.root}/hub/acct/other"
    os.makedirs(outside)
    os.symlink(outside, work.path("way"))
    os.symlink(f"{outside}/b.md", work.path("b.md"))
    for name in ("../other/a.md", "way/a.md", "b.md", "~/a.md", "$HOME/a.md"):
        assert not work.step(name, file_text="x").startswith(DONE), name
    assert os.listdir(outside) == []


def test_an_empty_folder_with_the_files_name_makes_way_and_no_other(work):
    for name in ("essay.md", "full.md", "notes", "kept.md/inside"):
        os.makedirs(work.path(name))
    assert work.step("essay.md", file_text="x").startswith(DONE) and work.text("essay.md") == "x"
    assert work.ask("full.md", "x")[0] == 0 and not os.path.exists(work.path("full.md"))
    assert not work.step("notes", file_text="x").startswith(DONE) and not work.step("kept.md", file_text="x").startswith(DONE)
    assert os.path.isdir(work.path("notes")) and os.path.isdir(work.path("kept.md/inside"))


def test_a_file_an_earlier_step_of_the_same_answer_needs_waits(work):
    work.step("a.py", file_text="1")
    work.asked("a.py", call="open", command="str_replace")
    assert "still needed" in work.step("a.py", file_text="2") and "still needed" in work.step("a.py", "str_replace", old_str="1", new_str="2")
    assert work.text("a.py") == "1"


def test_a_program_written_by_its_short_name_counts_as_made():
    for answer, made in ((DONE + " sum.py is written.", True), ("The file editor needs the full path.", False)):
        seen = Seen("/workspace/hub/a/b")
        seen.saw({"kind": "ActionEvent", "id": "1", "tool_name": "file_editor",
                  "action": {"command": "create", "path": "sum.py", "file_text": "print(1)"}})
        seen.saw({"kind": "UserRejectObservation", "action_id": "1", "rejection_reason": answer})
        assert (seen.made, seen.program) == (made, made)
