"""KOMET's switches in the page's Settings, the computer's side of them.

The page runs nothing. komet-core writes one small request file into KOMET_HOME/switch/ask, the only folder it shares
for this; this program, a systemd user service of the person KOMET belongs to (`komet-hub.sh switches on`), reads it,
compares it with the list below and calls komet-hub.sh with its OWN words, never with text from the file and never
through a shell. The one exception is a model's name (MODEL): it has to be a name and nothing else, it is handed over as one
word, and komet-hub.sh takes only a model the model server already has. What came of it goes into KOMET_HOME/switch/said, which komet-core only reads.

komet-core is not trusted here: whatever it writes, no more can happen than the changes on the list, at most LIMIT of
them in SPAN seconds. What lets the agent reach more (QUESTIONS) happens only after somebody pressed Allow on this
computer's own desktop: the page's password is komet-core's to check, this answer never passes through komet-core.
Remote access, backups, accounts and `down` are not on the list and never will be from here.

"Update" (RELEASE) is apart too: the page can have it looked up whether there is a newer release, and can ask for it. Which one, and
where it comes from, is not the page's to say: the newest release of the place this KOMET was installed from, and never an older one.

"Delete everything" (REMOVAL) is apart from the switches: the page can have the list of what would go made, and can ask
for the removal, which always puts the question on this desktop. komet-remove.sh does it, in a unit of its own, because
this service is one of the things that go.
Python's own library only; it runs outside the containers.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ON_OFF = ("on", "off")
WORDS = {"internet": ON_OFF, "browser": ON_OFF, "team": ON_OFF, "tasks": ON_OFF,
         "context": ("32k", "64k", "128k", "256k"), "loaded": ("always", "1h", "10m")}
# "own 256k" or "<name> 32k": the same names as `model_name` in komet-hub.sh and NAME in komet/hub/models.py
_PART = r"[A-Za-z0-9][A-Za-z0-9._-]*"
MODEL = re.compile(rf"(own|(?!komet-)(?:hf\.co/{_PART}/{_PART}|(?:[a-z0-9][a-z0-9_-]*/)?[a-z0-9][a-z0-9._-]*)(?::{_PART})?) (32k|64k|128k|256k)")
OWN_MODEL = "gemma4:26b-a4b-it-qat"  # as in komet-hub.sh
LINES = {"internet": "KOMET_HUB_INTERNET", "browser": "KOMET_HUB_BROWSER", "team": "KOMET_HUB_TEAM",
         "tasks": "KOMET_HUB_TASKS", "context": "KOMET_HUB_CONTEXT", "loaded": "KOMET_HUB_LOADED", "model": "KOMET_HUB_MODEL_BASE"}
NAMES = {"internet": "The agent's internet", "browser": "The agent's browser", "team": "Specialists",
         "tasks": "Tasks", "context": "The context size", "loaded": "How long the model stays loaded", "model": "The model"}
REMOVAL = {"remove": ("list", "all", "keep")}  # look only; everything; everything but saved files and backups, which are moved first
RELEASE = {"release": ("look", "go")}  # is there a newer release of KOMET; move to it
ASKED, SAID, LISTED, RELEASED = "request.json", "status.json", "removal.json", "release.json"
MAX_BYTES = 400
FRESH = 60.0  # seconds: an older request (this program was not running) is dropped, not carried out late
LIMIT, SPAN = 6, 600.0
# What is asked on the desktop before it is turned on. The words are these and never the request's.
QUESTIONS = {
    "internet": "Turn on the internet for KOMET's agent?\n\nThis was asked for in KOMET's Settings. The agent can then read public web "
                "pages, and could send out what it can read.",
    "browser": "Turn on the browser for KOMET's agent?\n\nThis was asked for in KOMET's Settings. The agent can then open web pages in a "
               "browser of its own.",
}
CUTS_OFF = "\n\nKOMET is stopped for this, and an answer it is working on is cut off."
NOT_YOU = "\n\nIf you did not ask for this, choose Not now."
QUESTION_SECONDS = 90.0
BEAT = 5.0  # seconds between two signs of life while the question is open
TOO_QUICK = 0.7  # seconds: nobody has read a dialog that soon; it failed, or a key was meant for another window
DESKTOP = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_CURRENT_DESKTOP", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "DBUS_SESSION_BUS_ADDRESS")
REMOVE_TITLE = "Delete KOMET and all of its files from this computer?"
REMOVE_WHAT = ("\n\nThis was asked for in KOMET's Settings. All accounts, conversations, projects and their files, the memory and the models "
               "are deleted, about {size}. This cannot be undone.")
REMOVE_KEPT = {"all": "\n\nSaved files (Outputs) and the backups in KOMET's folder are deleted too.",
               "keep": "\n\nSaved files (Outputs) and backups are moved to {kept} first."}
REMOVE_STARTS = 90.0  # seconds: by then the removal has taken this service away, or it did not get that far
COMMAND_SECONDS = 900
UPDATE_SECONDS = 5400  # an update may make every part of KOMET anew, over a slow line
NOTES = 6000  # characters of a release's notes that are kept
ANSWER_SECONDS = 120


def read_request(folder: Path, *, now=time.time) -> dict | None:
    """The request, taken out of the folder, as this program's own words; None when there is none or it is not one.
    One fixed name is looked at and no other. A link is not followed, and only an ordinary, small file is read."""
    path = folder / ASKED
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:  # a link, or something else that is not a file
        _drop(path)
        return None
    try:
        about = os.fstat(handle)
        raw = os.read(handle, MAX_BYTES + 1) if stat.S_ISREG(about.st_mode) else b""
    except OSError:
        raw = b""
    finally:
        os.close(handle)
    _drop(path)
    if not 0 < len(raw) <= MAX_BYTES or not -5.0 <= now() - about.st_mtime <= FRESH:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != {"id", "word", "value", "stop"} or not isinstance(data["stop"], bool):
        return None
    if not isinstance(data["id"], str) or not re.fullmatch(r"[0-9a-f]{32}", data["id"]):
        return None
    if data["word"] == "model" and isinstance(data["value"], str) and len(data["value"]) <= 170 and ".." not in data["value"]:
        named = MODEL.fullmatch(data["value"])
        return {"id": data["id"], "word": "model", "value": f"{named[1]} {named[2]}", "stop": data["stop"]} if named else None
    for word, values in (WORDS | REMOVAL | RELEASE).items():
        for value in values:
            if data["word"] == word and data["value"] == value:
                return {"id": data["id"], "word": word, "value": value, "stop": data["stop"]}
    return None


def _drop(path: Path) -> None:
    try:
        path.unlink()
    except IsADirectoryError:
        try:
            path.rmdir()
        except OSError:
            pass
    except OSError:
        pass


OFF_OR_ON = {"team": "1"}  # what holds with no line there, where that is not "off" (compose/docker-compose.hub.yml has the same)


def present(env_file: Path, word: str) -> str:
    """The value a switch has now, from its line in komet-hub.env. No other line is looked at."""
    found = ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        name, _, value = line.partition("=")
        if name == LINES[word]:
            found = value.strip()
    if word == "model":
        return f"{found if found and found != OWN_MODEL else 'own'} {present(env_file, 'context')}"
    if word == "loaded":
        return found if found and found != "-1" else "always"
    if word == "context":
        return f"{(int(found) if found.isdigit() else 131072) // 1024}k"
    return "on" if (found or OFF_OR_ON.get(word, "0")) == "1" else "off"


def command(word: str, value: str) -> list[str]:
    """What komet-hub.sh is called with."""
    if word != "model":
        return [word, value]
    name, size = value.split(" ")
    return ["model", "own", size] if name == "own" else ["model", "use", name, size]


def amount(size: float) -> str:
    return f"{size / 1e9:.0f} GB" if size >= 1e9 else f"{max(size / 1e6, 1):.0f} MB"


def desktop_environment() -> dict:
    """This program's environment with where the desktop is now. The service often starts before the desktop has told
    systemd, so systemd is asked at the moment of the question."""
    found = dict(os.environ)
    try:
        told = subprocess.run(["systemctl", "--user", "show-environment"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, errors="replace", timeout=10, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        told = ""
    for line in told.splitlines():
        name, _, value = line.partition("=")
        if name in DESKTOP and re.fullmatch(r"[\w./:=,@+-]+", value):
            found[name] = value
    return found


def dialog(env: dict, text: str) -> tuple[list[str], object] | None:
    """The program that asks, and how its end (exit code, what it wrote) is read as Allow. None: there is no desktop.
    In each of them Return means "Not now", and a dialog that is closed or fails is not an Allow."""
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return None
    kdialog, zenity, notify = (shutil.which(name, path=env.get("PATH")) for name in ("kdialog", "zenity", "notify-send"))
    if kdialog and (not zenity or "KDE" in env.get("XDG_CURRENT_DESKTOP", "").upper().split(":")):
        # KDE gives Return to its "yes" button, whatever is written on it: so that one is "Not now" and its "no" is
        # "Allow" (exit 1). A start that fails also ends with 1; the window's number says that a dialog was there.
        return ([kdialog, "--title", "KOMET", "--print-winid", "--yes-label", "Not now", "--no-label", "Allow", "--warningyesno", text],
                lambda code, wrote: code == 1 and re.search(r"^winId: \d+$", wrote, re.M) is not None)
    if zenity:
        return ([zenity, "--question", "--title=KOMET", "--no-markup", "--default-cancel", "--ok-label=Allow", "--cancel-label=Not now",
                 "--text=" + text], lambda code, wrote: code == 0)
    if notify:
        return ([notify, "--app-name=KOMET", f"--expire-time={int(QUESTION_SECONDS * 1000)}", "--action=no=Not now", "--action=allow=Allow",
                 "KOMET", text], lambda code, wrote: code == 0 and wrote.strip() == "allow")
    return None


def tell_desktop(text: str, *, environment=desktop_environment) -> None:
    """Say something that must be seen, in a window that stays until it is closed. Without a desktop: a notification, or nothing."""
    env = environment()
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return
    for name, words in (("kdialog", ["--title", "KOMET", "--msgbox", text]), ("zenity", ["--info", "--title=KOMET", "--no-markup", "--text=" + text]),
                        ("notify-send", ["--app-name=KOMET", "--expire-time=0", "KOMET", text])):
        program = shutil.which(name, path=env.get("PATH"))
        if program:
            try:
                if subprocess.run([program, *words], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=24 * 3600, check=False).returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass


def ask_desktop(text: str, beat, *, environment=desktop_environment, seconds: float = QUESTION_SECONDS, clock=time.monotonic) -> str:
    """Ask at the computer: "allow", "no", "silent" (nobody answered) or "nowhere" (no desktop to ask on). `beat()` is
    called while it waits."""
    env = environment()
    how = dialog(env, text)
    if how is None:
        return "nowhere"
    began = clock()
    try:
        asking = subprocess.Popen(how[0], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  text=True, errors="replace")
    except OSError:
        return "nowhere"
    try:
        while True:
            left = seconds - (clock() - began)
            if left <= 0:
                return "silent"
            try:
                wrote, _ = asking.communicate(timeout=min(BEAT, left))
                break
            except subprocess.TimeoutExpired:
                beat()
    finally:
        if asking.poll() is None:  # not answered, or something went wrong here: the question goes away with it
            asking.terminate()
            try:
                asking.communicate(timeout=3)
            except subprocess.TimeoutExpired:
                asking.kill()
                asking.communicate()
    return "allow" if clock() - began >= TOO_QUICK and how[1](asking.returncode, wrote) else "no"


class Switcher:
    """`run(words)` calls komet-hub.sh and gives (exit code, what it wrote to standard error); `answers()` is whether
    the page came back; `notify(text)` tells the person at the computer; `question(text, beat)` asks them (ask_desktop);
    `remover` looks and removes (class Remover). All are replaced in the tests."""

    def __init__(self, home: Path, *, run, answers, notify, question, remover=None, releases=None, clock=time.time):
        self._remover, self._releases = remover, releases
        self.ask, self.said, self.env = home / "switch" / "ask", home / "switch" / "said", home / "komet-hub.env"
        self._run, self._answers, self._notify, self._question, self._clock = run, answers, notify, question, clock
        self._times: list[float] = []
        self._last: dict | None = None
        try:
            held = json.loads((self.said / SAID).read_text(encoding="utf-8")).get("last")
            self._last = held if isinstance(held, dict) else None
        except (OSError, ValueError, AttributeError):
            pass
        if self._last and self._last.get("state") == "asking":  # it was stopped with the question open
            self._last.update(state="refused", text="The question on the computer's screen was cut off. Nothing was changed.", at=self._clock())
        if self._last and self._last.get("state") == "working":  # this program was stopped in the middle of it
            self._last.update(state="failed", text="The change was cut off. Look at what the switch says now.", at=self._clock())

    def say(self, **last) -> None:
        """The status file, written aside and moved into place. It has a time in it, so the page knows somebody is here."""
        if last:
            self._last = {**last, "at": self._clock()}
        aside = self.said / (SAID + ".new")
        aside.write_text(json.dumps({"alive": self._clock(), "last": self._last}), encoding="utf-8")
        aside.chmod(0o644)
        aside.replace(self.said / SAID)

    def once(self) -> bool:
        """Look once; whether there was something to do."""
        asked = read_request(self.ask, now=self._clock)
        if asked is None:
            return False
        word, value = asked["word"], asked["value"]
        told = {"id": asked["id"], "word": word, "value": value}
        now = self._clock()
        self._times = [at for at in self._times if now - at < SPAN]
        if word in REMOVAL:
            self.remove(told, asked["stop"])
            return True
        if word in RELEASE:
            self.release(told, asked["stop"])
            return True
        before = present(self.env, word)
        if before == value:
            self.say(**told, state="done", text=f"{NAMES[word]}: {value} already.")
            return True
        if len(self._times) >= LIMIT:
            self.say(**told, state="refused", text="Too many changes in a few minutes. Wait ten minutes, then try again.")
            return True
        self._times.append(now)  # a question that is refused counts too: nobody can keep putting it on the screen
        if value == "on" and word in QUESTIONS:
            no = self.not_allowed(told, QUESTIONS[word] + (CUTS_OFF if asked["stop"] else "") + NOT_YOU)
            if no:
                self.say(**told, state="refused", text=no)
                return True
            before = present(self.env, word)  # the question may have been open for a while
            if before == value:
                self.say(**told, state="done", text=f"{NAMES[word]}: {value} already.")
                return True
        self.say(**told, state="working", text="")
        code, wrote = self._run(command(word, value) + (["--now"] if asked["stop"] else []))
        if code != 0 and "Nothing was changed." in wrote and "KOMET is working in" in wrote:
            self._times.pop()  # nothing happened, so it does not count
            self.say(**told, state="busy", text="KOMET is working in a conversation, and this would cut it off. Nothing was changed.")
            return True
        if code == 0 and self._answers():
            self.say(**told, state="done", text=f"{NAMES[word]}: {value} now.")
            self._notify(f"{NAMES[word]}: {value} now, changed in KOMET's Settings.")
            return True
        back = 0
        if present(self.env, word) != before or code == 0:
            back, _ = self._run([*command(word, before), "--now"])
        if back == 0 and self._answers():
            text = f"That did not work. {NAMES[word]}: {before}, as before."
        else:
            text = f"That did not work, and KOMET did not come back by itself. At the computer: komet-hub.sh {' '.join(command(word, before))}"
        self.say(**told, state="failed", text=text)
        self._notify(text)
        return True

    def not_allowed(self, told: dict, text: str) -> str:
        """Put the question on the desktop and wait. Empty when it was allowed, else the sentence for the page."""
        self.say(**told, state="asking", text="")

        def beat():
            try:
                self.say()
            except OSError:
                pass  # a full disk for a moment: the question stays open, and the page sees that nobody writes
        answer = self._question(text, beat)
        _drop(self.ask / ASKED)  # one question at a time: whatever was asked for meanwhile is not carried out after it
        if answer == "allow":
            return ""
        return {"silent": "Nobody answered the question on the computer's screen, so nothing was changed.",
                "nowhere": "There is no desktop on the computer to ask on, so nothing was changed. At the computer: "
                           f"komet-hub.sh {told['word']} {told['value']}",
                }.get(answer, "Not allowed at the computer. Nothing was changed.")

    def release(self, told: dict, stop: bool) -> None:
        """Look whether there is a newer release, or move to it. The command keeps a copy of the data first and puts the version
        from before back when the new one does not start."""
        if self._releases is None or len(self._times) >= LIMIT:
            self.say(**told, state="refused", text="That is not possible here." if self._releases is None else
                     "Asked for too often in a few minutes. Wait ten minutes, then try again.")
            return
        self._times.append(self._clock())
        self.say(**told, state="working", text="")
        found, why = self._releases.look()
        if found is None:
            self.say(**told, state="failed", text=why)
            return
        self._released(found)
        if told["value"] == "look" or not found["newer"]:
            self.say(**told, state="done", text="" if found["newer"] else "KOMET is up to date.")
            return
        code, wrote = self._run(["update", "release", *(["--now"] if stop else [])])
        if code != 0 and "Nothing was changed." in wrote and "KOMET is " in wrote:
            self._times.pop()
            self.say(**told, state="busy", text="KOMET is working in a conversation, and the update would cut it off. Nothing was changed.")
            return
        if code == 0 and self._answers():
            self._released({**found, "now": found["latest"], "newer": False})
            self.say(**told, state="done", text=f"KOMET is updated to {found['latest']}.")
            self._notify(f"KOMET is updated to {found['latest']}.")
            return
        text = ("The new version did not start, so the one from before is running again. Your data was not changed." if self._answers() else
                "The update did not work, and KOMET did not come back by itself. At the computer: komet-hub.sh back")
        if "changes of its own" in wrote:
            text = "KOMET's installed files were changed by hand, so it was not updated. At the computer, komet-hub.sh update says which."
        self.say(**told, state="failed", text=text)
        self._notify(text)

    def _released(self, found: dict) -> None:
        aside = self.said / (RELEASED + ".new")
        aside.write_text(json.dumps({**found, "at": self._clock()}), encoding="utf-8")
        aside.chmod(0o644)
        aside.replace(self.said / RELEASED)

    def remove(self, told: dict, stop: bool) -> None:
        """Delete everything: make the list for the page, or ask on the desktop and hand the work to a unit of its own."""
        value = told["value"]
        if self._remover is None:
            self.say(**told, state="refused", text="That is not possible here. Nothing was deleted.")
            return
        if len(self._times) >= LIMIT:
            self.say(**told, state="refused", text="Asked for too often in a few minutes. Wait ten minutes, then try again.")
            return
        self._times.append(self._clock())
        self.say(**told, state="working", text="")
        found, why = self._remover.look()
        if found is None:
            self.say(**told, state="failed", text=why or "What would go could not be listed. Nothing was deleted.")
            return
        if value == "list":
            aside = self.said / (LISTED + ".new")
            aside.write_text(json.dumps(found), encoding="utf-8")
            aside.chmod(0o644)
            aside.replace(self.said / LISTED)
            self.say(**told, state="done", text="")
            return
        why = self._remover.ready(keep=value == "keep", stop=stop)
        if why:
            busy = "KOMET is working in" in why and not stop
            self.say(**told, state="busy" if busy else "failed", text=why)
            return
        size = amount(sum(item.get("size") or 0 for item in found["goes"]))
        text = REMOVE_TITLE + REMOVE_WHAT.format(size=size) + REMOVE_KEPT[value].format(kept=found["kept"]) + (CUTS_OFF if stop else "") + NOT_YOU
        no = self.not_allowed(told, text)
        if no:
            self.say(**told, state="refused", text=no.replace("changed", "deleted").replace(" At the computer: komet-hub.sh remove " + value,
                                                                                            " At the computer: komet-hub.sh remove-everything"))
            return
        self.say(**told, state="working", text="")
        # From here on this service is one of the things that are removed. Coming back from this call means it was not.
        self.say(**told, state="failed", text=self._remover.start(keep=value == "keep", stop=stop))



class Remover:
    """komet-hub.sh remove-everything, for the page. Every word given to it is written here."""

    def __init__(self, script: Path, home: Path, unit: str):
        self._words, self._home, self._unit = ["bash", str(script), "remove-everything"], home, unit

    def _call(self, *words):
        try:
            done = subprocess.run([*self._words, *words], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                                  timeout=COMMAND_SECONDS, check=False)
        except subprocess.TimeoutExpired:
            return 124, "", ""
        return done.returncode, done.stdout, done.stderr.strip().removeprefix("komet-hub: ")[-600:]

    def look(self) -> tuple[dict | None, str]:
        code, wrote, why = self._call("--json")
        try:
            return (json.loads(wrote), "") if code == 0 else (None, why)
        except ValueError:
            return None, ""

    def ready(self, *, keep: bool, stop: bool) -> str:
        code, _, why = self._call("--ready", *(["--keep"] if keep else []), *(["--now"] if stop else []))
        return "" if code == 0 else why or "It could not be told whether KOMET can be removed now. Nothing was deleted."

    def start(self, *, keep: bool, stop: bool) -> str:
        words = [*self._words, "--carry-out", *(["--keep"] if keep else []), *(["--now"] if stop else [])]
        logs = f"See: journalctl --user -u {self._unit}, and the newest KOMET-removed file in your home folder."
        made = subprocess.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit={self._unit}", f"--setenv=KOMET_HOME={self._home}", *words],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60, check=False)
        if made.returncode:
            return "The removal could not be started. Nothing was deleted. At the computer: komet-hub.sh remove-everything"
        until = time.monotonic() + REMOVE_STARTS
        while time.monotonic() < until:
            time.sleep(1)
            if subprocess.run(["systemctl", "--user", "is-active", "--quiet", self._unit], stdin=subprocess.DEVNULL, check=False).returncode:
                return f"The removal ended before it was through. {logs}"
        return f"The removal has not come far in {REMOVE_STARTS:.0f} seconds. {logs}"


class Releases:
    """The newest release of the place the installed KOMET came from, told by its tags (v1.2.3), and what GitHub says is new in it."""

    def __init__(self, app: Path, *, fetch=None):
        self._app, self._fetch = app, fetch or self._get

    def _git(self, *words):
        try:
            done = subprocess.run(["git", "-C", str(self._app), *words], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                                  timeout=120, check=False, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
        except (OSError, subprocess.TimeoutExpired):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    @staticmethod
    def _get(address: str) -> dict:
        asked = urllib.request.Request(address, headers={"User-Agent": "KOMET", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(asked, timeout=20) as answer:
            return json.loads(answer.read(1_000_000))

    def look(self) -> tuple[dict | None, str]:
        place = self._git("remote", "get-url", "origin")
        if not place:
            return None, "This KOMET has nowhere to fetch a newer version from."
        if self._git("fetch", "-q", "--tags", "origin", "+refs/heads/*:refs/remotes/origin/*") is None:
            return None, "The place KOMET's releases are kept could not be reached. Is this computer online?"
        tags = [re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", tag) for tag in (self._git("tag", "-l") or "").split()]
        numbers = [tuple(map(int, tag.groups())) for tag in tags if tag]
        if not numbers:
            return None, "There is no release there yet."
        latest = ".".join(map(str, max(numbers)))
        newer = self._git("merge-base", "--is-ancestor", f"v{latest}^{{commit}}", "HEAD") is None  # a later state than the release is no older one
        near = self._git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")
        found = {"now": near[1:] if near else "", "latest": latest, "newer": newer, "title": f"KOMET {latest}", "notes": "", "page": ""}
        project = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?", place)
        if project:
            found["page"] = f"https://github.com/{project[1]}/releases/tag/v{latest}"
            try:
                told = self._fetch(f"https://api.github.com/repos/{project[1]}/releases/tags/v{latest}")
                found.update(title=str(told.get("name") or found["title"])[:200], notes=str(told.get("body") or "")[:NOTES])
            except (OSError, ValueError, AttributeError):
                pass  # the version is known all the same; its page has the notes
        return found, ""


def main(words=()) -> int:
    if len(words) == 2 and words[0] == "--tell":  # komet-remove.sh, at its end
        tell_desktop(words[1])
        return 0
    script = Path(__file__).resolve().with_name("komet-hub.sh")
    home = Path(os.environ.get("KOMET_HOME") or Path.home() / "Komet")
    here = Path(__file__).resolve()
    mine = here.read_bytes()

    def run(words):
        # nothing from the request is in `words`: read_request gave back entries of WORDS
        try:
            done = subprocess.run(["bash", str(script), *words], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                  text=True, errors="replace", timeout=UPDATE_SECONDS if words[0] == "update" else COMMAND_SECONDS, check=False)
        except subprocess.TimeoutExpired:
            print(f"komet-switch: {' '.join(words)}: no end after {COMMAND_SECONDS} s", flush=True)
            return 124, ""
        print(f"komet-switch: {' '.join(words)}: exit {done.returncode}", flush=True)
        if done.returncode:
            print(done.stderr[-2000:], flush=True)  # in this person's own journal; never in what komet-core reads
        return done.returncode, done.stderr

    def answers():
        port = "3090"
        for line in (home / "komet-hub.env").read_text(encoding="utf-8").splitlines():
            if line.startswith("KOMET_HUB_PORT=") and line[15:].strip().isdigit():
                port = line[15:].strip()
        until = time.monotonic() + ANSWER_SECONDS
        while time.monotonic() < until:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as answer:
                    if answer.status == 200:
                        return True
            except OSError:
                pass
            time.sleep(1)
        return False

    def notify(text):
        try:
            subprocess.run(["notify-send", "--app-name=KOMET", "KOMET", text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass  # no desktop: the page says it all the same

    switcher = Switcher(home, run=run, answers=answers, notify=notify, question=ask_desktop,
                        remover=Remover(script, home, "komet-removal"), releases=Releases(script.parents[2]))
    written = 0.0
    while True:
        try:
            if switcher.once() or time.monotonic() - written > 10:
                switcher.say()
                written = time.monotonic()
        except OSError as exc:
            print(f"komet-switch: {type(exc).__name__}", flush=True)
        try:
            if here.read_bytes() != mine:  # KOMET was updated or went back: systemd starts the program that is there now
                return 0
        except OSError:
            return 0
        time.sleep(1)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
