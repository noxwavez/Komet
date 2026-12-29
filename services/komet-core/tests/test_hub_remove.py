"""Delete everything: komet-hub.sh remove-everything takes what this install made, by name, and nothing else; and the page's way to it.

The real script runs in a home folder made here, with a stand-in for docker that keeps containers, networks, volumes and
images in a file. What it cannot show is Docker itself, real file owners, a real desktop and systemd: those were looked
at in a Docker inside a container."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time

import pytest
from test_hub_gateway import BROWSER, PASSWORD, cheap_hash, run  # noqa: F401  (cheap_hash is a fixture)
from test_hub_install import CURL, REPO, Bench
from test_hub_remote import NAME, REMOTE
from test_hub_switches import Computer, Page, asked

from komet.hub.door import RemoteDoor

sys.path.insert(0, str(REPO / "scripts" / "hub"))
import komet_switch as computer  # noqa: E402

PROJECT, LABEL = "stand-in", "com.docker.compose.project"
OLLAMA = "ollama/ollama@sha256:668c3d617fb5909328accbb74eb435e2fde5573a6b8227636c6d90fa0abf52b5"
DOCKER = r'''#!/usr/bin/env python3
"""Stands in for docker: the state is $STUB/docker.json, every command goes to $STUB/docker.log."""
import json, os, subprocess, sys
from pathlib import Path
stub, words = Path(os.environ["STUB"]), sys.argv[1:]
with open(stub / "docker.log", "a") as log: log.write(" ".join(words).split("\n")[0] + "\n")
have = json.loads((stub / "docker.json").read_text())
def keep(): (stub / "docker.json").write_text(json.dumps(have))
filters = [words[n + 1] for n, word in enumerate(words) if word == "--filter"]
shape = words[words.index("--format") + 1] if "--format" in words else ""
P, S = "com.docker.compose.project", "com.docker.compose.service"
def fits(item, name=""):
    for one in filters:
        kind, _, rest = one.partition("=")
        if kind == "label":
            key, equal, value = rest.partition("=")
            if key not in item or (equal and item[key] != value): return False
        if kind == "status" and not item.get("running"): return False
        if kind == "ancestor" and item["image"] != rest and item["image"] != image(rest): return False
    return True
def image(ref):
    for one, item in have["images"].items():
        if ref == one or ref in item["tags"] or ref == item.get("digest"): return one
if words[0] == "info": sys.exit(1 if (stub / "no-docker").exists() else 0)
elif words[0] == "ps":
    for name, item in have["containers"].items():
        if fits(item):
            if ".Label \"com.docker.compose.service\"" in shape: print(name, name, item.get(S, ""), sep="\t")
            elif shape: print(name, item.get(P, ""), item.get("com.docker.compose.config-hash", ""), sep="\t")
            else: print(name)
elif words[0] == "inspect": print(have["containers"][words[-1]]["data"])
elif words[0] == "exec": print((stub / "turns").read_text() if (stub / "turns").exists() else "0")
elif words[0] == "compose" and words[-1] == "komet.hub.working": print((stub / "beginning").read_text() if (stub / "beginning").exists() else "0")
elif words[0] == "rm": del have["containers"][words[-1]]; keep()
elif words[:2] in (["network", "ls"], ["volume", "ls"]):
    for name, item in have[words[0] + "s"].items():
        if fits(item): print(name)
elif words[:2] in (["network", "rm"], ["volume", "rm"]):
    if have[words[0] + "s"][words[2]].get("busy"): sys.exit("it is in use")
    del have[words[0] + "s"][words[2]]; keep()
elif words[:2] == ["image", "ls"]:
    for name, item in have["images"].items():
        if fits(item): print(name)
elif words[:2] == ["image", "inspect"]:
    found = image(words[-1])
    if found is None: sys.exit(1)
    item = have["images"][found]
    if "RepoTags" in shape: print("\n".join(item["tags"]) + "\n")
    elif "Size" in shape: print(item["size"])
elif words[:2] == ["image", "rm"]:
    assert "-f" not in words
    found = image(words[2]); item = have["images"][found]
    if any(one["image"] == found for one in have["containers"].values()): sys.exit("in use by a container")
    if words[2] in item["tags"]: item["tags"].remove(words[2])
    if not item["tags"]: del have["images"][found]
    keep()
elif words[0] == "run":
    assert "none" in words and "ALL" in words
    where, _, how = words[words.index("-v") + 1].partition(":/at")
    if not where.startswith("/"): print("5000\t."); sys.exit(0)
    if not how: subprocess.run(["chmod", "-R", "u+rwx", where])   # a container's root may what this user may not
    sys.exit(subprocess.run(["sh", "-c", words[-1]], cwd=where).returncode)
else: sys.exit("unknown: " + " ".join(words))
'''
TAILSCALE = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB/tailscale.log"
case "$*" in
  "status --json") printf '{"BackendState":"Running","Self":{"DNSName":"pc.tail.ts.net."},"CertDomains":["pc.tail.ts.net"]}' ;;
  "serve status --json") cat "$STUB/serve.json" ;;
  "serve --https=443 off") printf '{}' > "$STUB/serve.json" ;;
esac
"""
SYSTEMCTL = "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"$STUB/systemctl.log\"\n"
OURS = '{"TCP":{"443":{"HTTPS":true}},"Web":{"pc.tail.ts.net:443":{"Handlers":{"/":{"Proxy":"http://127.0.0.1:3091"}}}}}'


class House(Bench):
    """An installed KOMET with everything it makes, and beside each thing one of the same kind that is somebody else's."""

    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        for name, text in (("docker", DOCKER), ("curl", CURL), ("tailscale", TAILSCALE), ("systemctl", SYSTEMCTL)):
            (self.stub / name).write_text(text, encoding="utf-8")
            (self.stub / name).chmod(stat.S_IRWXU)
        for part in ("scripts/hub/komet-remove.sh", "scripts/hub/komet_switch.py", "versions.lock"):
            shutil.copy(REPO / part, self.source / part)
        self.commit("whole")
        for name in ("XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
            self.env.pop(name, None)
        self.env |= {"TMPDIR": str(self.home / "tmp"), "PYTHONDONTWRITEBYTECODE": "1"}
        (self.home / "tmp").mkdir()
        self.komet.mkdir()
        self.git(self.root, "clone", "-q", str(self.source), str(self.app))
        self.file = self.komet / "komet-hub.env"
        self.file.write_text(f"KOMET_ENGINE_KEY=secret\nKOMET_HUB_PROJECT={PROJECT}\nKOMET_HUB_REMOTE=1\n")
        for name in ("data/core/hub/accounts.sqlite", "models/blobs/one", "Outputs/Course (abc123)/paper.docx", "backups/komet-backup-1/core.tar",
                     "said/backup.json", "switch/ask/x", "vault/k1/key.asc", ".komet-hub.lock", "app.previous"):
            self.put(self.komet / name)
        (self.komet / "data/core/hub").chmod(0o500)   # stands for a container user's folder
        share, config = self.home / "share", self.home / ".config"
        self.entries = {name: self.put(share / "applications" / name, f'Exec=bash "{self.app}/{path}" open\n') for name, path in
                        (("komet.desktop", "scripts/hub/komet-hub.sh"), ("komet-terminal.desktop", "cli/komet.py"))}
        self.put(share / "icons/hicolor/scalable/apps/komet.svg")
        self.put(share / "Komet/Komet/QtWebEngine/Komet/Cookies")
        self.put(self.home / ".cache/Komet/Komet/QtWebEngine/Komet/x")
        self.put(config / "Komet/Komet.conf")
        self.put(config / "komet/cli.json")
        (self.home / ".local/bin").mkdir(parents=True)
        (self.home / ".local/bin/komet").symlink_to(self.app / "cli/komet.py")
        self.units = config / "systemd/user"
        for name in (f"komet-switch-{PROJECT}.service", f"komet-backup-{PROJECT}.timer", f"komet-backup-{PROJECT}.service"):
            self.put(self.units / name, f'Environment="KOMET_HOME={self.komet}"\n')
        self.others = [self.put(self.home / name) for name in ("notes.txt", "Komet-old/komet-hub.env", ".local/bin/other")]
        self.others += [self.put(self.units / "komet-switch.service", 'Environment="KOMET_HOME=/somewhere/else"\n'),
                        self.put(share / "applications/other.desktop")]
        ours = lambda **more: {LABEL: PROJECT, **more}  # noqa: E731
        service, made = "com.docker.compose.service", {"com.docker.compose.config-hash": "x", "com.docker.compose.oneoff": "False"}
        self.docker({
            "containers": {f"{PROJECT}-komet-core-1": ours(**{service: "komet-core", "image": "sha-core", "running": True,
                                                                      "data": f"{self.komet}/data/core", **made}),
                           f"{PROJECT}-komet-engine-1": ours(**{service: "komet-engine", "image": "sha-engine", "running": True, "data": "", **made}),
                           "komet-hub-komet-core-1": {LABEL: "komet-hub", "image": "sha-theirs", "data": "/x"},
                           # made by hand from an image of KOMET's, whose labels it has therefore
                           "somebody": ours(image="sha-shared", data="", running=True)},
            "networks": {f"{PROJECT}_engine": ours(), "komet-hub_engine": {LABEL: "komet-hub"}, "bridge": {}},
            "volumes": {f"{PROJECT}_hub-workspace": ours(), "komet-hub_hub-workspace": {LABEL: "komet-hub"}, "stand-in-too_data": {}},
            "images": {"sha-core": ours(tags=["komet/komet-core:1"], size=200_000_000),
                       "sha-engine": ours(tags=["komet/komet-engine:1"], size=6_000_000_000),
                       "sha-before": ours(tags=[], size=100), "sha-shared": ours(tags=["komet/stt:1"], size=5),
                       "sha-named": ours(tags=["komet/komet-egress:1", "mine/copy:1"], size=5),
                       "sha-theirs": {LABEL: "komet-hub", "tags": ["komet/komet-core:other"], "size": 5},
                       "sha-ollama": {"tags": [OLLAMA], "digest": OLLAMA, "size": 8_000_000_000}, "sha-debian": {"tags": ["debian:13"], "size": 5}}})
        (self.stub / "serve.json").write_text(OURS)

    def put(self, path, text="words\n"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def docker(self, state=None):
        if state is not None:
            (self.stub / "docker.json").write_text(json.dumps(state))
        return json.loads((self.stub / "docker.json").read_text())

    def remove(self, *words, typed="", script=None):
        done = subprocess.run(["bash", str(script or self.app / "scripts/hub/komet-hub.sh"), "remove-everything", *words], input=typed,
                              capture_output=True, text=True, env=self.env, timeout=120)
        return done.returncode, done.stdout, done.stderr

    def whole(self):
        """Nothing of KOMET's was touched."""
        return self.file.exists() and (self.komet / "Outputs/Course (abc123)/paper.docx").exists() and len(self.docker()["containers"]) == 4 \
            and len(self.docker()["images"]) == 8 and not any(" rm " in f" {line} " for line in self.asked())


@pytest.fixture
def house(tmp_path):
    if not shutil.which("git") or not shutil.which("flock"):
        pytest.skip("git and flock are needed")
    made = House(tmp_path)
    yield made
    for folder in (made.komet / "data/core/hub",):
        if folder.is_dir():
            folder.chmod(0o700)


def test_the_list_names_what_goes_and_what_stays_and_changes_nothing(house):
    code, out, err = house.remove("--list")
    goes, stays = out.split("What stays:")
    assert code == 0, err
    for name in (f"{PROJECT}-komet-core-1", f"{PROJECT}_engine", f"{PROJECT}_hub-workspace", "komet/komet-core:1", "komet/komet-engine:1",
                 "sha-before", OLLAMA,
                 f"{house.komet}/data", f"{house.komet}/Outputs", f"{house.komet}/komet-hub.env", "komet.desktop", "cli.json", "Komet/Komet",
                 f"komet-backup-{PROJECT}.timer", "KOMET's entry in Tailscale"):
        assert name in goes and name not in stays.replace(str(house.komet), ""), name
    assert "komet/stt:1  (in use by somebody)" in stays and "mine/copy:1" in stays and "Docker, the graphics driver, Tailscale" in stays
    for name in ("komet-hub-komet-core-1", "komet-hub_", "komet/komet-core:other", "debian", "Komet-old", "stand-in-too"):
        assert name not in out, name
    assert "secret" not in out and house.whole()


def test_all_of_it_goes_and_nothing_that_is_somebody_elses(house):
    code, out, err = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 0, out + err
    assert not house.komet.exists() and not os.path.lexists(house.home / ".local/bin/komet")
    assert all(path.exists() for path in house.others) and not any(path.exists() for path in house.entries.values())
    left = {str(path.relative_to(house.home)) for path in house.home.rglob("*") if path.is_file()}
    logs = [name for name in left if name.startswith("KOMET-removed-")]
    menu = {name for name in left if name.startswith("share/applications/mime")}   # what the system's own menu program writes
    assert len(logs) == 1 and left - set(logs) - menu == {str(path.relative_to(house.home)) for path in house.others}
    state = house.docker()
    assert set(state["containers"]) == {"komet-hub-komet-core-1", "somebody"} and set(state["networks"]) == {"komet-hub_engine", "bridge"}
    assert set(state["volumes"]) == {"komet-hub_hub-workspace", "stand-in-too_data"}
    assert set(state["images"]) == {"sha-shared", "sha-named", "sha-theirs", "sha-debian"}
    assert (house.stub / "serve.json").read_text() == "{}"
    log = (house.home / logs[0]).read_text()
    assert f"gone:       {house.komet}" in log and "KOMET is gone from this computer" in log and "you can delete it" in log
    assert not list((house.home / "tmp").iterdir())
    assert f"disable -q --now komet-backup-{PROJECT}.timer" in (house.stub / "systemctl.log").read_text()


def test_saved_files_and_backups_are_moved_away_first_when_asked(house):
    code, out, err = house.remove(typed="yes\nDELETE KOMET\n")
    kept = list(house.home.glob("KOMET-kept-*"))
    assert code == 0 and len(kept) == 1 and not house.komet.exists(), out + err
    assert (kept[0] / "Outputs/Course (abc123)/paper.docx").read_text() == "words\n" and (kept[0] / "backups/komet-backup-1/core.tar").exists()
    assert stat.S_IMODE(kept[0].stat().st_mode) == 0o700


def test_the_copy_it_was_installed_from_stays_and_the_list_says_how_to_delete_it(house):
    assert "Komet-source" not in house.remove("--list")[1]
    house.put(house.home / "Komet-source/letters.txt")   # a folder of that name that is no copy of KOMET is not spoken of
    assert "Komet-source" not in house.remove("--list")[1]
    house.put(house.home / "Komet-source/.git/HEAD")
    house.put(house.home / "Komet-source/scripts/hub/komet-hub.sh")
    assert "rm -rf ~/Komet-source" in house.remove("--list")[1].split("What stays:")[1]
    assert house.remove(typed="no\nDELETE KOMET\n")[0] == 0 and (house.home / "Komet-source/letters.txt").exists()


@pytest.mark.parametrize("name, used, goes", [("ollama/ollama:0.40.26", False, True), ("mine/ollama:1", False, False),
                                              ("ollama/ollama:0.40.26", True, False)])
def test_the_model_servers_image_goes_with_its_makers_name_and_stays_for_another_program(house, name, used, goes):
    state = house.docker()
    state["images"]["sha-ollama"]["tags"].append(name)
    if used:
        state["containers"]["their-ollama"] = {"image": "sha-ollama", "data": ""}
    house.docker(state)
    listed = house.remove("--list")[1].split("What stays:")
    assert (name in listed[0]) is goes and ((name in listed[1]) or used or goes)
    assert not used or "in use by their-ollama" in listed[1]
    code, out, err = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 0 and ("sha-ollama" in house.docker()["images"]) is not goes, out + err


@pytest.mark.parametrize("typed", ["", "no\n", "no\ndelete komet\n", "no\nDELETE KOMET \n", "perhaps\nDELETE KOMET\n", "DELETE KOMET\n"])
def test_anything_but_the_phrase_deletes_nothing(house, typed):
    code, _, err = house.remove(typed=typed)
    assert code == 1 and "Nothing was deleted" in err and house.whole()


def test_a_turn_under_way_is_not_cut_off_unless_that_is_said(house):
    (house.stub / "turns").write_text("2")
    code, _, err = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 1 and "working in 2 conversation(s)" in err and house.whole()
    assert house.remove("--carry-out")[0] == 1 and house.whole()   # asked again at the last moment
    (house.stub / "turns").write_text("0")
    (house.stub / "beginning").write_text("1")   # only just being started: the engine does not count it yet
    code, _, err = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 1 and "just beginning in 1 conversation(s)" in err and house.whole()
    (house.stub / "turns").write_text("no number")   # an engine that cannot say is taken for one at work
    assert house.remove("--ready")[0] == 1 and house.whole()
    assert house.remove("--now", typed="no\nDELETE KOMET\n")[0] == 0 and not house.komet.exists()


def test_a_link_goes_and_what_it_leads_to_stays(house):
    far = house.put(house.root / "disk/precious.txt")
    shutil.rmtree(house.komet / "Outputs")
    (house.komet / "Outputs").symlink_to(far.parent)
    (house.komet / "models/more").symlink_to(far.parent)
    (house.komet / "data/core/out").symlink_to(far.parent)
    code, out, err = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 0 and far.read_text() == "words\n" and not house.komet.exists(), out + err
    assert str(far.parent) in out.split("What stays:")[1]


def test_what_a_person_put_into_the_folder_stays_with_the_folder(house):
    mine = house.put(house.komet / "my thesis/one.txt")
    code, out, _ = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 0 and mine.exists() and [path.name for path in house.komet.iterdir()] == ["my thesis"]
    assert "KOMET did not make it" in out and "which is not empty: my thesis" in out


def test_what_could_not_be_removed_is_said_and_it_can_be_run_again(house):
    state = house.docker()
    state["volumes"][f"{PROJECT}_hub-workspace"]["busy"] = True
    house.docker(state)
    code, out, _ = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 1 and "1 thing(s) could not be" in out and "it is in use" in out and house.file.exists() and not house.app.exists()
    state = house.docker()
    del state["volumes"][f"{PROJECT}_hub-workspace"]["busy"]
    house.docker(state)
    # the installed script is gone by now: another copy of KOMET finishes it
    assert house.remove(typed="DELETE KOMET\n", script=house.source / "scripts/hub/komet-hub.sh")[0] == 0
    assert not house.komet.exists() and f"{PROJECT}_hub-workspace" not in house.docker()["volumes"]


def test_a_folder_that_is_not_plainly_komets_own_is_refused(house):
    other = house.root / "other"
    other.mkdir()
    house.put(other / "komet-hub.env", "KOMET_ENGINE_KEY=x\n")
    for where, says in ((house.home, "There is no KOMET"), (house.root / "nothing", "There is no KOMET"), (other, "do not belong together")):
        house.env["KOMET_HOME"] = str(where)
        code, _, err = house.remove(typed="no\nDELETE KOMET\n", script=house.source / "scripts/hub/komet-hub.sh")
        assert code == 1 and says in err, (where, err)
    house.put(house.home / "komet-hub.env", "KOMET_ENGINE_KEY=x\n")   # somebody made the home folder KOMET's folder
    house.env["KOMET_HOME"] = str(house.home)
    code, _, err = house.remove(typed="no\nDELETE KOMET\n", script=house.source / "scripts/hub/komet-hub.sh")
    assert code == 1 and "holds your own home folder" in err
    house.put(other / "komet-hub.env", f"KOMET_ENGINE_KEY=x\nKOMET_HUB_PROJECT={PROJECT}\n")   # containers whose data is another folder's
    house.env["KOMET_HOME"] = str(other)
    code, _, err = house.remove(typed="no\nDELETE KOMET\n", script=house.source / "scripts/hub/komet-hub.sh")
    assert code == 1 and "belong to another KOMET" in err and house.whole()


def test_from_a_checkout_beside_an_install_and_without_docker_nothing_is_done(house):
    code, _, err = house.remove(typed="no\nDELETE KOMET\n", script=house.source / "scripts/hub/komet-hub.sh")
    assert code == 1 and "Use its own script" in err and house.whole()
    (house.stub / "no-docker").touch()
    assert house.remove(typed="no\nDELETE KOMET\n")[0] == 1 and house.file.exists()


def test_what_tailscale_serves_for_somebody_else_stays(house):
    (house.stub / "serve.json").write_text(OURS.replace("3091", "8080"))
    code, out, _ = house.remove(typed="no\nDELETE KOMET\n")
    assert code == 0 and "Tailscale serves something on it that is not KOMET alone" in out
    assert "8080" in (house.stub / "serve.json").read_text() and "off" not in (house.stub / "tailscale.log").read_text()


# ---- the service on the computer ----------------------------------------------------------------------------------
class Remover:
    def __init__(self, pc):
        self.pc, self.did, self.why = pc, [], ""
        self.found = {"at": 5, "home": "/h/Komet", "kept": "/h/KOMET-kept-2026-12-27", "stays": [],
                      "goes": [{"kind": "file", "name": "/h/Komet/data", "size": 52_000_000_000, "words": "d"}]}

    def look(self):
        return self.found, ""

    def ready(self, *, keep, stop):
        return self.why

    def start(self, *, keep, stop):
        self.did.append((keep, stop, self.pc.last()["state"], len(self.pc.asked)))
        return "The removal ended before it was through."


@pytest.fixture
def pc(tmp_path):
    made = Computer(tmp_path)
    made.remover = made.switcher._remover = Remover(made)
    return made


def test_the_list_is_made_without_a_question_and_the_removal_never_without_one(pc):
    said = pc.want("remove", "list")
    assert said["state"] == "done" and not pc.asked and not pc.remover.did
    assert json.loads((pc.home / "switch/said/removal.json").read_text())["goes"][0]["name"] == "/h/Komet/data"
    said = pc.want("remove", "keep")
    text, state, _ = pc.asked[0]
    assert state == "asking" and "Delete KOMET and all of its files" in text and "52 GB" in text and "moved to /h/KOMET-kept-2026-12-27 first" in text
    assert pc.remover.did == [(True, False, "working", 1)] and said["state"] == "failed" and "before it was through" in said["text"]
    assert pc.want("remove", "all") and "deleted too" in pc.asked[1][0] and not pc.ran


@pytest.mark.parametrize("answer", ["no", "silent", "nowhere"])
def test_anything_but_allow_on_the_desktop_deletes_nothing(pc, answer):
    pc.answer = answer
    said = pc.want("remove", "all")
    assert said["state"] == "refused" and "deleted" in said["text"] and "changed" not in said["text"] and not pc.remover.did
    assert answer != "nowhere" or said["text"].endswith("At the computer: komet-hub.sh remove-everything")


def test_a_turn_under_way_is_said_before_anybody_is_asked_and_the_questions_are_counted(pc):
    pc.remover.why = "KOMET is working in 1 conversation(s). Nothing was deleted."
    assert pc.want("remove", "all")["state"] == "busy" and not pc.asked
    pc.remover.why, pc.answer = "", "no"
    for _ in range(5):
        pc.want("remove", "all")
    assert pc.want("remove", "all")["state"] == "refused" and len(pc.asked) == 5 and not pc.remover.did


def test_the_service_hands_the_work_to_a_unit_of_its_own_with_its_own_words(tmp_path, monkeypatch):
    log = tmp_path / "log"
    for name, code in (("systemd-run", 0), ("systemctl", 3)):
        (tmp_path / name).write_text(f'#!/bin/sh\necho {name} "$@" >> {log}\nexit {code}\n')
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    said = computer.Remover(tmp_path / "komet-hub.sh", tmp_path / "Komet", "komet-removal").start(keep=True, stop=False)
    assert "ended before it was through" in said
    assert log.read_text().splitlines()[0] == (f"systemd-run --user --collect --quiet --unit=komet-removal --setenv=KOMET_HOME={tmp_path}/Komet "
                                               f"bash {tmp_path}/komet-hub.sh remove-everything --carry-out --keep")


# ---- komet-core and the page --------------------------------------------------------------------------------------
LIST = {"home": "/h/Komet", "kept": "/h/KOMET-kept-1",
        "goes": [{"kind": "file", "name": "/h/Komet/data", "size": 7, "words": "accounts"}], "stays": []}


@pytest.fixture
def page(tmp_path):
    made = Page(tmp_path)
    yield made
    made.accounts.close()
    made.conversations.close()


def listed(page, age=0):
    """The service has written its list, `age` seconds ago."""
    path = page.pc.home / "switch/said/removal.json"
    at = int(time.time()) - age
    path.write_text(json.dumps({**LIST, "at": at}))
    return at


def test_the_page_asks_only_with_the_list_the_phrase_and_the_password(page):
    async def scenario():
        async with page.signed() as client:
            send = lambda data: client.post("/hub/api/removal", json=data, headers=BROWSER)  # noqa: E731
            told = (await client.get("/hub/api/removal")).json()
            assert told["may"] and told["on"] and told["here"] and told["list"] is None
            whole = {"do": "keep", "list": int(time.time()), "phrase": "DELETE KOMET", "password": PASSWORD}
            assert (await send(whole)).status_code == 409   # nobody has looked at a list yet
            at = whole["list"] = listed(page)
            assert (await client.get("/hub/api/removal")).json()["list"]["goes"][0]["name"] == "/h/Komet/data"
            for wrong, code in (({"list": at - 1}, 409), ({"list": None}, 409), ({"phrase": "delete komet"}, 400), ({"phrase": None}, 400),
                                ({"password": "wrong password"}, 403), ({"password": None}, 403), ({"do": "everything"}, 400), ({"do": ["all"]}, 400),
                                ({"stop": 1}, 400)):
                assert (await send({**whole, **wrong})).status_code == code, wrong
                assert asked(page) is None
            page.accounts._db.execute("DELETE FROM failures")
            answer = await send(whole)
            assert answer.status_code == 202 and asked(page) == {"id": answer.json()["id"], "word": "remove", "value": "keep", "stop": False}
            (page.pc.home / "switch/ask/request.json").unlink()
            # the switches' own address does not take it: there it would need neither the phrase nor the list
            assert (await client.post("/hub/api/switches", json={"word": "remove", "value": "all"}, headers=BROWSER)).status_code == 400
            assert (await send({"do": "list"})).status_code == 202 and asked(page)["value"] == "list"
    run(scenario())


def test_an_old_list_is_not_one_to_say_yes_to(page):
    async def scenario():
        async with page.signed() as client:
            at = listed(page, age=3600)
            whole = {"do": "all", "list": at, "phrase": "DELETE KOMET", "password": PASSWORD}
            assert (await client.post("/hub/api/removal", json=whole, headers=BROWSER)).status_code == 409 and asked(page) is None
    run(scenario())


def test_nobody_else_and_no_other_device_asks_or_sees_the_list(page):
    at = listed(page)
    whole = {"do": "all", "list": at, "phrase": "DELETE KOMET", "password": PASSWORD}

    async def scenario():
        import httpx
        async with page.client() as nobody:
            assert (await nobody.get("/hub/api/removal")).status_code == 401
            assert (await nobody.post("/hub/api/removal", json=whole, headers=BROWSER)).status_code == 401
        async with page.signed("guest@example.org") as guest:
            told = (await guest.get("/hub/api/removal")).json()
            assert told["may"] is False and told["list"] is None and told["last"] is None
            for data in (whole, {"do": "list"}):
                assert (await guest.post("/hub/api/removal", json=data, headers=BROWSER)).status_code == 403
        async with page.signed() as client:
            assert (await client.post("/hub/api/removal", json=whole, headers={**BROWSER, "origin": "http://evil.example"})).status_code == 403
        far_browser = {**BROWSER, "origin": REMOTE}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=RemoteDoor(page.app)), base_url="https://" + NAME) as far:
            assert (await far.post("/hub/api/login", json={"name": "owner@example.org", "password": PASSWORD}, headers=far_browser)).status_code == 200
            told = (await far.get("/hub/api/removal")).json()
            assert told["may"] is False and told["list"] is None
            for data in (whole, {"do": "list"}):
                assert (await far.post("/hub/api/removal", json=data, headers=far_browser)).status_code == 403
    run(scenario())
    assert asked(page) is None


def test_with_the_service_off_the_page_cannot_do_it(tmp_path):
    made = Page(tmp_path, on=False)

    async def scenario():
        async with made.signed() as client:
            assert (await client.get("/hub/api/removal")).json()["on"] is False
            assert (await client.post("/hub/api/removal", json={"do": "list"}, headers=BROWSER)).status_code in (404, 503)
    run(scenario())
    made.accounts.close()
    made.conversations.close()


def test_both_sides_and_the_page_have_the_same_words():
    from komet.hub.switches import CHOICES, REMOVAL
    assert tuple(REMOVAL) == tuple(computer.REMOVAL) and "remove" not in CHOICES
    static = REPO / "services/komet-core/komet/hub/static"
    page, script = (static / "index.html").read_text(encoding="utf-8"), (static / "hub.js").read_text(encoding="utf-8")
    last = page[page.index('id="nav-remove"'):page.index("</nav>", page.index('id="nav-remove"'))]
    assert last.startswith('id="nav-remove" hidden>Delete everything</button>') and re.findall(r'data-part="(\w+)"', last) == ["update"]
    assert '<input type="checkbox" id="remove-keep"> First keep my saved files and backups' in page   # not ticked
    assert '"DELETE KOMET"' in script and "Type DELETE KOMET" in page and "remove-everything" in script
