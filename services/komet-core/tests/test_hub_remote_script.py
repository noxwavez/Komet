"""komet-hub.sh remote: the switch for remote access, off unless turned on, and what it asks of Tailscale.

The real script runs with stand-ins for docker and for tailscale. The stand-in for tailscale answers as Tailscale's
own program does in each state (its documentation and source say how), keeps what it "serves" in a file and writes
down every command it was given: so these cases show which commands KOMET runs, and that it runs no others. What
they cannot show is a real Tailscale network, a certificate, or a phone."""
import json
import shutil
import stat

import pytest
import yaml
from test_hub_install import DOCKER, REPO, Bench

NAME = "laptop.example-net.ts.net"
ORIGIN = "https://" + NAME
WHERE = NAME + ":443"
OURS = {"TCP": {"443": {"HTTPS": True}}, "Web": {WHERE: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3091"}}}}}
THEIRS = {"TCP": {"443": {"HTTPS": True}}, "Web": {WHERE: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}}}}  # another program's
BOTH = {"TCP": {"443": {"HTTPS": True}}, "Web": {WHERE: {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3091"}, "/notes": {"Path": "/srv/notes"}}}}}
TAILSCALE = r'''#!/usr/bin/env python3
"""Stands in for tailscale. $STUB/ts-state: stopped, signedout, down, nocert or ready (ready when missing); $STUB/ts-name:
this computer's name; $STUB/ts-serve.json: what it serves; $STUB/ts-deny: this user may not change that; $STUB/ts-deaf: it
takes a change and does nothing; $STUB/ts-keep: `off` removes nothing. Every command is written to $STUB/tailscale.log."""
import json, os, sys
from pathlib import Path

stub, words = Path(os.environ["STUB"]), sys.argv[1:]
with open(stub / "tailscale.log", "a", encoding="utf-8") as log:
    log.write(" ".join(words) + "\n")
read = lambda name, default: (stub / name).read_text(encoding="utf-8").strip() if (stub / name).exists() else default
state, name, serve = read("ts-state", "ready"), read("ts-name", "laptop.example-net.ts.net"), stub / "ts-serve.json"
if state == "stopped":
    sys.exit("failed to connect to local tailscaled; it doesn't appear to be running (sudo systemctl start tailscaled ?)")
held = json.loads(serve.read_text(encoding="utf-8")) if serve.exists() else {}
if words == ["status", "--json"]:
    told = {"BackendState": {"signedout": "NeedsLogin", "down": "Stopped"}.get(state, "Running"),
            "Self": {"DNSName": "" if state == "signedout" else name + "."}, "CertDomains": [name] if state == "ready" else None}
    print(json.dumps(told, indent=2))
elif words == ["serve", "status", "--json"]:
    print(json.dumps(held, indent=2))
elif words[:3] == ["serve", "--bg", "--https=443"] and len(words) == 4:
    if (stub / "ts-deny").exists():
        sys.exit("Access denied: serve config denied\n\nUse 'sudo tailscale serve --bg --https=443 " + words[3] + "'\n"
                 "To not require root, use 'sudo tailscale set --operator=$USER' once.")
    if not (stub / "ts-deaf").exists():
        held.setdefault("TCP", {})["443"] = {"HTTPS": True}
        held.setdefault("Web", {})[name + ":443"] = {"Handlers": {"/": {"Proxy": words[3]}}}
        held.get("AllowFunnel", {}).pop(name + ":443", None)
        serve.write_text(json.dumps(held), encoding="utf-8")
    print("Available within your tailnet:\n\nhttps://" + name + "/\n|-- proxy " + words[3] + "\n\nServe started and running in the background.")
elif words == ["serve", "--https=443", "off"]:
    if not (stub / "ts-keep").exists():
        held.get("TCP", {}).pop("443", None)
        held.get("Web", {}).pop(name + ":443", None)
        serve.write_text(json.dumps({key: value for key, value in held.items() if value}), encoding="utf-8")
else:
    sys.exit(3)  # nothing else is KOMET's to ask: signing in, switching on, Funnel, the operator, a reset
'''
SUDO = "#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> \"$STUB/sudo.log\"\nexit 1\n"
# docker as in the install cases, and: what the account command answers, and a start that fails only with the remote door
MORE = '''case " $* " in
  *"komet.hub.accounts end-remote"*) cat "$STUB/ended" 2>/dev/null || echo 0 ;;
  *"komet.hub.accounts remote"*) cat "$STUB/rows" 2>/dev/null || true ;;
  *"hub.remote.yml up -d"*) [ ! -f "$STUB/fail-remote-up" ] || exit 1 ;;
esac
exit 0
'''


class Remote(Bench):
    def __init__(self, tmp_path, tailscale=True):
        super().__init__(tmp_path)
        assert DOCKER.rstrip().endswith("exit 0")
        programs = {"docker": DOCKER.rstrip()[:-len("exit 0")] + MORE, "sudo": SUDO} | ({"tailscale": TAILSCALE} if tailscale else {})
        for name, text in programs.items():
            (self.stub / name).write_text(text, encoding="utf-8")
            (self.stub / name).chmod(stat.S_IRWXU)
        self.file = self.komet / "komet-hub.env"
        assert self.run("up")[0] == 0  # KOMET is running, as it is when the owner turns a switch
        self.forget()

    def forget(self):
        for name in ("docker.log", "tailscale.log"):
            (self.stub / name).unlink(missing_ok=True)

    def set(self, name, text=""):
        (self.stub / name).write_text(text, encoding="utf-8")

    def serves(self, config=None):
        if config is not None:
            self.set("ts-serve.json", json.dumps(config))
        path = self.stub / "ts-serve.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def told(self):
        log = self.stub / "tailscale.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def changes(self):
        """What Tailscale was asked beyond being read."""
        return [line for line in self.told() if line not in ("status --json", "serve status --json")]

    def starts(self):
        return [line for line in self.asked() if " up -d --build" in line]

    def kept(self):
        return self.file.read_text(encoding="utf-8")


@pytest.fixture
def remote(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is needed")
    return Remote(tmp_path)


def test_remote_access_is_off_until_it_is_turned_on(remote):
    assert "KOMET_HUB_REMOTE" not in remote.kept()
    code, out, _ = remote.run("remote")
    assert code == 0 and out.strip() == "Remote access is off."
    code, out, _ = remote.run("up")
    assert code == 0 and "Remote access" not in out and "remote.yml" not in remote.starts()[-1]  # off: a start says nothing of it
    assert "Remote access is off." in remote.run("status")[1]
    assert remote.changes() == [] and remote.serves() == {}


def test_without_tailscale_komet_starts_as_ever_and_remote_on_says_what_is_missing(tmp_path):
    if not shutil.which("git"):
        pytest.skip("git is needed")
    if shutil.which("tailscale"):
        pytest.skip("this computer has Tailscale; the case is about one that has not")
    bench = Remote(tmp_path, tailscale=False)
    before = bench.kept()
    code, out, err = bench.run("remote", "on")
    assert code == 1 and "Tailscale is not installed on this computer, so remote access stays off." in err and out == ""
    assert bench.kept() == before and bench.starts() == []
    assert bench.run("remote")[1].strip() == "Remote access is off." and bench.run("remote", "off")[0] == 0
    assert not (bench.stub / "sudo.log").exists()


@pytest.mark.parametrize("state, sentence, command", [
    ("stopped", "its service is not running", "sudo systemctl enable --now tailscaled"),
    ("signedout", "not signed in to Tailscale", "sudo tailscale up"),
    ("down", "switched off on this computer", "sudo tailscale up"),
    ("nocert", "HTTPS certificates are not turned on", "https://login.tailscale.com/admin/dns"),
])
def test_remote_on_refuses_and_changes_nothing_while_tailscale_is_not_ready(remote, state, sentence, command):
    remote.set("ts-state", state)
    before = remote.kept()
    code, out, err = remote.run("remote", "on")
    assert code == 1 and out == "" and sentence in err and command in err and "remote access stays off" in err.lower()
    assert remote.kept() == before and remote.starts() == [] and remote.changes() == [] and remote.serves() == {}
    assert not (remote.stub / "sudo.log").exists()  # it names the command; it never runs it


@pytest.mark.parametrize("held, sentence", [
    ({**OURS, "AllowFunnel": {WHERE: True}}, "Tailscale Funnel is on"),  # KOMET's own mapping, made public by hand
    ({**THEIRS, "AllowFunnel": {WHERE: True}}, "Tailscale Funnel is on"),
    (THEIRS, "already serves something else"),
    (BOTH, "already serves something else"),  # KOMET's, and a folder beside it: not KOMET's to take over or to remove
    ({"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}, "already serves something else"),
    ({"Foreground": {"abc": {"TCP": {"443": {"HTTPS": True}}, "Web": {WHERE: {"Handlers": {"/": {"Text": "hello"}}}}}}},
     "already serves something else"),
])
def test_remote_on_refuses_when_funnel_is_on_or_the_port_is_somebody_elses(remote, held, sentence):
    remote.serves(held)
    before = remote.kept()
    code, _, err = remote.run("remote", "on")
    assert code == 1 and sentence in err and "stays off" in err
    assert remote.kept() == before and remote.starts() == [] and remote.changes() == [] and remote.serves() == held


def test_remote_on_refuses_when_this_user_may_not_change_what_tailscale_serves_and_names_the_one_command(remote):
    remote.set("ts-deny")
    before = remote.kept()
    code, _, err = remote.run("remote", "on")
    assert code == 1 and "sudo tailscale set --operator=$USER" in err and "remote access stays off" in err
    assert remote.kept() == before and remote.starts() == [] and remote.serves() == {}
    assert not (remote.stub / "sudo.log").exists()


def test_remote_on_refuses_a_name_that_is_not_a_tailscale_name(remote):
    remote.set("ts-name", "laptop.example.org")  # another coordination server's kind of name
    before = remote.kept()
    code, _, err = remote.run("remote", "on")
    assert code == 1 and "not a ts.net name" in err and remote.kept() == before and remote.changes() == []


def test_remote_on_makes_the_mapping_and_opens_the_remote_door_and_it_is_remembered(remote):
    code, out, err = remote.run("remote", "on")
    assert code == 0, err
    assert remote.changes() == ["serve --bg --https=443 http://127.0.0.1:3091"]  # tailnet only: serve, never funnel; nothing else
    assert remote.serves() == OURS
    assert "KOMET_HUB_REMOTE=1\n" in remote.kept() and f"KOMET_HUB_REMOTE_ORIGIN={ORIGIN}\n" in remote.kept()
    assert "docker-compose.hub.remote.yml up -d --build --remove-orphans" in remote.starts()[-1]
    assert f"open: {ORIGIN}/hub/" in out and f"komet login --hub {ORIGIN}" in out and "KOMET's own sign-in" in out
    assert stat.S_IMODE(remote.file.stat().st_mode) == 0o600
    assert remote.run("up")[0] == 0 and "hub.remote.yml up -d" in remote.starts()[-1]  # a later start, and so an update or a way back
    assert remote.run("remote", "on")[0] == 0  # asked twice: the same, once
    assert remote.kept().count("KOMET_HUB_REMOTE=") == 1 and remote.kept().count("KOMET_HUB_REMOTE_ORIGIN=") == 1 and remote.serves() == OURS
    assert not (remote.stub / "sudo.log").exists()


def test_remote_on_takes_the_mapping_away_again_when_komet_does_not_start_with_its_remote_door(remote):
    remote.set("fail-remote-up")
    code, _, err = remote.run("remote", "on")
    assert code == 1 and "the mapping was removed and remote access is off again" in err
    assert remote.serves() == {} and remote.changes() == ["serve --bg --https=443 http://127.0.0.1:3091", "serve --https=443 off"]
    assert "KOMET_HUB_REMOTE=0\n" in remote.kept() and "KOMET_HUB_REMOTE_ORIGIN" not in remote.kept()
    assert "remote.yml" not in remote.starts()[-1]  # and KOMET was started again as it was


def test_remote_on_takes_nothing_for_granted_when_tailscale_does_not_show_the_mapping(remote):
    remote.set("ts-deaf")
    before = remote.kept()
    code, _, err = remote.run("remote", "on")
    assert code == 1 and "does not show the mapping" in err and remote.kept() == before and remote.starts() == []


def test_remote_off_removes_the_mapping_closes_the_door_and_ends_the_sign_ins_from_outside(remote):
    assert remote.run("remote", "on")[0] == 0
    remote.forget()
    remote.set("ended", "2\n")
    code, out, err = remote.run("remote", "off")
    assert code == 0, err
    assert remote.changes() == ["serve --https=443 off"] and remote.serves() == {}
    assert "KOMET_HUB_REMOTE=0\n" in remote.kept() and "KOMET_HUB_REMOTE_ORIGIN" not in remote.kept()
    assert "remote.yml" not in remote.starts()[-1] and "--remove-orphans" in remote.starts()[-1]
    assert any("komet.hub.accounts end-remote" in line for line in remote.asked())
    assert "Remote access is off" in out and "ended: 2." in out and "could not be shown" not in out
    assert remote.run("remote")[1].strip() == "Remote access is off."
    assert remote.run("up")[0] == 0 and "remote.yml" not in remote.starts()[-1]


def test_remote_off_closes_komets_door_and_says_so_when_tailscale_cannot_be_asked(remote):
    assert remote.run("remote", "on")[0] == 0
    remote.set("ts-state", "stopped")
    code, out, _ = remote.run("remote", "off")
    assert code == 0 and "KOMET_HUB_REMOTE=0\n" in remote.kept() and "remote.yml" not in remote.starts()[-1]
    assert "Remote access is off" in out and "could not be shown to hold no mapping" in out and "tailscale serve --https=443 off" in out
    remote.set("ts-state", "ready")  # Tailscale runs again, with the mapping it kept: every look says so until it is gone
    for words in (("remote",), ("status",), ("up",)):
        assert "still holds a mapping to KOMET's remote port" in remote.run(*words)[1], words
    assert remote.run("remote", "off")[0] == 0 and remote.serves() == {}
    assert remote.run("remote")[1].strip() == "Remote access is off."


def test_remote_off_says_so_when_tailscale_does_not_let_the_mapping_go(remote):
    assert remote.run("remote", "on")[0] == 0
    remote.set("ts-keep")
    code, out, _ = remote.run("remote", "off")
    assert code == 0 and "could not be shown to hold no mapping" in out and "KOMET_HUB_REMOTE=0\n" in remote.kept()


def test_remote_off_leaves_a_mapping_alone_that_is_not_komets(remote):
    other = dict(THEIRS)
    remote.serves(other)
    code, out, _ = remote.run("remote", "off")
    assert code == 0 and remote.changes() == [] and remote.serves() == other and "serves something else" in out


def test_remote_says_which_it_is_the_address_and_who_is_signed_in_from_outside(remote):
    assert remote.run("remote", "on")[0] == 0
    code, out, _ = remote.run("remote")
    assert code == 0 and f"Remote access is on: {ORIGIN}/hub/" in out and "Signed in from outside: nobody." in out and "But" not in out
    remote.set("rows", "owner@example.org\t2026-12-26 18:00 UTC\t2026-12-26 18:05 UTC\n")
    out = remote.run("remote")[1]
    assert "  owner@example.org\t2026-12-26 18:00 UTC\t2026-12-26 18:05 UTC" in out and "remote end" in out
    assert f"Remote access is on: {ORIGIN}/hub/" in remote.run("status")[1]
    remote.set("ended", "1\n")
    code, out, _ = remote.run("remote", "end")
    assert code == 0 and "ended: 1." in out and remote.serves() == OURS and "KOMET_HUB_REMOTE=1\n" in remote.kept()  # the door stays open
    code, _, err = remote.run("remote", "sideways")
    assert code == 1 and "remote on | off | end" in err


@pytest.mark.parametrize("change, sentence", [
    (lambda r: r.serves({}), "holds no mapping to KOMET"),
    (lambda r: r.serves({**OURS, "AllowFunnel": {WHERE: True}}), "WARNING: Tailscale Funnel is on for this address"),
    (lambda r: r.serves(THEIRS), "serves something else"),
    (lambda r: r.set("ts-state", "stopped"), "Tailscale's service is not running"),
    (lambda r: r.set("ts-state", "signedout"), "not signed in to Tailscale"),
    (lambda r: r.set("ts-state", "down"), "Tailscale is switched off"),
    (lambda r: r.set("ts-state", "nocert"), "HTTPS certificates are turned off"),
    (lambda r: r.set("ts-name", "desk.example-net.ts.net"), "is called desk.example-net.ts.net on Tailscale now"),
])
def test_every_difference_between_the_switch_and_tailscale_is_said_and_nothing_is_changed_by_looking(remote, change, sentence):
    assert remote.run("remote", "on")[0] == 0
    change(remote)
    remote.forget()
    held, kept = remote.serves(), remote.kept()
    for words in (("remote",), ("status",), ("up",)):
        code, out, _ = remote.run(*words)
        assert code == 0 and "Remote access is on" in out and sentence in out, words
    assert remote.changes() == [] and remote.serves() == held and remote.kept() == kept


def test_stopping_komet_keeps_the_mapping_and_says_so(remote):
    code, out, _ = remote.run("down")
    assert code == 0 and "Remote access" not in out  # off: nothing to say
    assert remote.run("remote", "on")[0] == 0
    remote.forget()
    code, out, _ = remote.run("down")
    assert code == 0 and f"Remote access stays switched on: until KOMET is started again, {ORIGIN}/hub/ answers with an error." in out
    assert "remote off" in out and remote.changes() == [] and remote.serves() == OURS and "KOMET_HUB_REMOTE=1\n" in remote.kept()


def test_an_update_and_the_way_back_keep_remote_access_as_it_was(remote):
    assert remote.run("install")[0] == 0
    assert remote.installed("remote", "on")[0] == 0
    remote.commit("second")
    remote.git(remote.app, "remote", "add", "origin", str(remote.source))
    remote.forget()
    code, out, err = remote.installed("update")
    assert code == 0, err
    assert "hub.remote.yml up -d" in remote.starts()[-1] and remote.changes() == [] and remote.serves() == OURS
    assert remote.installed("back")[0] == 0 and "hub.remote.yml up -d" in remote.starts()[-1] and remote.serves() == OURS


def test_the_remote_door_is_published_to_this_computer_alone_and_only_by_its_own_file():
    extra = yaml.safe_load((REPO / "compose" / "docker-compose.hub.remote.yml").read_text(encoding="utf-8"))
    assert extra == {"services": {"komet-core": {"environment": {"KOMET_HUB_REMOTE_ORIGIN": "${KOMET_HUB_REMOTE_ORIGIN:?}"},
                                                 "ports": ["127.0.0.1:${KOMET_HUB_REMOTE_PORT:-3091}:3091"]}}}
    for name in ("docker-compose.hub.yml", "docker-compose.hub.internet.yml"):
        text = (REPO / "compose" / name).read_text(encoding="utf-8")
        assert "3091" not in text and "KOMET_HUB_REMOTE" not in text, name


def test_the_script_never_installs_signs_in_runs_sudo_or_turns_funnel_on():
    script = (REPO / "scripts" / "hub" / "komet-hub.sh").read_text(encoding="utf-8")
    code = [line.split(" say ")[0].split(" die ")[0] for line in script.splitlines() if not line.lstrip().startswith("#")]
    ran = [line for line in code if "tailscale " in line and "command -v" not in line and "tailscale_" not in line]
    assert ran and all(any(part in line for part in ("tailscale status --json", "tailscale serve status --json", "tailscale serve --bg --https=",
                                                      "tailscale serve --https=\"$REMOTE_HTTPS\" off")) for line in ran), ran
    assert not any(line.lstrip().startswith("sudo ") or "| sudo" in line or "$(sudo" in line for line in code)
    assert "komet-hub.sh remote on|off" in script and "remote" in "".join(script.splitlines()[1:25])  # and the help names the switch
