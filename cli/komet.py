#!/usr/bin/env python3
"""komet: KOMET in a terminal. One file, the Python standard library only.

It talks to the hub's own gateway and to nothing else. It signs in with KOMET's own accounts; the hub gives a
program that is not a browser its session token in the answer, and this file keeps it (owner-only file) and
sends it as `Authorization: Bearer`. The password is typed or read from standard input, never taken as an
argument and never stored. A request whose outcome is not known is never sent a second time.
"""
from __future__ import annotations

import argparse
import base64
import codecs
import datetime
import difflib
import getpass
import hashlib
import itertools
import json
import os
import queue
import re
import secrets
import select
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import textwrap
import threading
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

VERSION = "1.2.0"
MAX_FILE = 50 * 1024 * 1024  # the hub takes files up to this size
DEFAULT_HUB = "http://localhost:3090"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
RUNNING_NOTE = "ctrl-c to stop"
SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
KEPT, LONGEST = 300, 4000  # how many sent messages are kept between runs, and the longest one that is


# How komet ends, for a script that runs it: the number, and the word a failure carries with --json.
DONE, FAILED, MISTAKE, SIGN_IN, AWAY, TIMED_OUT, INTERRUPTED = 0, 1, 2, 3, 7, 124, 130
FORK_WAIT = 300.0  # seconds: the files of a conversation are copied
ENDINGS = {FAILED: "failed", MISTAKE: "invalid_arguments", SIGN_IN: "sign_in_required", AWAY: "unavailable", TIMED_OUT: "timeout",
           INTERRUPTED: "interrupted"}


class Problem(Exception):
    """A message for the person; `uncertain` when a request may or may not have been taken. `code` is what komet ends
    with when the problem ends it: a mistake in what was typed (MISTAKE), no sign-in (SIGN_IN), a hub that does not
    answer (AWAY), or anything else (FAILED)."""

    def __init__(self, text: str, *, uncertain: bool = False, status: int = 0, code: int = FAILED):
        super().__init__(text)
        self.uncertain, self.status, self.code = uncertain, status, code


class Mistake(Problem):
    """What was typed cannot be done as it stands: something is missing, or names nothing that is there."""

    def __init__(self, text: str):
        super().__init__(text, code=MISTAKE)


# ---------------------------------------------------------------- where the session is kept

def state_path(env=os.environ) -> Path:
    if env.get("KOMET_CLI_STATE"):
        return Path(env["KOMET_CLI_STATE"])
    if os.name == "nt" and env.get("APPDATA"):
        return Path(env["APPDATA"]) / "Komet" / "cli.json"
    return Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "komet" / "cli.json"


def load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    handle = os.open(str(temp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(handle, "w", encoding="utf-8") as out:
        json.dump(data, out)
    os.replace(temp, path)


def history_path(state: Path) -> Path:
    """Where the messages sent before are kept: beside the session file, in a file of its own."""
    return state.with_name(state.stem + "-history.json")


def load_history(path: Path, account: str) -> list[str]:
    """What this account sent before from this terminal command, oldest first. Another account's is never read."""
    kept = load_state(path).get(account)
    return [text for text in kept if isinstance(text, str) and text][-KEPT:] if isinstance(kept, list) else []


def keep_history(path: Path, account: str, sent: list[str] | None) -> None:
    """Keeps an account's sent messages (owner-only file), or forgets them with None. A very long one is not kept."""
    data = load_state(path)
    if sent is None:
        if account not in data:
            return
        del data[account]
    else:
        data[account] = [text for text in sent if len(text) <= LONGEST][-KEPT:]
    try:
        save_state(path, data)
    except OSError:
        pass  # a convenience: a folder that cannot be written to costs the history, not the conversation


def checked_hub(address: str) -> str:
    """The hub's address, refused when a password or token would cross a network in the clear."""
    parts = urlsplit(address if "//" in address else "http://" + address)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise Mistake("That is not a hub address. Example: http://localhost:3090")
    if parts.scheme == "http" and parts.hostname not in LOCAL_HOSTS:
        raise Mistake("KOMET does not send a password over plain http to another computer. Use https or this computer's hub.")
    return f"{parts.scheme}://{parts.netloc}"


# ---------------------------------------------------------------- the hub

def http_transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float):
    request = urllib.request.Request(url, data=body, method=method, headers=headers)  # noqa: S310  (http or https: checked_hub)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # the hub is local: no proxy
    try:
        with opener.open(request, timeout=timeout) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


class Hub:
    def __init__(self, address: str, token: str | None = None, *, transport=http_transport):
        self.address, self.token, self._transport = address, token, transport

    def ask(self, method: str, path: str, raw: bytes | None = None, kind: str | None = None, *, timeout: float = 60.0) -> bytes:
        """One request; the answer's bytes. A refusal is a Problem with the hub's own sentence."""
        headers = {"x-komet-client": "cli", "accept": "application/json"}
        if self.token:
            headers["authorization"] = "Bearer " + self.token
        if raw is not None:
            headers["content-type"] = kind or "application/json"
        change = method != "GET"
        try:
            status, data = self._transport(method, self.address + "/hub/api" + path, headers, raw, timeout)
        except (urllib.error.URLError, ConnectionError) as exc:
            reason = getattr(exc, "reason", exc)
            # A hub on another computer of the person's (remote access, over https). Both happen before anything is sent,
            # so neither leaves it open whether the hub took a message.
            if isinstance(reason, ssl.SSLCertVerificationError):
                raise Problem(f"The certificate of {self.address} could not be verified, so nothing was sent to it.", code=AWAY) from None
            if isinstance(reason, socket.gaierror):
                far = (urlsplit(self.address).hostname or "").endswith(".ts.net")
                raise Problem(f"{self.address} was not found." + (" Is Tailscale switched on at this computer?" if far else ""), code=AWAY) from None
            if isinstance(reason, (ConnectionRefusedError, FileNotFoundError)) or "refused" in str(reason).lower():
                raise Problem(f"KOMET's hub is not answering at {self.address}. Is it started?", code=AWAY) from None
            raise Problem("The hub did not answer.", uncertain=change, code=AWAY) from None
        except (TimeoutError, OSError):
            raise Problem("The hub did not answer.", uncertain=change, code=AWAY) from None
        if status == 401 and path != "/login":
            raise Problem("Sign in first: komet login", status=401, code=SIGN_IN)
        if status == 502 and urlsplit(self.address).hostname not in LOCAL_HOSTS:
            # Tailscale answers for a computer whose KOMET is stopped: the way there stays when KOMET goes down
            raise Problem(f"KOMET's hub is not answering at {self.address}. Is it started?", uncertain=change, code=AWAY)
        if status >= 400:
            answer = self._dict(data)
            text = answer.get("error") if isinstance(answer.get("error"), str) else f"The hub refused the request ({status})."
            # 404: what was named is not there (a file, a conversation, a copy), which is the command's mistake
            raise Problem(text, uncertain=answer.get("uncertain") is True, status=status, code=MISTAKE if status == 404 else FAILED)
        return data or b""

    @staticmethod
    def _dict(data) -> dict:
        try:
            answer = json.loads(data or b"{}")
        except ValueError:
            return {}
        return answer if isinstance(answer, dict) else {}

    def call(self, method: str, path: str, body: dict | None = None, *, timeout: float = 60.0):
        raw = json.dumps(body).encode("utf-8") if body is not None else None
        return self._dict(self.ask(method, path, raw, timeout=timeout))


# ---------------------------------------------------------------- how things look

class Look:
    def __init__(self, out, *, color: bool | None = None, width: int | None = None):
        self.out = out
        tty = hasattr(out, "isatty") and out.isatty()
        self.color = (tty and not os.environ.get("NO_COLOR")) if color is None else color
        self.live = tty
        self.width = width or max(40, min(shutil.get_terminal_size((100, 24)).columns, 140))
        self.sink = None

    def paint(self, text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color and text else text

    def dim(self, text):
        return self.paint(text, "2")

    def bold(self, text):
        return self.paint(text, "1")

    def accent(self, text):
        return self.paint(text, "38;5;45")

    def good(self, text):
        return self.paint(text, "38;5;78")

    def bad(self, text):
        return self.paint(text, "38;5;203")

    def write(self, text: str = "", again=None) -> None:
        """`again` gives the same lines for another width: the live terminal asks for them when its window was made narrower."""
        if self.sink:  # the live terminal keeps its message box under what is written
            self.sink(text, again)
            return
        self.out.write(text + "\n")
        self.out.flush()

    def status(self, text: str) -> None:
        """A line that is drawn over itself (only on a real terminal)."""
        if self.live and not self.sink:
            self.out.write("\r\x1b[2K" + text)
            self.out.flush()

    def clear_status(self) -> None:
        if self.live and not self.sink:
            self.out.write("\r\x1b[2K")
            self.out.flush()


def clean(text: str) -> str:
    """Text from the hub with terminal control sequences taken out, so that it cannot move the cursor or recolor."""
    text = re.sub(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]", "", text if isinstance(text, str) else "")
    return "".join(ch for ch in text if ch in "\n\t" or ch >= " ")


def specialist(item) -> str:
    """The name of the specialist an item of the hub's is from ("researcher"), or "" when it is KOMET's own. A
    specialist is a second agent KOMET handed a part of the work to; its steps show in the same conversation."""
    who = item.get("who") if isinstance(item, dict) else None
    return who if isinstance(who, str) and re.fullmatch(r"[a-z]{1,20}", who) else ""


def writing_now(hub: Hub, conversation: str) -> tuple[str, bool] | None:
    """The words of the step KOMET is writing, and whether they are thoughts rather than the answer. None when there are
    none; raises Problem with status 404 from a hub that is older than this (it then stops being asked)."""
    now = hub.call("GET", f"/conversations/{conversation}/writing", timeout=10.0).get("writing")
    if not isinstance(now, dict):
        return None
    said, thought = (now.get(key) if isinstance(now.get(key), str) else "" for key in ("text", "thinking"))
    return (clean(said), False) if said.strip() else (clean(thought), True) if thought.strip() else None


def one_line(text: str, width: int) -> str:
    line = " ".join(clean(text).split())
    return line if len(line) <= width else line[: max(1, width - 1)] + "…"


def duration(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m {seconds % 60:02d}s"


def size(number) -> str:
    return f"{number / 2**30:.1f} GB" if isinstance(number, (int, float)) else "?"


def amount(number: int) -> str:
    """A file's size in the unit that fits it."""
    for unit, scale in (("GB", 2**30), ("MB", 2**20), ("KB", 2**10)):
        if number >= scale:
            return f"{number / scale:.1f} {unit}"
    return f"{number} B"


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
STYLES = {"code": "38;5;180", "bold": "1", "italic": "3", "link": "4;38;5;45", "dim": "2", "strike": "9", "head": "1;38;5;45"}
INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)|~~(.+?)~~|(?<![\w*])\*([^*\s](?:[^*]*[^*\s])?)\*(?![\w*])")
RULE = re.compile(r"\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*")


def width_of(text: str) -> int:
    """The columns a text takes on the screen: colors take none, wide characters two."""
    return sum(0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in ANSI.sub("", text))


def cut(text: str, width: int) -> str:
    """A painted line shortened to a width, its colors kept and closed."""
    if width_of(text) <= width:
        return text
    out, used = [], 0
    for piece in re.split(r"(\x1b\[[0-9;?]*[A-Za-z])", text):
        if piece.startswith("\x1b["):
            out.append(piece)
            continue
        for ch in piece:
            if used + width_of(ch) > width - 1:
                return "".join(out) + "…\x1b[0m"
            out.append(ch)
            used += width_of(ch)
    return "".join(out)


def spans(line: str) -> list[tuple[str, str]]:
    """A line as pieces of text, each with how it is written: code, bold, italic, link, struck out or plain."""
    out, at = [], 0
    for found in INLINE.finditer(line):
        if found.start() > at:
            out.append((line[at:found.start()], ""))
        code, bold, label, address, struck, italic = found.groups()
        if code is not None:
            out.append((code, "code"))
        elif bold is not None:
            out.append((bold, "bold"))
        elif label is not None:
            out.append((label, "link"))
            if address != label:
                out.append((f" ({address})", "dim"))
        elif struck is not None:
            out.append((struck, "strike"))
        else:
            out.append((italic, "italic"))
        at = found.end()
    if at < len(line):
        out.append((line[at:], ""))
    return out


def painted(parts, look: Look) -> str:
    return "".join(look.paint(text, STYLES[style]) if style else text for text, style in parts)


def wrapped(parts, width: int) -> list[list[tuple[str, str]]]:
    """Pieces of text broken into lines of a width at the spaces; a word longer than a line is cut."""
    width = max(8, width)
    lines, line, used = [], [], 0
    for text, style in parts:
        for token in re.findall(r"\s+|\S+", text):
            if token.isspace():
                if line and used + 1 <= width:
                    line.append((" ", style))
                    used += 1
                continue
            while width_of(token) > width:  # a word that no line holds
                room = width - used
                if room < 4:
                    lines.append(line)
                    line, used, room = [], 0, width
                line.append((token[:room], style))
                lines.append(line)
                line, used, token = [], 0, token[room:]
            if used + width_of(token) > width and line:
                while line and line[-1][0].isspace():
                    line.pop()
                lines.append(line)
                line, used = [], 0
            if token:
                line.append((token, style))
                used += width_of(token)
    while line and line[-1][0].isspace():
        line.pop()
    if line or not lines:
        lines.append(line)
    return lines


def table(rows: list[list[str]], aligns: list[str], look: Look, width: int | None) -> list[str]:
    """A table drawn with lines, its columns narrowed and its cells wrapped until it fits the width."""
    count = max(len(row) for row in rows)
    cells = [[spans(cell.strip()) for cell in row + [""] * (count - len(row))] for row in rows]
    widths = [max(3, max(sum(width_of(text) for text, _ in row[column]) for row in cells)) for column in range(count)]
    room = (width - 3 * count - 1) if width else None
    while room is not None and sum(widths) > room and max(widths) > 6:
        widths[widths.index(max(widths))] -= 1
    edge = STYLES["dim"]

    def line(left: str, middle: str, right: str) -> str:
        return look.paint(left + middle.join("─" * (w + 2) for w in widths) + right, edge)
    out, bar = [line("┌", "┬", "┐")], look.paint("│", edge)
    for number, row in enumerate(cells):
        broken = [wrapped(cell, widths[column]) for column, cell in enumerate(row)]
        for depth in range(max(len(cell) for cell in broken)):
            shown = []
            for column, cell in enumerate(broken):
                parts = cell[depth] if depth < len(cell) else []
                text = painted([(t, "bold" if number == 0 and not st else st) for t, st in parts], look)
                gap = " " * (widths[column] - sum(width_of(t) for t, _ in parts))
                shown.append(gap + text if aligns[column:column + 1] == ["right"] else text + gap)
            out.append(bar + " " + f" {bar} ".join(shown) + " " + bar)
        if number == 0:
            out.append(line("├", "┼", "┤"))
    out.append(line("└", "┴", "┘"))
    return out


PICTURE = re.compile(r"^\s*!\[([^\]\n]*)\]\(([^()\s:?#\\]+\.(?:png|jpe?g|gif|webp))\)\s*$", re.IGNORECASE)


def markdown(text: str, look: Look, width: int | None = None) -> list[str]:
    """The answer as a terminal shows it: headings, lists, tables, quotes, code blocks, bold, code and links.
    With a width (a real terminal) the lines are wrapped to it; without, each line stays one line. Nothing is run."""
    out, lines, at, code = [], clean(text).split("\n"), 0, False

    def flow(parts, first: str = "", rest: str = "", lead: int = 0) -> None:
        if width is None:
            out.append(first + painted(parts, look))
            return
        for number, row in enumerate(wrapped(parts, width - lead)):
            out.append((rest if number else first) + painted(row, look))
    while at < len(lines):
        line = lines[at]
        at += 1
        if line.strip().startswith("```"):
            code = not code
            continue
        shown = None if code else PICTURE.match(line)
        if shown:  # a picture of the conversation's folder: a terminal names it, the page shows it
            flow([(f"[picture: {shown.group(2)}" + (f", {shown.group(1)}" if shown.group(1) else "") + "]", "dim")], "  ", "  ", 2)
            continue
        if code:
            out.append("    " + look.paint(line, STYLES["code"]))
            continue
        if "|" in line and at < len(lines) and "|" in lines[at] and RULE.fullmatch(lines[at]):
            def cells(row: str) -> list[str]:
                return [cell.replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", row.strip().strip("|"))]
            aligns = ["right" if cell.strip().endswith(":") and not cell.strip().startswith(":") else "left" for cell in cells(lines[at])]
            rows, at = [cells(line)], at + 1
            while at < len(lines) and "|" in lines[at] and lines[at].strip():
                rows.append(cells(lines[at]))
                at += 1
            out += table(rows, aligns, look, width)
            continue
        heading = re.match(r"\s{0,3}(#{1,6})\s+(.*)", line)
        if heading:
            flow([(text, style or "head") for text, style in spans(heading.group(2).strip("# "))])
            continue
        if re.fullmatch(r"\s*([-*_])(\s*\1){2,}\s*", line):
            out.append(look.dim("─" * min(48, width or 48)))
            continue
        quote = re.match(r"\s*>\s?(.*)", line)
        if quote:
            flow(spans(quote.group(1)), look.dim("▌ "), look.dim("▌ "), 2)
            continue
        bullet = re.match(r"(\s*)[-*+]\s+(?:\[([ xX])\]\s+)?(.*)", line)
        if bullet:
            mark = "• " if bullet.group(2) is None else ("☐ " if bullet.group(2) == " " else "☑ ")
            flow(spans(bullet.group(3)), bullet.group(1) + mark, bullet.group(1) + "  ", len(bullet.group(1)) + 2)
            continue
        numbered = re.match(r"(\s*)(\d+[.)])\s+(.*)", line)
        if numbered:
            lead = len(numbered.group(1)) + len(numbered.group(2)) + 1
            flow(spans(numbered.group(3)), numbered.group(1) + numbered.group(2) + " ", " " * lead, lead)
            continue
        indent = re.match(r"\s*", line).group(0)
        flow(spans(line[len(indent):]), indent, indent, len(indent))
    while out and not out[-1].strip():
        out.pop()
    return out


def step_lines(item: dict, look: Look, verbose: int) -> list[str]:
    """The lines one hub item becomes at a verbosity of 0 (answers only) to 4 (everything)."""
    kind, text = item.get("kind"), item.get("text") if isinstance(item.get("text"), str) else ""
    who = specialist(item)
    by = look.dim(who + ": ") if who else ""  # whose step it is, when it is not KOMET's own
    room = look.width - 14 - (len(who) + 2 if who else 0)
    if kind == "assistant":
        head = look.bold(look.accent(who.capitalize())) + look.dim(" · specialist's report to KOMET") if who else look.bold(look.accent("KOMET"))
        return ["", head] + ["  " + line for line in markdown(text, look, look.width - 3 if look.live else None)] + [""]
    if kind == "user":  # the person's own words are on the screen already; what a task of theirs sent is not (komet/hub/tasks.py)
        return ["", look.dim("Task  ") + clean(text).replace("\n", "\n      ")] if item.get("task") is True else []
    if kind == "error":
        return [look.bad("✗ Error    ") + by + one_line(text, room)]
    if item.get("check") is True:  # its own second look at a program it wrote (komet/hub/second.py): a second answer follows
        if item.get("past") is True:
            return [look.dim("● KOMET's check of its work")]
        return ["", look.accent("● " + one_line(text, look.width - 4)) + look.dim("  The answer above stands."), ""]
    if kind == "note":
        return [look.dim("● " + one_line(text, look.width - 4))]
    if verbose < 1:
        return []
    if kind == "thought":
        if verbose >= 3:
            return [look.dim("● Thought  " + (who + ": " if who else "") + line) for line in clean(text).strip().split("\n")]
        return [look.dim("● Thought  " + (who + ": " if who else "") + one_line(text, room))]
    if kind == "command":
        if verbose >= 3:
            lines = clean(text).strip().split("\n")
            return [look.accent("● Ran      ") + by + lines[0]] + ["           " + line for line in lines[1:]]
        return [look.accent("● Ran      ") + by + one_line(text, room)]
    if kind == "file":
        verb, _, path = clean(text).partition(" ")
        label = {"create": "Wrote", "replace": "Rewrote", "edit": "Edited", "view": "Read", "undo": "Undid"}.get(verb, "File")
        return [look.accent(f"● {label:<9}") + by + one_line(path, room)]
    if kind == "tool":
        return [look.accent("● Used     ") + by + one_line(text, room)]
    if kind in ("output", "result"):
        failed = item.get("failed") is True
        lines = [line for line in clean(text).rstrip().split("\n") if line.strip()]
        if kind == "result" and not failed and verbose < 3:
            return []
        keep = {1: 0, 2: 6, 3: 30}.get(verbose, 10_000)
        if failed:
            keep = max(keep, 3)
        code = item.get("exit")
        out = []
        if failed:
            out.append(look.bad("  ✗ failed" + (f" (exit {code})" if isinstance(code, int) else "")))
        shown = lines[-keep:] if keep else []
        if keep and len(lines) > len(shown):
            out.append(look.dim(f"  ⎿ … {len(lines) - len(shown)} more lines"))
        out += [look.dim("  ⎿ " + line[: look.width - 6]) for line in shown]
        return out
    return []


# ---------------------------------------------------------------- one turn

def both(first: str, second: str) -> str:
    """The answer, and what KOMET said after it had checked its work: neither takes the other's place."""
    return first + "\n\n" + second if first and second else first or second


def follow(hub: Hub, conversation: str, look: Look, *, verbose: int, after: int = 0, limit: float | None = None,
           sleep=time.sleep, clock=time.monotonic, show_answer: bool = True) -> dict:
    """Shows what happens in a conversation until the agent stops working. Returns what was seen."""
    started, seen, steps, answer, stopping, status = clock(), after, 0, "", False, "unknown"
    first = ""  # the answer that was there when KOMET began to check its work: it stands, and what the check found comes after it
    context, who, late = None, "", False  # late: the time given with `limit` ran out
    frames = itertools.cycle(SPIN)
    live, tail = look.live and not look.sink, ""  # only a real terminal has the line that is drawn over itself
    while True:
        try:
            data = hub.call("GET", f"/conversations/{conversation}/events?after={seen}")
            items = data.get("items") if isinstance(data.get("items"), list) else []
            status = data.get("status") if isinstance(data.get("status"), str) else "unknown"
            context = data.get("context") if isinstance(data.get("context"), dict) else context
            who = specialist(data)  # the specialist that is the one at work now, if one is
            if items:
                look.clear_status()
            for item in items:
                if not isinstance(item, dict):
                    continue
                if item.get("kind") == "assistant" and not specialist(item):  # the answer is KOMET's; a specialist's is a report to it
                    answer = item.get("text") or answer
                elif item.get("check") is True:
                    first, answer = both(first, answer), ""
                elif item.get("kind") in ("command", "file", "tool"):
                    steps += 1
                if item.get("kind") == "assistant" and not show_answer and (not specialist(item) or verbose < 1):
                    continue  # the caller prints KOMET's answer itself; a specialist's report is shown with the steps
                for line in step_lines(item, look, verbose):
                    look.write(line)
            seen = data.get("next") if isinstance(data.get("next"), int) else seen + len(items)
            if not data.get("working") and not items:
                break
            if limit is not None and clock() - started > limit and not stopping:
                stopping = late = True
                hub.call("POST", f"/conversations/{conversation}/stop", {})
            if live and data.get("working") and not stopping:
                try:
                    now = writing_now(hub, conversation)
                    tail = " ".join(now[0].split()) if now else ""
                except Problem as exc:
                    live, tail = exc.status != 404, ""  # an older hub: the answer arrives whole, as before
            else:
                tail = ""
            for _ in range(5):
                note = "Stopping…" if stopping else "Writing…" if tail else "Checking its work…" if data.get("checking") is True else "Working…"
                if who and not stopping:
                    note = who.capitalize() + " " + note.lower()
                head = f" {note} " + look.dim(f"{duration(clock() - started)} · ")
                room = (look.width or shutil.get_terminal_size((100, 24)).columns) - len(note) - 16
                rest = look.dim(("…" + tail[-(room - 1):] if len(tail) > room else tail) if tail and room > 20 else RUNNING_NOTE)
                look.status(look.accent(next(frames)) + head + rest)
                sleep(0.12)
        except KeyboardInterrupt:
            look.clear_status()
            if stopping:
                look.write(look.dim("Left it. The conversation may still be stopping."))
                break
            stopping = True
            try:
                hub.call("POST", f"/conversations/{conversation}/stop", {})
                look.write(look.dim("Asked KOMET to stop. Ctrl-c again to leave without waiting."))
            except Problem as exc:
                look.write(look.bad(str(exc)))
                break
    look.clear_status()
    return {"id": conversation, "status": status, "answer": both(first, answer), "steps": steps, "seconds": round(clock() - started, 1),
            "first": bool(first), "next": seen, "stopped": stopping, "late": late, "context": context}


def send(hub: Hub, conversation: str | None, text: str, files=(), project: str | None = None) -> str:
    """Starts a conversation with the text, or adds the text to one. Never sent twice.

    Files (name, bytes) go into the conversation's folder first; a new conversation is then made without its message."""
    if conversation is None:
        body = {"text": text, **({"send": False} if files else {}), **({"project": project} if project else {})}
        made = hub.call("POST", "/conversations", body, timeout=120.0)["id"]
        if not files:
            return made
        conversation = made
    for name, data in files:
        put(hub, conversation, name, data)
    hub.call("POST", f"/conversations/{conversation}/messages", {"text": text}, timeout=120.0)
    return conversation


def load(path: str) -> tuple[str, bytes]:
    """A file of this computer as (its name, its bytes); a Problem when it cannot be read or is too large."""
    found = Path(path).expanduser()
    try:
        if found.is_dir():
            raise Mistake(f"{path} is a folder. Name a file in it.")
        if found.stat().st_size > MAX_FILE:  # asked before it is read: a very large file is not taken into memory first
            raise Mistake(f"{path} is larger than {MAX_FILE // (1024 * 1024)} MB.")
        data = found.read_bytes()
    except OSError as exc:
        raise Mistake(f"{path}: {exc.strerror or 'cannot be read'}.") from None
    if len(data) > MAX_FILE:
        raise Mistake(f"{path} is larger than {MAX_FILE // (1024 * 1024)} MB.")
    return found.name, data


def dropped(text: str, *, isfile=os.path.isfile) -> list[str]:
    """The files a pasted text names, when it names files of this computer and nothing else: what a terminal types
    when files are dragged into it. Only whole paths count, so a word that happens to be a file's name stays a word."""
    text = text.strip()
    if not text or len(text) > 4000:
        return []
    whole = text[1:-1] if len(text) > 1 and text[0] == text[-1] and text[0] in "'\"" else text
    try:
        words = [whole] if "\n" not in whole and isfile(os.path.expanduser(whole)) else shlex.split(text)
    except ValueError:
        return []
    paths = []
    for word in words[:20]:
        if word.startswith("file://"):
            word = unquote(urlsplit(word).path)
        path = os.path.expanduser(word)
        if not os.path.isabs(path) or not isfile(path):
            return []
        paths.append(path)
    return paths if len(words) <= 20 else []


def file_names(files: list) -> str:
    """Files that go with a message, each with its size."""
    return ", ".join(f"{name} ({amount(len(data))})" for name, data in files)


def put(hub: Hub, conversation: str, name: str, data: bytes) -> None:
    hub.ask("POST", f"/conversations/{conversation}/files?name={quote(name, safe='')}", data, "application/octet-stream", timeout=300.0)


def explain(problem: Problem) -> str:
    if problem.uncertain:
        return (f"{problem} It is not known whether KOMET took that message. It was not sent again: "
                "look at the conversation (komet session list) before you repeat it.")
    return str(problem)


def footer(result: dict, look: Look) -> str:
    word = {"finished": "done", "paused": "stopped", "error": "ended with an error", "stuck": "stuck"}.get(result["status"], result["status"])
    context = result.get("context") or {}
    used, window = context.get("used"), context.get("of")
    full = f" · context {min(100, round(100 * used / window))}%" if isinstance(used, int) and isinstance(window, int) and window > 0 else ""
    return look.dim(f"  ─ {word} · {duration(result['seconds'])} · {result['steps']} step{'s' if result['steps'] != 1 else ''}{full}")


# ---------------------------------------------------------------- commands

class Session:
    """What a command needs: where the hub is, who is signed in, where to write."""

    def __init__(self, args, *, stdin, stdout, stderr, transport, env):
        self.args, self.stdin, self.stdout, self.stderr, self.env = args, stdin, stdout, stderr, env
        self.path = state_path(env)
        self.state = load_state(self.path)
        address = args.hub or env.get("KOMET_HUB") or self.state.get("hub") or DEFAULT_HUB
        address = checked_hub(address)
        # the kept session belongs to the hub it was given by, and is sent to no other
        self.hub = Hub(address, self.state.get("token") if self.state.get("hub") == address else None, transport=transport)
        self.look = Look(stdout, color=False if args.json else None)

    def remember(self, **changes) -> None:
        self.state.update(changes)
        save_state(self.path, {key: value for key, value in self.state.items() if value is not None})

    def history(self, name=None) -> tuple[Path, str] | None:
        """The file and the entry of the signed-in account's sent messages; None when they are not to be kept."""
        name = name or self.state.get("name")
        if self.env.get("KOMET_HISTORY") == "0" or not name:
            return None
        return history_path(self.path), f"{self.hub.address} {name}"


def command_login(s: Session) -> int:
    name = s.args.name
    interactive = hasattr(s.stdin, "isatty") and s.stdin.isatty()
    if not name:
        if not interactive:
            raise Mistake("Give the account: komet login --name <name> (the password is read from standard input).")
        s.stdout.write("Account: ")
        s.stdout.flush()
        name = s.stdin.readline().strip()
    password = getpass.getpass("Password: ") if interactive else s.stdin.readline().rstrip("\r\n")
    if not name or not password:
        raise Mistake("A name and a password are needed.")
    hub = Hub(s.hub.address, None, transport=s.hub._transport)
    answer = hub.call("POST", "/login", {"name": name, "password": password})
    token = answer.get("token")
    if not isinstance(token, str) or not token:
        raise Problem("The hub did not give a session.")
    before = s.state.get("name")
    if before and before != answer.get("name"):  # another account from here on: what the one before typed does not stay for it
        keep_history(history_path(s.path), f"{s.state.get('hub') or s.hub.address} {before}", None)
    s.remember(hub=s.hub.address, token=token, name=answer.get("name"), last=None)
    s.look.write(s.look.good("✓") + f" Signed in as {answer.get('name')} ({answer.get('role')}).")
    return 0


def command_logout(s: Session) -> int:
    if s.hub.token:
        try:
            s.hub.call("POST", "/logout", {})
        except Problem as exc:
            if exc.status != 401:
                s.look.write(s.look.dim(f"The hub was not told ({exc}); the session is forgotten on this computer."))
    if s.state.get("name"):  # what this account typed does not stay for whoever signs in next
        keep_history(history_path(s.path), f"{s.state.get('hub') or s.hub.address} {s.state['name']}", None)
    s.remember(token=None, name=None, last=None)
    s.look.write("Signed out.")
    return 0


def command_account(s: Session) -> int:
    me = s.hub.call("GET", "/me")
    if s.args.json:
        s.look.write(json.dumps({"name": me.get("name"), "role": me.get("role"), "model": me.get("model"), "hub": s.hub.address}))
    else:
        s.look.write(f"{s.look.bold(str(me.get('name')))} · {me.get('role')} · model {me.get('model')} · {s.hub.address}")
    return 0


def system_lines(state: dict, look: Look) -> list[str]:
    def mark(value):
        return look.good("●") if value else look.bad("●")
    lines = [f"{mark(state.get('engine'))} Agent engine   {'ready' if state.get('engine') else 'not answering'}",
             f"{mark(state.get('ollama'))} Model server   {'ready' if state.get('ollama') else 'not answering'}"]
    for model in state.get("models") or []:
        total, card = model.get("size") or 0, model.get("on_graphics_card") or 0
        share = f"{round(100 * card / total)}% on the graphics card" if total else ""
        context = f"{model['context'] // 1024}K context · " if isinstance(model.get("context"), int) else ""
        lines.append(f"  {look.bold(str(model.get('name')))}  {size(total)} · {context}{share}")
    if state.get("ollama") and not state.get("models"):
        said = {"loading": "  The model is being loaded.", "away": "  The model is off the graphics card for now; the next step brings it back.",
                "failed": "  The model did not load; KOMET tries again within a minute."}
        lines.append(look.dim(said.get(state.get("model_state"), "  No model is loaded yet; the first message loads it.")))
    if isinstance(state.get("listen"), bool):  # absent or None: this hub has no speech input
        lines.append(f"{mark(state['listen'])} Speech input   {'ready' if state['listen'] else 'not answering'}")
    if isinstance(state.get("internet"), bool):
        lines.append("  The agent's internet is " + ("on (public web addresses, through KOMET's proxy)." if state["internet"] else "off."))
    if state.get("browser") is True:
        lines.append("  KOMET has its own browser (in the engine; what it opens appears under Work, Browser in the window).")
    if state.get("team") is True:
        lines.append("  KOMET's specialists are on (a researcher, a coder, a writer and a reviewer; they report back to KOMET).")
    if state.get("memory_total"):
        lines.append(f"  RAM {size(state.get('memory_used'))} of {size(state['memory_total'])}"
                     f" · load {state.get('load', '?')} on {state.get('cores', '?')} cores")
    return lines


def command_status(s: Session) -> int:
    state = s.hub.call("GET", "/system")
    if s.args.json:
        s.look.write(json.dumps(state))
    else:
        for line in system_lines(state, s.look):
            s.look.write(line)
    return 0 if state.get("engine") and state.get("ollama") else 1


def conversations(s: Session) -> list[dict]:
    found = s.hub.call("GET", "/conversations").get("conversations")
    return [c for c in found if isinstance(c, dict) and isinstance(c.get("id"), str)] if isinstance(found, list) else []


def resolve(s: Session, wanted: str | None) -> str:
    """A conversation id from an id, the start of one, a number of the list, or `last`."""
    found = conversations(s)
    if not found:
        raise Mistake("There is no conversation yet.")
    if wanted in (None, "", "last"):
        last = s.state.get("last")
        return last if any(c["id"] == last for c in found) else found[0]["id"]
    if wanted.isdigit() and 1 <= int(wanted) <= len(found):
        return found[int(wanted) - 1]["id"]
    if re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", wanted.lower()):
        return wanted.lower()  # a whole id may be of one older than the list; the hub says when there is none
    match = [c["id"] for c in found if c["id"].startswith(wanted.lower())]
    if len(match) != 1:
        raise Mistake("No one conversation matches that. See: komet session list")
    return match[0]


def project_of(s: Session, wanted: str | None) -> dict | None:
    """A project from its name, a number of `komet projects`, or the start of its id; None for no project."""
    if wanted in (None, "", "none"):
        return None
    found = s.hub.call("GET", "/projects").get("projects") or []
    if wanted.isdigit() and 1 <= int(wanted) <= len(found):
        return found[int(wanted) - 1]
    match = [row for row in found if row["name"].lower() == wanted.lower()] or [row for row in found if row["id"].startswith(wanted.lower())]
    if len(match) != 1:
        raise Mistake("No one project matches that. See: komet projects")
    return match[0]


def project_lines(found: list, look: Look) -> list[str]:
    if not found:
        return [look.dim('No project yet. komet projects new "Name" --about "what it is about"')]
    out = []
    for number, row in enumerate(found, 1):
        count = row.get("conversations") or 0
        put_by = " · archived" if row.get("archived") else ""
        out.append(f"{number:>3}  {row.get('name')}  {look.dim('· ' + str(count) + (' conversation' if count == 1 else ' conversations') + put_by)}")
        if row.get("about"):
            out.append("     " + look.dim(" ".join(str(row["about"]).split())[:look.width - 8]))
    return out


SAID = {"goal": "Goal", "belongs": "Belongs to it", "outside": "Does not belong"}
USES = {"internet": "internet", "browser": "browser", "team": "specialists"}


def rule_lines(rules: list, look: Look) -> list[str]:
    if not rules:
        return [look.dim('No rules. komet projects rules <project> add "Always ..."')]
    lines = [(f"{number:>3}  {rule['text']}", rule.get("on")) for number, rule in enumerate(rules, 1)]
    return [line if on else look.dim(line + "  (off)") for line, on in lines]


def project_sheet(data: dict, look: Look) -> list[str]:
    """One project with what is set for it."""
    settings, here = data["settings"], data.get("here") or {}
    out = [look.bold(data["name"]) + (look.dim("  archived") if settings.get("archived") else "")]
    parts = [("Description", data.get("about"))] + [(name, settings.get(key)) for key, name in SAID.items()]
    parts += [("Look first at", "\n".join(settings.get("sources") or [])), ("Read first", "\n".join(settings.get("pinned") or [])),
              ("Answers", " ".join(filter(None, (settings.get("length"), settings.get("tone")))))]
    for name, value in parts:
        if value:
            first, *rest = str(value).split("\n")
            out += [f"{name:<16}{first}", *(" " * 16 + line for line in rest)]
    out.append(f"{'Rules':<16}{sum(1 for rule in settings['rules'] if rule['on'])} on")
    out += ["  " + line for line in rule_lines(settings["rules"], look)]
    off = [name for key, name in USES.items() if not settings.get(key)] + ([] if settings.get("notes") else ["memory notes"])
    out.append(f"{'Does without':<16}{', '.join(off) if off else 'nothing'}")
    missing = [name for key, name in USES.items() if settings.get(key) and not here.get(key)]
    if missing:
        out.append(look.dim(f"{'Not on here':<16}{', '.join(missing)}: switched off for all of this KOMET"))
    out.append(look.dim(f"{'Room':<16}{data.get('used')} of {data.get('room')} characters"))
    return out


def project_rules(s: Session, found: dict, words: list[str]) -> int:
    """komet projects rules <project> [add "text" | on N | off N | remove N]"""
    rules = s.hub.call("GET", f"/projects/{found['id']}")["settings"]["rules"]
    act, rest = (words[0], words[1:]) if words else ("", [])
    if act == "add" and rest:
        rules.append({"text": " ".join(rest), "on": True})
    elif act in ("on", "off", "remove") and len(rest) == 1:
        if not rest[0].isdigit() or not 1 <= int(rest[0]) <= len(rules):
            raise Mistake("There is no rule of that number. See: komet projects rules <project>")
        if act == "remove":
            del rules[int(rest[0]) - 1]
        else:
            rules[int(rest[0]) - 1]["on"] = act == "on"
    elif act:
        raise Mistake('komet projects rules <project> [add "text" | on N | off N | remove N]')
    if act:
        s.hub.call("PUT", f"/projects/{found['id']}", {"settings": {"rules": rules}})
    if s.args.json:
        s.look.write(json.dumps(rules))
        return 0
    for line in rule_lines(rules, s.look):
        s.look.write(line)
    if act:
        s.look.write(s.look.dim("Saved. New conversations are given the rules; an open one is told with your next message."))
    return 0


def brain_lines(data: dict, look: Look) -> list[str]:
    """What KOMET keeps about a project from its conversations: its pages by kind, each with its day and where it came from."""
    if not data["on"]:
        return [look.dim("The Brain of this project is off.")]
    out = []
    for kind, name in data["kinds"].items():
        pages = [page for page in data["pages"] if page["kind"] == kind]
        out += ([look.bold(name)] if pages else []) + [line for page in pages for line in (
            f"  {page['title']}" + ("  (locked)" if page["locked"] else ""), *("    " + part for part in page["text"].split("\n")),
            look.dim("    " + time.strftime("%Y-%m-%d", time.localtime(page["at"]))
                     + (", written by you" if page["by"] == "person" else f", from {page['from']}" if page["from"] else "")))]
    return out or [look.dim("No pages yet. KOMET learns them from the project's conversations.")]


def command_project(s: Session) -> int:
    action, words = s.args.action, s.args.words
    if action in ("show", "rules", "brain", "archive", "unarchive"):
        if not words:
            raise Mistake(f"Which project? komet projects {action} <name or number>")
        found = project_of(s, words[0] if action == "rules" else " ".join(words))
        if found is None:
            raise Mistake("Which project?")
        if action == "rules":
            return project_rules(s, found, words[1:])
        if action == "show":
            data = s.hub.call("GET", f"/projects/{found['id']}")
            for line in [json.dumps(data)] if s.args.json else project_sheet(data, s.look):
                s.look.write(line)
            return 0
        if action == "brain":
            data = s.hub.call("GET", f"/projects/{found['id']}/brain")
            for line in [json.dumps(data)] if s.args.json else brain_lines(data, s.look):
                s.look.write(line)
            return 0
        s.hub.call("PUT", f"/projects/{found['id']}", {"settings": {"archived": action == "archive"}})
        s.look.write(f"{found['name']} is archived: nothing new begins in it, and its conversations and files stay." if action == "archive"
                     else f"{found['name']} is out of the archive.")
        return 0
    if action == "new":
        if not words:
            raise Mistake('A project needs a name: komet projects new "Name" [--about "..."]')
        body = {"name": " ".join(words), "about": s.args.about or ("" if s.args.like is None else None)}
        if s.args.start is not None:
            body["start"] = s.args.start
        if s.args.like is not None:
            other = project_of(s, s.args.like)
            if other is None:
                raise Mistake("Which project's settings?")
            body["like"] = other["id"]
        made = s.hub.call("POST", "/projects", body)
        s.look.write(f"Made the project {made.get('name')}. Start in it with: komet --project \"{made.get('name')}\"")
        return 0
    if action in ("delete", "about"):
        if not words:
            raise Mistake(f"Which project? komet projects {action} <name or number>")
        found = project_of(s, words[0] if action == "about" or len(words) == 1 else " ".join(words))
        if found is None:
            raise Mistake("Which project?")
        if action == "delete":
            done = s.hub.call("DELETE", f"/projects/{found['id']}")
            s.look.write(f"Deleted the project {found['name']}" + (" and its files." if done.get("files") != "left" else
                                                                    ". Its files could not be removed from KOMET's workspace."))
            return 0
        if s.args.about is None:
            raise Mistake('komet projects about <name or number> --about "the new text"')
        s.hub.call("PUT", f"/projects/{found['id']}", {"about": s.args.about})
        s.look.write(f"Saved. New conversations of {found['name']} are told, and an open one with your next message.")
        return 0
    found = s.hub.call("GET", "/projects").get("projects") or []
    if s.args.json:
        s.look.write(json.dumps(found))
        return 0
    for line in project_lines(found, s.look):
        s.look.write(line)
    return 0


def memory_lines(data: dict, look: Look) -> list[str]:
    notes = data.get("notes") or []
    state = "on" if data.get("give") else "off"
    own = "KOMET may add notes by itself" if data.get("take") else "KOMET does not add notes by itself"
    out = [look.dim(f"Memory is {state}; {own}. A new conversation starts with these notes.")]
    if not notes:
        out.append(look.dim("Nothing yet. komet memory add \"...\", or ask KOMET to remember something."))
    for number, note in enumerate(notes, 1):
        who = "KOMET" if note.get("source") == "komet" else "you"
        out.append(f"{number:>3}  {note.get('text')}  {look.dim('· ' + who + ' · ' + time.strftime('%b %d', time.localtime(note.get('at') or 0)))}")
    return out


def command_memory(s: Session) -> int:
    action, words = s.args.action, s.args.words
    if action == "add":
        if not words:
            raise Mistake('What should KOMET keep? komet memory add "one short sentence"')
        note = s.hub.call("POST", "/memory", {"text": " ".join(words)})
        s.look.write(f"KOMET will remember: {note.get('text')}")
        return 0
    if action == "forget":
        notes = s.hub.call("GET", "/memory").get("notes") or []
        if words == ["all"]:
            done = s.hub.call("DELETE", "/memory")
            s.look.write(f"Forgot {done.get('forgotten')} note{'s' if done.get('forgotten') != 1 else ''}.")
            return 0
        if len(words) != 1 or not words[0].isdigit() or not 1 <= int(words[0]) <= len(notes):
            raise Mistake("Which note? A number of `komet memory`, or `all`.")
        s.hub.call("DELETE", f"/memory/{notes[int(words[0]) - 1]['id']}")
        s.look.write(f"Forgot: {notes[int(words[0]) - 1]['text']}")
        return 0
    if action in ("on", "off"):
        s.hub.call("PUT", "/memory/settings", {"give": action == "on"})
    elif action == "auto":
        if words not in (["on"], ["off"]):
            raise Mistake("komet memory auto on, or komet memory auto off.")
        s.hub.call("PUT", "/memory/settings", {"take": words == ["on"]})
    data = s.hub.call("GET", "/memory")
    if s.args.json:
        s.look.write(json.dumps(data))
        return 0
    for line in memory_lines(data, s.look):
        s.look.write(line)
    return 0


def found_lines(data: dict, listed: set[str], look: Look) -> list[str]:
    """What a search found: conversations by name, then by what was said in them, each with the words around the found ones."""
    def named(row: dict) -> str:  # the short id opens it as long as the list holds it; an older one needs its whole id
        return look.dim(row["id"][:8] if row["id"] in listed else row["id"])
    rows = {key: [row for row in data.get(key) or [] if isinstance(row, dict) and isinstance(row.get("id"), str)]
            for key in ("conversations", "said")}
    out = []
    if rows["conversations"]:
        out.append(look.dim("By name"))
        out += [f"  {named(row)}  {one_line(str(row.get('title')), look.width - 14)}" for row in rows["conversations"]]
    if rows["said"]:
        out.append(look.dim("In what was said"))
    for row in rows["said"]:
        who = "a task" if row.get("task") is True else "you" if row.get("who") == "you" else "KOMET"
        when = look.dim("· " + who + " · " + said_on(row.get("at")))
        out.append(f"  {named(row)}  {one_line(str(row.get('title')), look.width - 34)}  {when}")
        out.append("            " + "".join((look.bold if piece.get("hit") is True else look.dim)(clean(str(piece.get("text") or "")))
                                            for piece in row.get("excerpt") or [] if isinstance(piece, dict)))
    if not out:
        out.append(look.dim("Nothing has that in its name, and nothing like it was said."))
    if data.get("more") or data.get("said_more"):
        out.append(look.dim("There are more. Give more words."))
    if data.get("reading") is True:
        out.append(look.dim("KOMET is still reading older conversations, so more may be found in a while."))
    return out


def said_on(at) -> str:
    """The day of a message, by this computer's calendar; the engine writes its times in UTC."""
    try:
        moment = datetime.datetime.fromisoformat(str(at))
    except ValueError:
        return "?"
    return (moment if moment.tzinfo else moment.replace(tzinfo=datetime.UTC)).astimezone().strftime("%b %d")


def find_said(s: Session, words: str) -> int:
    if not words:
        raise Mistake("What to look for? komet session find <words>")
    data = s.hub.call("GET", "/search?q=" + quote(words))
    if getattr(s.args, "json", False):
        s.look.write(json.dumps(data))
        return 0
    for line in found_lines(data, {row["id"] for row in conversations(s)}, s.look):
        s.look.write(line)
    return 0


def fork_line(done: dict) -> str:
    """What a fork was given to work with, for the person."""
    left = done.get("left")
    return ("It works in the same project folder." if done.get("files") == "project" else "It has its own copy of the files.") \
        + (f" Files that could not be copied: {left}." if left else "")


def move_session(s: Session) -> int:
    """Into a project, or with `none` out of the one it is in. Both are named: neither is taken from what was used last."""
    where = " ".join(s.args.words).strip()
    if not s.args.id or not where:
        raise Mistake("Which one, and where to? komet session move <a number of the list, an id, or last> <project, or none>")
    conversation, project = resolve(s, s.args.id), project_of(s, where)
    done = s.hub.call("POST", f"/conversations/{conversation}/move", {"project": project["id"] if project else None}, timeout=FORK_WAIT)
    if s.args.json:
        s.look.write(json.dumps(done))
    elif project is None:
        s.look.write(f"Took {conversation[:8]} out of its project. It works in a new folder of its own; the files stayed in the project.")
    else:
        files = f" Its files were copied into \"{done['files']}\" there." if done.get("files") else ""
        s.look.write(f"Moved {conversation[:8]} into {one_line(str(project['name']), 60)}.{files}")
    return 0


def command_session(s: Session) -> int:
    action = s.args.action
    if action == "list":
        found = conversations(s)
        if s.args.json:
            s.look.write(json.dumps(found))
            return 0
        if not found:
            s.look.write(s.look.dim("No conversations yet."))
        for number, c in enumerate(found, 1):
            when = time.strftime("%b %d %H:%M", time.localtime(c.get("created") or 0))
            note = "" if c.get("state") == "ready" else s.look.bad(f" [{c.get('state')}]")
            s.look.write(f"{number:>3}  {s.look.dim(c['id'][:8])}  {s.look.dim(when)}  {one_line(str(c.get('title')), s.look.width - 34)}{note}")
        return 0
    if action == "delete" and not s.args.id:  # never the last one by default: what is deleted is named
        raise Mistake("Which conversation? komet session delete <a number of the list, an id, or last>")
    if action == "find":
        return find_said(s, " ".join([s.args.id or "", *s.args.words]).strip())
    if action == "move":
        return move_session(s)
    if s.args.words:
        raise Mistake(f"One conversation at a time: komet session {action} <a number of the list, an id, or last>")
    conversation = resolve(s, s.args.id)
    if action == "export":
        if s.args.output:
            s.look.write(f"Saved the conversation as {export(s.hub, conversation, s.args.output)}.")
        else:
            s.stdout.write(as_markdown(whole(s.hub, conversation)))
        return 0
    if action == "fork":
        done = s.hub.call("POST", f"/conversations/{conversation}/fork", {}, timeout=FORK_WAIT)
        s.remember(last=done["id"])
        if s.args.json:
            s.look.write(json.dumps(done))
            return 0
        s.look.write(f"Forked {conversation[:8]} as {done['id'][:8]}. {fork_line(done)} To go on in it: komet --resume last")
        return 0
    if action == "delete":
        done = s.hub.call("DELETE", f"/conversations/{conversation}")
        if s.state.get("last") == conversation:
            s.remember(last=None)
        s.look.write(f"Removed {conversation[:8]}" + {"removed": " and its files.", "project": "; its project's files stay.",
                                                      "left": ". Its files could not be removed from KOMET's workspace."}.get(done.get("files"), "."))
        return 0
    data = s.hub.call("GET", f"/conversations/{conversation}/events?after=0")
    if s.args.json:
        s.look.write(json.dumps(data))
        return 0
    show_history(s, data)
    return 0


# ---------------------------------------------------------------- tasks
# What KOMET is to do later or at regular times (the hub's /api/tasks; services/komet-core/komet/hub/tasks.py).
# This block is the whole of it in this file, besides its entries in COMMANDS and parser().

def local_zone(env=os.environ) -> str | None:
    """This computer's time zone by name (as in Europe/Berlin), or None when it cannot be told: the hub then uses
    the one the account named before, or its own computer's."""
    named = env.get("TZ", "").lstrip(":")
    if re.fullmatch(r"[A-Za-z_]+(/[A-Za-z0-9_+-]+){1,2}", named):
        return named
    try:
        real = os.path.realpath("/etc/localtime")
    except OSError:
        return None
    found = re.search(r"/zoneinfo/(?:posix/|right/)?([A-Za-z_]+(?:/[A-Za-z0-9_+-]+){0,2})$", real)
    return found.group(1) if found else None


def task_time(at, zone) -> str:
    """A moment in the task's own time zone, the one its "at 7:30" is in: this terminal may be on a computer elsewhere.
    Where Python has no list of time zones it is this computer's time."""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(at or 0, ZoneInfo(str(zone))).strftime("%b %d %H:%M")
    except (ImportError, OSError, ValueError, KeyError):  # ZoneInfoNotFoundError is a KeyError
        return time.strftime("%b %d %H:%M", time.localtime(at or 0))


def task_state(task: dict) -> str:
    """One task's last run in a few words."""
    last = task.get("last") if isinstance(task.get("last"), dict) else None
    if not last:
        return "has not run yet"
    at = task_time(last.get("at"), task.get("zone"))
    words = {"recorded": "waiting to run", "starting": "starting", "started": "running now", "finished": f"ran {at}", "stopped": f"stopped {at}",
             "failed": f"failed {at}", "missed": f"missed {at}", "skipped": f"not run {at}", "not known": f"not known whether it ran {at}"}
    text = words.get(last.get("state"), str(last.get("state")))
    late = last.get("late")
    if isinstance(late, (int, float)) and late >= 90 and last.get("state") in ("started", "finished", "stopped", "failed"):
        text += f", {duration(late)} late" + {"busy": " (KOMET was busy)", "down": " (KOMET was not running)"}.get(last.get("held"), "")
    return text + (". " + last["why"] if isinstance(last.get("why"), str) and last["why"] else "")


def task_lines(data: dict, look: Look) -> list[str]:
    tasks = [task for task in data.get("tasks") or [] if isinstance(task, dict)]
    if not data.get("on"):
        head = "Tasks are switched off on this KOMET: they are kept and listed, and none runs. Whoever looks after it: komet-hub.sh tasks on"
    elif not data.get("auto"):
        head = "KOMET does not run your tasks by itself: they are kept, and `komet task run N` runs one now. To let it: komet task auto on"
    else:
        head = "KOMET runs your tasks at their times."
    out = [look.dim(head), look.dim(f"Times are in {data.get('zone')}.")]
    if not tasks:
        out.append(look.dim('No tasks yet. komet task add "every weekday at 7:30" "What is in my calendar today?"'))
    for number, task in enumerate(tasks, 1):
        named = task.get("where") or "(deleted)"
        where = {"project": f"in the project {named}", "conversation": f"in the conversation {named}"}
        nxt = task.get("next")
        state = "off" if task.get("paused") else "done" if task.get("done") else "on"
        if task.get("source") == "komet" and not task.get("confirmed"):
            made = task.get("made_in") if isinstance(task.get("made_in"), dict) else {}
            # The title is the person's own first words: without its closing full stop it reads as part of this line.
            title = clean(str(made.get("title") or "")).rstrip(". ")
            state = f"off: made by KOMET in {title or 'a deleted conversation'}; turn it on with `komet task resume {number}`"
        out.append(f"{number:>3}  {clean(str(task.get('text')))}")
        zone = "" if task.get("zone") == data.get("zone") else f" ({task.get('zone')})"
        parts = [str(task.get("when")) + zone, where.get(task.get("place"), "in a new conversation"), state]
        if isinstance(nxt, (int, float)) and not task.get("paused"):
            parts.append("next " + task_time(nxt, task.get("zone")))
        out.append("     " + look.dim(" · ".join(parts)))
        out.append("     " + look.dim(task_state(task)))
    return out


def command_task(s: Session) -> int:
    action, words = s.args.action, s.args.words
    project, session = getattr(s.args, "project", None), getattr(s.args, "session", None)

    def chosen_task() -> dict:
        tasks = s.hub.call("GET", "/tasks").get("tasks") or []
        if len(words) != 1 or not words[0].isdigit() or not 1 <= int(words[0]) <= len(tasks):
            raise Mistake("Which task? A number of `komet task`.")
        return tasks[int(words[0]) - 1]

    if action == "add":
        if len(words) != 2:
            raise Mistake('komet task add "<when>" "<what>", for example: komet task add "every weekday at 7:30" "What is in my calendar today?"')
        if project and session:
            raise Mistake("A task runs in a project or in one conversation, not both.")
        body = {"when": words[0], "text": words[1]}
        if project:
            body.update(place="project", target=project_of(s, project)["id"])
        elif session:
            body.update(place="conversation", target=resolve(s, session))
        zone = local_zone(s.env)
        if zone:
            body["zone"] = zone
        task = s.hub.call("POST", "/tasks", body)
        nxt = task_time(task.get("next"), task.get("zone"))
        s.look.write(f"Task added: {clean(str(task.get('text')))} ({task.get('when')}, {task.get('zone')}). Next: {nxt}.")
        state = s.hub.call("GET", "/tasks")
        if not state.get("on") or not state.get("auto"):
            s.look.write(s.look.dim(task_lines(state | {"tasks": [task]}, Look(None, color=False))[0]))
        return 0
    if action in ("pause", "resume"):
        task = chosen_task()
        s.hub.call("PUT", f"/tasks/{task['id']}", {"paused": action == "pause"})
        s.look.write(("Paused: " if action == "pause" else "Turned on: ") + clean(str(task.get("text"))))
        return 0
    if action == "run":
        task = chosen_task()
        s.hub.call("POST", f"/tasks/{task['id']}/run", {})
        s.look.write(f"KOMET runs it as soon as no other turn is running: {clean(str(task.get('text')))}")
        return 0
    if action == "delete":
        task = chosen_task()
        s.hub.call("DELETE", f"/tasks/{task['id']}")
        s.look.write("Deleted: " + clean(str(task.get("text"))))
        return 0
    if action == "auto":
        if words not in (["on"], ["off"]):
            raise Mistake("komet task auto on, or komet task auto off.")
        s.hub.call("PUT", "/tasks/settings", {"auto": words == ["on"]})
    data = s.hub.call("GET", "/tasks")
    if s.args.json:
        s.look.write(json.dumps(data))
        return 0
    for line in task_lines(data, s.look):
        s.look.write(line)
    return 0


def asked(text: str, look: Look) -> str:
    """A message of the person's as it is shown: marked, and above the live message box broken at the window's width."""
    if not look.sink:
        return look.accent("› ") + clean(text).replace("\n", "\n  ")
    rows = [look.bold(painted(row, look)) for line in clean(text).split("\n") for row in (wrapped([(line, "")], max(20, look.width - 3)) or [[]])]
    return look.accent("› ") + "\n  ".join(rows)


def show_history(s: Session, data: dict) -> None:
    look, verbose = s.look, s.args.verbose
    def title() -> str:
        return look.bold(one_line(str(data.get("title")), look.width - 1))
    look.write(title(), title)
    for item in data.get("items") or []:
        if isinstance(item, dict) and item.get("check") is True:
            item = {**item, "past": data.get("checking") is not True}
        if isinstance(item, dict) and item.get("kind") == "user" and item.get("task") is True:  # sent by a task, not typed
            look.write("\n".join(step_lines(item, look, verbose)), lambda item=item: "\n".join(step_lines(item, look, verbose)))
        elif isinstance(item, dict) and item.get("kind") == "user":
            look.write("")
            look.write(asked(item.get("text") or "", look), lambda item=item: asked(item.get("text") or "", look))
        elif isinstance(item, dict) and step_lines(item, look, verbose):
            look.write("\n".join(step_lines(item, look, verbose)), lambda item=item: "\n".join(step_lines(item, look, verbose)))


def command_files(s: Session) -> int:
    """The files of a conversation's folder: list them, get one, or put files in. `flush` is about all conversations."""
    if s.args.action == "flush":
        return flush_files(s)
    conversation = resolve(s, s.args.session)
    if s.args.action == "put":
        if not s.args.paths:
            raise Mistake("Which file? komet files put <file> ...")
        for name, data in [load(path) for path in s.args.paths]:
            put(s.hub, conversation, name, data)
            s.look.write(f"Put {name} ({amount(len(data))}) into {conversation[:8]}. KOMET is told with your next message.")
        return 0
    if s.args.action == "get":
        if len(s.args.paths) != 1:
            raise Mistake("Which file? komet files get <path> [-o <where>]")
        path = s.args.paths[0]
        data = s.hub.ask("GET", f"/conversations/{conversation}/files/content?path={quote(path, safe='')}", timeout=300.0)
        if s.args.output == "-":
            s.stdout.buffer.write(data) if hasattr(s.stdout, "buffer") else s.stdout.write(data.decode("utf-8", "replace"))
            return 0
        target = Path(s.args.output).expanduser() if s.args.output else Path(Path(path).name)
        if target.is_dir():
            target = target / Path(path).name
        if target.exists() and not s.args.force:
            raise Mistake(f"{target} is already there. Use --force to replace it, or -o to name another place.")
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise Problem(f"{target}: {exc.strerror or 'cannot be written'}.") from None
        s.look.write(f"Saved {target} ({amount(len(data))}).")
        return 0
    if s.args.action == "open":
        if len(s.args.paths) != 1:
            raise Mistake("Which file? komet files open <path>")
        done = open_file(s, conversation, s.args.paths[0])
        if s.args.json:
            s.look.write(json.dumps({key: done[key] for key in ("saved", "how", "started")}))
            return 0
        for line in opened_lines(done, s.look):
            s.look.write(line)
        return 0
    if s.args.action == "show":
        if len(s.args.paths) != 1:
            raise Mistake("Which file? komet files show <path>")
        for line in shown(s.hub, conversation, s.args.paths[0], s.look):
            s.look.write(line)
        return 0
    if s.args.action in ("copies", "restore"):
        copies = s.hub.call("GET", f"/conversations/{conversation}/files/copies").get("copies") or []
        if s.args.action == "copies":
            if s.args.json:
                s.look.write(json.dumps(copies))
            elif not copies:
                s.look.write(s.look.dim("KOMET has kept no copy of this conversation's files yet (one is taken when a turn ends)."))
            for number, copy in enumerate(copies, 1):
                when = time.strftime("%b %d %H:%M", time.localtime(copy.get("at") or 0))
                count = copy.get("files")
                s.look.write(f"{number:>3}  {s.look.dim(when)}  {count} file{'s' if count != 1 else ''} · {amount(copy.get('size') or 0)}")
            return 0
        wanted = s.args.paths[0] if s.args.paths else "1"
        if not wanted.isdigit() or not 1 <= int(wanted) <= len(copies):
            raise Mistake("No such copy. See: komet files copies")
        done = s.hub.call("POST", f"/conversations/{conversation}/files/restore", {"copy": copies[int(wanted) - 1]["id"]}, timeout=300.0)
        s.look.write(f"Put back {done.get('restored')} file{'s' if done.get('restored') != 1 else ''} into {conversation[:8]}. Nothing was deleted.")
        return 0
    data = s.hub.call("GET", f"/conversations/{conversation}/files")
    if s.args.json:
        s.look.write(json.dumps(data))
        return 0
    for line in file_lines(data, s.look):
        s.look.write(line)
    return 0


def flush_files(s: Session) -> int:
    """Delete the files of all the account's conversations outside projects, after the number was shown and agreed to."""
    if s.args.paths or s.args.session:
        raise Mistake("komet files flush is about all your conversations; it takes no path and no --session.")
    now = s.hub.call("GET", "/files", timeout=120.0)
    count, copies = int(now.get("files") or 0), int(now.get("copies") or 0)
    if not count and not copies:
        s.look.write(s.look.dim("There is nothing to flush: your conversations outside projects have no files."))
        return 0
    what = f"{count} file{'s' if count != 1 else ''} ({amount(now.get('size') or 0)})" if count else "KOMET's kept copies of earlier files"
    if not s.args.yes:
        if s.args.json or not (hasattr(s.stdin, "isatty") and s.stdin.isatty()):
            raise Mistake(f"This deletes {what}. Give --yes to do it without a question.")
        s.look.write(f"This deletes {what} of your conversations, and KOMET's kept copies of them. It cannot be undone.")
        if now.get("marked"):
            s.look.write(f"{now['marked']} of them marked Keep; those go too.")
        s.look.write("The conversations stay, and so do the files of projects, the Outputs folder and backups.")
        s.look.write("Type yes to delete them:")
        if s.stdin.readline().strip().lower() != "yes":
            s.look.write("Nothing was deleted.")
            return 1
    done = s.hub.call("POST", "/files/flush", {"seen": count}, timeout=900.0)
    if s.args.json:
        s.look.write(json.dumps(done))
        return 0
    s.look.write(f"Deleted {done.get('files')} file{'s' if done.get('files') != 1 else ''} ({amount(done.get('size') or 0)}).")
    for title in done.get("working") or []:
        s.look.write(f"Left alone, KOMET is working there: {clean(str(title))}")
    if done.get("left"):
        s.look.write(f"{done['left']} could not be deleted. Run it again to try once more.")
    return 0


def shown(hub: Hub, conversation: str, path: str, look: Look) -> list[str]:
    """A file of the conversation's folder as the hub shows it: a text, or what a document says. Not a picture."""
    data = hub.ask("GET", f"/conversations/{conversation}/files/view?path={quote(path, safe='')}", timeout=120.0)
    answer = Hub._dict(data)
    if not isinstance(answer.get("text"), str):
        raise Problem(f"A picture is not shown in a terminal. Save it with: komet files get {path}")
    text = clean(answer["text"]).rstrip("\n")
    notes = {"document": "The document's text. Its layout is in the file: komet files get " + path,
             "page": "The web page as its text. Open it in the hub to see it as a page."}
    lines = text.split("\n") if text else [look.dim("(empty)")]
    if answer.get("cut") is True:
        lines.append(look.dim("… cut here; the whole file: komet files get " + path))
    return lines + ([look.dim(notes[answer["kind"]])] if answer.get("kind") in notes else [])


def goes(file: dict) -> str:
    """When a file is deleted by itself, for an account that gave its files a time (Settings, Files)."""
    left = file.get("goes")
    if not isinstance(left, (int, float)):
        return ""
    hours = left / 3600
    return "  goes in " + (f"{round(hours / 24)} days" if hours >= 48 else f"{round(hours)} h" if hours >= 1 else f"{max(1, round(left / 60))} min")


def file_lines(data: dict, look: Look) -> list[str]:
    found = [f for f in data.get("files") or [] if isinstance(f, dict)]
    if not found:
        return [look.dim("No files in this conversation's folder yet.")]
    lines = [f"{amount(f.get('size') or 0):>9}  {look.dim(time.strftime('%b %d %H:%M', time.localtime(f.get('modified') or 0)))}  "
             f"{clean(str(f.get('path')))}{look.dim(goes(f))}" for f in found]
    return lines + ([look.dim("  … and more; only the first are listed.")] if data.get("more") else [])


# ---------------------------------------------------------------- a file of a conversation, opened on this computer

# KOMET's window (desktop/komet_window.py) saves a file that is opened under Outputs in the KOMET home, in a folder the
# hub names for the conversation, and starts the computer's program for a few kinds of file. The terminal does the same
# by the same rules, so that a file opened from either is one file in one place. The rules are written here a second
# time because komet is one file that runs without the rest of KOMET; a test holds the two against each other.
STARTS = ("docx", "xlsx", "pptx", "odt", "ods", "odp", "pdf", "rtf", "txt", "md", "csv", "tsv", "json", "log",
          "png", "jpg", "jpeg", "gif", "webp", "bmp")  # never anything that is, or can carry, a program; never anything unknown
INCOMING, SAVED = ".incoming", ".komet-saved.json"  # in Outputs: downloads under way, and what KOMET itself saved there
ROOM = 1024 ** 3  # a file is not saved when the disk would be left with less than this


def outputs_of(env) -> Path:
    """The folder a conversation's files are saved under: Outputs in the KOMET home (KOMET_HOME, by default ~/Komet)."""
    return Path(os.path.abspath(Path(env.get("KOMET_HOME") or Path.home() / "Komet") / "Outputs"))


def starts(name: str) -> bool:
    """Whether a file of this name is one a program is started for (by its ending; see STARTS)."""
    name = Path(name).name
    return "." in name.strip(".") and name.rsplit(".", 1)[-1].lower() in STARTS


def target_of(root: Path, into: str, path: str) -> Path:
    """Where a conversation's file goes under Outputs. Refused when a link on the way would lead out of the folder."""
    folder, target = root / into, root / into / path
    target.parent.mkdir(parents=True, exist_ok=True)
    if folder.resolve() != root.resolve() / into or not target.parent.resolve().is_relative_to(folder.resolve()):
        raise Problem("That folder leads somewhere else; nothing was saved.")
    return target


def has_room(folder: Path, size: int) -> bool:
    """Whether the disk keeps ROOM free after a file of this size (a size the hub did not say counts as nothing)."""
    try:
        return shutil.disk_usage(folder).free - max(0, size) >= ROOM
    except OSError:
        return True  # the save itself says what is wrong


def _mark(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def read_saved(root: Path) -> dict:
    """What KOMET saved under Outputs before: {path under Outputs: the content's mark}. Anything unreadable is nothing."""
    try:
        data = json.loads((root / SAVED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: value for key, value in data.items() if isinstance(key, str) and isinstance(value, str)} if isinstance(data, dict) else {}


def write_saved(root: Path, saved: dict) -> None:
    try:
        (root / SAVED).write_text(json.dumps(dict(list(saved.items())[-5000:])), encoding="utf-8")
    except OSError:
        pass  # without the list a later copy is kept beside the earlier one instead of replacing it: nothing is lost


def settle(staged: Path, target: Path, root: Path, saved: dict) -> tuple[Path, str]:
    """Put a fetched file in its place and say how: "new"; "same" (the file there already is this one); "replaced" (the
    file there was an earlier copy KOMET saved and nobody changed); "beside" (the file there was changed by the person,
    or is not KOMET's: it stays, and this one gets a name of its own beside it, report (2).docx).

    A copy beside goes by the same rules, so opening again never piles up copies."""
    mark, first, n = _mark(staged), target, 1
    while True:
        key = target.relative_to(root).as_posix()
        if not target.is_symlink() and not target.exists():
            how = "new" if target == first else "beside"
            break
        have = _mark(target) if target.is_file() and not target.is_symlink() else None  # a link is never written through
        if have == mark:
            how = "same"
            break
        if have is not None and saved.get(key) == have:
            how = "replaced" if target == first else "beside"
            break
        n += 1
        target = first.with_name(f"{first.stem} ({n}){first.suffix}")
    if how == "same":
        staged.unlink()
    else:
        os.replace(staged, target)
    saved.pop(key, None)
    saved[key] = mark
    return target, how


def _plain(text, limit: int) -> bool:
    return isinstance(text, str) and 0 < len(text) <= limit and "\\" not in text and not any(ch < " " or ch == "\x7f" for ch in text)


def placed(folder, path) -> bool:
    """Whether the folder's name and the file's path, as the hub gave them, are one plain name and a path that stays
    inside it. The hub made them; they are checked all the same before anything is written with them."""
    if not _plain(folder, 120) or "/" in folder or folder.startswith(".") or folder != folder.strip() or not _plain(path, 400):
        return False
    return not path.startswith("/") and not any(part in ("", ".", "..") for part in path.split("/"))


def named_in(words: str, paths: list[str]) -> list[str]:
    """The conversation's files an answer names, in the order it first names them: by the path as the list has it, or
    by the name alone when one file only has that name and it has an ending (a file called "notes" is also a word).
    A name inside a longer one (data.py in metadata.py) is not it. KOMET's page offers Open under an answer by this rule."""
    def edge(ch: str) -> bool:
        return ch.isascii() and (ch.isalnum() or ch == "_")
    found = []
    for path in paths:
        name = path.rsplit("/", 1)[-1]
        ending, tries = name.rfind(".") > 0, [path]
        if name != path and ending and sum(other.rsplit("/", 1)[-1] == name for other in paths) == 1:
            tries.append(name)
        elif name == path and not ending:
            continue
        first = -1
        for wanted in tries:
            at = words.find(wanted)
            while at >= 0:
                before, after = words[at - 1:at], words[at + len(wanted):at + len(wanted) + 1]
                if not edge(before) and before != "/" and not edge(after):
                    first = at if first < 0 else min(first, at)
                    break
                at = words.find(wanted, at + 1)
        if first >= 0:
            found.append((first, path))
    return [path for _, path in sorted(found)]


def files_named(hub: Hub, conversation: str, answer: str) -> list[str]:
    """The files of the conversation's folder that KOMET's answer names. None when the hub cannot be asked: the line
    under the answer is a convenience, and /files still lists them."""
    if not answer or not conversation:
        return []
    try:
        rows = hub.call("GET", f"/conversations/{conversation}/files").get("files") or []
    except Problem:
        return []
    return named_in(clean(answer), [row["path"] for row in rows if isinstance(row, dict) and isinstance(row.get("path"), str)])


def files_line(names: list[str], inside: bool = True) -> str:
    """Under an answer that names files of the conversation: which, and how to have one on this computer."""
    shown = ", ".join(clean(name) for name in names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    one = clean(names[0]) if " " not in names[0] else '"' + clean(names[0]) + '"'
    if not inside:
        return f"files: {shown}  (komet files open {one if len(names) == 1 else '<name>'} saves and opens it; komet files lists them)"
    how = f"/open {clean(names[0])} to save and open it" if len(names) == 1 else "/files to list, /open <name> to save and open"
    return f"files: {shown}  ({how})"


def start_program(path: Path, env, *, which=shutil.which, popen=subprocess.Popen) -> str:
    """Hands a saved file to this computer's own program for it. Nothing when that was done, else the reason it was not."""
    if not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")):
        return "Nothing was started: there is no desktop in this terminal."
    tool = which("xdg-open", path=env.get("PATH"))
    if not tool:
        return "Nothing was started: this computer has no xdg-open."
    try:
        started = popen([tool, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            if started.wait(timeout=3) != 0:  # it ends at once when it has handed the file on, or has nothing to hand it to
                return "This computer has no program set for this kind of file."
        except subprocess.TimeoutExpired:
            pass  # the program itself is in front: it was started
    except OSError:
        return "Nothing was started: xdg-open could not be run."
    return ""


def open_file(s: Session, conversation: str, wanted: str, lists: str = "komet files") -> dict:
    """Saves a file of the conversation under Outputs on this computer, as KOMET's window does, and starts the
    computer's program for it when it is a kind KOMET starts. What was done: {"saved": the file's place, written
    by this command, "how": new, same, replaced or beside, "starts", "started", "why"}."""
    listing = s.hub.call("GET", f"/conversations/{conversation}/files")
    rows = [row for row in listing.get("files") or [] if isinstance(row, dict) and isinstance(row.get("path"), str)]
    match = [row for row in rows if row["path"] == wanted] or [row for row in rows if row["path"].rsplit("/", 1)[-1] == wanted]
    if len(match) != 1:
        raise Mistake(f"No one file of this conversation is called {clean(wanted)}. {lists} lists them.")
    path, folder = match[0]["path"], listing.get("folder")
    if not placed(folder, path):
        raise Problem(f"This hub did not name a folder for the conversation, so nothing was saved under Outputs. komet files get {clean(path)} "
                      "saves the file where you are.")
    root = outputs_of(s.env)
    staging = root / INCOMING
    try:
        root.mkdir(parents=True, exist_ok=True, mode=0o700)  # the person's files: for their own user
        staging.mkdir(exist_ok=True, mode=0o700)
    except OSError:
        raise Problem(f"KOMET could not make the folder {root}.") from None
    size = match[0].get("size")
    if not has_room(root, size if isinstance(size, int) else 0):
        raise Problem("There is too little room left on the disk to save it.")
    # the hub gives the file for this folder only when the name is the one it made itself for the conversation
    data = s.hub.ask("GET", f"/conversations/{conversation}/files/content?path={quote(path, safe='')}&into={quote(folder, safe='')}", timeout=300.0)
    staged = staging / secrets.token_hex(16)
    try:
        staged.write_bytes(data)
        saved = read_saved(root)
        target, how = settle(staged, target_of(root, folder, path), root, saved)
        write_saved(root, saved)
    except OSError:
        staged.unlink(missing_ok=True)
        raise Problem(f"KOMET could not save it under {root}.") from None
    except Problem:
        staged.unlink(missing_ok=True)
        raise
    may = starts(target.name)
    why = start_program(target, s.env) if may else ""
    return {"saved": str(target), "how": how, "starts": may, "started": may and not why, "why": why}


def opened_lines(done: dict, look: Look) -> list[str]:
    """What became of a file that was opened, and where it is: a place this command wrote to itself."""
    name = Path(done["saved"]).name
    head = f"Opened {name}. It is saved here:" if done["started"] else f"{name} is already here:" if done["how"] == "same" else f"Saved {name} here:"
    notes = {"beside": "The file that was there had been changed, so this copy has a name of its own.",
             "replaced": "It took the place of the copy KOMET saved there before."}
    after = [notes[done["how"]]] if done["how"] in notes else []
    if not done["starts"]:
        after.append("KOMET does not start this kind of file; open it from its folder.")
    elif done["why"]:
        after.append(done["why"])
    return [head, "  " + done["saved"]] + [look.dim(line) for line in after]


def command_exec(s: Session) -> int:
    text = s.args.prompt if s.args.prompt not in (None, "-") else s.stdin.read()
    if not text or not text.strip():
        raise Mistake("A prompt is needed: komet exec \"...\" (or - to read it from standard input).")
    conversation = resolve(s, s.args.resume) if s.args.resume else None
    after = 0
    if conversation:
        after = s.hub.call("GET", f"/conversations/{conversation}/events?after=1000000").get("next") or 0
    project = project_of(s, getattr(s.args, "project", None)) if conversation is None else None
    paths = (getattr(s.args, "attach", None) or []) + (s.args.file or [])
    conversation = send(s.hub, conversation, text, [load(path) for path in paths], project["id"] if project else None)
    s.remember(last=conversation)
    result = follow(s.hub, conversation, Look(s.stderr), verbose=s.args.verbose, after=after, limit=s.args.timeout, show_answer=False)
    named = files_named(s.hub, conversation, result["answer"])
    if s.args.json:
        s.stdout.write(json.dumps({**{k: result[k] for k in ("id", "status", "answer", "steps", "seconds", "stopped")}, "files": named}) + "\n")
    else:
        s.stdout.write(clean(result["answer"]).rstrip() + "\n" if result["answer"] else "")
        if named and s.args.verbose:  # with the steps, on standard error: standard output is the answer and nothing else
            Look(s.stderr).write(Look(s.stderr).dim(files_line(named, inside=False)))
    s.stdout.flush()
    if result["late"] and result["first"]:  # only the check of the work was cut short: the answer itself was complete
        return DONE
    if result["stopped"]:  # the answer so far was printed all the same; the number says why it is not the whole one
        return TIMED_OUT if result["late"] else INTERRUPTED
    return DONE if result["status"] == "finished" and result["answer"] else FAILED


def banner(s: Session, me: dict) -> None:
    look = s.look
    look.write("")
    look.write(f" {look.accent('✦')} {look.bold('KOMET')} {look.dim('·')} {me.get('model')} {look.dim('· local · ' + str(me.get('name')))}")
    look.write(look.dim("   /help for commands · ctrl-c stops the agent · ctrl-d leaves"))
    look.write("")


# ---------------------------------------------------------------- the conversation

SLASH = (  # name, what it does, its argument ("" none, "?" may have one, "!" needs one, "+" chosen from a list), group, other names
    ("new", "start a new conversation", "", "Conversation", ()),
    ("resume", "continue another conversation: choose it from the list", "+", "Conversation", ("sessions", "session")),
    ("fork", "copy this conversation and go on in the copy; the first stays as it is", "", "Conversation", ()),
    ("find", "find a conversation by its name or by what was said in it", "!", "Conversation", ()),
    ("status", "the model, the engine and this computer", "", "KOMET", ()),
    ("files", "the files in this conversation's folder", "", "Files", ()),
    ("show", "print a file of the folder here: a text, or what a document says", "!", "Files", ()),
    ("open", "save a file of the folder on this computer and open it", "!", "Files", ()),
    ("attach", "give KOMET a file of this computer with your next message", "!", "Files", ()),
    ("detach", "take the files off again that would go with your next message", "", "Files", ()),
    ("projects", "start a new conversation in a project: choose it from the list", "+", "Projects and memory", ("project",)),
    ("memory", "the notes KOMET keeps about you between conversations", "", "Projects and memory", ()),
    ("remember", "add a note yourself", "!", "Projects and memory", ()),
    ("verbose", "how much of KOMET's work is shown, 0 to 4", "?", "Display", ()),
    ("copy", "copy KOMET's last answer", "", "Conversation", ()),
    ("export", "save this conversation as a Markdown file", "?", "Conversation", ()),
    ("clear", "clear the screen and start a new conversation", "", "Conversation", ()),
    ("stop", "ask KOMET to stop", "", "Conversation", ()),
    ("help", "keys and commands; /help <command> says more about one", "?", "Display", ("?",)),
    ("doctor", "check this setup", "", "KOMET", ()),
    ("account", "who is signed in, and to which hub", "", "KOMET", ()),
    ("logout", "sign out and leave", "", "KOMET", ()),
    ("quit", "leave (ctrl-d); the conversation is kept", "", "KOMET", ("exit", "q")),
)
GROUPS = ("Conversation", "Files", "Projects and memory", "Display", "KOMET")
USE = {"resume": "[n]", "find": "<words>", "show": "<file>", "open": "<file>", "attach": "<file>", "projects": "[name]",
       "remember": "<text>", "verbose": "[0-4]", "export": "[file]", "help": "[command]"}
MORE = {  # what /help <command> adds to the one line of the list
    "resume": "Alone it opens the list of your conversations: type to narrow it, up and down choose, Enter opens. A number of that list or "
              "the start of an id names one directly, and /resume last continues the one you were in. shift-Tab on an empty box opens the "
              "same list.",
    "find": "Looks in the names, in your messages and in KOMET's answers. A word finds those that begin with it; capitals and "
            "accents do not matter. The id in front of a row opens it: /resume and the id.",
    "projects": "Alone it opens the list of your projects; the first row is no project. A name, a number of the list or none after it "
                "chooses directly. The next message starts a new conversation there.",
    "help": "Alone, or with keys or commands after it, it opens the help under the box (Tab changes the page, Esc closes it). "
            "/help print writes all of it into the conversation.",
    "remember": "One short sentence that KOMET is given at the start of every new conversation. /memory lists the notes.",
    "show": "After /show and a space the folder's files are listed to choose from. A picture is not shown: komet files get <path> saves it.",
    "open": "After /open and a space the folder's files are listed to choose from. The file is saved under Outputs in KOMET's folder on "
            "this computer, in a folder named after the conversation, where KOMET's window saves it too, and the place is printed. "
            "Documents, tables, slides, PDFs, texts and pictures are then opened with this computer's program for them; anything else "
            "is only saved. A copy you changed is never replaced: the new one gets a name of its own beside it.",
    "attach": "After /attach and a space the files of the folder are listed: type to narrow, Tab finishes, Enter on a folder goes into it. "
              "An @ and a path inside a message does the same, and so does a file dragged into the terminal or its path pasted. "
              "Backspace on an empty box takes the newest one off again; /attach alone says what is attached. "
              f"A file can be up to {MAX_FILE // (1024 * 1024)} MB.",
    "detach": "All of them. Backspace on an empty box takes off only the newest.",
    "verbose": "0 answers only, 1 one line a step, 2 the end of each output, 3 thoughts and outputs in full, 4 everything. "
               "ctrl-o opens the newest step without changing the number for good.",
    "export": "Writes the conversation, your messages and KOMET's answers and steps, to a file here (default komet-<id>.md). "
              "A file that is already there is never replaced.",
    "stop": "The same as Esc while KOMET works. What it had done so far stays.",
    "copy": "Uses the desktop's clipboard tool when there is one, else asks the terminal.",
    "clear": "The conversation itself is kept: /resume finds it again.",
    "logout": "The session is given back to the hub and forgotten here, and so are the messages kept for the up arrow.",
    "quit": "A turn that is running goes on in the hub; komet --resume last finds the conversation again.",
}
NAMES = {other: name for name, _, _, _, others in SLASH for other in others} | {name: name for name, *_ in SLASH}
BUSY = ("new", "fork", "resume", "sessions", "session", "project", "projects", "clear", "logout")  # not while KOMET works
ASKS = ("resume", "fork", "sessions", "session", "status", "files", "show", "open", "projects", "project", "memory", "remember", "doctor", "account",
        "export", "find", "logout")  # these ask the hub
KEYS = (  # the keys of the live terminal, in the order a person needs them: (the first ones are the essentials)
    ("Enter", "send the message; while KOMET works it waits and goes next"),
    ("ctrl-j", "a new line in the box (also alt-Enter, or a \\ and then Enter)"),
    ("/", "the commands, as a list that narrows while you type"),
    ("@", "a file of this computer to give KOMET; Tab finishes the path"),
    ("a pasted path", "a file dragged into the terminal, or its whole path pasted, is attached"),
    ("Backspace", "on an empty box: take the newest attached file off again"),
    ("Esc", "ask KOMET to stop; or close a list; or empty the box"),
    ("ctrl-o", "open the newest step: what it ran and what came back"),
    ("shift-Tab", "continue another conversation (on an empty box)"),
    ("ctrl-r", "search the messages you sent before"),
    ("?", "this help (on an empty box)"),
    ("ctrl-c twice, ctrl-d", "leave"),
    None,
    ("up, down", "the messages sent before, also from earlier runs; in a list: choose"),
    ("Tab", "finish the chosen command, file or row"),
    ("left, right, ctrl-b, ctrl-f", "move in the text"),
    ("alt-b, alt-f, ctrl-left, ctrl-right", "move by a word"),
    ("ctrl-a, ctrl-e, Home, End", "the start and the end of the line"),
    ("ctrl-w, alt-Backspace", "delete the word before the cursor"),
    ("ctrl-u, ctrl-k", "delete to the start, to the end of the line"),
    ("ctrl-c", "empty the box"),
    ("ctrl-l", "clear the screen"),
    ("//text", "send a message that begins with a /"),
)


def usage(name: str) -> str:
    return "/" + name + (" " + USE[name] if name in USE else "")


def help_pages() -> list[tuple[str, list]]:
    """The help as pages of rows: (left, right), a heading (text, None), or None for an empty row."""
    first = KEYS.index(None)
    commands = []
    for group in GROUPS:
        commands += [None] * bool(commands) + [(group, None)]
        for name, what, _, where, others in SLASH:
            if where == group:
                also = [other for other in others if other not in ("q", "?", "session")]
                commands.append((usage(name), what + (" (also " + ", ".join("/" + other for other in also) + ")" if also else "")))
    return [("Essentials", list(KEYS[:first])), ("Keys", list(KEYS[first + 1:])), ("Commands", commands)]


def help_body(rows: list, look: Look, wide: int) -> list[str]:
    """The rows of one help page as lines of a width: what is typed on the left, what it does on the right, wrapped."""
    span = min(max(len(row[0]) for row in rows if row and row[1] is not None) + 2, max(12, wide // 2))
    lines = []
    for row in rows:
        if row is None:
            lines.append("")
        elif row[1] is None:
            lines.append("  " + look.bold(row[0]))
        else:
            broken = wrapped([(row[1], "")], max(16, wide - span - 2))
            lines += ["  " + (look.accent(f"{row[0]:<{span}}") if number == 0 else " " * span) + painted(part, look)
                      for number, part in enumerate(broken)]
    return lines


def help_lines(look: Look, verbose: int, topic: str = "") -> list[str]:
    """The help as lines to print: all of it, one page (keys, commands), or one command."""
    topic = topic.strip().lower().lstrip("/")
    if topic and topic not in ("keys", "commands", "essentials", "print"):
        name = NAMES.get(topic)
        if not name:
            return [look.dim(unknown(topic))]
        _, what, _, _, others = next(row for row in SLASH if row[0] == name)
        also = "  (also " + ", ".join("/" + other for other in others) + ")" if others else ""
        # Broken at the spaces for the width there is, as the lines under it are: a narrow window never cuts a word.
        lines = [painted(row, look) for row in wrapped([(usage(name), "bold"), ("  " + what, ""), (also, "dim")], look.width - 2)]
        if name in MORE:
            lines += ["  " + painted(row, look) for row in wrapped([(MORE[name], "dim")], look.width - 4)]
        return lines
    plain = look.sink is None  # the plain prompt has no keys of its own: the terminal's line editing is what there is
    lines = []
    for title, rows in help_pages():
        if (topic in ("", "print") and not (plain and title != "Commands")) or title.lower() == topic or (topic == "keys" and title == "Essentials"):
            lines += [""] * bool(lines) + [look.accent(look.bold(title))] + help_body(rows, look, look.width - 2)
    notes = f"/verbose is {verbose} now. /help <command> says more about one."
    if plain:
        notes += " This is the plain prompt: a line ending in \\ continues on the next line, and /help keys lists the keys of the live message box."
    return lines + [""] + ["  " + painted(row, look) for row in wrapped([(notes, "dim")], look.width - 4)]


def unknown(word: str) -> str:
    near = difflib.get_close_matches(word, list(NAMES), n=1, cutoff=0.6)
    return f"/{word} is not a command." + (f" Did you mean /{near[0]}?" if near else "") + " /help lists them."


def as_markdown(data: dict) -> str:
    """A conversation as a Markdown text: what was said by whom, and one line for each step KOMET took."""
    out = ["# " + " ".join(clean(str(data.get("title") or "A conversation with KOMET")).split()), ""]
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        kind, text = item.get("kind"), clean(item.get("text") if isinstance(item.get("text"), str) else "").strip()
        if kind == "user":
            out += ["## You", "", text, ""]
        elif kind == "assistant":
            out += ["## KOMET's " + specialist(item) if specialist(item) else "## KOMET", "", text, ""]
            if item.get("cut") is True:  # Stop ended it
                out += ["(Stopped here: this answer is not finished.)", ""]
        elif item.get("check") is True:
            out += ["(KOMET's check of its work.)", ""]
        elif kind in ("command", "file", "tool", "error") and text:
            out += [f"- {kind}: `" + " ".join(text.split()).replace("`", "'") + "`", ""]
    return "\n".join(out).rstrip() + "\n"


def whole(hub: Hub, conversation: str) -> dict:
    """All of a conversation: the hub gives five hundred items at a time."""
    data = hub.call("GET", f"/conversations/{conversation}/events?after=0")
    items, after = list(data.get("items") or []), 0
    while isinstance(data.get("next"), int) and data["next"] > after and data.get("items"):
        after = data["next"]
        data = hub.call("GET", f"/conversations/{conversation}/events?after={after}")
        items += data.get("items") or []
    return {**data, "items": items}


def export(hub: Hub, conversation: str, where: str | None) -> Path:
    """Writes a conversation as Markdown to a file that is not there yet; the file's path."""
    target = Path(where).expanduser() if where else Path(f"komet-{conversation[:8]}.md")
    if target.is_dir():
        target = target / f"komet-{conversation[:8]}.md"
    text = as_markdown(whole(hub, conversation))
    try:
        with open(target, "x", encoding="utf-8") as out:  # "x": never over a file that is there
            out.write(text)
    except FileExistsError:
        raise Mistake(f"{target} is already there and was left as it is. Name another file.") from None
    except OSError as exc:
        raise Problem(f"{target}: {exc.strerror or 'cannot be written'}.") from None
    return target


def copy_text(text: str, look: Look, *, which=shutil.which, run=subprocess.run) -> bool:
    """Put a text on the clipboard: with the desktop's own tool when there is one, else by asking the terminal."""
    for tool in (["wl-copy"], ["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]):
        if which(tool[0]):
            try:
                if run(tool, input=text.encode("utf-8"), timeout=3, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                    return True
            except (OSError, subprocess.SubprocessError):
                pass
    if look.live and len(text) < 70_000:
        look.out.write("\x1b]52;c;" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "\x07")
        look.out.flush()
        return True
    return False


class Chat:
    """One conversation at a time and the / commands, for the plain prompt and for the live one."""

    def __init__(self, s: Session):
        self.s = s
        self.conversation, self.after, self.verbose = None, 0, s.args.verbose
        self.project, self.attached, self.answer, self.busy = None, [], "", False
        self.stop = self.wipe = None  # the live terminal's own ways to stop the agent and to clear the screen
        for path in getattr(s.args, "attach", None) or ():  # --attach: read before anything is begun, so a file that cannot be read ends it here
            self.attach(path)

    def say(self, text: str = "") -> None:
        self.s.look.write(text)

    def open(self, pick: bool = False) -> None:
        """`pick`: the live terminal lets the conversation be chosen from a list when --resume names none."""
        s = self.s
        self.project = project_of(s, getattr(s.args, "project", None))
        if self.project:
            self.say(s.look.dim(f"New conversations start in the project {self.project['name']}."))
        if s.args.resume is not None and not (pick and s.args.resume == ""):
            self.resume(s.args.resume)

    def resume(self, wanted: str | None) -> None:
        self.conversation = resolve(self.s, wanted)
        data = self.s.hub.call("GET", f"/conversations/{self.conversation}/events?after=0")
        show_history(self.s, data)
        self.after = data.get("next") or 0

    def fresh(self) -> None:
        self.conversation, self.after = None, 0

    def attach(self, path: str) -> str:
        """A file of this computer goes with the next message. One of the same name takes the earlier one's place:
        in the conversation's folder there is room for one file of a name."""
        name, data = load(path)
        self.attached = [(other, kept) for other, kept in self.attached if other != name] + [(name, data)]
        return name

    def command(self, text: str) -> bool:
        """One line that begins with /. True when it asks to leave."""
        s, look = self.s, self.s.look
        word, _, rest = text[1:].partition(" ")
        word, rest = word.lower(), rest.strip()
        try:
            if word in ("quit", "exit", "q"):
                return True
            if self.busy and word in BUSY:
                self.say(look.dim("KOMET is still working: /stop first, or wait for it."))
            elif word in ("help", "?"):
                for line in help_lines(look, self.verbose, rest):
                    self.say(line)
            elif word == "new":
                self.fresh()
                self.say(look.dim("New conversation."))
            elif word == "clear":
                self.fresh()
                if self.wipe:
                    self.wipe()
                self.say(look.dim("New conversation."))
            elif word in ("sessions", "session") and not rest:
                s.args.action = "list"
                command_session(s)
            elif word in ("resume", "sessions", "session"):
                self.resume(rest or None)
                s.remember(last=self.conversation)
            elif word == "fork":
                if self.conversation:
                    done = s.hub.call("POST", f"/conversations/{self.conversation}/fork", {}, timeout=FORK_WAIT)
                    was = self.conversation[:8]
                    self.resume(done["id"])
                    s.remember(last=self.conversation)
                    self.say(look.dim(f"This is the fork. {fork_line(done)} Back to the first one: /resume {was}"))
                else:
                    self.say(look.dim("No conversation yet."))
            elif word == "find":
                if rest:
                    data = s.hub.call("GET", "/search?q=" + quote(rest))
                    for line in found_lines(data, {row["id"] for row in conversations(s)}, look):
                        self.say(line)
                else:
                    self.say(look.dim("/find <words>"))
            elif word == "status":
                for line in system_lines(s.hub.call("GET", "/system"), look):
                    self.say(line)
            elif word == "verbose":
                if rest.isdigit() and 0 <= int(rest) <= 4:
                    self.verbose = int(rest)
                elif rest:
                    self.say(look.dim("/verbose takes a number from 0 (answers only) to 4 (everything)."))
                self.say(look.dim(f"Verbosity {self.verbose}."))
            elif word == "files":
                if self.conversation:
                    for line in file_lines(s.hub.call("GET", f"/conversations/{self.conversation}/files"), look):
                        self.say(line)
                else:
                    self.say(look.dim("No conversation yet."))
            elif word == "show":
                if self.conversation and rest:
                    for line in shown(s.hub, self.conversation, rest, look):
                        self.say(line)
                else:
                    self.say(look.dim("/show <path from /files>" if self.conversation else "No conversation yet."))
            elif word == "open":
                if self.conversation and rest:
                    for line in opened_lines(open_file(s, self.conversation, rest, "/files"), look):
                        self.say(line)
                else:
                    self.say(look.dim("/open <path from /files>" if self.conversation else "No conversation yet."))
            elif word == "attach":
                if rest:
                    self.attach(rest[1:-1] if len(rest) > 1 and rest[0] == rest[-1] and rest[0] in "'\"" else rest)
                self.say(look.dim("With your next message: " + (file_names(self.attached) or "no files") + "."))
            elif word == "detach":
                self.say(look.dim(f"Taken off: {file_names(self.attached)}." if self.attached else "No file was attached."))
                self.attached = []
            elif word == "projects" and not rest:
                for line in project_lines(s.hub.call("GET", "/projects").get("projects") or [], look):
                    self.say(line)
            elif word in ("project", "projects"):
                self.project = project_of(s, rest or None)
                self.fresh()
                self.say(look.dim(f"New conversation in the project {self.project['name']}." if self.project else "New conversation, in no project."))
            elif word == "memory":
                for line in memory_lines(s.hub.call("GET", "/memory"), look):
                    self.say(line)
            elif word == "remember":
                if rest:
                    self.say(look.dim("KOMET will remember: " + str(s.hub.call("POST", "/memory", {"text": rest}).get("text"))))
                else:
                    self.say(look.dim("/remember <one short sentence>"))
            elif word == "copy":
                if not self.answer:
                    self.say(look.dim("No answer yet."))
                else:
                    done = copy_text(clean(self.answer), look)
                    self.say(look.dim("Copied KOMET's last answer." if done else "There is no clipboard to copy to here."))
            elif word == "stop":
                if self.stop:
                    self.stop()
                elif self.conversation:
                    s.hub.call("POST", f"/conversations/{self.conversation}/stop", {})
                    self.say(look.dim("Asked KOMET to stop."))
            elif word == "export":
                if self.conversation:
                    self.say(look.dim(f"Saved the conversation as {export(s.hub, self.conversation, rest or None)}."))
                else:
                    self.say(look.dim("No conversation yet."))
            elif word == "account":
                me = s.hub.call("GET", "/me")
                self.say(f"{look.bold(str(me.get('name')))} {look.dim('·')} {me.get('role')} {look.dim('· model')} {me.get('model')} "
                         + look.dim("· " + s.hub.address))
            elif word == "doctor":
                command_doctor(s)
            elif word == "logout":
                command_logout(s)
                self.conversation = None
                return True
            else:
                self.say(look.dim(unknown(word)))
        except Problem as exc:
            self.say(look.bad(explain(exc)))
        return False

    def ended(self, result: dict) -> None:
        """What is written under a turn."""
        self.after = result["next"]
        self.answer = result.get("answer") or self.answer
        self.say(footer(result, self.s.look))
        if result.get("files"):
            self.say(self.s.look.dim("  " + files_line(result["files"])))
        if result["status"] == "stuck":
            self.say(self.s.look.dim("  KOMET repeated the same step without getting further and was stopped. Say what to do differently, or /new."))
        self.say("")


def read_prompt(s: Session) -> str | None:
    lines = []
    while True:
        try:
            line = input(s.look.accent("› ") if not lines else s.look.dim("… "))
        except EOFError:
            return None
        if line.endswith("\\"):
            lines.append(line[:-1])
            continue
        lines.append(line)
        return "\n".join(lines).strip()


def command_chat(s: Session) -> int:
    live = live_terminal(s)
    try:
        me = s.hub.call("GET", "/me")
    except Problem as exc:
        if exc.status != 401 or not live:
            raise
        s.look.write(s.look.dim("Not signed in to KOMET yet."))  # opened from the menu: sign in here instead of closing
        s.args.name = None
        command_login(s)
        s.hub.token = s.state.get("token")
        me = s.hub.call("GET", "/me")
    chat = Chat(s)
    if live:
        return Live(s, chat, Terminal(s.stdin, s.stdout)).run(me)
    try:
        import readline  # noqa: F401  (line editing and history for input())
    except ImportError:
        pass
    banner(s, me)
    chat.open()
    if chat.attached:
        s.look.write(s.look.dim("With your next message: " + file_names(chat.attached) + "."))
    pending = s.args.prompt
    while True:
        if pending is not None:
            text, pending = pending, None
            s.look.write(s.look.accent("› ") + text)
        else:
            try:
                text = read_prompt(s)
            except KeyboardInterrupt:
                s.look.write("")
                continue
            if text is None:
                s.look.write("")
                return 0
        if not text:
            continue
        if text.startswith("/") and not text.startswith("//"):
            if chat.command(text):
                return 0
            continue
        text = text[1:] if text.startswith("//") else text  # a message that begins with a /
        try:
            chat.conversation = send(s.hub, chat.conversation, text, chat.attached, chat.project["id"] if chat.project else None)
            chat.attached = []
        except Problem as exc:
            s.look.write(s.look.bad(explain(exc)))
            if exc.status == 401:
                return SIGN_IN
            continue
        s.remember(last=chat.conversation)
        try:
            result = follow(s.hub, chat.conversation, s.look, verbose=chat.verbose, after=chat.after)
        except Problem as exc:
            s.look.write(s.look.bad(explain(exc)))
            continue
        chat.ended({**result, "files": files_named(s.hub, chat.conversation, result["answer"])})


# ---------------------------------------------------------------- the live terminal

CONTROL = {"\r": "enter", "\n": "newline", "\t": "tab", "\x7f": "backspace", "\x08": "backspace", "\x01": "home", "\x05": "end",
           "\x02": "left", "\x06": "right", "\x0b": "kill", "\x15": "kill-back", "\x17": "word-backspace", "\x03": "ctrl-c",
           "\x04": "ctrl-d", "\x0c": "ctrl-l", "\x0f": "ctrl-o", "\x10": "up", "\x0e": "down", "\x12": "ctrl-r"}
FINAL = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end", "Z": "shift-tab"}
TILDE = {"1": "home", "7": "home", "4": "end", "8": "end", "3": "delete", "5": "page-up", "6": "page-down"}
ALT = {"\r": "newline", "\n": "newline", "\x7f": "word-backspace", "\x08": "word-backspace", "b": "word-left", "f": "word-right", "d": "word-delete"}
PASTE, PASTED = "\x1b[200~", "\x1b[201~"


def keys_of(data: str, final: bool = False) -> tuple[list[tuple[str, str]], str]:
    """What was typed, as keys: ("text", "abc"), ("key", "up"), ("paste", "..."). What is left over is the start of a
    sequence whose end has not come yet; with final, a lone escape left over is the Esc key."""
    found, at = [], 0
    while at < len(data):
        ch = data[at]
        if data.startswith(PASTE, at):
            end = data.find(PASTED, at)
            if end < 0:
                return found, data[at:]  # the rest of what is pasted is still coming
            found.append(("paste", data[at + len(PASTE):end].replace("\r\n", "\n").replace("\r", "\n")))
            at = end + len(PASTED)
        elif ch == "\x1b":
            rest = data[at + 1:]
            if not rest or (PASTE.startswith(data[at:]) and not final):
                if final and not rest:
                    found.append(("key", "esc"))
                    return found, ""
                return found, data[at:]
            if rest[0] in "[O":
                sequence = re.match(r"\[([0-9;?<]*)([@-~])|O([A-Za-z])", rest)
                if not sequence:
                    if final or not re.fullmatch(r"\[[0-9;?<]*|O", rest):
                        at += 2  # not a sequence this knows: dropped
                        continue
                    return found, data[at:]
                numbers, letter, single = sequence.groups()
                name = FINAL.get(single or letter)
                first, _, modifier = (numbers or "").partition(";")
                if letter == "~":
                    name = TILDE.get(first)
                elif letter == "u":
                    name = "newline" if first == "13" else "esc" if first == "27" else None
                if modifier in ("3", "5", "7") and name in ("left", "right"):
                    name = "word-" + name
                if name:
                    found.append(("key", name))
                at += 1 + sequence.end()
            elif rest[0] == "\x1b":
                found.append(("key", "esc"))
                at += 1
            else:
                if rest[0] in ALT:
                    found.append(("key", ALT[rest[0]]))
                at += 2
        elif ch in CONTROL:
            found.append(("key", CONTROL[ch]))
            at += 1
        elif ch < " ":
            at += 1
        else:
            end = at
            while end < len(data) and data[end] >= " " and data[end] != "\x7f":
                end += 1
            found.append(("text", data[at:end]))
            at = end
    return found, ""


class Editor:
    """The text in the message box: where the cursor is, what was sent before."""

    def __init__(self):
        self.text, self.cursor, self.sent, self.back, self.draft = "", 0, [], None, ""

    def put(self, text: str) -> None:
        self.text, self.cursor = text, len(text)

    def insert(self, text: str) -> None:
        self.text = self.text[:self.cursor] + text + self.text[self.cursor:]
        self.cursor += len(text)

    def _word(self, step: int) -> int:
        at = self.cursor
        if step < 0:
            while at > 0 and self.text[at - 1].isspace():
                at -= 1
            while at > 0 and not self.text[at - 1].isspace():
                at -= 1
        else:
            while at < len(self.text) and self.text[at].isspace():
                at += 1
            while at < len(self.text) and not self.text[at].isspace():
                at += 1
        return at

    def _line(self) -> tuple[int, int]:
        start = self.text.rfind("\n", 0, self.cursor) + 1
        end = self.text.find("\n", self.cursor)
        return start, len(self.text) if end < 0 else end

    def _delete(self, start: int, end: int) -> None:
        self.text, self.cursor = self.text[:start] + self.text[end:], start

    def key(self, name: str) -> bool:
        """One editing key. False when the key is not one of the editor's."""
        start, end = self._line()
        if name == "backspace":
            self._delete(max(0, self.cursor - 1), self.cursor)
        elif name == "delete":
            self._delete(self.cursor, min(len(self.text), self.cursor + 1))
        elif name == "left":
            self.cursor = max(0, self.cursor - 1)
        elif name == "right":
            self.cursor = min(len(self.text), self.cursor + 1)
        elif name == "word-left":
            self.cursor = self._word(-1)
        elif name == "word-right":
            self.cursor = self._word(1)
        elif name == "home":
            self.cursor = start
        elif name == "end":
            self.cursor = end
        elif name == "kill":
            self._delete(self.cursor, end if end > self.cursor else min(len(self.text), end + 1))
        elif name == "kill-back":
            self._delete(start, self.cursor)
        elif name == "word-backspace":
            self._delete(self._word(-1), self.cursor)
        elif name == "word-delete":
            self._delete(self.cursor, self._word(1))
        elif name == "newline":
            self.insert("\n")
        elif name in ("up", "down"):
            return self._move(name == "up", start, end)
        else:
            return False
        return True

    def _move(self, up: bool, start: int, end: int) -> bool:
        column = self.cursor - start
        if up and start > 0:
            before = self.text.rfind("\n", 0, start - 1) + 1
            self.cursor = min(before + column, start - 1)
        elif not up and end < len(self.text):
            after = self.text.find("\n", end + 1)
            self.cursor = min(end + 1 + column, len(self.text) if after < 0 else after)
        elif up and self.sent and (self.back is None or self.back > 0):  # the first line: what was sent before
            if self.back is None:
                self.draft, self.back = self.text, len(self.sent)
            self.back -= 1
            self.put(self.sent[self.back])
        elif not up and self.back is not None:
            self.back += 1
            self.put(self.sent[self.back] if self.back < len(self.sent) else self.draft)
            if self.back >= len(self.sent):
                self.back = None
        return True

    def take(self) -> str:
        text = self.text.strip()
        if text and (not self.sent or self.sent[-1] != text):
            self.sent.append(text)
        self.text, self.cursor, self.back, self.draft = "", 0, None, ""
        return text

    def layout(self, width: int) -> tuple[list[str], int, int]:
        """The text as rows of a width, and the row and column the cursor is at."""
        rows, used, at = [""], 0, None
        for index, ch in enumerate(self.text):
            wide = width_of(ch)
            if ch != "\n" and used + wide > width:
                rows.append("")
                used = 0
            if index == self.cursor:
                at = (len(rows) - 1, used)
            if ch == "\n":
                rows.append("")
                used = 0
            else:
                rows[-1] += ch
                used += wide
        if at is None:
            if used >= width:
                rows.append("")
                used = 0
            at = (len(rows) - 1, used)
        return rows, at[0], at[1]


LISTS = {"resume": "sessions", "sessions": "sessions", "session": "sessions", "project": "projects", "projects": "projects", "show": "files",
         "open": "files"}
LEVELS = ("answers only", "one line a step", "the end of each output", "thoughts and outputs in full", "everything")


def wants(text: str) -> str | None:
    """Which list of the hub's the command being typed chooses from: sessions, projects, files, or none."""
    found = re.match(r"/(\S+)\s", text)
    return LISTS.get(found.group(1).lower()) if found and not text.startswith("//") else None


def chosen(word: str, rest: str, lists: dict) -> list[tuple[str, str, str, bool]]:
    """What a command's argument can be chosen from, narrowed by what is typed after it."""
    rest, out = " ".join(rest.lower().split()), []
    if LISTS.get(word) == "sessions" and rest != "last":
        for number, row in enumerate(lists.get("sessions") or [], 1):
            title = one_line(str(row.get("title") or ""), 56)
            if rest and rest != str(number) and not row["id"].startswith(rest) and rest not in title.lower():
                continue
            when = time.strftime("%b %d %H:%M", time.localtime(row.get("created") or 0))
            note = " · open now" if row["id"] == lists.get("current") else "" if row.get("state") in (None, "ready") else f" · {row.get('state')}"
            out.append((f"{number:>2}  {title}", f"{when} · {row['id'][:8]}{note}", f"/resume {row['id']}", True))
        out.sort(key=lambda found: not found[0].split()[0] == rest)  # the number typed comes first
    elif LISTS.get(word) == "projects" and "projects" in lists:
        rows = [("No project", "a conversation of its own", "/projects none")]
        for row in lists.get("projects") or []:
            count = row.get("conversations") or 0
            about = " ".join(str(row.get("about") or "").split())
            # a name of digits only would be read as a number of the list: such a project is named by its id
            name = str(row.get("name"))
            rows.append((one_line(name, 40), f"{count} conversation{'' if count == 1 else 's'}" + (f" · {about}" if about else ""),
                         "/projects " + (str(row.get("id")) if name.isdigit() else name)))
        out = [(label, what, text, True) for label, what, text in rows if not rest or rest in label.lower() or text.lower().endswith(" " + rest)]
    elif word in ("show", "open"):
        out = [(clean(str(row.get("path"))), amount(row.get("size") or 0), f"/{word} " + clean(str(row.get("path"))), True)
               for row in lists.get("files") or [] if isinstance(row, dict) and rest in str(row.get("path")).lower()]
    elif word == "verbose":
        out = [(str(number), what, f"/verbose {number}", True) for number, what in enumerate(LEVELS) if not rest or rest == str(number)]
    elif word in ("help", "?"):
        topics = [("keys", "every key of the message box"), ("commands", "every command")] + [(name, what) for name, what, *_ in SLASH]
        out = [(label, what, f"/help {label}", True) for label, what in topics if label.startswith(rest.lstrip("/"))]
    return out[:60]


def choices(text: str, cursor: int, *, listdir=os.listdir, isdir=os.path.isdir, lists: dict | None = None) -> list[tuple[str, str, str, bool]]:
    """What could finish what is being typed: a / command at the start, what a command chooses from, or a file after an @.
    Each: what is shown, what it is, the text when chosen, and whether Enter may send it as it is."""
    if text.startswith("/") and not text.startswith("//") and not re.search(r"\s", text):
        word = text[1:].lower()
        found = ([c for c in SLASH if c[0].startswith(word)] or [c for c in SLASH if any(other.startswith(word) for other in c[4]) and word]
                 or [c for c in SLASH if word in c[0]])
        return [("/" + name, what, "/" + name + (" " if argument else ""), argument in ("", "?")) for name, what, argument, _, _ in found]
    command = re.match(r"/(\S+)\s+(.*)$", text, re.DOTALL)
    if command and not text.startswith("//"):
        if command.group(1).lower() == "attach":  # the rest of the line is the path, spaces and all
            return [(label, what, "/attach " + whole + ("/" if inside else ""), not inside)
                    for label, what, whole, inside in beside(command.group(2), listdir, isdir)]
        found = chosen(command.group(1).lower(), command.group(2), lists or {})
        if found or command.group(1).lower() in LISTS:
            return found
    typed = re.search(r'(?:^|\s)@("[^"]*|\S*)$', text[:cursor])
    if not typed:
        return []
    out = []
    for label, what, whole, inside in beside(typed.group(1).lstrip('"'), listdir, isdir):
        if re.search(r"\s", whole):  # a path with a space in it is held together by quotes
            whole = '"' + whole + ("/" if inside else '" ')
        else:
            whole += "/" if inside else " "
        out.append((label, what, text[:typed.start(1)] + whole + text[cursor:], False))
    return out


def beside(part: str, listdir=os.listdir, isdir=os.path.isdir) -> list[tuple[str, str, str, bool]]:
    """The files and folders that could finish the path being typed: what is shown, what it is, the whole path, whether it is a folder."""
    folder, base = os.path.split(part)
    try:
        names = sorted(listdir(os.path.expanduser(folder) or "."), key=str.lower)
    except OSError:
        return []
    out = []
    for name in names:
        if not name.lower().startswith(base.lower()) or (name.startswith(".") and not base.startswith(".")):
            continue
        whole = os.path.join(folder, name)
        inside = isdir(os.path.expanduser(whole))
        out.append((name + ("/" if inside else ""), "folder" if inside else "file", whole, inside))
        if len(out) >= 40:
            break
    return out


def attachments(text: str, *, isfile=os.path.isfile) -> tuple[str, list[str]]:
    """The files named with an @ in a message: the message with their names in place of the paths, and the paths."""
    paths = []

    def name(found) -> str:
        path = os.path.expanduser(found.group(2) or found.group(3))
        if not isfile(path):
            return found.group(0)
        paths.append(path)
        return found.group(1) + os.path.basename(path)
    return re.sub(r'(^|\s)@(?:"([^"]+)"|(\S+))', name, text), paths


class Terminal:
    """The real terminal: keys as they are pressed, nothing echoed by it, and the way back to how it was."""

    def __init__(self, stdin, out):
        self.fd, self.out, self.rest, self.saved = stdin.fileno(), out, "", None
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def __enter__(self):
        import termios
        self.saved = termios.tcgetattr(self.fd)
        mode = termios.tcgetattr(self.fd)
        mode[0] &= ~(termios.IXON | termios.ICRNL | termios.INLCR | termios.ISTRIP)
        mode[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
        mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0
        termios.tcsetattr(self.fd, termios.TCSADRAIN, mode)
        self.out.write("\x1b[?2004h")  # what is pasted comes marked as pasted
        self.out.flush()
        return self

    def __exit__(self, *problem):
        import termios
        self.out.write("\x1b[?2004l\x1b[?25h")
        self.out.flush()
        termios.tcsetattr(self.fd, termios.TCSADRAIN, self.saved)

    def keys(self, timeout: float) -> list[tuple[str, str]]:
        if select.select([self.fd], [], [], timeout)[0]:
            data = os.read(self.fd, 65536)
            if not data:
                return [("key", "ctrl-d")]
            self.rest += self.decoder.decode(data)
        found, self.rest = keys_of(self.rest)
        if self.rest and not select.select([self.fd], [], [], 0.03)[0]:  # nothing follows: an escape alone is the Esc key
            more, self.rest = keys_of(self.rest, final=True)
            found += more
        return found

    def size(self) -> tuple[int, int]:
        size = shutil.get_terminal_size((100, 24))
        return size.columns, size.lines


def live_terminal(s: Session) -> bool:
    """Whether the conversation can be the live one: a real terminal on both sides, and not asked to be plain."""
    if getattr(s.args, "plain", False) or s.env.get("KOMET_PLAIN") or s.env.get("TERM") in ("dumb", ""):
        return False
    if not s.look.live or not (hasattr(s.stdin, "isatty") and s.stdin.isatty() and hasattr(s.stdin, "fileno")):
        return False
    try:
        import termios  # noqa: F401
    except ImportError:
        return False
    return True


LOGO = ("█▄▀ █▀█ █▀▄▀█ █▀▀ ▀█▀", "█ █ █▄█ █ ▀ █ ██▄  █ ")
SHADES = (51, 45, 39, 33, 69, 105, 141)
PHASES = {"command": "Running", "file": "Writing", "tool": "Using a tool", "thought": "Thinking", "output": "Reading the result", "result": "Thinking"}
STEPS = ("command", "file", "tool")
HINTS = {"idle": "? shortcuts · / commands · @ files", "typing": "enter sends · ctrl-j new line",
         "list": "↑↓ choose · tab completes · enter runs · esc closes", "seek": "type to narrow · enter takes it · esc closes",
         "working": "enter queues a message · esc stops · ctrl-o opens a step", "help": "tab next page · ↑↓ scroll · esc closes"}


class Live:
    """The conversation on a real terminal. The message box stays at the bottom and takes keys while KOMET works
    above it: a message typed then waits and is sent when the turn ends. The hub is asked from a second thread,
    so that a slow answer never holds a key."""

    ROWS, MENU, DRAFT, PAGE = 8, 8, 6, 600

    def __init__(self, s: Session, chat: Chat, source, *, clock=time.monotonic):
        self.s, self.chat, self.source, self.clock, self.look = s, chat, source, clock, s.look
        self.editor, self.inbox, self.waiting = Editor(), queue.Queue(), []
        self.drawn, self.row, self.last, self.blank = 0, 0, None, False
        self.working, self.stopping, self.started, self.steps, self.phase, self.turn = False, False, 0.0, 0, "Thinking", 0
        self.result, self.asking, self.main = {}, 0, threading.current_thread()
        self.menu, self.pick, self.shut = [], 0, None
        self.note, self.until, self.leave_at, self.code = "", 0.0, 0.0, None
        self.asked, self.wake = threading.Event(), threading.Event()
        self.info, self.context = "", None
        self.first = ""  # the answer that was there when KOMET began to check its work
        self.draft = None  # (the words of the step being written, whether they are thoughts): shown under the conversation
        self.who = ""  # the specialist that is the one at work now, when KOMET handed a part of the work on
        self.page, self.columns = [], None  # what was written above the box (to draw it again), and the width the box was drawn for
        self.lists, self.fetching, self.none = {}, set(), ""  # the hub's lists a command chooses from, while it is being typed
        self.seek = False  # ctrl-r: the list under the box is the messages sent before
        self.panel = None  # the help under the box: [its page, the first row shown]
        self.recent, self.opened = [], None  # this turn's steps and what came back, for ctrl-o
        self.kept = None  # where the sent messages are kept between runs
        chat.stop, chat.wipe = self.stop, self.wipe

    # ---- drawing

    def write(self, text: str) -> None:
        self.s.stdout.write(text)
        self.s.stdout.flush()

    def _erase(self) -> str:
        if not self.drawn:
            return ""
        text = (f"\x1b[{self.row}A" if self.row else "") + "\r\x1b[J"
        self.drawn = self.row = 0
        return text

    def _region(self) -> str:
        lines, row, column = self.region()
        self.last = (lines, row, column)
        back = len(lines) - 1 - row
        self.drawn, self.row, self.columns = len(lines), row, self.source.size()[0]
        return "\r\n".join(lines) + (f"\x1b[{back}A" if back else "") + "\r" + (f"\x1b[{column}C" if column else "")

    def emit(self, text: str = "", again=None) -> None:
        """Lines written above the message box. Only the first thread writes; another one hands its lines over.
        `again` gives the same lines for the width the terminal has by then."""
        if threading.current_thread() is not self.main:
            self.inbox.put((None, "say", text))
            return
        if not text.strip() and self.blank:
            return  # never two empty lines one after the other
        lines = text.split("\n")[1 if self.blank and text.startswith("\n") else 0:]
        self.blank = not lines[-1].strip()
        self.page.append((text, again))
        del self.page[:-self.PAGE]
        self.fit()
        self.write("\x1b[?25l" + self._erase() + "".join(line + "\r\n" for line in lines) + self._region() + "\x1b[?25h")

    def draw(self) -> None:
        self.fit()
        if self.region() != self.last:
            self.write("\x1b[?25l" + self._erase() + self._region() + "\x1b[?25h")

    def fit(self) -> None:
        """A window made narrower breaks the lines that were drawn for the wider one in two, and the box is then not
        where it is looked for from the cursor: what is seen is drawn again from the top of the window instead."""
        if self.drawn and self.columns is not None and self.source.size()[0] < self.columns:
            self.repaint()

    def repaint(self) -> None:
        columns, rows = self.source.size()
        self.look.width = max(40, min(columns, 140))
        self.drawn = self.row = 0
        region = self._region()
        room, above = rows - self.drawn - 1, []
        for text, again in reversed(self.page):  # the end of the conversation, as much of it as the window holds
            for line in reversed((again() if again else text).split("\n")):
                if not line.strip() and above and not above[0].strip():
                    continue  # never two empty lines one after the other
                room -= max(1, -(-width_of(line) // columns))  # a line that is given as it was takes more than one row now
                if room < 0:
                    break
                above.insert(0, line)
            if room < 0:
                break
        # From the top left, everything below erased: the scrollback, and what was there before komet, is left alone.
        self.write("\x1b[?25l\x1b[H\x1b[J" + "".join(line + "\r\n" for line in above) + region + "\x1b[?25h")

    def wipe(self) -> None:
        self.drawn = self.row = 0
        self.page = []
        self.write("\x1b[2J\x1b[3J\x1b[H")
        self.last = None

    def shimmer(self, text: str) -> str:
        if not self.look.color:
            return text
        lit = int(self.clock() * 14) % (len(text) + 10) - 3
        shades = ("1;38;5;195", "38;5;45", "38;5;39")
        return "".join(f"\x1b[{shades[0 if abs(n - lit) < 2 else 1 if abs(n - lit) < 4 else 2]}m{ch}" for n, ch in enumerate(text)) + "\x1b[0m"

    def region(self) -> tuple[list[str], int, int]:
        """The lines under the conversation: what KOMET is doing, what waits, the message box and the list, the help or the hints under it."""
        look = self.look
        columns, height = self.source.size()
        wide = max(24, min(columns - 1, 120))
        look.width = max(40, min(columns, 140))
        lines = []
        if self.asking and not self.working:
            lines.append(" " + look.accent(SPIN[int(self.clock() * 12) % len(SPIN)]) + " " + self.shimmer("Asking KOMET's hub…"))
        if self.working and self.draft and not self.stopping:
            # The end of what KOMET is writing, a few lines of it: the whole step is written above when the hub has it.
            text, thought = self.draft
            rows = [row for line in text.split("\n") for row in (wrapped([(line, "")], wide - 4) or [[]])][-self.DRAFT:]
            for row in rows:
                shown = "".join(part for part, _ in row)
                lines.append("  " + (look.dim(shown) if thought else shown))
        if self.working:
            spin = SPIN[int(self.clock() * 12) % len(SPIN)]
            word = "Stopping" if self.stopping else "Writing" if self.draft and not self.draft[1] else self.phase
            if self.who and not self.stopping:
                word = self.who.capitalize() + ": " + word.lower()
            steps = f" · {self.steps} step{'s' if self.steps != 1 else ''}" if self.steps else ""
            took = look.dim(f"  {duration(self.clock() - self.started)}{steps} · esc to stop")
            lines.append(cut(" " + look.accent(spin) + " " + self.shimmer(word + "…") + took, wide))
        for text, files in self.waiting[-3:]:
            more = f"  (+{len(files)} file{'s' if len(files) != 1 else ''})" if files else ""
            lines.append(look.dim(cut("  ↳ next: " + one_line(text, wide - 14 - len(more)) + more, wide)))
        if self.chat.attached:
            off = "" if self.editor.text else " · backspace takes the last off"
            lines.append(look.dim(cut("  + " + file_names(self.chat.attached) + " with your next message" + off, wide)))
        room = wide - 6  # the two edges, a space each side and the mark
        rows, row, column = self.editor.layout(room)
        first = max(0, row - self.ROWS + 1)
        edge = "38;5;45" if not self.working else "38;5;240"
        lines.append(look.paint("╭" + "─" * (wide - 2) + "╮", edge))
        top = len(lines)
        for number, text in enumerate(rows[first:first + self.ROWS], first):
            if not self.editor.text:
                hold = ("Search the messages you sent before" if self.seek
                        else "Type the next message; it is sent when KOMET is done" if self.working
                        else "Ask KOMET anything" if not self.chat.conversation else "Reply to KOMET")
                text, shown = hold[:room], look.dim(hold[:room])
            else:
                shown = text
            mark = look.accent("› ") if number == 0 else "  "
            lines.append(look.paint("│", edge) + " " + mark + shown + " " * (room - width_of(text)) + " " + look.paint("│", edge))
        lines.append(look.paint("╰" + "─" * (wide - 2) + "╯", edge))
        under = max(3, min(self.MENU, height - len(lines) - 3))  # the rows there are for a list under the box
        left = ""
        if self.panel is not None:
            lines += self.help_rows(wide, max(4, height - len(lines) - 5))
        elif self.menu:
            start = max(0, min(self.pick - under + 1, len(self.menu) - under)) if self.pick >= under else 0
            span = min(max(width_of(label) for label, *_ in self.menu) + 2, max(12, wide - 32))
            for number, (label, what, *_) in enumerate(self.menu[start:start + under], start):
                label = cut(label, span - 1)
                line = label + " " * (span - width_of(label)) + what
                lines.append(cut(look.accent("  ❯ " + line) if number == self.pick else look.dim("    " + line), wide))
            if len(self.menu) > under:
                left = f"  {self.pick + 1} of {len(self.menu)}"
        elif self.none:
            lines.append(look.dim(cut("    " + self.none, wide)))
        if self.note and self.clock() < self.until:
            lines.append(cut("  " + look.accent(self.note), wide))
        else:
            state = self.state()
            lefts = [left] if left else ["  asking KOMET's hub…"] if self.fetching else ["  " + self.info + self.fullness(), "  " + self.info]
            for left in lefts:  # in a narrow window the model's name alone, without how full the context is
                gap = wide - width_of(left) - len(HINTS[state]) - 1
                if gap >= 2:
                    break
            # When both do not fit, the keys of a list, of the help or of a turn matter more than the model's name.
            line = left + " " * gap + HINTS[state] if gap >= 2 else lefts[0] if state in ("idle", "typing") else "  " + HINTS[state]
            lines.append(look.dim(cut(line, wide)))
        return lines, top + row - first, 4 + column

    def state(self) -> str:
        """What the keys do at the moment, for the line of hints."""
        return ("help" if self.panel is not None else "seek" if self.seek else "list" if self.menu else "working" if self.working
                else "typing" if self.editor.text else "idle")

    def help_rows(self, wide: int, room: int) -> list[str]:
        look, pages = self.look, help_pages()
        body = help_body(pages[self.panel[0]][1], look, wide)
        self.panel[1] = top = max(0, min(self.panel[1], len(body) - room))
        tabs = "   ".join(look.bold(look.accent(name)) if number == self.panel[0] else look.dim(name) for number, (name, _) in enumerate(pages))
        more = look.dim(f"   {top + 1}-{min(len(body), top + room)} of {len(body)}") if len(body) > room else ""
        return [cut("  " + tabs + more, wide)] + [cut(line, wide) for line in body[top:top + room]]

    def fullness(self) -> str:
        context = self.context or {}
        used, window = context.get("used"), context.get("of")
        if not (isinstance(used, int) and isinstance(window, int) and window > 0):
            return ""
        share = min(1.0, used / window)
        return f" · context {'▰' * round(share * 8)}{'▱' * (8 - round(share * 8))} {round(share * 100)}%"

    def hint(self, text: str, seconds: float = 2.5) -> None:
        self.note, self.until = text, self.clock() + seconds

    # ---- a turn

    def begin(self, text: str, files: list) -> None:
        self.emit("")
        self.emit(asked(text, self.look), lambda: asked(text, self.look))
        for name, data in files:
            self.emit(self.look.dim(f"  + {name} ({amount(len(data))})"))
        self.turn += 1
        self.working, self.stopping, self.started, self.steps, self.phase, self.who = True, False, self.clock(), 0, "Thinking", ""
        self.recent, self.opened, self.first = [], None, ""
        self.chat.busy = True
        self.result = {"status": "unknown", "answer": "", "next": self.chat.after}
        self.asked.clear()
        self.wake.clear()
        project = self.chat.project["id"] if self.chat.project else None
        threading.Thread(target=self.work, args=(self.turn, self.chat.conversation, text, files, project, self.chat.after), daemon=True).start()

    def work(self, turn: int, conversation, text: str, files: list, project, seen: int) -> None:
        """The second thread: sends the message once and reads what happens. It writes nothing to the terminal."""
        hub, asked, early, answer, first = self.s.hub, False, True, "", ""
        try:
            conversation = send(hub, conversation, text, files, project)
            self.inbox.put((turn, "sent", conversation))
            while turn == self.turn:
                if self.asked.is_set() and not asked:
                    asked = True
                    hub.call("POST", f"/conversations/{conversation}/stop", {})
                data = hub.call("GET", f"/conversations/{conversation}/events?after={seen}" + ("&waiting=1" if self.waiting else ""))
                items = [item for item in data.get("items") or [] if isinstance(item, dict)] if isinstance(data.get("items"), list) else []
                seen = data.get("next") if isinstance(data.get("next"), int) else seen + len(items)
                self.inbox.put((turn, "events", {"items": items, "status": data.get("status"), "context": data.get("context"), "next": seen,
                                                  "who": specialist(data)}))
                for item in items:
                    if item.get("check") is True:
                        first, answer = both(first, answer), ""  # the files the first answer names are named still
                    elif item.get("kind") == "assistant" and item.get("text") and not specialist(item):  # a specialist's report names files to KOMET
                        answer = item["text"]
                if not data.get("working") and not items:
                    self.inbox.put((turn, "named", files_named(hub, conversation, both(first, answer))))
                    break
                if early and data.get("working") and not asked:
                    try:
                        self.inbox.put((turn, "writing", writing_now(hub, conversation)))
                    except Problem as exc:
                        early = exc.status != 404  # an older hub: the answer arrives whole, as before
                self.wake.wait(0.05 if items else 0.3)
                self.wake.clear()
        except Problem as exc:
            self.inbox.put((turn, "problem", exc))
        self.inbox.put((turn, "done", None))

    def stop(self) -> None:
        if self.working and not self.stopping:
            self.stopping = True
            self.asked.set()
            self.wake.set()
            self.emit(self.look.dim("Asked KOMET to stop."))

    def pump(self) -> None:
        """What the second thread found, written above the message box."""
        while True:
            try:
                turn, kind, value = self.inbox.get_nowait()
            except queue.Empty:
                return
            if kind == "say":
                self.emit(value)
            elif kind == "asked":
                self.asking -= 1
                if value:
                    self.code = 0
                elif not self.asking and not self.working and self.waiting:
                    self.begin(*self.waiting.pop(0))
            elif kind == "list":
                self.fetching.discard(value[0])
                if wants(self.editor.text) == value[0]:  # still being chosen from; else it is asked for again the next time
                    self.lists[value[0]] = value[1]
                    self.suggest()
            elif turn != self.turn:
                continue
            elif kind == "sent":
                self.chat.conversation = value
                self.s.remember(last=value)
            elif kind == "writing":
                self.draft = value
            elif kind == "events":
                shown, verbose = [], self.chat.verbose
                if value["items"]:
                    self.draft = None  # the step is there in full now
                self.who = value.get("who") or ""
                for item in value["items"]:
                    if item.get("kind") == "assistant" and not specialist(item):  # the answer is KOMET's; a specialist's is a report to it
                        self.result["answer"] = both(self.first, item["text"]) if item.get("text") else self.result["answer"]
                    elif item.get("check") is True:
                        self.first = self.result["answer"]
                    elif item.get("kind") in STEPS:
                        self.steps += 1
                    if item.get("kind") in STEPS + ("output", "result"):
                        self.recent.append(item)
                    self.phase = "Checking its work" if item.get("check") is True else PHASES.get(item.get("kind"), self.phase)
                    if step_lines(item, self.look, verbose):
                        shown.append(item)
                if isinstance(value["status"], str):
                    self.result["status"] = value["status"]
                if isinstance(value["context"], dict):
                    self.context = value["context"]
                self.result["next"] = value["next"]
                if shown:
                    def lines(shown=shown, verbose=verbose) -> str:
                        return "\n".join(line for item in shown for line in step_lines(item, self.look, verbose))
                    self.emit(lines(), lines)
            elif kind == "named":
                self.result["files"] = value
            elif kind == "problem":
                self.result["problem"] = value
                self.emit(self.look.bad(explain(value)))
                if value.status == 401:
                    self.code = SIGN_IN
            elif kind == "done":
                self.finish()

    def finish(self) -> None:
        self.working = self.chat.busy = False
        self.draft = None
        failed = "problem" in self.result
        if failed:
            self.chat.after = self.result["next"]
        else:
            self.chat.ended({**self.result, "steps": self.steps, "seconds": round(self.clock() - self.started, 1), "context": self.context})
        if self.waiting and failed:  # what waited is not sent after a turn that went wrong: it goes back into the box
            if not self.editor.text:
                self.editor.put("\n".join(text for text, _ in self.waiting))
            self.waiting = []
            self.emit(self.look.dim("What you typed meanwhile was not sent; it is back in the box."))
        elif self.waiting and not self.asking:
            self.begin(*self.waiting.pop(0))

    def newest(self) -> list[str]:
        """The newest step in full: what was run or written, and what came back. Nothing when it was opened already."""
        at = max((number for number, item in enumerate(self.recent) if item.get("kind") in STEPS), default=None)
        if at is None or self.opened is self.recent[at]:
            return []
        self.opened = self.recent[at]
        return [line for item in self.recent[at:] for line in step_lines(item, self.look, 3)]

    # ---- keys

    def submit(self) -> None:
        text = self.editor.take()
        self.menu, self.seek, self.none = [], False, ""
        if re.match(r"/(resume|projects|show|open) \S", text) and self.editor.sent[-1:] == [text]:
            self.editor.sent.pop()  # a row chosen from a list is not a thing to send again: the list has changed by then
        if self.kept:
            keep_history(*self.kept, self.editor.sent)
        if not text:
            return
        if text.startswith("/") and not text.startswith("//"):
            word, _, rest = text[1:].partition(" ")
            word, rest = word.lower(), rest.strip()
            if word in ("help", "?") and rest.lower() in ("", "keys", "commands", "essentials"):
                self.panel = [{"keys": 1, "commands": 2}.get(rest.lower(), 0), 0]
                return
            if LISTS.get(word) in ("sessions", "projects") and not rest and not self.working:
                self.editor.put("/resume " if LISTS[word] == "sessions" else "/projects ")  # alone, these open their list
                self.shut = None
                self.suggest()
                return
            self.emit(self.look.dim("› " + text))
            if word in ASKS and not (self.working and word in BUSY):
                self.asking += 1  # asked from a thread of its own, so that a slow hub holds no key
                threading.Thread(target=lambda: self.inbox.put((None, "asked", self.chat.command(text))), daemon=True).start()
            elif self.chat.command(text):
                self.code = 0
            return
        if text.startswith("//"):
            text = text[1:]  # a message that begins with a /
        typed, before = text, list(self.chat.attached)
        try:
            text, paths = attachments(typed)
            for path in paths:
                self.chat.attach(path)
        except Problem as exc:
            self.chat.attached = before  # nothing of a message that was not sent stays attached
            self.emit(self.look.bad(explain(exc)))
            self.editor.put(typed)  # as it was typed, to be put right
            return
        files, self.chat.attached = self.chat.attached, []
        if self.working or self.asking:
            self.waiting.append((text, files))
        else:
            self.begin(text, files)

    def drop(self, pasted: str) -> bool:
        """Files dragged into the terminal, or their paths pasted: they go with the next message. False when it is a text."""
        paths = dropped(pasted)
        try:
            names = [self.chat.attach(path) for path in paths]
        except Problem as exc:
            self.emit(self.look.bad(explain(exc)))
            return True
        if names and self.editor.text:  # in the middle of a message: the file is named where it was dropped, as after an @
            self.editor.insert(", ".join(names) + " ")
            self.menu, self.none = [], ""
        if names:
            self.hint("Attached " + ", ".join(names) + " · backspace on an empty box takes it off again", 4.0)
        return bool(names)

    def choose(self, send: bool) -> None:
        _, _, text, ready = self.menu[self.pick]
        self.editor.put(text)
        self.menu, self.pick = [], 0
        if self.seek:  # a message sent before: it is put in the box to be changed, never sent by the same key
            self.seek, send = False, False
        if send and ready:
            self.submit()
        else:
            self.shut = None
            self.suggest()

    def suggest(self) -> None:
        text, self.none = self.editor.text, ""
        if self.seek:
            found = list(dict.fromkeys(entry for entry in reversed(self.editor.sent) if text.lower() in entry.lower()))[:60]
            self.menu, self.pick = [(one_line(entry, 100), "", entry, False) for entry in found], min(self.pick, max(0, len(found) - 1))
            self.none = "" if found else "Nothing you sent before has that." if self.editor.sent else "Nothing was sent from here yet."
            return
        need = wants(text)
        if need is None:
            self.lists = {}  # asked for again the next time: it may have changed by then
        elif need not in self.lists and need not in self.fetching:
            self.fetch(need)
        found = [] if text == self.shut else choices(text, self.editor.cursor, lists={**self.lists, "current": self.chat.conversation})
        if len(found) == 1 and found[0][2] == self.editor.text:
            found = []  # nothing left to finish
        if need in self.lists and not found and text != self.shut and not text.rstrip().endswith(" last"):
            self.none = ("Nothing matches." if self.lists[need] or need == "projects"
                         else "No conversation yet." if need == "sessions" or not self.chat.conversation
                         else "No files in this conversation's folder yet.")
        self.menu, self.pick = found, min(self.pick, max(0, len(found) - 1))

    def fetch(self, need: str) -> None:
        """Asks the hub, from a thread of its own, for the list a command chooses from."""
        self.fetching.add(need)
        hub, conversation = self.s.hub, self.chat.conversation

        def ask() -> None:
            rows = []
            try:
                if need == "sessions":
                    rows = conversations(self.s)
                elif need == "projects":
                    rows = [row for row in hub.call("GET", "/projects").get("projects") or [] if isinstance(row, dict)]
                elif conversation:
                    rows = [row for row in hub.call("GET", f"/conversations/{conversation}/files").get("files") or [] if isinstance(row, dict)]
            except Problem as exc:
                self.inbox.put((None, "say", self.look.bad(explain(exc))))
            self.inbox.put((None, "list", (need, rows)))
        threading.Thread(target=ask, daemon=True).start()

    def help_key(self, kind: str, value: str) -> bool:
        """A key while the help is shown. False when the key closes it and is then taken as it would be without."""
        pages = len(help_pages())
        if kind != "key":
            self.panel = None
            return value == "?"  # the same key closes it; anything else typed is what the person went on to write
        if value in ("tab", "right"):
            self.panel = [(self.panel[0] + 1) % pages, 0]
        elif value in ("shift-tab", "left"):
            self.panel = [(self.panel[0] - 1) % pages, 0]
        elif value in ("up", "down", "page-up", "page-down"):
            self.panel[1] = max(0, self.panel[1] + {"up": -1, "down": 1, "page-up": -8, "page-down": 8}[value])
        elif value in ("esc", "enter", "ctrl-c", "ctrl-d"):
            self.panel = None
        return True

    def key(self, kind: str, value: str) -> None:
        now = self.clock()
        if self.panel is not None and self.help_key(kind, value):
            return
        if kind in ("text", "paste"):
            if kind == "text" and value == "?" and not self.editor.text and not self.seek:
                self.panel = [0, 0]
                return
            if kind == "paste" and not self.seek and self.drop(value):
                return
            self.editor.insert(value)
        elif value == "backspace" and not self.editor.text and self.chat.attached and not self.seek:
            name, _ = self.chat.attached.pop()
            self.hint(f"{name} does not go with your next message any more")
            return
        elif value == "enter":
            if self.seek and self.menu:
                self.choose(send=False)
            elif self.menu and self.menu[self.pick][2].rstrip() != self.editor.text.rstrip() and self.editor.text.startswith("/"):
                self.choose(send=True)
            elif self.editor.text[:self.editor.cursor].endswith("\\"):  # a \ and then Enter: a new line, where no key for one is known
                self.editor.key("backspace")
                self.editor.insert("\n")
            else:
                self.submit()
            return
        elif value == "tab":
            if self.menu:
                self.choose(send=False)
            return
        elif value == "shift-tab":
            if not self.editor.text and not self.seek:  # the conversations, to continue another one
                self.editor.put("/resume ")
                self.shut = None
                self.suggest()
            return
        elif value == "ctrl-r":
            self.seek, self.shut, self.pick = True, None, 0
            self.suggest()
            return
        elif value in ("up", "down") and self.menu:
            self.pick = (self.pick + (-1 if value == "up" else 1)) % len(self.menu)
            return
        elif value == "esc":
            if self.seek:
                self.seek, self.menu, self.none = False, [], ""
            elif self.menu or self.none:
                self.menu, self.none, self.shut = [], "", self.editor.text
            elif self.working:
                self.stop()
            elif self.editor.text:
                self.editor.put("")
            return
        elif value == "ctrl-c":
            if self.working and not self.stopping:
                self.stop()
            elif self.working:  # a second time: leave the turn where it is
                self.turn += 1
                self.working = self.chat.busy = False
                self.wake.set()
                self.emit(self.look.dim("Left it. The conversation may still be stopping."))
            elif self.editor.text or self.seek:
                self.editor.put("")
                self.seek = False
            elif now < self.leave_at:
                self.code = 0
            else:
                self.leave_at = now + 2.0
                self.hint("ctrl-c again to leave", 2.0)
            return
        elif value == "ctrl-d":
            if not self.editor.text:
                self.code = 0
            else:
                self.editor.key("delete")
        elif value == "ctrl-l":
            self.wipe()
            return
        elif value == "ctrl-o":
            if self.chat.verbose >= 2:
                self.chat.verbose = 1
                self.hint("Back to one line a step")
            else:
                self.chat.verbose = 2  # the steps that follow are shown with the end of their output
                opened = self.newest()
                if opened:
                    self.emit("\n".join(opened))
                self.hint("The newest step, opened; the next ones show their output" if opened else "The next steps show their output")
            return
        elif not self.editor.key(value):
            return
        self.shut = None if self.editor.text != self.shut else self.shut
        self.suggest()

    # ---- the whole

    def welcome(self, me: dict) -> None:
        look = self.look
        try:
            system = self.s.hub.call("GET", "/system", timeout=5)
        except Problem:
            system = {}
        models = [m for m in system.get("models") or [] if isinstance(m, dict)]
        context = next((m["context"] for m in models if isinstance(m.get("context"), int)), None)
        self.info = str(me.get("model") or "local model")
        if context and not self.info.lower().endswith(f"-{context // 1024}k"):  # the alias often says the size already
            self.info += f" · {context // 1024}K"
        online = "" if not isinstance(system.get("internet"), bool) else " · internet on" if system["internet"] else " · offline"
        about = ["Your assistant, on this computer", self.info + online]
        if look.color:
            logo = ["".join(f"\x1b[38;5;{SHADES[n * len(SHADES) // len(row)]}m{ch}" for n, ch in enumerate(row)) + "\x1b[0m" for row in LOGO]
        else:
            logo = list(LOGO)
        self.write("\x1b]0;KOMET\x07")

        def head() -> str:
            wide = max(24, self.source.size()[0] - 1)
            rows = [cut("  " + row + "   " + (look.bold(text) if text is about[0] else look.dim(text)), wide)
                    for row, text in zip(logo, about, strict=True)]
            tips = "  ? for shortcuts · / for commands · @ to attach a file · esc stops KOMET · ctrl-d leaves"
            return "\n".join(rows + ["", look.dim(cut(tips, wide))])
        self.emit("")
        self.emit(head(), head)
        if system and not (system.get("engine") and system.get("ollama")):
            self.emit(look.bad("  KOMET is not ready: ") + look.dim("/status says what is missing."))

    def run(self, me: dict) -> int:
        self.look.sink = self.emit
        self.kept = self.s.history(me.get("name"))
        if self.kept:
            self.editor.sent = load_history(*self.kept)
        try:
            with self.source:
                self.welcome(me)
                pick = getattr(self.s.args, "resume", None) == "" and not self.s.args.prompt
                try:
                    self.chat.open(pick)
                except Problem as exc:
                    self.emit(self.look.bad(explain(exc)))
                if pick:  # --resume with nothing after it: choose from the list (with a prompt to send it is the last one, as it was)
                    self.editor.put("/resume ")
                    self.suggest()
                if self.s.args.prompt:
                    files, self.chat.attached = self.chat.attached, []
                    self.begin(self.s.args.prompt, files)
                self.draw()
                while self.code is None:
                    for kind, value in self.source.keys(0.06 if self.working or self.asking or self.fetching else 0.25):
                        self.key(kind, value)
                        if self.code is not None:
                            break
                    self.pump()
                    self.draw()
                self.turn += 1  # the second thread stops reading
                self.wake.set()
                self.write(self._erase())
        finally:
            self.look.sink = None
        if self.chat.conversation and self.code == 0:
            self.look.write(self.look.dim("komet --resume last continues this conversation."))
        return self.code


def command_doctor(s: Session) -> int:
    look, bad = s.look, 0

    def line(ok, text):
        look.write(f"{look.good('✓') if ok else look.bad('✗')} {text}")
        return 0 if ok else 1
    line(True, f"komet {VERSION}, Python {sys.version.split()[0]}; hub {s.hub.address}")
    mode = None
    try:
        mode = s.path.stat().st_mode & 0o777
    except OSError:
        pass
    if mode is not None and os.name != "nt":
        bad += line(mode & 0o077 == 0, f"The session file is readable by this user only ({oct(mode)[2:]}).")
    try:
        mode = history_path(s.path).stat().st_mode & 0o777
        if os.name != "nt":
            bad += line(mode & 0o077 == 0, f"The messages kept for the up arrow are readable by this user only ({oct(mode)[2:]}).")
    except OSError:
        pass  # nothing was sent from the live terminal yet, or it is not kept (KOMET_HISTORY=0)
    try:
        me = s.hub.call("GET", "/me")
        line(True, f"Signed in as {me.get('name')} ({me.get('role')}); model {me.get('model')}.")
        state = s.hub.call("GET", "/system")
        for text in system_lines(state, look):
            look.write(text)
        bad += 0 if state.get("engine") and state.get("ollama") else 1
    except Problem as exc:
        bad += line(False, str(exc))
    return 1 if bad else 0


COMMANDS = {"login": command_login, "logout": command_logout, "account": command_account, "status": command_status,
            "session": command_session, "sessions": command_session, "exec": command_exec, "doctor": command_doctor, "files": command_files,
            "memory": command_memory, "projects": command_project, "project": command_project,
            "task": command_task}
# `komet --help` lists the commands under these headings, in this order. A command that is not named here is listed
# last under "More", so that one added elsewhere is never left out of the help.
LAYOUT = (("Work", ("exec", "session", "files", "projects", "task", "memory")),
          ("Account", ("login", "logout", "account")),
          ("This computer", ("status", "doctor")))
OWN = ("--hub", "--json", "--verbose", "--help", "--version")  # the options that mean the same after every command
ENDS = ("0 done", "1 it failed", "2 the command cannot be done as typed", "3 sign in first (komet login)", "7 the hub is not answering",
        "124 the time given to exec ran out", "130 interrupted")


class Help(argparse.HelpFormatter):
    """The help's own manner: `Usage:` with a capital, and room for the longer options."""

    def __init__(self, prog):
        super().__init__(prog, max_help_position=34, width=min(110, max(60, shutil.get_terminal_size((100, 24)).columns - 1)))

    def add_usage(self, usage, actions, groups, prefix=None):
        super().add_usage(usage, actions, groups, "Usage: " if prefix is None else prefix)

    def _format_action_invocation(self, action):
        """`-o, --output PATH`: the value named once, whichever Python this is."""
        if not action.option_strings or action.nargs == 0:
            return super()._format_action_invocation(action)
        return ", ".join(action.option_strings) + " " + self._format_args(action, self._get_default_metavar_for_optional(action))


class Parser(argparse.ArgumentParser):
    """A command's help under the headings Arguments and Options, whichever Python names them otherwise."""

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("formatter_class", Help)
        super().__init__(*args, **kwargs)
        self._positionals.title, self._optionals.title = "Arguments", "Options"

    def error(self, message):
        """A command line that cannot be read: one line that says what is wrong, and where the help is. Not the
        whole list of options, which is what `--help` is for."""
        wrong = re.match(r"argument COMMAND: invalid choice: '(.*?)' \(choose from (.*)\)$", message, re.DOTALL)
        if wrong:
            near = difflib.get_close_matches(wrong.group(1), re.findall(r"[a-z]+", wrong.group(2)), 1)
            hint = f"Did you mean {near[0]}?" if near else 'To ask KOMET something: komet exec "..."'
            message = f"{clean(wrong.group(1))!r} is not a command. {hint}"
        self.exit(MISTAKE, f"komet: {message}\nSee: {self.prog} --help\n")


class Top(Parser):
    """`komet --help`: the commands by what they are for, then the options of a conversation, then the ones every command takes."""

    def format_help(self) -> str:
        wide = Help(self.prog)._width
        said, others = self.said, self.also
        listed = [name for _, names in LAYOUT for name in names]
        groups = [(title, [name for name in names if name in said]) for title, names in LAYOUT]
        groups.append(("More", [name for name in said if name not in listed]))
        room = max(len(name) for name in said) + 2

        def rows(pairs: list[tuple[str, str]], left: int) -> list[str]:
            out = []
            for name, what in pairs:
                lines = textwrap.wrap(what, max(20, wide - left - 4)) or [""]
                out.append(f"  {name:<{left}}  {lines[0]}".rstrip())
                out += [" " * (left + 4) + line for line in lines[1:]]
            return out
        out = [self.description, "", "Usage: komet [OPTIONS] [COMMAND]", "", *textwrap.wrap(self.epilog, wide)]
        for title, names in groups:
            if names:
                out += ["", title + ":"]
                out += rows([(name, said[name] + (f"  [also: {', '.join(others[name])}]" if others[name] else "")) for name in names], room)
        options = [action for action in self._actions if action.option_strings]
        formatter = Help(self.prog)
        mine = [(formatter._format_action_invocation(action), action.help or "") for action in options if not set(action.option_strings) & set(OWN)]
        every = [(formatter._format_action_invocation(action), action.help or "") for action in options if set(action.option_strings) & set(OWN)]
        left = max(len(name) for name, _ in mine + every)
        out += ["", "Conversation options:", *rows(mine, left), "", "Global options:", *rows(every, left)]
        out += ["", *textwrap.wrap("Exit status: " + " · ".join(ENDS) + ".", wide),
                "Run `komet <command> --help` for a command's own arguments and options."]
        return "\n".join(out) + "\n"


def _common(default) -> argparse.ArgumentParser:
    """The options every command takes. In a subcommand they are left out when not given, so that
    `komet --json status` and `komet status --json` mean the same."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--hub", default=default(None), metavar="ADDRESS",
                        help="The hub's address (default: the one signed in to, or http://localhost:3090)")
    common.add_argument("--json", action="store_true", default=default(False),
                        help="Print JSON on standard output; a failure is then one object with `error` and `code`")
    common.add_argument("--verbose", type=int, nargs="?", const=2, default=default(None), metavar="LEVEL",
                        help="How much of KOMET's work is shown, 0 (answers only) to 4 (everything)")
    return common


def parser() -> argparse.ArgumentParser:
    common = _common(lambda value: argparse.SUPPRESS)
    top = Top(prog="komet", parents=[_common(lambda value: value)], add_help=False,
              description="KOMET in a terminal: your local assistant and its workspace.",
              epilog="With no command, komet opens a conversation. In it, ? shows the keys and / lists the commands.")
    top.add_argument("-h", "--help", action="help", help="Show this help, or a command's own after its name")
    top.add_argument("-V", "--version", action="version", version=f"komet {VERSION}", help="Show komet's version")
    top.add_argument("-p", "--prompt", help="Start the conversation with this prompt")
    top.add_argument("--resume", nargs="?", const="", metavar="SESSION",
                     help="Continue a conversation: a number, an id or `last`; with nothing after it, choose it from the list")
    top.add_argument("--project", metavar="PROJECT", help="Start new conversations in this project: its name or a number of `komet projects`")
    top.add_argument("--attach", action="append", metavar="FILE", help="Give KOMET this file with the first message (may be repeated)")
    top.add_argument("--plain", action="store_true", help="A plain prompt, one line at a time, instead of the live message box")
    sub = top.add_subparsers(dest="command", metavar="COMMAND", parser_class=Parser)
    top.said, top.also = {}, {}  # each command's line for `komet --help`, and its other names

    def command(name: str, what: str, *, also=(), more: str | None = None) -> argparse.ArgumentParser:
        """A subcommand: one line for `komet --help`, and the same line, or a longer one, at the top of its own help."""
        top.said[name], top.also[name] = what, list(also)
        return sub.add_parser(name, aliases=list(also), parents=[common], help=what, description=(more or what) + ".")
    login = command("login", "Sign in to KOMET", more="Sign in to KOMET. The password is typed, or read from standard input when it is piped in")
    login.add_argument("--name", help="The account")
    command("logout", "Sign out")
    command("account", "Show who is signed in")
    command("status", "Show the model, the agent engine and this computer")
    command("doctor", "Check this setup")
    run = command("exec", "Run one prompt and print the answer",
                  more="Run one prompt without the message box and print the answer on standard output. What KOMET does meanwhile goes to "
                       "standard error with --verbose")
    run.add_argument("prompt", nargs="?", help="The prompt, or - to read it from standard input")
    run.add_argument("--resume", nargs="?", const="last", default=argparse.SUPPRESS, metavar="SESSION",
                     help="Add to a conversation instead of starting one")
    run.add_argument("--project", default=argparse.SUPPRESS, metavar="PROJECT", help="Start the conversation in this project")
    run.add_argument("--timeout", type=float, default=None, metavar="SECONDS", help="Ask KOMET to stop after this long (exit status 124)")
    run.add_argument("--attach", "--file", dest="file", action="append", metavar="FILE",
                     help="Give KOMET this file with the prompt (may be repeated; --file is the older name)")
    files = command("files", "List a conversation's files, open, get or show one, or put files in",
                    more="The files of a conversation's folder. list (the default); open PATH saves a file under KOMET's Outputs folder on this "
                         "computer and starts the program for it; get PATH saves it here; show PATH prints it; put FILE... gives KOMET files of "
                         "this computer; copies lists the copies KOMET kept, restore N puts one back; "
                         "flush deletes the files of all your conversations outside projects, after asking")
    files.add_argument("action", nargs="?", choices=["list", "open", "get", "show", "put", "copies", "restore", "flush"], default="list",
                       metavar="ACTION",
                       help="list, open, get, show, put, copies, restore or flush (default: list)")
    files.add_argument("paths", nargs="*", metavar="PATH",
                       help="open, get, show: the file's path in the list; put: files on this computer; restore: a number of `copies` (default 1)")
    files.add_argument("--session", metavar="SESSION", help="A number of the list, an id or `last` (default: the last one)")
    files.add_argument("-o", "--output", metavar="WHERE", help="get: where to save it (- for standard output)")
    files.add_argument("--force", action="store_true", help="get: replace a file that is already there")
    files.add_argument("--yes", action="store_true", help="flush: delete without the question")
    project = command("projects", "List, make, describe or delete projects", also=("project",),
                      more="Projects: conversations that share a folder and a description. list (the default); new NAME [--start KIND | --like "
                           "PROJECT]; show PROJECT; about PROJECT --about TEXT; rules PROJECT [add TEXT | on N | off N | remove N]; "
                           "brain PROJECT (what KOMET keeps about it); archive, "
                           "unarchive or delete PROJECT")
    project.add_argument("action", nargs="?", default="list", metavar="ACTION",
                         choices=["list", "new", "show", "about", "rules", "brain", "archive", "unarchive", "delete"],
                         help="list, new, show, about, rules, brain, archive, unarchive or delete (default: list)")
    project.add_argument("words", nargs="*", metavar="NAME", help="new: the name; the others: the name or a number of the list")
    project.add_argument("--about", metavar="TEXT", help="What the project is about; KOMET is told this in its conversations")
    project.add_argument("--start", metavar="KIND", choices=["coursework", "software", "research", "trip"],
                         help="new: begin with settings for coursework, software, research or trip")
    project.add_argument("--like", metavar="PROJECT", help="new: begin with the settings of another project (not its files)")
    task = command("task", "List, add, pause, run or delete what KOMET does at set times",
                   more="Tasks: what KOMET does later or at regular times. list (the default); add WHEN WHAT, as in add \"every weekday at 7:30\" "
                        "\"What is new in the folder?\"; pause N, resume N; run N runs it now; delete N; auto on or off (whether KOMET runs your "
                        "tasks by itself)")
    task.add_argument("action", nargs="?", choices=["list", "add", "pause", "resume", "run", "delete", "auto"], default="list", metavar="ACTION",
                      help="list, add, pause, resume, run, delete or auto (default: list)")
    task.add_argument("words", nargs="*", metavar="WORDS",
                      help="add: when, then what, each in quotes; pause, resume, run, delete: a number of the list; auto: on or off")
    task.add_argument("--project", default=argparse.SUPPRESS, metavar="PROJECT", help="add: run it in a new conversation of this project each time")
    task.add_argument("--session", metavar="SESSION", help="add: run it in this one conversation each time")
    memory = command("memory", "Show or change the notes KOMET keeps about you",
                     more="The notes KOMET keeps about you between conversations. list (the default); add SENTENCE; forget N or all; on, off; "
                          "auto on or off (whether KOMET adds notes itself)")
    memory.add_argument("action", nargs="?", choices=["list", "add", "forget", "on", "off", "auto"], default="list", metavar="ACTION",
                        help="list, add, forget, on, off or auto (default: list)")
    memory.add_argument("words", nargs="*", metavar="WORDS",
                        help="add: the sentence; forget: a number of the list, or all; auto: on or off")
    session = command("session", "List, find, show, fork, move, export or delete conversations", also=("sessions",),
                      more="Your conversations. list (the default); find WORDS, in their names and in what was said; show SESSION; "
                           "fork SESSION copies it, to go on in the copy; move SESSION PROJECT puts it into a project (none: out of it); "
                           "export SESSION writes it as Markdown to standard output, or to "
                           "a file with -o; delete SESSION")
    session.add_argument("action", nargs="?", choices=["list", "find", "show", "fork", "move", "export", "delete"], default="list", metavar="ACTION",
                         help="list, find, show, fork, move, export or delete (default: list)")
    session.add_argument("id", nargs="?", metavar="SESSION", help="A number of the list, an id or its start, or `last` (the default)")
    session.add_argument("words", nargs="*", metavar="WORDS", help="find: the words to look for; move: the project, or none")
    session.add_argument("-o", "--output", metavar="PATH", help="export: the file to write (never over one that is there); a folder takes "
                                                              "komet-<id>.md")
    return top


def main(argv=None, *, stdin=None, stdout=None, stderr=None, transport=http_transport, env=None) -> int:
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    args = parser().parse_args(argv)
    if args.verbose is None:
        args.verbose = 0 if args.command == "exec" else 1
    args.verbose = max(0, min(4, args.verbose))
    try:
        session = Session(args, stdin=stdin, stdout=stdout, stderr=stderr, transport=transport, env=os.environ if env is None else env)
        return (COMMANDS.get(args.command) or command_chat)(session)
    except Problem as exc:
        if args.json:  # a script reads one object from standard output, whether it went well or not
            stdout.write(json.dumps({"error": explain(exc), "code": ENDINGS.get(exc.code, "failed"), **({"uncertain": True} if exc.uncertain else {})})
                         + "\n")
        else:
            stderr.write("komet: " + explain(exc) + "\n")
        return exc.code
    except KeyboardInterrupt:
        stderr.write("\n")
        return INTERRUPTED
    except BrokenPipeError:
        return 0


def name_process() -> None:
    """A terminal shows the running program's name in its title: KOMET, not python3."""
    try:
        Path("/proc/self/comm").write_text("KOMET", encoding="ascii")
    except OSError:  # only a title: komet works without it
        pass


def run() -> None:
    name_process()
    try:
        code = main()
        sys.stdout.flush()
    except BrokenPipeError:  # the reader went away (komet ... | head)
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 0
    sys.exit(code)


if __name__ == "__main__":
    run()
