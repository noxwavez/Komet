"""setup/linux/2-install-komet.sh with stand-ins for everything it calls: no package, service, container or account is real."""

import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "setup" / "linux" / "2-install-komet.sh"
CHANGES = ("sudo ", "git clone", "hub install", "hub account add", " on", "powerprofilesctl set", "kwriteconfig6")

# Every stand-in writes its call down and answers from the files in $PC, which a test sets or removes.
STAND_IN = r"""#!/usr/bin/env bash
me="$(basename "$0")"; echo "$me $*" >> "$PC/calls"
broken() { [ -e "$PC/broken-$1" ]; }
case "$me $*" in
  "sudo "*) if broken sudo; then exit 1; fi; exec "$@" ;;
  "pacman -Syu"*) [ ! -e "$PC/new-kernel" ] || rm -rf "$PC/modules"/*; if broken update; then exit 1; fi ;;
  "pacman -Qq "*) grep -qx -- "$2" "$PC/packages" ;;
  "pacman -S "*) if broken install; then exit 1; fi; shift 2; printf '%s\n' "$@" >> "$PC/packages" ;;
  "nvidia-smi "*) [ -e "$PC/driver" ] || exit 9; cat "$PC/driver" ;;
  "chwd "*) echo "NVIDIA RTX 4000 Ada, 12282" > "$PC/driver" ;;
  "systemctl is-enabled docker"*) if [ -e "$PC/docker-on" ]; then echo enabled; else echo disabled; exit 1; fi ;;
  "systemctl is-active -q docker"*) [ -e "$PC/docker-on" ] ;;
  "systemctl enable --now docker"*) touch "$PC/docker-on" ;;
  "systemctl is-active -q tailscaled"*) [ -e "$PC/tail-on" ] ;;
  "systemctl enable --now tailscaled"*) touch "$PC/tail-on" ;;
  "nvidia-ctk "*) echo '{"runtimes": {"nvidia": {"path": "nvidia-container-runtime"}}}' > "$PC/daemon.json" ;;
  "usermod "*) touch "$PC/listed" ;;
  "getent group docker") if [ -e "$PC/listed" ]; then echo "docker:x:968:$(/usr/bin/id -un)"; else echo "docker:x:968:"; fi ;;
  "id -nG") if [ -e "$PC/member" ]; then echo "users docker"; else echo users; fi ;;
  "id -u") if [ -e "$PC/root" ]; then echo 0; else echo 1000; fi ;;
  "id "*) exec /usr/bin/id "$@" ;;
  "docker info --format"*) [ -e "$PC/member" ] || exit 1; if grep -qs nvidia "$PC/daemon.json"; then echo "nvidia runc "; else echo "runc "; fi ;;
  "docker info"*) [ -e "$PC/member" ] && [ -e "$PC/docker-on" ] ;;
  "docker run"*) if broken container; then exit 1; fi; echo "GPU 0: NVIDIA RTX 4000 Ada" ;;
  "curl "*"localhost"*) [ -e "$PC/page" ] ;;
  "curl "*) ! broken net ;;
  "git clone "*) if broken clone; then exit 1; fi; cp -r "$PC/repo" "${@: -1}" ;;
  "git -C "*"get-url"*) cat "$PC/origin" ;;
  "git -C "*"--porcelain"*) cat "$PC/dirty" 2>/dev/null || true ;;
  "tailscale status") [ -e "$PC/joined" ] ;;
  "tailscale up"*) touch "$PC/joined" ;;
  "df "*) echo "head"; echo "x 1 1 $(( $(cat "$PC/free") * 1048576 )) 1% /" ;;
esac
"""
HUB = r"""#!/usr/bin/env bash
#   komet-hub.sh backup daily on [folder] | off
set -u
echo "hub $*" >> "$PC/calls"; home="${KOMET_HOME}"
case "$1 ${2:-}" in
  "install ") [ ! -e "$PC/broken-hub" ] || exit 1
     mkdir -p "$home/app/scripts/hub" "$HOME/.local/bin"; cp "$0" "$home/app/scripts/hub/komet-hub.sh"; chmod +x "$home/app/scripts/hub/komet-hub.sh"
     touch "$home/komet-hub.env" "$PC/page" "$HOME/.local/bin/komet" ;;
  "account list") cat "$PC/accounts" 2>/dev/null || true ;;
  "account add") read -r password; [ "${#password}" -ge 10 ] || exit 1; printf '%s\tadmin\tactive\n' "$3" >> "$PC/accounts" ;;
  "backup daily") read -r one; read -r two; [ "$one" = "$two" ] && [ "${#one}" -ge 12 ] || exit 1
     mkdir -p "$home/vault"; echo on > "$home/vault/daily" ;;
  "remote on") [ -e "$PC/https" ] || exit 1; echo KOMET_HUB_REMOTE=1 >> "$home/komet-hub.env"; echo "https://laptop.example.ts.net/hub/" ;;
  *" on") echo "KOMET_HUB_${1^^}=1" >> "$home/komet-hub.env" ;;
esac
"""
TOOLS = ("sudo pacman nvidia-smi chwd systemctl nvidia-ctk usermod getent id docker curl git gh tailscale df powerprofilesctl kwriteconfig6").split()
ALL_PACKAGES = ("git python curl docker docker-compose docker-buildx nvidia-container-toolkit python-pyqt6 python-pyqt6-webengine "
                "libreoffice-fresh").split()


class Laptop:
    def __init__(self, tmp_path):
        self.pc, self.home, tools = tmp_path / "pc", tmp_path / "home", tmp_path / "bin"
        for d in (self.pc, self.home, tools, self.pc / "repo/scripts/hub", self.pc / "repo/.git", self.pc / "power/AC", self.pc / "pci/0"):
            d.mkdir(parents=True)
        for name in TOOLS:
            (tools / name).write_text(STAND_IN)
            (tools / name).chmod(0o755)
        (self.pc / "repo/scripts/hub/komet-hub.sh").write_text(HUB)
        (self.pc / "modules" / os.uname().release).mkdir(parents=True)
        self.set("os-release", "ID=cachyos\n")
        self.set("meminfo", "MemTotal:       131500000 kB\n")
        self.set("power/AC/online", "1\n")
        self.set("pci/0/vendor", "0x10de\n")
        self.set("driver", "NVIDIA RTX 4000 Ada, 12282\n")
        self.set("free", "300")
        self.set("packages", "git\npython\ncurl\n")
        self.set("origin", "https://github.com/noxwavez/Komet.git\n")
        self.set("https")
        self.hub = self.home / "Komet/app/scripts/hub/komet-hub.sh"
        self.env = {"PATH": f"{tools}:/usr/bin:/bin", "HOME": str(self.home), "PC": str(self.pc), "SHELL": "/bin/bash",
                    "KOMET_HOME": str(self.home / "Komet"),
                    "KOMET_SETUP_TEST": "1", "KOMET_OS_RELEASE": f"{self.pc}/os-release", "KOMET_MEMINFO": f"{self.pc}/meminfo",
                    "KOMET_POWER": f"{self.pc}/power", "KOMET_PCI": f"{self.pc}/pci", "KOMET_MODULES": f"{self.pc}/modules",
                    "KOMET_DAEMON_JSON": f"{self.pc}/daemon.json", "TERM": "dumb", "LC_ALL": "C.UTF-8"}

    def set(self, name, text=""):
        (self.pc / name).write_text(text)

    def unset(self, name):
        (self.pc / name).unlink(missing_ok=True)

    def run(self, *words, answers="yes\n" * 40):
        self.unset("calls")
        done = subprocess.run(["bash", str(SCRIPT), *words], env=self.env, input=answers, capture_output=True, text=True, timeout=60)
        self.text = done.stdout + done.stderr
        self.calls = (self.pc / "calls").read_text().splitlines() if (self.pc / "calls").exists() else []
        return done.returncode

    def changed(self):
        return [c for c in self.calls if any(c.startswith(x) if x != " on" else c.startswith("hub ") and c.endswith(x) for x in CHANGES)]

    def ready(self):
        """Everything up to the install is done; what is left are KOMET itself and what comes after it."""
        self.set("packages", "\n".join(ALL_PACKAGES) + "\n")
        for name in ("docker-on", "member", "listed"):
            self.set(name)
        self.set("daemon.json", "nvidia-container-runtime")
        state = self.home / ".local/state/komet-setup"
        state.mkdir(parents=True)
        (state / "updated").touch()
        (state / "asked").write_text("office\ncontainer-card\nperformance\nsleep\n")


NAMED = "a.person\nlong enough 1\n"
PHRASE = "words upon words\n" * 2


@pytest.fixture
def pc(tmp_path):
    return Laptop(tmp_path)


def test_check_changes_nothing_and_writes_nothing(pc):
    assert pc.run("--check") == 0, pc.text
    assert not pc.changed()
    assert not list(pc.home.iterdir())


@pytest.mark.parametrize("name, text, line", [
    ("meminfo", "MemTotal: 33000000 kB\n", "Memory"), ("free", "90", "Free space"), ("driver", "NVIDIA T600, 4096\n", "Graphics card"),
])
def test_a_laptop_that_is_too_small_is_red_and_the_guided_run_stops_before_the_first_change(pc, name, text, line):
    pc.set(name, text)
    assert pc.run("--check") == 1
    assert re.search(rf"RED +{line}", pc.text)
    assert pc.run() == 1
    assert not pc.changed()


def test_without_a_network_nothing_is_begun(pc):
    pc.set("broken-net")
    assert pc.run() == 1 and not pc.changed()


def test_a_dry_run_names_every_step_and_changes_nothing(pc):
    assert pc.run("--dry-run", answers="") == 0, pc.text
    for n in range(1, 12):
        assert f"== {n}. " in pc.text
    for command in ("pacman -Syu", "usermod -aG docker", "nvidia-ctk runtime configure",
                    "git clone https://github.com/noxwavez/Komet.git", "komet-hub.sh install", "tailscale up"):
        assert command in pc.text
    assert not pc.changed()
    assert not list(pc.home.iterdir())


@pytest.mark.parametrize("answer", ["", "\n", "y\n", "no\n", "yes please\n"])
def test_only_the_word_yes_is_a_yes(pc, answer):
    assert pc.run(answers=answer) == 1
    assert not pc.changed()


def test_as_root_it_does_not_start(pc):
    pc.set("root")
    assert pc.run() == 1 and "without sudo" in pc.text and not pc.changed()


def test_a_word_it_does_not_know_does_nothing(pc):
    assert pc.run("--force") == 2 and not pc.calls


def test_from_a_fresh_system_to_a_working_komet_with_the_restarts_in_between(pc):
    pc.set("new-kernel")
    assert pc.run() == 3 and "Restart the laptop" in pc.text      # the new kernel
    assert not [c for c in pc.changed() if "pacman -S " in c]
    (pc.pc / "modules" / os.uname().release).mkdir()
    pc.unset("new-kernel")
    assert pc.run() == 3 and "Restart the laptop" in pc.text      # the docker group
    assert not any("-Syu" in c for c in pc.calls), "the update was done minutes ago"
    assert pc.run() == 3, "without the restart it asks for it again and goes no further"
    pc.set("member")
    early = "yes\n" * 5    # go on, performance, sleep, copy KOMET, install it
    assert pc.run(answers=early + NAMED + "yes\n" * 5 + "\n" + PHRASE + "yes\n" * 20) == 0, pc.text
    assert "KOMET is ready" in pc.text
    kept = (pc.home / "Komet/komet-hub.env").read_text()
    for name in ("INTERNET", "BROWSER", "TASKS", "SWITCHES", "REMOTE"):
        assert f"KOMET_HUB_{name}=1" in kept
    assert pc.run() == 0, pc.text
    assert not pc.changed(), "a second run finds everything done"


def test_the_password_and_the_name_are_in_neither_the_log_nor_a_command(pc):
    pc.ready()
    assert pc.run(answers="yes\nyes\nyes\n" + NAMED + "\n" * 20) == 0, pc.text
    log = (pc.home / ".local/state/komet-setup/setup.log").read_text()
    assert "making the first account" in log
    for secret in ("long enough 1", "a.person"):
        assert secret not in log
    assert not [c for c in pc.calls if "long enough" in c]


def test_everything_optional_stays_off_when_the_answer_is_no(pc):
    pc.ready()
    assert pc.run(answers="yes\nyes\nyes\n" + NAMED + "\n" * 20) == 0, pc.text
    assert (pc.home / "Komet/komet-hub.env").read_text() == ""
    assert not any("tailscale" in c for c in pc.changed())


@pytest.mark.parametrize("fault, after", [("update", "pacman -S "), ("install", "systemctl enable"), ("sudo", "pacman")])
def test_after_a_failed_step_nothing_more_is_done(pc, fault, after):
    pc.set(f"broken-{fault}")
    assert pc.run() == 1 and "STOPPED" in pc.text
    assert not [c for c in pc.calls if c.startswith(after)]


def test_a_failed_clone_and_a_failed_install_stop_it_and_the_next_run_goes_on(pc):
    pc.ready()
    pc.set("broken-clone")
    assert pc.run() == 1 and not any(c.startswith("hub") for c in pc.calls)
    pc.unset("broken-clone"), pc.set("broken-hub")
    assert pc.run() == 1 and not any("account" in c for c in pc.calls)
    pc.unset("broken-hub")
    assert pc.run(answers="yes\nyes\n" + NAMED + "\n" * 20) == 0, pc.text


def test_a_container_that_does_not_see_the_card_stops_it_before_the_big_download(pc):
    pc.ready()
    (pc.home / ".local/state/komet-setup/asked").write_text("office\n")
    pc.set("broken-container")
    assert pc.run() == 1 and "does not see the card" in pc.text
    assert not any(c.startswith("hub") for c in pc.calls)


def test_komet_is_copied_without_an_account_or_a_sign_in_at_github(pc):
    pc.ready()
    assert pc.run(answers="yes\nyes\nyes\n" + NAMED + "\n" * 20) == 0, pc.text
    assert f"git clone https://github.com/noxwavez/Komet.git {pc.home}/Komet-source" in pc.calls
    assert not any(c.startswith("gh ") for c in pc.calls)


@pytest.mark.parametrize("origin, dirty", [
    ("https://github.com/someone/else.git\n", ""), ("https://github.com/noxwavez/Komet.git\n", " M README.md\n"),
])
def test_a_folder_that_is_something_else_or_was_edited_is_left_alone(pc, origin, dirty):
    pc.ready()
    (pc.home / "Komet-source/.git").mkdir(parents=True)
    pc.set("origin", origin), pc.set("dirty", dirty)
    assert pc.run() == 1 and "Move it away" in pc.text
    assert not pc.changed()


def test_remote_access_waits_for_the_two_switches_of_tailscale(pc):
    pc.ready()
    no_switches = "\n" * 4    # internet, tasks, switches, daily backups
    assert pc.run(answers="yes\nyes\nyes\n" + NAMED + no_switches + "yes\n\n") == 3, pc.text
    assert not any("remote on" in c for c in pc.calls)
    pc.unset("https")
    assert pc.run(answers="yes\nyes\nyes\n") == 1 and "Remote access is off" in pc.text
    pc.set("https")
    assert pc.run(answers="yes\nyes\nyes\n") == 0, pc.text
    assert "KOMET_HUB_REMOTE=1" in (pc.home / "Komet/komet-hub.env").read_text()


def test_specialists_are_on_unless_the_file_says_no_and_are_not_asked_about(pc):
    pc.ready()
    assert pc.run(answers="yes\nyes\nyes\n" + NAMED + "\n" * 20) == 0, pc.text
    assert re.search(r"on +team", pc.text) and "hub team on" not in pc.calls
    (pc.home / "Komet/komet-hub.env").write_text("KOMET_HUB_TEAM=0\n")
    assert pc.run(answers="yes\n") == 0
    assert re.search(r"off +team", pc.text)


def test_a_daily_backup_goes_to_the_folder_named_and_its_passphrase_to_komet_alone(pc, tmp_path):
    pc.ready()
    disk = tmp_path / "second disk"
    start = "yes\nyes\nyes\n" + NAMED + "\n" * 3 + "yes\n"
    assert pc.run(answers=start + f"{disk}\n") == 1 and "no such folder" in pc.text
    disk.mkdir()
    assert pc.run(answers=f"yes\nyes\n{disk}\n" + PHRASE) == 0, pc.text
    assert f"hub backup daily on {disk}" in pc.calls
    log = (pc.home / ".local/state/komet-setup/setup.log").read_text()
    assert "words upon words" not in log + pc.text and "second disk" not in log
    assert pc.run(answers="yes\n") == 0 and "on already" in pc.text


def test_a_komet_without_daily_backups_is_not_asked_for_them(pc):
    script = pc.pc / "repo/scripts/hub/komet-hub.sh"
    script.write_text(script.read_text().replace("backup daily on [folder] | off", "backup [folder]"))
    pc.ready()
    assert pc.run(answers="yes\nyes\nyes\n" + NAMED + "\n" * 20) == 0, pc.text
    assert "A backup every day" not in pc.text


def test_the_script_has_no_way_around_a_question_and_never_touches_a_disk_the_firewall_or_the_sign_in():
    code = "\n".join(x for x in SCRIPT.read_text().splitlines() if not x.lstrip().startswith("#"))
    for word in ("--noconfirm", "--force", "--overwrite", "mkfs", "parted", "fdisk", "wipefs", "dd if", "ufw", "iptables", "funnel", "NOPASSWD",
                 "rm -rf", "--now-all", "| bash", "| sh"):
        assert word not in code, word
