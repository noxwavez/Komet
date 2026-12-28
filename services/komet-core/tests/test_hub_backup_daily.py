"""komet-hub.sh backup daily, and encrypted backups: opened by the passphrase and by nothing else, on any computer; made by
themselves; and seen when they are not.

As in test_hub_backup.py the real script runs with a stand-in for docker; gpg is the real one, and so are the archives.
systemctl and notify-send are stand-ins that write down what they were asked. The timer itself was looked at apart."""
import json
import os
import pty
import resource
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest
from test_hub_backup import Kept, damage_byte, resum

from komet.hub.backups import last_backup

WORDS = "correct horse, battery staple"
LOCKED = ["README.txt", "SHA256SUMS", "backup.txt", "contents.txt.gpg", "core.tar.gpg", "key.asc", "komet-hub.env.gpg", "models.txt",
          "versions.lock", "workspace.tar.gpg"]
NOTE = '#!/bin/sh\nprintf "%s\\n" "$*" >> "$STUB/NAME.log"\n[ ! -f "$STUB/fail-NAME" ]\n'
# Looks over gpg's shoulder: what it is told in the open, and what lies on the disk each time it is started.
WATCH = '#!/bin/sh\n{ printf "%s\\n" "$*"; env; } >> "$STUB/gpg.log"\n' \
        'find "$KOMET_HOME/backups" -type f 2>/dev/null >> "$STUB/disk.log"\nexec REAL "$@"\n'


class Daily(Kept):
    def __init__(self, tmp_path, memory):
        super().__init__(tmp_path)
        self.memory = memory
        self.env |= {"XDG_RUNTIME_DIR": str(memory), "XDG_CONFIG_HOME": str(self.home / "config"), "GNUPGHOME": str(self.home / "own-keyring")}
        self.stand_in("gpg", WATCH.replace("REAL", shutil.which("gpg")))
        for name in ("systemctl", "notify-send"):
            self.stand_in(name, NOTE.replace("NAME", name))
        assert self.run("install")[0] == 0
        self.vault, self.kept_in = self.komet / "vault", self.komet / "backups"

    def run(self, *words, script=None):  # the installed copy's own script, once there is one
        installed = self.app / "scripts/hub/komet-hub.sh"
        return super().run(*words, script=script or (installed if installed.exists() else None))

    def stand_in(self, name, text):
        (self.stub / name).write_text(text, encoding="utf-8")
        (self.stub / name).chmod(0o700)

    def log(self, name):
        file = self.stub / f"{name}.log"
        return file.read_text(encoding="utf-8", errors="replace") if file.exists() else ""

    def typed(self, answers, *words):
        """The command at a terminal of its own, with these lines typed."""
        ours, theirs = pty.openpty()
        try:
            os.write(ours, "".join(answer + "\n" for answer in answers).encode())
            done = subprocess.run(["bash", str(self.app / "scripts/hub/komet-hub.sh"), *words], stdin=theirs, capture_output=True, text=True,
                                  env=self.env, timeout=120, start_new_session=True)
        finally:
            os.close(ours)
            os.close(theirs)
        return done.returncode, done.stdout, done.stderr

    def do(self, *words, given="", **more):
        """The command with no terminal, as the timer has it."""
        done = subprocess.run(["bash", str(self.app / "scripts/hub/komet-hub.sh"), *words], input=given, capture_output=True, text=True,
                              env=self.env, timeout=120, **more)
        return done.returncode, done.stdout, done.stderr

    def back_to(self, made, words=WORDS):
        """A restore that must work. What the command said is shown when it does not."""
        code, out, err = self.do("restore", made, "--yes", given=words + "\n" if words else "")
        assert code == 0, f"restore ended with {code}\n{out}\n{err}"
        return out + err

    def gpg_fails(self, step, said, times):
        """gpg ends with these words at this step so many times, and is itself again afterwards."""
        self.stand_in("gpg", '#!/bin/sh\ncase "$*" in *STEP*)\n  echo x >> "$STUB/failed.log"\n'
                             '  if [ "$(wc -l < "$STUB/failed.log")" -le TIMES ]; then echo "SAID" >&2; exit 2; fi ;;\nesac\nexec REAL "$@"\n'
                      .replace("STEP", step).replace("TIMES", str(times)).replace("SAID", said).replace("REAL", shutil.which("gpg")))

    def on(self, *folder, words=WORDS):
        code, out, err = self.typed([words, words], "backup", "daily", "on", *folder)
        assert code == 0, err
        return out

    def daily(self, **more):
        return self.do("backup", "daily", "run", **more)

    def yesterday(self, days=1):
        """As if the last one had been made some days ago, and nothing had been tried since."""
        (self.vault / "made_at").write_text(f"{int(time.time()) - days * 86400}\n")
        (self.vault / "failed_at").unlink(missing_ok=True)

    def stops(self):
        return len([line for line in self.asked() if " stop " in line])


@pytest.fixture
def memory(tmp_path_factory):
    folder = Path("/dev/shm") / f"kt{os.getpid()}"
    folder.mkdir(mode=0o700)
    yield folder
    left = list(folder.iterdir())
    subprocess.run(["rm", "-rf", str(folder)], check=False)
    assert left == []  # no key and no opened file stays behind, whatever a test did


@pytest.fixture
def kept(tmp_path, memory):
    for tool in ("git", "flock", "numfmt", "gpg", "gpgconf"):
        if not shutil.which(tool):
            assert not os.environ.get("CI"), f"{tool} is missing, and these must not be skipped where the checks run"
            pytest.skip(f"{tool} is needed")
    return Daily(tmp_path, memory)


# ---- the passphrase ---------------------------------------------------------------------------------------------
def test_on_asks_for_a_passphrase_twice_and_neither_keeps_it_nor_shows_it(kept):
    out = kept.on()
    assert "Daily backups are on" in out and "nobody can give it back" in out
    assert kept.daily()[0] == 0
    for file in [path for path in kept.root.rglob("*") if path.is_file() and not path.is_symlink()]:  # gpg's arguments and environment too
        assert WORDS.encode() not in file.read_bytes(), file
    assert WORDS not in out and stat.S_IMODE(kept.vault.stat().st_mode) == 0o700
    assert not (kept.home / "own-keyring").exists()  # nothing of the person's own keyring is used or made
    timer = (kept.home / "config/systemd/user/komet-backup-stand-in.timer").read_text()
    assert "OnCalendar=*:0/15" in timer and "enable -q komet-backup-stand-in.timer" in kept.log("systemctl")
    assert f'"{kept.app}/scripts/hub/komet-hub.sh" backup daily run' in (kept.home / "config/systemd/user/komet-backup-stand-in.service").read_text()


@pytest.mark.parametrize("answers, said", [(["short", "short"], "shorter than 12"),
                                           ([WORDS, WORDS + "x"], "not the same"), ([WORDS, ""], "not the same")])
def test_a_short_or_mistyped_passphrase_turns_nothing_on(kept, answers, said):
    code, _, err = kept.typed(answers, "backup", "daily", "on")
    assert code == 1 and said in err and "Nothing was changed" in err
    assert "off" in kept.do("backup", "daily")[1] and "enable" not in kept.log("systemctl") and not (kept.vault / "key").exists()


def test_the_passphrase_is_never_taken_without_a_terminal_and_nothing_is_on_by_itself(kept):
    code, _, err = kept.do("backup", "daily", "on", given=f"{WORDS}\n{WORDS}\n")
    assert code == 1 and "at a terminal" in err
    assert kept.do("backup", "daily")[1] == "Daily backups are off.\n" and kept.daily() == (0, "", "")
    assert not kept.kept_in.exists() or kept.names() == []


# ---- what is in one, and who can open it ------------------------------------------------------------------------
def test_an_encrypted_backup_shows_its_time_and_version_and_nothing_readable_was_ever_on_the_disk(kept):
    (kept.work / "hub/ab/c1/diary.txt").write_text("a very private sentence")
    kept.on()
    made = kept.kept_in / kept.backup()
    assert kept.names(made) == LOCKED and {stat.S_IMODE(path.stat().st_mode) for path in made.iterdir()} == {0o600}
    key = next(line for line in kept.file.read_text().splitlines() if line.startswith("KOMET_ENGINE_KEY=")).split("=")[1]
    everything = b"".join(path.read_bytes() for path in made.iterdir())
    assert b"a very private sentence" not in everything and key.encode() not in everything and b"diary.txt" not in everything
    assert "accounts" not in (made / "backup.txt").read_text()  # how many there are is inside
    seen = {line.rsplit("/", 1)[1] for line in kept.log("disk").splitlines()}  # half-written ones too
    assert "core.tar.gpg" in seen and seen <= set(LOCKED)
    plain = kept.kept_in / kept.backup("--plain")  # the same look finds it where it is not encrypted
    assert b"a very private sentence" in (plain / "workspace.tar").read_bytes() and "not encrypted" in (plain / "README.txt").read_text()


def test_the_round_trip_with_the_passphrase_and_the_undo_of_it(kept):
    kept.on()
    before, settings, made = kept.state(), kept.file.read_text(), kept.backup()
    kept.change()
    later = kept.state()
    code, out, err = kept.do("restore", made, "--yes", given=WORDS + "\n")
    assert code == 0, err
    assert kept.state() == before and kept.running() and "2 accounts, 3 conversations" in out
    assert sorted(kept.file.read_text().splitlines()) == sorted(settings.splitlines())
    undo = next(line.rsplit(" ", 1)[1] for line in out.splitlines() if line.startswith("To undo this:"))
    assert kept.names(kept.kept_in / undo) == LOCKED  # the present is not left lying about readable either
    kept.back_to(undo)
    assert kept.state() == later


def test_another_computer_needs_the_folder_and_the_passphrase_and_nothing_else(kept, tmp_path):
    kept.on()
    kept.daily()
    before, made = kept.state(), kept.kept_in / kept.names()[0]
    (tmp_path / "second").mkdir()
    other = Daily(tmp_path / "second", kept.memory)
    other.git(other.app, "fetch", "-q", str(kept.source), "main")  # the same version of KOMET is installed there
    other.git(other.app, "checkout", "-q", "--detach", "FETCH_HEAD")
    other.change()
    assert other.state() != before and not other.vault.exists()
    shutil.copytree(made, other.root / "stick")
    shutil.rmtree(kept.komet)  # the first computer is gone
    code, _, err = other.do("restore", str(other.root / "stick"), "--yes", given="not the passphrase\n")
    assert code == 1 and "does not open this backup" in err and other.state() != before
    code, _, err = other.do("restore", str(other.root / "stick"), "--yes", given=WORDS + "\n")
    assert code == 0, err
    assert other.state() == before and other.running()


def test_what_the_readme_says_opens_it_without_komet(kept):
    kept.on()
    made, ring = kept.kept_in / kept.backup(), kept.memory / "ring"
    ring.mkdir(mode=0o700)
    real = ["gpg", "--homedir", str(ring), "--batch", "--quiet", "--pinentry-mode", "loopback"]
    try:
        subprocess.run([*real, "--import", str(made / "key.asc")], check=True, capture_output=True, timeout=60, env=kept.env)
        tar = subprocess.run([*real, "--passphrase-fd", "0", "--decrypt", str(made / "workspace.tar.gpg")], input=WORDS.encode(), check=True,
                             capture_output=True, timeout=60, env=kept.env).stdout
        assert b"conversations/c1/events/1.json" in tar
    finally:
        subprocess.run(["gpgconf", "--homedir", str(ring), "--kill", "all"], check=False)
        shutil.rmtree(ring, ignore_errors=True)


def test_a_wrong_passphrase_changes_nothing_and_a_terminal_gets_three_tries(kept):
    kept.on()
    made = kept.backup()
    kept.change()
    before, stops = kept.state(), kept.stops()
    for tried in (kept.do("restore", made, "--yes", given="wrong\n"), kept.do("restore", made, "--yes"),
                  kept.typed(["wrong", "wrong again", "still wrong"], "restore", made, "--yes")):
        assert tried[0] == 1 and "does not open this backup. Nothing was changed" in tried[2]
    assert kept.state() == before and kept.running() and kept.stops() == stops and len(kept.names()) == 1
    code, _, err = kept.typed(["wrong", WORDS], "restore", made, "--yes")
    assert code == 0, err


NO_AGENT = "gpg: can't connect to the gpg-agent: IPC connect call failed"


@pytest.mark.parametrize("step", ["--import", "contents.txt.gpg", "komet-hub.env.gpg"])
def test_a_gpg_that_fails_for_a_moment_is_asked_again_before_anything_is_changed(kept, step):
    kept.on()
    before, made = kept.state(), kept.backup()
    kept.change()
    kept.gpg_fails(step, NO_AGENT, 2)
    said = kept.back_to(made)
    assert kept.log("failed").count("x") == 3 and kept.state() == before and "passphrase does not open" not in said


def test_a_gpg_that_keeps_failing_is_quoted_and_the_passphrase_is_not_blamed(kept):
    kept.on()
    made = kept.backup()
    kept.change()
    before, stops = kept.state(), kept.stops()
    kept.gpg_fails("contents.txt.gpg", NO_AGENT, 99)
    code, out, err = kept.do("restore", made, "--yes", given=WORDS + "\n")
    assert code == 1 and "it is not the passphrase. Nothing was changed. gpg said: " + NO_AGENT in err
    assert "That passphrase" not in err and WORDS not in out + err and kept.log("failed").count("x") == 3
    assert kept.state() == before and kept.running() and kept.stops() == stops and len(kept.names()) == 1


def test_a_wrong_passphrase_is_not_tried_again_by_itself(kept):
    kept.on()
    made = kept.backup()
    asked = kept.log("gpg").count("contents.txt.gpg")
    assert "does not open this backup" in kept.do("restore", made, "--yes", given="wrong\n")[2]
    assert kept.log("gpg").count("contents.txt.gpg") == asked + 1


def test_a_helper_of_gpg_that_cannot_be_started_beforehand_does_not_stop_a_restore(kept):
    kept.on()
    before, made = kept.state(), kept.backup()
    kept.change()
    kept.stand_in("gpgconf", '#!/bin/sh\ncase "$*" in *--launch*|*--create-socketdir*) exit 1 ;; esac\nexec REAL "$@"\n'
                  .replace("REAL", shutil.which("gpgconf")))
    kept.back_to(made)  # gpg starts its helper itself, as it did before
    assert kept.state() == before


def test_an_archive_that_is_not_whole_is_named_with_what_gpg_said(kept):
    kept.on()
    made = kept.kept_in / kept.backup()
    altered(made, "workspace.tar.gpg")
    err = kept.do("restore", str(made), "--yes", given=WORDS + "\n")[2]
    assert "not whole (workspace: " in err and " expected). Nothing was changed. gpg said: gpg: " in err


def altered(made, file, at=-200):
    data = bytearray((made / file).read_bytes())
    data[at] ^= 1
    (made / file).write_bytes(data)
    resum(made)


@pytest.mark.parametrize("fault, said", [
    (lambda made: altered(made, "workspace.tar.gpg"), "not whole"),
    (lambda made: altered(made, "core.tar.gpg"), "not whole"),
    (lambda made: ((made / "core.tar.gpg").write_bytes((made / "core.tar.gpg").read_bytes()[:-3000]), resum(made)), "not whole"),
    (lambda made: altered(made, "komet-hub.env.gpg", -30), "settings cannot be opened"),
    (lambda made: altered(made, "contents.txt.gpg", -30), "does not open"),
    (lambda made: ((made / "key.asc").write_text("no key"), resum(made)), "key in this backup cannot be read"),
    (lambda made: (made / "key.asc").unlink(), "key.asc is missing"),
    (lambda made: (made / "core.tar.gpg").write_bytes(b""), "damaged"),
])
def test_an_encrypted_backup_that_is_damaged_changes_nothing_also_when_its_checksums_were_made_again(kept, fault, said):
    kept.on()
    made = kept.kept_in / kept.backup()
    kept.change()
    fault(made)
    before, stops = kept.state(), kept.stops()
    code, _, err = kept.do("restore", str(made), "--yes", given=WORDS + "\n")
    assert code == 1 and said in err and kept.state() == before and kept.running() and kept.stops() == stops and len(kept.names()) == 1


def test_a_plain_backup_from_before_is_still_taken_and_asks_for_nothing(kept):
    before, made = kept.state(), kept.backup()
    kept.on()
    kept.change()
    kept.back_to(made, words="")
    assert kept.state() == before
    kept.change()
    damage_byte(kept.kept_in / made)
    assert "damaged" in kept.do("restore", made, "--yes")[2]


def test_another_passphrase_is_for_the_backups_to_come_and_the_older_ones_keep_theirs(kept):
    kept.on()
    first = kept.backup()
    assert kept.typed(["short", "short"], "backup", "passphrase")[0] == 1
    kept.back_to(kept.backup())  # the refused one changed nothing
    code, out, err = kept.typed(["another one entirely", "another one entirely"], "backup", "passphrase")
    assert code == 0 and "only with that" in out, err
    second = kept.backup()
    assert kept.do("restore", second, "--yes", given=WORDS + "\n")[0] == 1
    kept.back_to(second, words="another one entirely")
    kept.back_to(first)
    assert len(list(kept.vault.glob("key-*"))) == 1


def test_a_key_that_is_gone_makes_no_unencrypted_backup(kept):
    kept.on()
    for file in kept.vault.glob("key-*/public.gpg"):
        file.unlink()
    for words in (("backup",), ("backup", "daily", "run")):
        code, _, err = kept.do(*words)
        assert code == 1 and "its key is gone" in err and kept.names() == [] and kept.running()
    assert "its key is gone" in kept.log("notify-send")


# ---- every day --------------------------------------------------------------------------------------------------
def test_one_is_made_once_a_day_and_at_once_after_days_without_the_computer(kept):
    kept.on()
    assert kept.daily()[0] == 0 and len(kept.names()) == 1 and kept.names()[0].endswith("-daily") and kept.running()
    asked = len(kept.asked())
    assert kept.daily() == (0, "", "") and len(kept.asked()) == asked  # a look that finds nothing to do asks docker nothing
    kept.yesterday(3)
    assert kept.daily()[0] == 0 and len(kept.names()) == 2
    assert "off" in kept.do("backup", "daily", "off")[1]
    kept.yesterday(3)
    assert kept.daily() == (0, "", "") and len(kept.names()) == 2 and "disable -q --now komet-backup-stand-in.timer" in kept.log("systemctl")
    assert list((kept.home / "config/systemd/user").iterdir()) == []


@pytest.mark.parametrize("now, made, failed, soon, due", [
    ("2026-12-27 03:29", "2026-12-26 03:31", "", "", False),
    ("2026-12-27 03:31", "2026-12-26 03:31", "", "", True),
    ("2026-12-27 03:46", "2026-12-27 03:32", "", "", False),
    ("2026-12-27 21:00", "2026-12-26 21:10", "", "", True),   # late yesterday does not count for today
    ("2026-12-27 01:00", "2026-12-25 04:00", "", "", True),   # yesterday's was missed: not left until 03:30
    ("2026-12-27 05:00", "2026-12-26 04:00", "2026-12-27 03:31", "", False),  # failed a moment ago
    ("2026-12-27 09:32", "2026-12-26 04:00", "2026-12-27 03:31", "", True),
    ("2026-12-27 05:00", "2026-12-26 04:00", "2026-12-27 03:31", "1", True),  # the disk may be there by now
])
def test_when_one_is_due(tmp_path, now, made, failed, soon, due):
    (tmp_path / "vault").mkdir()
    at = {name: subprocess.run(["date", "-d", value, "+%s"], capture_output=True, text=True, check=True).stdout.strip()
          for name, value in (("now", now), ("made_at", made), ("failed_at", failed)) if value}
    for name, value in {**at, "daily": "on", "soon": soon}.items():
        (tmp_path / "vault" / name).write_text(value + "\n")
    script = f'''KOMET_HOME={tmp_path}; ENV_FILE=/dev/null; . {Path(__file__).resolve().parents[3]}/scripts/hub/komet-backup.sh
date() {{ case "$*" in +%s) echo {at["now"]} ;; *today*) command date -d "{now[:10]} 03:30" +%s ;;
*yesterday*) command date -d "{now[:10]} 03:30 1 day ago" +%s ;; esac; }}
daily_due'''
    assert (subprocess.run(["bash", "-euo", "pipefail", "-c", script], check=False).returncode == 0) is due


def test_a_running_turn_is_never_cut_off_and_the_backup_is_made_when_it_has_ended(kept):
    kept.on()
    kept.note("turns", "1")
    code, out, _ = kept.daily()
    assert code == 0 and "Not now" in out and kept.names() == [] and kept.running() and kept.log("notify-send") == ""
    assert "still to be made" in kept.do("status")[1] and not any(line.endswith("stop komet-engine") for line in kept.asked())
    (kept.vault / "on_at").write_text(f"{int(time.time()) - 3 * 86400}\n")  # and so for three days: then it is said
    kept.daily()
    kept.daily()
    assert kept.log("notify-send").count("There has been none since") == 1
    kept.note("turns", "0")
    assert (kept.komet / "said/daily.json").read_text() == '{"on": true, "failed": 0}\n'   # what the page's Settings is told
    assert kept.daily()[0] == 0 and len(kept.names()) == 1 and "still to be made" not in kept.do("status")[1]


def test_docker_that_is_not_up_yet_and_another_command_at_work_are_waited_for(kept):
    kept.on()
    kept.note("no-docker")
    code, out, _ = kept.daily()
    assert code == 0 and "Docker is not running" in out and kept.log("notify-send") == ""
    (kept.stub / "no-docker").unlink()
    holder = subprocess.Popen(["flock", "-s", str(kept.komet / ".komet-hub.lock"), "-c", "echo held; read x"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    assert holder.stdout.readline() == "held\n"
    assert kept.daily() == (0, "", "") and kept.names() == [] and "on, encrypted" in kept.do("backup", "daily")[1]
    holder.communicate("\n", timeout=10)
    assert kept.daily()[0] == 0 and len(kept.names()) == 1


def full(size):
    """A disk that takes no more after so many bytes: the writing itself fails, as it does when another program filled it."""
    def limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (size, size))
    return limit


def test_a_disk_that_fills_up_while_it_is_written_leaves_no_half_backup_and_is_said(kept):
    (kept.work / "big.bin").write_bytes(os.urandom(3_000_000))
    kept.on()
    before = kept.state()
    code, _, err = kept.daily(preexec_fn=full(1_000_000))
    assert code == 1 and "could not be copied whole" in err and kept.running() and kept.state() == before
    assert kept.names() == [] and "could not be copied whole" in kept.log("notify-send")
    assert "THE LAST TRY FAILED" in kept.do("status")[1] and not (kept.komet / "said/backup.json").exists()
    told = (kept.komet / "said/daily.json").read_text()   # the page learns that it failed, not why: that can name a folder
    assert '"failed": 0}' not in told and "copied" not in told and str(kept.home) not in told
    assert kept.daily() == (0, "", "") and kept.log("notify-send").count("\n") == 1  # not again every quarter of an hour
    (kept.vault / "failed_at").write_text("1\n")
    assert kept.daily()[0] == 0 and "FAILED" not in kept.do("status")[1]


def test_too_little_room_is_seen_before_anything_is_stopped(kept):
    kept.on()
    kept.stand_in("df", "#!/bin/sh\necho Avail\necho 1000\n")
    stops = kept.stops()
    assert "not enough room" in kept.daily()[2] and kept.stops() == stops and "not enough room" in kept.log("notify-send")


def test_without_a_desktop_the_failure_is_still_kept_for_status(kept):
    kept.on()
    kept.note("fail-notify-send")
    kept.note("half-tar")
    assert kept.daily()[0] == 1 and "THE LAST TRY FAILED" in kept.do("status")[1]


def test_the_other_disk_that_is_away_is_named_and_nothing_goes_anywhere_else(kept):
    disk = kept.root / "a disk"
    disk.mkdir()
    kept.on(str(disk))
    assert kept.daily()[0] == 0 and [name for name in kept.names(disk) if name.endswith("-daily")]
    disk.rename(kept.root / "unplugged")
    disk.mkdir()  # the empty place a disk leaves behind is still a folder
    kept.yesterday()
    stops = kept.stops()
    code, _, err = kept.daily()
    assert code == 1 and "The other disk is not there" in err and kept.names(disk) == [] and not kept.kept_in.exists() and kept.stops() == stops
    assert "The other disk is not there" in kept.log("notify-send") and "The other disk is not there" in kept.do("status")[1]
    disk.rmdir()
    assert kept.daily()[0] == 1 and not disk.exists() and kept.log("notify-send").count("\n") == 1
    (kept.root / "unplugged").rename(disk)
    assert kept.daily()[0] == 0  # at the next look, not after hours
    made = [name for name in kept.names(disk) if name.endswith("-daily")]
    assert len(made) == 2 and made[0] in kept.do("restore")[1]
    kept.back_to(made[0])  # on a failure it says what the command said


def test_the_newest_seven_daily_ones_stay_and_nothing_else_is_ever_removed(kept):
    kept.on()
    by_hand = Path(kept.backup()).name
    kept.daily()
    real = next(path for path in kept.kept_in.iterdir() if path.name.endswith("-daily"))
    for day in range(10, 20):
        shutil.copytree(real, kept.kept_in / f"komet-202601{day}-033000-0123456-daily")
    others = {}
    for name in ("komet-20250101-033000-0123456", "komet-20250102-033000-0123456-before-restore", "komet-20250103-033000-0123456-daily",
                 "komet-20250104-033000-0123456-daily", "komet-20250105-033000-0123456-daily", "komet-mine-daily", "hub-20250101-000000-abc.tar"):
        others[name] = kept.kept_in / name
        shutil.copytree(real, others[name])
    text = (real / "backup.txt").read_text()
    others["komet-20250103-033000-0123456-daily"].joinpath("backup.txt").write_text(text.replace("daily=", "daily=0"))  # another KOMET's
    others["komet-20250104-033000-0123456-daily"].joinpath("letter.txt").write_text("the person put this here")
    others["komet-20250105-033000-0123456-daily"].joinpath("backup.txt").unlink()  # it no longer says whose it is
    elsewhere = kept.root / "elsewhere"
    shutil.copytree(real, elsewhere)
    (kept.kept_in / "komet-20250106-033000-0123456-daily").symlink_to(elsewhere)
    kept.yesterday()
    assert kept.daily()[0] == 0
    names = kept.names()
    assert {*others, by_hand, "komet-20250106-033000-0123456-daily"} <= set(names) and kept.names(elsewhere) == LOCKED
    assert len(kept.names(others["komet-20250104-033000-0123456-daily"])) == len(LOCKED) + 1
    own = [name for name in names if name.startswith("komet-202") and name.endswith("-daily") and not name.startswith("komet-2025")]
    assert len(own) == 7 and own[0] == "komet-20260115-033000-0123456-daily" and real.name in own


def test_a_failed_day_removes_nothing(kept):
    kept.on()
    kept.daily()
    real = kept.kept_in / kept.names()[0]
    for day in range(10, 20):
        shutil.copytree(real, kept.kept_in / f"komet-202601{day}-033000-0123456-daily")
    kept.note("half-tar")
    kept.yesterday()
    assert kept.daily()[0] == 1 and len(kept.names()) == 11


# ---- what the page is told --------------------------------------------------------------------------------------
def test_the_page_learns_when_the_last_one_was_made_and_whether_it_is_encrypted(kept):
    said = kept.komet / "said"
    assert last_backup(said) is None
    kept.backup()
    assert last_backup(said)["encrypted"] is False and abs(last_backup(said)["made"] - time.time()) < 60
    kept.on()
    kept.daily()
    assert last_backup(said)["encrypted"] is True and set(json.loads((said / "backup.json").read_text())) == {"made", "encrypted"}
    assert stat.S_IMODE((said / "backup.json").stat().st_mode) == 0o644 and stat.S_IMODE(said.stat().st_mode) == 0o755


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"made": "<b>", "encrypted": true}',
                                  '{"made": 1e400, "encrypted": true}', '{"made": -5, "encrypted": true}',
                                  '{"made": true, "encrypted": true}', '{"made": 5, "encrypted": "yes"}', "[" * 1000,
                                  '{"made": 5, "encrypted": true}' + " " * 2000 + "x"])
def test_a_file_that_is_not_what_komet_writes_says_nothing_but_the_words_it_should(tmp_path, text):
    (tmp_path / "backup.json").write_text(text)
    said = last_backup(tmp_path)
    assert said is None or said == {"made": 5, "encrypted": True}


def test_a_link_a_pipe_or_a_folder_in_its_place_is_not_read(tmp_path):
    good = tmp_path / "elsewhere.json"
    good.write_text('{"made": 5, "encrypted": true}')
    (tmp_path / "backup.json").symlink_to(good)
    assert last_backup(tmp_path) is None
    (tmp_path / "backup.json").unlink()
    os.mkfifo(tmp_path / "backup.json")
    assert last_backup(tmp_path) is None
    (tmp_path / "backup.json").unlink()
    (tmp_path / "backup.json").mkdir()
    assert last_backup(tmp_path) is None
    good.rename(tmp_path / "x")
    (tmp_path / "backup.json").rmdir()
    (tmp_path / "x").rename(tmp_path / "backup.json")
    assert last_backup(tmp_path) == {"made": 5, "encrypted": True}
