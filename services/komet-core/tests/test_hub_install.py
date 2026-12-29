"""komet-hub.sh install, update and back: the installed copy at KOMET_HOME/app, moved by the script alone, with a way back.

The real script runs against a small repository made here, with stand-ins for docker and curl: what is tested is which
commit the installed copy is at, what points at it, and what happens when a new version does not start."""
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
PARTS = ["scripts/hub/komet-hub.sh", "compose/docker-compose.hub.yml", "desktop/komet_window.py", "overlay/komet-icon.svg", "cli/komet.py",
         "scripts/hub/komet-backup.sh"]  # `status` says how the daily backups stand
DOCKER = """#!/usr/bin/env bash
# Stands in for docker: writes down what it was asked, and fails `up` while the installed copy is at the commit in fail-up.
printf '%s\\n' "$*" >> "$STUB/docker.log"
case " $* " in
  *" ollama show komet-gemma-"*) [ ! -f "$STUB/no-alias" ] || exit 1 ;;
  *" exec -T komet-engine python "*) [ ! -f "$STUB/turns" ] || cat "$STUB/turns" ;;
  *" python -m komet.hub.working "*) [ ! -f "$STUB/beginning" ] || cat "$STUB/beginning" ;;
  *" up -d --build "*)
    if [ -f "$STUB/fail-up" ] && [ "$(git -C "$KOMET_HOME/app" rev-parse HEAD)" = "$(cat "$STUB/fail-up")" ]; then exit 1; fi ;;
  *" --entrypoint tar "*) [ ! -f "$STUB/fail-tar" ] || exit 1; printf 'copy' ;;
esac
exit 0
"""
CURL = """#!/usr/bin/env bash
# Stands in for curl: answers for the hub's page, and for a fetch (-o) writes what the test put under $STUB/fetch.
out=""; url=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; http*) url="$1" ;; esac; shift; done
if [ -n "$out" ] && [ "$out" != /dev/null ]; then
  printf '%s\\n' "$url" >> "$STUB/curl.log"
  [ -f "$STUB/fetch/$(basename "$url")" ] || exit 22
  cp "$STUB/fetch/$(basename "$url")" "$out"; exit 0
fi
[ ! -f "$STUB/no-answer" ] || exit 7
exit 0
"""


class Bench:
    def __init__(self, tmp_path):
        self.root, self.source, self.home, self.stub = tmp_path, tmp_path / "source", tmp_path / "home", tmp_path / "stub"
        self.komet, self.app = self.home / "Komet", self.home / "Komet" / "app"
        self.stub.mkdir()
        self.home.mkdir()
        for name, text in (("docker", DOCKER), ("curl", CURL)):
            (self.stub / name).write_text(text, encoding="utf-8")
            (self.stub / name).chmod(stat.S_IRWXU)
        for part in PARTS:
            (self.source / part).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(REPO / part, self.source / part)
        who = {f"GIT_{role}_{what}": value for role in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "KOMET"), ("EMAIL", "komet@example.org"))}
        self.env = {**os.environ, **who, "HOME": str(self.home), "XDG_DATA_HOME": str(self.home / "share"), "KOMET_HOME": str(self.komet),
                    "STUB": str(self.stub), "PATH": f"{self.stub}:{os.environ['PATH']}", "KOMET_HUB_START_WAIT": "1",
                    "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig")}
        self.git(self.source, "init", "-q", "-b", "main")
        self.first = self.commit("first")

    def git(self, where, *words):
        done = subprocess.run(["git", "-C", str(where), *words], capture_output=True, text=True, env=self.env, timeout=60)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def commit(self, text):
        (self.source / "VERSION").write_text(text + "\n", encoding="utf-8")
        self.git(self.source, "add", "-A")
        self.git(self.source, "commit", "-q", "-m", text)
        return self.git(self.source, "rev-parse", "HEAD")

    def run(self, *words, script=None):
        script = script or self.source / "scripts/hub/komet-hub.sh"
        done = subprocess.run(["bash", str(script), *words], capture_output=True, text=True, env=self.env, timeout=120)
        return done.returncode, done.stdout, done.stderr

    def installed(self, *words):
        return self.run(*words, script=self.app / "scripts/hub/komet-hub.sh")

    def at(self):
        return self.git(self.app, "rev-parse", "HEAD")

    def asked(self):
        log = self.stub / "docker.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


@pytest.fixture
def bench(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is needed")
    return Bench(tmp_path)


def test_install_makes_a_copy_of_its_own_and_points_the_command_and_the_menu_at_it(bench):
    code, out, err = bench.run("install")
    assert code == 0, err
    assert bench.at() == bench.first and "KOMET is installed at" in out
    assert bench.git(bench.app, "status", "--porcelain") == "" and bench.git(bench.app, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"  # detached
    assert any(f"{bench.app}/compose/docker-compose.hub.yml up -d --build" in line for line in bench.asked())  # started from the copy
    assert os.readlink(bench.home / ".local/bin/komet") == str(bench.app / "cli/komet.py")
    assert f'Exec=bash "{bench.app}/scripts/hub/komet-hub.sh" open\n' in (bench.home / "share/applications/komet.desktop").read_text(encoding="utf-8")
    terminal = (bench.home / "share/applications/komet-terminal.desktop").read_text(encoding="utf-8")
    assert f'Exec=python3 "{bench.app}/cli/komet.py"\n' in terminal and "Terminal=true\n" in terminal and "Name=KOMET Terminal\n" in terminal
    assert not (bench.komet / "app.previous").exists()
    assert stat.S_IMODE((bench.komet / "komet-hub.env").stat().st_mode) == 0o600
    code, out, _ = bench.run("install")
    assert code == 0 and "already" in out
    # An install whose first start failed is finished by running it again: the copy is there, so it is started and linked.
    (bench.home / ".local/bin/komet").unlink()
    before = len(bench.asked())
    code, out, _ = bench.run("install")
    assert code == 0 and "already" in out and any(" up -d --build" in line for line in bench.asked()[before:])
    assert os.readlink(bench.home / ".local/bin/komet") == str(bench.app / "cli/komet.py")
    code, _, err = bench.installed("install")
    assert code == 1 and "This is the installed copy" in err


def test_the_page_is_told_which_version_was_started_and_whether_it_is_the_installed_one(bench):
    told = lambda: json.loads((bench.komet / "said/version.json").read_text(encoding="utf-8"))  # noqa: E731
    day = bench.git(bench.source, "log", "-1", "--format=%cs")
    assert bench.run("up")[0] == 0 and told() == {"commit": bench.first[:7], "date": day, "installed": False}
    assert bench.run("install")[0] == 0 and told() == {"commit": bench.first[:7], "date": day, "installed": True}
    second = bench.commit("second")
    bench.git(bench.app, "remote", "add", "origin", str(bench.source))  # the test's source has no origin of its own
    assert bench.installed("update")[0] == 0 and told()["commit"] == second[:7]
    assert bench.installed("back")[0] == 0 and told()["commit"] == bench.first[:7]
    (bench.stub / "no-answer").touch()  # the newer one does not start and the old one is put back: the page names the old one
    assert bench.installed("update")[0] == 1 and told()["commit"] == bench.first[:7]


def test_a_newer_commit_is_installed_with_a_copy_of_the_data_and_a_way_back(bench):
    assert bench.run("install")[0] == 0
    (bench.komet / "data/core/hub").mkdir(parents=True)
    second = bench.commit("second")
    code, out, err = bench.run("install")
    assert code == 0, err
    assert bench.at() == second and (bench.komet / "app.previous").read_text().strip() == bench.first and "To return to it" in out
    kept = list((bench.komet / "backups").glob("hub-*.tar"))
    assert len(kept) == 1 and kept[0].read_text() == "copy" and stat.S_IMODE(kept[0].stat().st_mode) == 0o600
    asked = bench.asked()
    stop = max(n for n, line in enumerate(asked) if line.endswith("stop komet-core"))
    copy = max(n for n, line in enumerate(asked) if "--entrypoint tar" in line)
    assert "--exclude=hub/keep" in asked[copy] and ":/data:ro" in asked[copy] and stop < copy < len(asked) - 1  # stopped, copied, then started
    code, out, err = bench.installed("back")
    assert code == 0, err
    assert bench.at() == bench.first and (bench.komet / "app.previous").read_text().strip() == second
    assert bench.installed("back")[0] == 0 and bench.at() == second  # and back again


def test_update_takes_the_newest_main_from_where_the_install_came_from(bench):
    assert bench.run("install")[0] == 0
    bench.git(bench.app, "remote", "add", "origin", str(bench.source))  # the test's source has no origin of its own
    code, out, _ = bench.installed("update")
    assert code == 0 and "nothing newer" in out
    second = bench.commit("second")
    bench.git(bench.source, "tag", "v2")
    third = bench.commit("third")
    code, out, err = bench.installed("update")
    assert code == 0, err
    assert bench.at() == third and (bench.komet / "app.previous").read_text().strip() == bench.first
    assert bench.installed("update", "v2")[0] == 0 and bench.at() == second  # a named version, also an older one
    code, _, err = bench.installed("update", "no-such-version")
    assert code == 1 and "no such version" in err and bench.at() == second


def test_a_version_that_does_not_start_is_taken_back_and_the_old_one_runs(bench):
    assert bench.run("install")[0] == 0
    bad = bench.commit("does not start")
    (bench.stub / "fail-up").write_text(bad, encoding="utf-8")
    before = len(bench.asked())
    code, out, err = bench.run("install")
    assert code == 1 and "did not start" in err and "again and running" in err and "your data was not changed" in err
    assert bench.at() == bench.first and not (bench.komet / "app.previous").exists()
    ups = [line for line in bench.asked()[before:] if " up -d --build" in line]
    assert len(ups) == 2  # the new one tried, the old one started again
    assert os.readlink(bench.home / ".local/bin/komet") == str(bench.app / "cli/komet.py")


def test_a_version_whose_hub_does_not_answer_is_taken_back_too(bench):
    assert bench.run("install")[0] == 0
    bench.commit("starts but never answers")
    (bench.stub / "no-answer").write_text("", encoding="utf-8")
    code, _, err = bench.run("install")
    assert code == 1 and "did not start" in err and "either" in err and bench.at() == bench.first  # nothing answers in this test, so it says so


def test_nothing_moves_when_the_data_cannot_be_copied_or_the_copy_was_edited(bench):
    assert bench.run("install")[0] == 0
    (bench.komet / "data/core/hub").mkdir(parents=True)
    bench.commit("second")
    (bench.stub / "fail-tar").write_text("", encoding="utf-8")
    code, _, err = bench.run("install")
    assert code == 1 and "nothing was changed" in err and bench.at() == bench.first and list((bench.komet / "backups").glob("*.tar")) == []
    (bench.stub / "fail-tar").unlink()
    (bench.app / "cli/komet.py").write_text("# edited by hand\n", encoding="utf-8")
    for words in (("install",), ("back",)):
        code, _, err = bench.run(*words)
        assert code == 1 and ("not edited by hand" in err or "no earlier version" in err) and bench.at() == bench.first
    (bench.source / "cli/komet.py").write_text("# not committed\n", encoding="utf-8")
    code, _, err = bench.run("install")
    assert code == 1 and "not committed" in err


def test_only_the_five_newest_copies_of_the_data_are_kept(bench):
    assert bench.run("install")[0] == 0
    (bench.komet / "data/core/hub").mkdir(parents=True)
    (bench.komet / "backups").mkdir()
    for n in range(7):
        old = bench.komet / "backups" / f"hub-2026010{n}-000000-abc.tar"
        old.write_text("old", encoding="utf-8")
        os.utime(old, (1_700_000_000 + n, 1_700_000_000 + n))
    bench.commit("second")
    assert bench.run("install")[0] == 0
    kept = sorted(p.name for p in (bench.komet / "backups").glob("hub-*.tar"))
    assert len(kept) == 5 and kept[:4] == [f"hub-2026010{n}-000000-abc.tar" for n in (3, 4, 5, 6)]


def test_update_release_takes_the_newest_release_and_never_an_older_state(bench):
    assert bench.run("install")[0] == 0
    bench.git(bench.app, "remote", "add", "origin", str(bench.source))
    code, _, err = bench.installed("update", "release")
    assert code == 1 and "no release" in err
    bench.git(bench.source, "tag", "v1.9.0")
    code, out, _ = bench.installed("update", "release")
    assert code == 0 and "nothing newer" in out
    second = bench.commit("second")
    bench.git(bench.source, "tag", "v1.10.0")
    third = bench.commit("third")  # not released
    bench.git(bench.source, "tag", "v2-try")
    assert bench.installed("update", "release")[0] == 0 and bench.at() == second
    assert bench.installed("update")[0] == 0 and bench.at() == third
    code, out, _ = bench.installed("update", "release")
    assert code == 0 and "nothing newer" in out and bench.at() == third


def test_update_and_back_say_so_when_there_is_nothing_to_do(bench):
    code, _, err = bench.run("update")
    assert code == 1 and "not installed yet" in err
    assert bench.run("install")[0] == 0
    code, _, err = bench.installed("back")
    assert code == 1 and "no earlier version" in err
    code, _, err = bench.installed("update")
    assert code == 1 and "nowhere to fetch from" in err


def test_the_agents_internet_is_switched_on_and_off_and_remembered(bench):
    env = bench.komet / "komet-hub.env"
    assert bench.run("up")[0] == 0 and "KOMET_HUB_INTERNET=0" in env.read_text() and "internet.yml" not in bench.asked()[-1]
    assert "is off" in bench.run("internet")[1]
    code, out, _ = bench.run("internet", "on")
    made = [line for line in bench.asked() if " up -d --build" in line][-1]
    assert code == 0 and "public web addresses" in out and "KOMET_HUB_INTERNET=1" in env.read_text() and "KOMET_HUB_INTERNET=0" not in env.read_text()
    assert "docker-compose.hub.internet.yml up -d --build --remove-orphans" in made
    assert "is on" in bench.run("internet")[1]
    bench.run("up")  # a later start, and so an update, keeps the way out
    assert "docker-compose.hub.internet.yml up -d" in [line for line in bench.asked() if " up -d --build" in line][-1]
    code, out, _ = bench.run("internet", "off")
    made = [line for line in bench.asked() if " up -d --build" in line][-1]
    assert code == 0 and "no way out" in out and "KOMET_HUB_INTERNET=0" in env.read_text() and "internet.yml" not in made
    assert "--remove-orphans" in made  # the proxy's container goes with the way out
    assert bench.run("internet", "maybe")[0] == 1 and env.read_text().count("KOMET_HUB_INTERNET=") == 1
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_the_agents_browser_is_switched_on_and_off_and_remembered(bench):
    env = bench.komet / "komet-hub.env"
    assert bench.run("up")[0] == 0 and "KOMET_HUB_BROWSER" not in env.read_text()  # off unless turned on
    assert "browser is off" in bench.run("browser")[1]
    ups = len([line for line in bench.asked() if " up -d --build" in line])
    code, out, _ = bench.run("browser", "on")
    assert code == 0 and "its own browser now" in out and "KOMET_HUB_BROWSER=1" in env.read_text()
    assert len([line for line in bench.asked() if " up -d --build" in line]) == ups + 1  # the gateway is made again and told
    assert "browser is on" in bench.run("browser")[1]
    assert bench.run("up")[0] == 0 and "KOMET_HUB_BROWSER=1" in env.read_text()  # a later start, and so an update, keeps it
    code, out, _ = bench.run("browser", "off")
    assert code == 0 and "no browser now" in out and "KOMET_HUB_BROWSER=0" in env.read_text() and "KOMET_HUB_BROWSER=1" not in env.read_text()
    assert bench.run("browser", "maybe")[0] == 1 and env.read_text().count("KOMET_HUB_BROWSER=") == 1
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_the_context_is_128k_unless_another_is_chosen_and_the_choice_is_remembered(bench):
    env, models = bench.komet / "komet-hub.env", bench.komet / "models"
    (bench.stub / "no-alias").write_text("")  # the model server has no alias yet: each one asked for is made
    assert bench.run("up")[0] == 0 and "KOMET_HUB_CONTEXT" not in env.read_text()
    assert (models / "Modelfile.komet-gemma-128k").read_text() == "FROM gemma4:26b-a4b-it-qat\nPARAMETER num_ctx 131072\nPARAMETER num_batch 2048\n"
    assert any("ollama create komet-gemma-128k -f /models/Modelfile.komet-gemma-128k" in line for line in bench.asked())
    assert "128K tokens at a time (komet-gemma-128k)" in bench.run("context")[1]
    code, out, _ = bench.run("context", "256k")
    assert code == 0 and "up to 256k tokens" in out and "KOMET_HUB_CONTEXT=262144\n" in env.read_text()
    assert (models / "Modelfile.komet-gemma-256k").read_text() == "FROM gemma4:26b-a4b-it-qat\nPARAMETER num_ctx 262144\nPARAMETER num_batch 2048\n"
    assert any("ollama create komet-gemma-256k " in line for line in bench.asked())
    assert " up -d --build --remove-orphans" in [line for line in bench.asked() if " up -d" in line][-1]  # the gateway is told
    assert "256K tokens at a time (komet-gemma-256k)" in bench.run("context")[1]
    bench.run("up")  # a later start, and so an update, keeps the choice
    asked = bench.asked()
    last_start = max(number for number, line in enumerate(asked) if " up -d" in line)
    later = asked[last_start:]
    assert any("ollama show komet-gemma-256k" in line for line in later) and not any("komet-gemma-128k" in line for line in later)
    assert bench.run("context", "64k")[0] == 0 and env.read_text().count("KOMET_HUB_CONTEXT=") == 1 and "KOMET_HUB_CONTEXT=65536" in env.read_text()
    for bad in ("1m", "100k", "262144", "-1"):
        assert bench.run("context", bad)[0] == 1
    assert "KOMET_HUB_CONTEXT=65536" in env.read_text() and stat.S_IMODE(env.stat().st_mode) == 0o600


@pytest.mark.parametrize("gib, line", [(125, "KOMET_CONVERSATION_RAM_MIB=49152"), (96, "KOMET_CONVERSATION_RAM_MIB=49152"), (95, None), (31, None)])
def test_memory_for_conversations_already_read_is_given_only_where_the_computer_has_it(bench, gib, line):
    meminfo, env = bench.root / "meminfo", bench.komet / "komet-hub.env"
    meminfo.write_text(f"MemTotal:       {gib * 1024 * 1024} kB\nMemFree:        1000 kB\n", encoding="utf-8")
    bench.env["KOMET_MEMINFO"] = str(meminfo)
    assert bench.run("up")[0] == 0
    found = [text for text in env.read_text().splitlines() if text.startswith("KOMET_CONVERSATION_RAM_MIB=")]
    assert found == ([line] if line else [])
    assert bench.run("up")[0] == 0 and env.read_text().count("KOMET_CONVERSATION_RAM_MIB=") == len(found)  # written once


def test_a_figure_already_chosen_for_that_memory_is_left_alone_and_a_computer_that_cannot_say_gets_none(bench):
    meminfo, env = bench.root / "meminfo", bench.komet / "komet-hub.env"
    bench.env["KOMET_MEMINFO"] = str(bench.root / "missing")
    assert bench.run("up")[0] == 0 and "KOMET_CONVERSATION_RAM_MIB" not in env.read_text()
    with env.open("a", encoding="utf-8") as file:
        file.write("KOMET_CONVERSATION_RAM_MIB=16384\n")
    meminfo.write_text(f"MemTotal:       {125 * 1024 * 1024} kB\n", encoding="utf-8")
    bench.env["KOMET_MEMINFO"] = str(meminfo)
    assert bench.run("up")[0] == 0
    assert [text for text in env.read_text().splitlines() if "CONVERSATION_RAM" in text] == ["KOMET_CONVERSATION_RAM_MIB=16384"]


def test_with_sudo_nothing_is_made_and_nothing_is_started(bench):
    # Without this check `sudo komet-hub.sh remote on` would make an empty KOMET under root's home and start it in place of the person's.
    (bench.stub / "id").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (bench.stub / "id").chmod(stat.S_IRWXU)
    (bench.stub / "stat").write_text('#!/bin/sh\ncase "$2" in %u) echo 1000 ;; %U) echo somebody ;; esac\n', encoding="utf-8")
    (bench.stub / "stat").chmod(stat.S_IRWXU)
    for words in (("remote", "on"), ("up",), ("install",), ("backup",), ("status",)):
        code, _, err = bench.run(*words)
        assert code == 1 and "without sudo" in err and "somebody" in err, words
    assert not (bench.stub / "docker.log").exists() and not bench.komet.exists()


def test_an_install_that_is_roots_own_is_left_to_root(bench):
    (bench.stub / "id").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (bench.stub / "id").chmod(stat.S_IRWXU)
    (bench.stub / "stat").write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
    (bench.stub / "stat").chmod(stat.S_IRWXU)
    assert "without sudo" not in bench.run("nothing-like-this")[2]


RESTARTS = [("update",), ("back",), ("team", "on"), ("tasks", "off"), ("internet", "off"), ("browser", "on"),
            ("remote", "off"), ("context", "64k")]


def ready_to_move(bench):
    """An installed KOMET with an earlier version to go back to and a newer one to update to."""
    assert bench.run("install")[0] == 0
    bench.git(bench.app, "remote", "add", "origin", str(bench.source))
    bench.commit("second")
    assert bench.installed("update")[0] == 0
    bench.commit("third")
    return bench.at(), (bench.komet / "komet-hub.env").read_text()


@pytest.mark.parametrize("words", RESTARTS, ids=" ".join)
def test_what_restarts_komet_is_refused_while_it_is_working_and_changes_nothing(bench, words):
    # Otherwise an update would stop a turn a person has only just sent.
    at, env = ready_to_move(bench)
    (bench.stub / "turns").write_text("2\n", encoding="utf-8")
    before = len(bench.asked())
    code, _, err = bench.installed(*words)
    assert code == 1 and "working in 2 conversation(s)" in err and "--now" in err
    assert bench.at() == at and (bench.komet / "komet-hub.env").read_text() == env
    assert not [line for line in bench.asked()[before:] if " stop " in line or " up -d" in line]


@pytest.mark.parametrize("words, turns", [(("update",), "0"), (("update",), ""), (("team", "on"), "0"),
                                          (("update", "--now"), "2"), (("team", "on", "--now"), "2")])
def test_nobody_at_work_an_engine_that_does_not_answer_or_now_lets_it_go_on(bench, words, turns):
    at, _ = ready_to_move(bench)
    (bench.stub / "turns").write_text(turns, encoding="utf-8")
    code, _, err = bench.installed(*words)
    assert code == 0, err
    assert (bench.at() != at) if words[0] == "update" else "KOMET_HUB_TEAM=1" in (bench.komet / "komet-hub.env").read_text()


@pytest.mark.parametrize("words", RESTARTS, ids=" ".join)
def test_a_conversation_that_is_only_just_being_started_counts_too(bench, words):
    # The engine's count is still nought between pressing Send and its first step; komet-core knows of it (komet/hub/working.py).
    at, _ = ready_to_move(bench)
    (bench.stub / "turns").write_text("0\n", encoding="utf-8")
    (bench.stub / "beginning").write_text("1\n", encoding="utf-8")
    before = len(bench.asked())
    code, _, err = bench.installed(*words)
    assert code == 1 and "just beginning in 1 conversation(s)" in err and "--now" in err and bench.at() == at
    assert not [line for line in bench.asked()[before:] if " stop " in line or " up -d" in line]
    (bench.stub / "beginning").write_text("No module named komet.hub.working\n", encoding="utf-8")   # a KOMET from before the question
    assert bench.installed(*words)[0] == 0


def test_asking_which_a_switch_is_and_starting_komet_are_never_refused(bench):
    ready_to_move(bench)
    (bench.stub / "turns").write_text("1", encoding="utf-8")
    for words in (("team",), ("tasks",), ("context",), ("internet",), ("up",), ("status",)):
        assert bench.installed(*words)[0] == 0, words
