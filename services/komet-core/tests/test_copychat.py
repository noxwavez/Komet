"""The engine's program that lays a copied conversation down with a folder of its own (services/komet-engine/copychat.py)."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "komet-engine" / "copychat.py"
T, N = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def place(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("copychat", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    root = tmp_path.resolve()
    monkeypatch.setattr(module, "CONVERSATIONS", str(root / "conversations"))
    monkeypatch.setattr(module, "FOLDER", module.re.compile(module.re.escape(str(root)) + r"/[^\x00-\x1f\"'\\$`]{1,400}"))
    module.old, module.new, module.root = root / "hub" / "a" / "old", root / "hub" / "a" / "new", root
    module.old.mkdir(parents=True)
    history = root / "conversations" / T.replace("-", "")
    (history / "events").mkdir(parents=True)
    (history / "base_state.json").write_text(json.dumps({"id": T, "workspace": {"working_dir": str(module.old)}}))
    (history / "events" / "event-00000-x.json").write_text(json.dumps({"id": "x", "text": f"You work in {module.old}. Beside it is {module.old}er."}))
    return module


def lay(place, *files):
    return place.main(["copychat.py", T, N, str(place.old), str(place.new), *(str(each) for each in files)])


def test_the_copy_names_its_own_folder_everywhere_and_the_original_is_untouched(place, capsys):
    (place.old / "run.sh").write_text(f"cd {place.old}\n")
    (place.old / "run.sh").chmod(0o755)
    (place.old / "sub").mkdir()
    (place.old / "sub" / "picture.bin").write_bytes(b"\0\1" + str(place.old).encode())
    assert lay(place, place.new) == 0
    assert json.loads(capsys.readouterr().out) == {"files": str(place.new), "copied": 2, "left": 0}
    history = place.root / "conversations" / N.replace("-", "")
    state, event = json.loads((history / "base_state.json").read_text()), json.loads((history / "events" / "event-00000-x.json").read_text())
    assert state == {"id": N, "workspace": {"working_dir": str(place.new)}}
    assert event["text"] == f"You work in {place.new}. Beside it is {place.old}er."  # another folder's longer name stays
    assert (place.new / "run.sh").read_text() == f"cd {place.new}\n" and os.access(place.new / "run.sh", os.X_OK)
    assert (place.old / "run.sh").read_text() == f"cd {place.old}\n"
    (place.new / "run.sh").write_text("changed")
    assert (place.old / "run.sh").read_text() != "changed"


def test_no_link_is_followed_and_one_into_the_old_folder_leads_into_the_new(place):
    secret = place.root / "secret.txt"
    secret.write_text("not the conversation's")
    (place.old / "a.txt").write_text("a")
    (place.old / "inside").symlink_to(place.old / "a.txt")
    (place.old / "near").symlink_to("a.txt")
    (place.old / "outside").symlink_to(secret)
    assert lay(place, place.new) == 0
    assert os.readlink(place.new / "inside") == str(place.new / "a.txt") and os.readlink(place.new / "near") == "a.txt"
    assert (place.new / "outside").is_symlink() and os.readlink(place.new / "outside") == str(secret)


def test_without_a_place_for_files_none_is_copied(place, capsys):
    (place.old / "a.txt").write_text("a")
    assert lay(place) == 0
    assert json.loads(capsys.readouterr().out)["files"] is None and list(place.new.iterdir()) == []


def test_the_copys_brain_command_reads_the_pages_laid_down_for_the_copy(place):
    """The engine goes on with the tools as the history has them, so the address is changed there."""
    def terminal(ident):
        return {"tools": [{"name": "terminal", "params": {"env": {"KOMET_BRAIN": f"/workspace/hub/a/brain-{ident}/pages.json"}}}]}
    original, said = "33333333-3333-4333-8333-333333333333", json.dumps(terminal("44444444-4444-4444-8444-444444444444"))
    history = place.root / "conversations"
    (history / T.replace("-", "") / "base_state.json").write_text(json.dumps({"agent": terminal(original), "said": said}))
    assert lay(place) == 0
    state = json.loads((history / N.replace("-", "") / "base_state.json").read_text())
    assert state == {"agent": terminal(N), "said": said}  # what somebody wrote about such an address stays as written


def test_what_is_there_is_never_written_over(place, capsys):
    place.new.mkdir()
    (place.new / "mine.txt").write_text("mine")
    assert lay(place, place.new) == 0
    assert json.loads(capsys.readouterr().out)["files"] == f"{place.new} (2)" and (place.new / "mine.txt").read_text() == "mine"


@pytest.mark.parametrize("spoil", ["history", "folder", "link", "same id"])
def test_a_copy_that_fails_leaves_nothing_behind(place, spoil):
    (place.old / "a.txt").write_text("a")
    if spoil == "history":
        (place.root / "conversations" / T.replace("-", "") / "events" / "event-00001-y.json").write_text("{half")
    elif spoil == "folder":
        place.old.rename(place.root / "gone")
    elif spoil == "link":
        place.old.rename(place.root / "real")
        place.old.symlink_to(place.root / "real")
    else:
        (place.root / "conversations" / N.replace("-", "")).mkdir()
    assert lay(place, place.new) == 1
    left = {each.name for each in (place.root / "conversations").iterdir()}
    assert not place.new.exists() and left <= {T.replace("-", "")} | ({N.replace("-", "")} if spoil == "same id" else set())


@pytest.mark.parametrize("bad", ["/etc", "../up", "conversations"])
def test_a_folder_that_is_no_conversations_is_refused(place, bad):
    folder = str(place.root / bad) if bad == "conversations" else bad
    assert place.main(["copychat.py", T, N, folder, str(place.new), str(place.new)]) == 1
    assert place.main(["copychat.py", "../../x", N, str(place.old), str(place.new)]) == 1


def test_drop_takes_a_copy_away_but_never_a_conversation_that_was_started(place):
    assert lay(place, place.new) == 0
    history = place.root / "conversations" / N.replace("-", "")
    (history / "meta.json").write_text("{}")
    assert place.main(["copychat.py", "--drop", N, str(place.new)]) == 1 and place.new.exists()
    (history / "meta.json").unlink()
    assert place.main(["copychat.py", "--drop", N, str(place.new)]) == 0 and not place.new.exists() and not history.exists()


# moving a conversation: the same id in another folder ------------------------------------------------
ONE = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
def moving(place):
    """The conversation ONE in its own folder `old`, the engine's passing copy T of it, and a project's folder with a file."""
    place.project = place.root / "hub" / "a" / "project-1"
    place.project.mkdir()
    (place.project / "plan.txt").write_text("the project's")
    (place.old / "run.sh").write_text(f"cd {place.old}\n")
    place.wanted = place.project / "Garden"
    place.live = place.root / "conversations" / ONE.replace("-", "")
    place.live.mkdir()
    (place.live / "meta.json").write_text("{}")
    history = place.root / "conversations" / T.replace("-", "") / "events"
    (history / "event-00001-p.json").write_text(json.dumps({"id": "p", "kind": "SystemPromptEvent", "text": f"You work in {place.old}."}))
    return place


def step(place, *words):
    return place.main(["copychat.py", *(str(word) for word in words)])


def ready(place, files=True):
    return step(place, "--ready", T, ONE, place.old, place.project, *([place.wanted] if files else []))


def everything(place):
    return {str(each.relative_to(place.root)): each.read_text() if each.is_file() else None for each in place.root.rglob("*")}


def test_a_move_is_made_ready_beside_the_conversation_and_named_only_when_the_engine_has_let_go(moving, capsys):
    assert ready(moving) == 0
    assert json.loads(capsys.readouterr().out) == {"files": str(moving.wanted), "copied": 1, "left": 0}
    assert not moving.wanted.exists() and (moving.live / "meta.json").exists()
    assert step(moving, "--place", ONE) == 1  # the conversation is still there
    (moving.live / "meta.json").unlink()
    moving.live.rmdir()
    assert step(moving, "--place", ONE) == 0 and step(moving, "--done", ONE) == 0
    assert (moving.wanted / "run.sh").read_text() == f"cd {moving.wanted}\n" and (moving.old / "run.sh").read_text() == f"cd {moving.old}\n"
    state, said, told = (json.loads((moving.live / name).read_text()) for name in
                         ("base_state.json", "events/event-00000-x.json", "events/event-00001-p.json"))
    assert state == {"id": ONE, "workspace": {"working_dir": str(moving.project)}}  # it works in the project's folder
    assert told["text"] == f"You work in {moving.project}." and said["text"].startswith(f"You work in {moving.wanted}.")  # what was said names files
    assert sorted(each.name for each in moving.project.iterdir()) == ["Garden", "plan.txt"]
    assert not list(moving.live.parent.glob("*.mov*"))


@pytest.mark.parametrize("placed", [False, True])
def test_a_move_taken_back_leaves_everything_as_it_was(moving, placed):
    (moving.live / "meta.json").unlink()
    moving.live.rmdir()
    before = everything(moving)
    assert ready(moving) == 0 and (not placed or step(moving, "--place", ONE) == 0)
    assert step(moving, "--back", ONE) == 0 and everything(moving) == before
    assert step(moving, "--back", ONE) == 0 and everything(moving) == before  # a second time takes nothing more


def test_a_folder_that_got_the_name_meanwhile_is_never_taken_for_the_moves_own(moving):
    (moving.live / "meta.json").unlink()
    moving.live.rmdir()
    assert ready(moving) == 0
    moving.wanted.mkdir()
    (moving.wanted / "mine.txt").write_text("another conversation's")
    assert step(moving, "--place", ONE) == 1 and step(moving, "--back", ONE) == 0
    assert (moving.wanted / "mine.txt").read_text() == "another conversation's"
    assert sorted(each.name for each in moving.project.iterdir()) == ["Garden", "plan.txt"]


def test_a_name_that_is_taken_gets_a_number_and_a_folder_with_nothing_in_it_makes_none(moving, capsys):
    moving.wanted.mkdir()
    assert ready(moving) == 0 and json.loads(capsys.readouterr().out)["files"] == str(moving.wanted) + " (2)"
    step(moving, "--done", ONE)
    import shutil
    shutil.rmtree(str(moving.live) + ".moving")
    shutil.rmtree(moving.project / f".moving-{ONE}")
    (moving.old / "run.sh").unlink()
    capsys.readouterr()
    assert ready(moving) == 0 and json.loads(capsys.readouterr().out)["files"] is None
    assert sorted(each.name for each in moving.project.iterdir()) == ["Garden", "plan.txt"]


def test_a_file_that_cannot_be_read_stops_a_move_before_anything_changed(moving):
    (moving.old / "shut.txt").write_text("x")
    (moving.old / "shut.txt").chmod(0)
    if os.access(moving.old / "shut.txt", os.R_OK):
        pytest.skip("this user reads everything")
    before = sorted(everything_names(moving))
    assert ready(moving) == 1 and sorted(everything_names(moving)) == before


def everything_names(place):
    return [str(each) for each in place.root.rglob("*")]


def test_a_move_is_made_ready_once_at_a_time_and_never_undone_over_a_conversation_the_engine_has(moving):
    assert ready(moving) == 0 and ready(moving) == 1
    assert step(moving, "--back", ONE) == 1 and (moving.live / "meta.json").exists()
    assert step(moving, "--ready", T, ONE, moving.old, moving.project, moving.root / "hub" / "elsewhere") == 1


@pytest.mark.parametrize("known", [True, False])
def test_what_an_engine_left_of_a_conversation_it_was_deleting_goes_only_when_the_copy_has_it_all(moving, known):
    (moving.live / "events").mkdir()
    (moving.live / "events" / ("event-00007-x.json" if known else "event-00007-new.json")).write_text("{}")
    assert ready(moving) == 0
    assert step(moving, "--back", ONE) == 1  # not without being told of the copy
    assert step(moving, "--back", ONE, T) == (0 if known else 1)
    assert moving.live.exists() is not known


def test_the_empty_repository_the_engine_makes_does_not_go_into_the_project_but_a_used_one_does(moving, capsys):
    git = moving.old / ".git"
    for part in ("objects/pack", "refs/heads", "hooks"):
        (git / part).mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main")
    assert ready(moving) == 0 and json.loads(capsys.readouterr().out)["copied"] == 1
    held = moving.project / f".moving-{ONE}"
    assert not (held / ".git").exists()
    assert step(moving, "--clear", ONE) == 0
    (git / "objects" / "ab").mkdir()
    (git / "objects" / "ab" / "cd").write_text("something kept")
    assert ready(moving) == 0 and (held / ".git" / "objects" / "ab" / "cd").exists()
