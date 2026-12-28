"""komet-hub.sh backup and restore: everything of the person's copied whole, put back whole, and never another KOMET's.

The real script runs with a stand-in for docker that keeps containers and volumes as files and folders and really runs
the small shell scripts KOMET gives a container, so the archives, the checksums and the swap here are real. What it
cannot show is Docker itself, the real engine and file owners: those need a real computer."""
import os
import shutil
import sqlite3
import stat
import subprocess
import time

import pytest
from test_hub_install import CURL, REPO, Bench

from komet.hub.accounts import AccountStore

DOCKER = r'''#!/usr/bin/env python3
"""Stands in for docker. $STUB/running/<service> exists while a service runs; $STUB/volumes/<name> is a volume; $STUB/home is
the data folder the containers were made with. Every command is written to $STUB/docker.log."""
import os, subprocess, sys
from pathlib import Path

stub, words = Path(os.environ["STUB"]), sys.argv[1:]
with open(stub / "docker.log", "a", encoding="utf-8") as log:
    log.write(" ".join(words).split("\n")[0] + "\n")
line, running = " " + " ".join(words) + " ", stub / "running"
flag = lambda name: (stub / name).exists()
both = ("komet-engine", "komet-core")
def kept_key():
    return [text for text in (Path(os.environ["KOMET_HOME"]) / "komet-hub.env").read_text().splitlines() if text.startswith("KOMET_ENGINE_KEY=")][0]
if words[0] == "info" and flag("no-docker"):
    sys.exit(1)
if words[:2] == ["volume", "inspect"]:
    sys.exit(0 if (stub / "volumes" / words[2]).is_dir() else 1)
if words[0] == "ps":
    print("c1" if flag("home") else "", end="")
elif words[0] == "inspect":
    print((stub / "home").read_text().strip())
elif words[0] == "run" and "sh" in words and "-w" in words:
    where, _, how = words[words.index("-v") + 1].partition(":/at")
    where = Path(where) if where.startswith("/") else stub / "volumes" / where
    script = words[-1]
    assert "--network none" in line and "--cap-drop ALL" in line and (how == ":ro") == ("--cap-add CHOWN" not in line)
    assert not (running / "komet-core").exists() or how == ":ro" or script.startswith("rm -rf .komet-old "), "written to while KOMET runs"
    if "tar --numeric-owner" in script:
        assert not any((running / name).exists() for name in both), "copied while KOMET runs"
    for name, part in (("fail-unpack", "tar -C .komet-new"), ("fail-swap", "mkdir .komet-old"), ("fail-back", "if [ -d .komet-old ]"),
                       ("fail-tidy", "rm -rf .komet-old .komet-old-whole")):
        if flag(name) and part in script and (stub / name).read_text() in str(where):
            if name == "fail-swap":  # cut off in the middle: the old has begun to leave
                script = script.split("; sync .")[0].replace(': > .komet-old-whole', "")
                subprocess.run(["sh", "-c", script], cwd=where)
            sys.exit(1)
    if flag("half-tar") and script.startswith("tar --numeric-owner"):
        sys.stdout.buffer.write(subprocess.run(["sh", "-c", script], cwd=where, stdout=subprocess.PIPE).stdout[:2048])
        sys.exit(0)
    sys.exit(subprocess.run(["sh", "-c", script], cwd=where).returncode)
elif words[0] == "compose":
    if " ps -q --status running " in line:
        print("c1" if (running / words[-1]).exists() else "", end="")
    elif " stop " in line:
        for name in both:
            if name in words:
                (running / name).unlink(missing_ok=True)
    elif " start " in line or " up -d " in line:
        if flag("fail-start") or (flag("fail-key") and kept_key() == (stub / "fail-key").read_text()):
            sys.exit(1)
        for name in both:
            (running / name).touch()
    elif "count?status=running" in " ".join(words):
        print((stub / "turns").read_text() if flag("turns") else "0")
    elif "komet.hub.working" in line:
        print((stub / "beginning").read_text() if flag("beginning") else "0")
    elif "python -" in line and " exec " in line and "komet.hub" not in line:
        sys.stdin.read(); print("2 accounts, 3 conversations")
    elif "end-all" in line:
        from komet.hub.accounts import AccountStore
        assert not (running / "komet-core").exists(), "KOMET runs with sign-ins of the backup's day"
        store = AccountStore(Path(os.environ["KOMET_HOME"]) / "data/core/hub/accounts.sqlite"); store.end_all(); store.close()
    elif "komet.hub.accounts list" in line:
        print("owner")
'''
PROJECT = "stand-in"


class Kept(Bench):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        for name, text in (("docker", DOCKER), ("curl", CURL)):
            (self.stub / name).write_text(text, encoding="utf-8")
            (self.stub / name).chmod(stat.S_IRWXU)
        for part in ("scripts/hub/komet-backup.sh", "versions.lock"):
            shutil.copy(REPO / part, self.source / part)
        self.first = self.commit("with backup")
        self.env |= {"KOMET_HUB_PROJECT": PROJECT, "PYTHONPATH": str(REPO / "services/komet-core")}
        self.core, self.work = self.komet / "data/core", self.stub / "volumes" / f"{PROJECT}_hub-workspace"
        self.work.mkdir(parents=True)
        (self.stub / "running").mkdir()
        assert self.run("up")[0] == 0
        self.note("home", str(self.core))
        self.file = self.komet / "komet-hub.env"
        self.fill()

    def note(self, name, text=""):
        (self.stub / name).write_text(text, encoding="utf-8")

    def fill(self):
        hub = self.core / "hub"
        hub.mkdir(parents=True)
        store = AccountStore(hub / "accounts.sqlite")
        store.add("owner", "a long password of the test", admin=True)
        self.session = store.sign_in("owner", "a long password of the test")
        store.close()
        (hub / "keep/ab").mkdir(parents=True)
        (hub / "keep/ab/1.tar.gz").write_bytes(b"\x1f\x8b kept")
        for place, text in (("conversations/c1/events/1.json", "{}"), ("hub/ab/c1/an odd name\nof two lines.txt", "words"),
                            ("hub/ab/c1/.hidden", "dot")):
            (self.work / place).parent.mkdir(parents=True, exist_ok=True)
            (self.work / place).write_text(text, encoding="utf-8")
        (self.work / "hub/ab/c1/link").symlink_to(".hidden")
        (self.work / "hub/ab/c1/run.sh").write_text("true\n")
        (self.work / "hub/ab/c1/run.sh").chmod(0o755)
        (self.work / "empty").mkdir()

    def state(self):
        """Every file as path, kind, mode and content; the sign-ins, which a restore ends, are looked at apart."""
        out = {}
        for top in (self.core, self.work):
            for path in sorted(top.rglob("*")):
                name = f"{top.name}/{path.relative_to(top)}"
                if path.name.startswith("accounts.sqlite"):
                    continue
                out[name] = (stat.S_IMODE(path.lstat().st_mode),
                             os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None)
        db = sqlite3.connect(self.core / "hub/accounts.sqlite")
        out["accounts"] = db.execute("SELECT id, name, hash FROM accounts").fetchall()
        db.close()
        return out

    def sign_ins(self):
        db = sqlite3.connect(self.core / "hub/accounts.sqlite")
        try:
            return db.execute("SELECT count(*) FROM sessions").fetchone()[0]
        finally:
            db.close()

    def change(self):
        shutil.rmtree(self.work / "conversations")
        (self.work / "hub/ab/c1/.hidden").write_text("changed")
        (self.work / "newer").write_text("made later")
        (self.core / "hub/tasks.sqlite").write_bytes(b"made later")
        self.file.write_text(self.file.read_text().replace("KOMET_HUB_INTERNET=0", "KOMET_HUB_INTERNET=1"))

    def names(self, where=None):
        return sorted(path.name for path in (where or self.komet / "backups").iterdir())

    def backup(self, *words):
        code, out, err = self.run("backup", *words)
        assert code == 0, err
        return next(line.split(": ", 1)[1].rsplit(" (", 1)[0] for line in out.splitlines() if line.startswith("Backup made: "))

    def running(self):
        return self.names(self.stub / "running") == ["komet-core", "komet-engine"]


@pytest.fixture
def kept(tmp_path):
    for tool in ("git", "flock", "numfmt"):
        if not shutil.which(tool):
            pytest.skip(f"{tool} is needed")
    return Kept(tmp_path)


def test_what_was_deleted_changed_and_added_since_is_as_it_was_after_a_restore_and_that_can_be_undone(kept):
    before, settings = kept.state(), kept.file.read_text()
    made = kept.backup()
    assert kept.running() and kept.state() == before
    kept.change()
    later, later_settings = kept.state(), kept.file.read_text()
    assert later != before
    code, out, err = kept.run("restore", made, "--yes")
    assert code == 0, err
    assert kept.state() == before and kept.running() and "KOMET_HUB_INTERNET=0" in kept.file.read_text()
    assert sorted(kept.file.read_text().splitlines()) == sorted(settings.splitlines())
    undo = next(line.rsplit(" ", 1)[1] for line in out.splitlines() if line.startswith("To undo this:"))
    code, _, err = kept.run("restore", undo, "--yes")
    assert code == 0, err
    assert kept.state() == later and sorted(kept.file.read_text().splitlines()) == sorted(later_settings.splitlines())
    left = [path for top in (kept.core, kept.work, kept.komet) for path in top.glob(".komet-hub.env*")]
    left += list(kept.work.glob(".komet-*")) + list(kept.core.glob(".komet-*"))
    assert left == [] and not (kept.komet / ".restoring").exists()


def test_a_backup_is_readable_by_its_owner_alone_and_names_what_is_not_in_it(kept):
    for where in ("manifests/registry.ollama.ai/library/base/35b", "manifests-v2/ollama.com/library/komet-gemma-128k/latest"):
        (kept.komet / "models" / where).parent.mkdir(parents=True)
        (kept.komet / "models" / where).write_text("{}")
    made = kept.komet / "backups" / kept.backup()
    assert stat.S_IMODE(made.stat().st_mode) == 0o700 and {stat.S_IMODE(path.stat().st_mode) for path in made.iterdir()} == {0o600}
    assert kept.names(made) == ["README.txt", "SHA256SUMS", "backup.txt", "core.tar", "komet-hub.env", "models.txt", "versions.lock", "workspace.tar"]
    assert "secrets" in (made / "README.txt").read_text() and "KOMET fetches them again" in (made / "models.txt").read_text()
    named = (made / "models.txt").read_text()
    assert "\nmodel registry.ollama.ai/library/base/35b manifest" in named and "\nmodel ollama.com/library/komet-gemma-128k/latest manifest" in named
    assert "\ndrafting-file unsloth/" in named and "mtp-gemma-4-26B-A4B-it-Q8_0.gguf sha256:75f58e" in named  # the model's drafting file
    assert "2 accounts, 3 conversations" in (made / "backup.txt").read_text()
    key = next(line for line in kept.file.read_text().splitlines() if line.startswith("KOMET_ENGINE_KEY="))
    code, out, err = kept.run("restore")
    assert code == 0 and made.name in out and key.split("=")[1] not in out + err


def test_komet_is_stopped_while_it_is_copied_and_a_komet_that_was_stopped_stays_so(kept):
    kept.backup()  # the stand-in refuses to copy while either container runs
    asked = [line for line in kept.asked() if " stop " in line or " start " in line]
    assert [line.rsplit(" ", 1)[1] for line in asked[-3:]] == ["komet-core", "komet-engine", "komet-core"]  # the gateway first
    for name in ("komet-core", "komet-engine"):
        (kept.stub / "running" / name).unlink()
    before, made = kept.state(), kept.backup()
    assert kept.names(kept.stub / "running") == []
    kept.change()
    code, out, _ = kept.run("restore", made, "--yes")
    assert code == 0 and "still is not" in out and kept.state() == before and kept.names(kept.stub / "running") == []


@pytest.mark.parametrize("answer, said", [("2", "working in 2 conversation"), ("", "could not be asked"), ("oops", "could not be asked")])
def test_nothing_is_stopped_while_komet_works_or_when_that_is_not_known(kept, answer, said):
    kept.note("turns", answer)
    code, _, err = kept.run("backup")
    assert code == 1 and said in err and kept.running() and kept.names() == [] and not any(" stop " in line for line in kept.asked())


def test_a_conversation_that_is_only_just_being_started_is_not_cut_off_by_a_backup(kept):
    kept.note("beginning", "1")
    code, _, err = kept.run("backup")
    assert code == 1 and "just beginning in 1 conversation(s)" in err and kept.running() and kept.names() == []
    kept.note("beginning", "")   # a KOMET that cannot say has none: only the engine must be able to answer
    assert kept.run("backup")[0] == 0


def test_a_disk_that_is_too_small_is_refused_before_anything_is_stopped(kept):
    made = kept.backup()
    (kept.stub / "df").write_text("#!/bin/sh\necho Avail\necho 1000\n")
    (kept.stub / "df").chmod(0o700)
    stops = len([line for line in kept.asked() if " stop " in line])
    for words in (("backup",), ("restore", made, "--yes")):
        code, _, err = kept.run(*words)
        assert code == 1 and "not enough room" in err and len(kept.names()) == 1
    assert kept.running() and stops == len([line for line in kept.asked() if " stop " in line])


def test_a_copy_that_is_not_whole_gets_no_name_and_komet_runs_again(kept):
    kept.note("half-tar")
    code, _, err = kept.run("backup")
    assert code == 1 and "No backup was made" in err and kept.names() == [] and kept.running() and "running again" in err


def test_a_backup_that_does_not_read_back_as_it_was_written_gets_no_name(kept):
    real = shutil.which("sha256sum")
    (kept.stub / "sha256sum").write_text(f'#!/bin/sh\ncase " $* " in *" -c "*) exit 1 ;; esac\nexec {real} "$@"\n')
    (kept.stub / "sha256sum").chmod(0o700)
    code, _, err = kept.run("backup")
    assert code == 1 and "did not read back" in err and kept.names() == [] and kept.running()


def test_a_folder_that_is_not_there_or_is_komets_own_is_refused(kept):
    elsewhere = kept.root / "disk"
    assert "not a folder that exists" in kept.run("backup", str(elsewhere))[2]
    assert "own data folder" in kept.run("backup", str(kept.core))[2]
    elsewhere.mkdir()
    assert kept.backup(str(elsewhere)).startswith(str(elsewhere) + "/komet-") and len(kept.names(elsewhere)) == 1


def test_a_disk_that_cannot_keep_a_file_to_one_user_is_refused(kept):
    real = shutil.which("stat")
    (kept.stub / "stat").write_text(f'#!/bin/sh\ncase " $* " in *"%a %u"*) echo "777 0"; exit 0 ;; esac\nexec {real} "$@"\n')
    (kept.stub / "stat").chmod(0o700)
    code, _, err = kept.run("backup")
    assert code == 1 and "readable by you alone" in err and kept.names() == [] and kept.running()


def damage_byte(made):
    data = bytearray((made / "workspace.tar").read_bytes())
    data[600] ^= 1
    (made / "workspace.tar").write_bytes(data)


def resum(made):
    """The checksums made again, as someone who changes a backup on purpose would."""
    names = sorted(path.name for path in made.iterdir() if path.name != "SHA256SUMS")
    (made / "SHA256SUMS").write_text(subprocess.run(["sha256sum", *names], cwd=made, capture_output=True, text=True, check=True).stdout)


def change(made, file, old, new):
    text = (made / file).read_text()
    assert old in text
    (made / file).write_text(text.replace(old, new))
    resum(made)


@pytest.mark.parametrize("fault, said", [
    (damage_byte, "damaged"),
    (lambda made: (made / "core.tar").unlink(), "core.tar is missing"),
    (lambda made: ((made / "core.tar").write_bytes((made / "core.tar").read_bytes()[:3000]), resum(made)), "not whole"),
    (lambda made: (made / "SHA256SUMS").write_text(""), "list of checksums"),
    (lambda made: change(made, "backup.txt", "format=1", "format=3"), "newer KOMET"),  # 2 is the encrypted one since daily backups
    (lambda made: change(made, "backup.txt", "commit=", "commit=" + "a" * 40 + "\ncommit="), "does not include"),
    (lambda made: change(made, "komet-hub.env", "KOMET_HUB_INTERNET=0", "KOMET_HUB_INTERNET=$(touch /tmp/komet-ran)"), "does not write"),
    (lambda made: change(made, "komet-hub.env", "KOMET_HUB_INTERNET=0", "PATH=/tmp"), "does not write"),
])
def test_a_backup_that_is_damaged_newer_or_altered_changes_nothing(kept, fault, said):
    made = kept.komet / "backups" / kept.backup()
    kept.change()
    fault(made)
    before = kept.state()
    stops = len([line for line in kept.asked() if " stop " in line])
    code, _, err = kept.run("restore", str(made), "--yes")
    assert code == 1 and said in err and kept.state() == before and kept.running() and len(kept.names()) == 1
    assert stops == len([line for line in kept.asked() if " stop " in line])


def test_a_backup_of_a_newer_version_is_refused_and_one_of_an_older_version_is_taken(kept):
    old = kept.backup()
    first, second = kept.first, kept.commit("newer")
    newer = kept.backup()
    kept.git(kept.source, "checkout", "-q", "--detach", first)
    code, _, err = kept.run("restore", newer, "--yes")
    assert code == 1 and "Update KOMET first" in err and kept.running()
    kept.git(kept.source, "checkout", "-q", "--detach", second)
    assert kept.run("restore", old, "--yes")[0] == 0


def test_what_is_replaced_is_said_first_and_nothing_happens_without_a_yes(kept):
    made = kept.backup()
    kept.change()
    before = kept.state()
    code, out, err = kept.run("restore", made)
    assert code == 1 and "Nothing was changed" in err and kept.state() == before and len(kept.names()) == 1 and kept.running()
    assert "REPLACES what KOMET has now: 2 accounts, 3 conversations" in out and "every account, its password" in out and "Kept as it is here" in out


@pytest.mark.parametrize("fault, where", [("fail-unpack", "hub-workspace"), ("fail-swap", "data/core"), ("fail-swap", "hub-workspace")])
def test_a_restore_that_fails_on_the_way_puts_back_what_was_there(kept, fault, where):
    made = kept.backup()
    kept.change()
    before, settings = kept.state(), kept.file.read_text()
    kept.note(fault, where)
    code, _, err = kept.run("restore", made, "--yes")
    assert code == 1 and "has been put back" in err and "running again" in err
    assert kept.state() == before and kept.file.read_text() == settings and kept.running() and kept.sign_ins() == 1
    assert not (kept.komet / ".restoring").exists() and list(kept.work.glob(".komet-*")) == [] and kept.names(kept.komet)[0] != ".komet-hub.env.new"


def test_restored_data_komet_does_not_start_with_is_taken_back(kept):
    made = kept.backup()
    was = next(line for line in kept.file.read_text().splitlines() if line.startswith("KOMET_ENGINE_KEY="))
    kept.file.write_text(kept.file.read_text().replace(was, "KOMET_ENGINE_KEY=another"))
    kept.change()
    before = kept.state()
    kept.note("fail-key", was)  # the stand-in does not start with the backup's key
    code, _, err = kept.run("restore", made, "--yes")
    assert code == 1 and "did not start with the restored data" in err and kept.state() == before and kept.running()
    assert "KOMET_ENGINE_KEY=another" in kept.file.read_text()


def test_after_a_power_cut_in_a_restore_the_next_start_puts_back_what_was_there_first(kept):
    made = kept.backup()
    kept.change()
    before = kept.state()
    kept.note("fail-swap", "hub-workspace")
    kept.note("fail-back", "hub-workspace")  # and it cannot be put back at once: as good as cut off
    code, _, err = kept.run("restore", made, "--yes")
    assert code == 1 and "could not be put back yet" in err and not kept.running() and (kept.komet / ".restoring").exists()
    code, _, err = kept.run("up")
    assert code == 1 and "Nothing was started" in err and not kept.running()  # never on half of each
    (kept.stub / "fail-back").unlink()
    code, _, err = kept.run("up")
    assert code == 0, err
    assert kept.state() == before and kept.running() and not (kept.komet / ".restoring").exists()


def test_a_restore_that_worked_is_not_taken_back_when_only_the_tidying_was_cut_off(kept):
    before, made = kept.state(), kept.backup()
    kept.change()
    kept.note("fail-tidy", "hub-workspace")
    code, _, err = kept.run("restore", made, "--yes")
    assert code == 1 and "Restored, but" in err and kept.running()
    (kept.stub / "fail-tidy").unlink()
    assert kept.run("up")[0] == 0 and kept.state() == before and not (kept.komet / ".restoring").exists()


def test_the_sign_ins_of_the_backups_day_do_not_come_back(kept):
    made = kept.backup()
    assert kept.sign_ins() == 1
    assert kept.run("restore", made, "--yes")[0] == 0 and kept.sign_ins() == 0


def test_remote_access_the_port_and_the_containers_name_stay_as_they_are_here(kept):
    with kept.file.open("a") as file:
        file.write("KOMET_HUB_REMOTE=1\nKOMET_HUB_REMOTE_ORIGIN=https://old.example.ts.net\nKOMET_FIT_TARGET_MIB=1111\nKOMET_HUB_CONTEXT=65536\n")
    made = kept.backup()
    text = "".join(line + "\n" for line in kept.file.read_text().splitlines() if "REMOTE" not in line and "FIT_TARGET" not in line)
    kept.file.write_text(text.replace("KOMET_HUB_PORT=3090", "KOMET_HUB_PORT=3777").replace("CONTEXT=65536", "CONTEXT=32768"))
    assert kept.run("restore", made, "--yes")[0] == 0
    now = kept.file.read_text()
    assert "REMOTE" not in now and "FIT_TARGET" not in now
    assert "KOMET_HUB_PORT=3777" in now and f"KOMET_HUB_PROJECT={PROJECT}" in now and "KOMET_HUB_CONTEXT=65536" in now
    assert stat.S_IMODE(kept.file.stat().st_mode) == 0o600


def test_the_copies_kept_before_an_update_and_the_backups_leave_each_other_alone(kept):
    made = kept.backup()
    old = kept.komet / "backups" / "hub-20260101-000000-abc.tar"
    old.write_text("old")
    code, _, err = kept.run("restore", str(old), "--yes")
    assert code == 1 and "copy KOMET keeps before an update" in err
    assert old.name in kept.names() and os.path.basename(made) in kept.names()


# ---- never another KOMET's --------------------------------------------------------------------------------------
def changes(kept):
    """What docker was asked beyond being looked at."""
    return [line for line in kept.asked() if line.split()[0] not in ("ps", "inspect", "info", "volume")]


def installed(kept):
    """The KOMET installed on this computer, as docker and its folders would show it."""
    volume = kept.stub / "volumes" / "komet-hub_hub-workspace"
    volume.mkdir()
    (volume / "theirs").write_text("the owner's")
    return volume


@pytest.mark.parametrize("command", [("backup",), ("restore", "BACKUP", "--yes")])
@pytest.mark.parametrize("up", [True, False])
def test_a_trial_that_forgot_its_containers_name_cannot_reach_the_installed_ones(kept, command, up):
    made = kept.backup()
    volume = installed(kept)
    kept.file.write_text(kept.file.read_text().replace(f"KOMET_HUB_PROJECT={PROJECT}\n", ""))
    del kept.env["KOMET_HUB_PROJECT"]  # so the name is komet-hub, the installed one
    if up:
        kept.note("home", "/srv/somebody/Komet/data/core")
    else:
        (kept.stub / "home").unlink()  # the installed KOMET is down: no container is there to ask
    (kept.stub / "docker.log").unlink()
    code, _, err = kept.run(*[made if word == "BACKUP" else word for word in command])
    assert code == 1 and "Nothing was done" in err and ("belong to another KOMET" in err) == up
    assert changes(kept) == [] and not any("komet-hub_hub-workspace" in line for line in kept.asked())
    assert (volume / "theirs").read_text() == "the owner's"


@pytest.mark.parametrize("way", ["plain", "link"])
def test_a_trials_name_does_not_open_the_installed_folder(kept, way):
    """The other half: the containers' name is the trial's and the folder is the person's own KOMET, also through a link."""
    user = kept.root / "user"
    user.mkdir()
    (kept.stub / "getent").write_text(f"#!/bin/sh\necho 'u:x:1:1::{user}:/bin/sh'\n")
    (kept.stub / "getent").chmod(0o700)
    kept.komet.rename(user / "Komet")
    (kept.root / "a-link").symlink_to(user / "Komet")
    kept.env["KOMET_HOME"] = str(user / "Komet" if way == "plain" else kept.root / "a-link")
    (kept.stub / "home").unlink()
    (kept.stub / "docker.log").unlink()
    code, _, err = kept.run("backup")
    assert code == 1 and "do not belong together" in err and changes(kept) == []


def test_a_folder_made_with_a_name_for_its_containers_remembers_it(kept):
    assert f"KOMET_HUB_PROJECT={PROJECT}\n" in kept.file.read_text()
    del kept.env["KOMET_HUB_PROJECT"]
    volume = installed(kept)
    kept.backup()
    assert not any("komet-hub_hub-workspace" in line for line in kept.asked()) and (volume / "theirs").exists()


def test_nothing_starts_or_moves_komet_while_a_backup_is_at_work_and_no_backup_begins_while_something_does(kept):
    lock = kept.komet / ".komet-hub.lock"
    for how, refused, let in (("-x", ("up", "down", "internet"), ()), ("-s", ("backup",), ("internet",))):
        holder = subprocess.Popen(["flock", how, str(lock), "-c", "echo held; read x"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            assert holder.stdout.readline() == "held\n"
            before = len(kept.asked())
            for word in refused:
                code, _, err = kept.run(word)
                assert code == 1 and "at work" in err
            assert len(kept.asked()) == before
            assert all(kept.run(word)[0] == 0 for word in let) and kept.run("status")[0] == 0
        finally:
            holder.communicate("\n", timeout=10)


def test_stopped_with_ctrl_c_leaves_no_half_backup_and_komet_running(kept):
    real = shutil.which("tee")
    (kept.stub / "tee").write_text(f'#!/bin/sh\ntouch "$STUB/copying"\nsleep 2\nexec {real} "$@"\n')
    (kept.stub / "tee").chmod(0o700)
    work = subprocess.Popen(["bash", str(kept.source / "scripts/hub/komet-hub.sh"), "backup"], env=kept.env, stderr=subprocess.PIPE, text=True)
    for _ in range(200):
        if (kept.stub / "copying").exists():
            break
        time.sleep(0.05)
    work.terminate()
    _, err = work.communicate(timeout=60)
    assert work.returncode == 130 and kept.names() == [] and kept.running() and "running again" in err
