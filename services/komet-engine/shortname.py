#!/usr/bin/env python3
"""The file editor with a file's short name: does the step the engine's editor would refuse.

The engine's editor takes full paths only, and the name of a conversation's folder is long. Told the full path the model
often copies it; on 2026-12-29 it sent the bare name fifteen times in a row, each time with the whole essay, and nothing was
ever written. The engine asks the guard (guard.py, beside this file) before each step and lets it only allow or refuse. So
for a plain name in the conversation's own folder the guard has the step done here, and the refusal says that it is done.

The rules are the editor's and anew.py's: nothing outside the folder, nothing through a link, a file that this conversation
did not make is not replaced, and an edit names text that is there once. anew.py knows these steps again by DONE.
"""
from __future__ import annotations

import contextlib
import os
import stat
import tempfile

import anew

DONE = anew.DONE
SHOWN = 20_000  # characters of a file the model is shown at once
AGAIN = " Do not send this step again: go on with the next one."


def step(given: dict, own: str, session) -> str | None:
    """What the model is told, beginning with DONE when the step was carried out; None: not for here."""
    path, command = os.path.normpath(os.path.join(own, given["path"])), given.get("command")
    if not path.startswith(own + "/") or os.path.realpath(path) != path:
        return None
    name = path[len(own) + 1:]
    if command == "create":
        return create(given.get("file_text"), path, name, own, session)
    data = anew.held(path)
    if command not in ("view", "str_replace", "insert") or data is None:
        return None
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return None
    if command == "view":
        return view(text, name, given.get("view_range"))
    if anew.needed(path, session, own):
        return anew.FIRST.format(path=path)
    new = given.get("new_str")
    if not isinstance(new, str):
        return None
    lines = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    after = anew.edited(text, given)
    if after is None:
        if command == "insert":
            return f"Nothing was changed: `insert_line` is a line of {name}, from 0 to {len(text.splitlines())}."
        count = text.count(given.get("old_str") or "") if given.get("old_str") else 0
        return (f"Nothing was changed: that `old_str` is in {name} {count} times. Give more of the lines around it, so that it is there once."
                if count > 1 else f"Nothing was changed: that `old_str` is not in {name}. Look at the file with `view` and copy the text exactly.")
    write(path, after.replace("\n", lines))
    return f"{DONE} {name} was changed.{AGAIN}"


def create(text, path: str, name: str, own: str, session) -> str | None:
    if not isinstance(text, str):
        return None
    if os.path.lexists(path):
        reason = anew.not_ours(path, own, session)
        if reason:
            return reason
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write(path, text)
    count = len(text.splitlines())
    return f"{DONE} {name} is written, {count} {'line' if count == 1 else 'lines'}. It is in the current folder.{AGAIN}"


def view(text: str, name: str, span) -> str:
    lines, first, last = text.splitlines(), 1, None
    if isinstance(span, list) and len(span) == 2 and all(type(one) is int for one in span) and span[0] >= 1:
        first, last = span[0], None if span[1] == -1 else span[1]
    shown = "\n".join(f"{number:6}\t{line}" for number, line in enumerate(lines[first - 1:last], first))
    cut = "\n[There is more: ask for the lines you need with `view_range`.]" if len(shown) > SHOWN else ""
    return f"{DONE} This is {name}, {len(lines)} lines:\n{shown[:SHOWN]}{cut}"


def write(path: str, text: str) -> None:
    """The whole file or none of it; a script that could be run stays one."""
    mode = 0o644
    with contextlib.suppress(FileNotFoundError):
        mode = stat.S_IMODE(os.lstat(path).st_mode)
    handle, part = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".komet-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text)
        os.chmod(part, mode)
        os.replace(part, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(part)
        raise
