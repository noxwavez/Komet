#!/usr/bin/env python3
"""A file KOMET wrote may be written anew: lets the file editor's `create` replace what this conversation made itself.

The engine's `create` refuses a file that is there, and the whole text the model wrote for it is thrown away. That is right
for a file of the person's and costly for the model's own draft (seen: up to four minutes of writing lost at a time). The
guard (guard.py, beside this file) asks here before such a step. When the file is this conversation's own, it is set
aside and the engine's own `create` runs as for a new file; else it is refused with what to do instead.

Whose a file is, is read from the engine's record of the conversation, which has the whole text of every create and edit that
was carried out: it was created here, each later edit went on from what the one before left, and what lies there now is
that text, byte for byte. So it holds for conversations begun before this program, after a restart, in a fork and after
a move, and any change by somebody else (the person, a specialist, another conversation in the project's folder, a command)
means no. What is replaced is therefore always still in the conversation's record.

Between the guard and the engine's `create` the file is away for a moment. It lies in ASIDE, where the agent does not reach,
with a note beside it. If the `create` does not come, it is put back: by a process that waits for it, by the next step of the
agent, or, when the engine was stopped just then, by the next step of any conversation or look at the files (komet/hub/engine.py).
"""
from __future__ import annotations

import contextlib
import difflib
import hashlib
import json
import os
import re
import stat
import sys
import time
import uuid
import zipfile

RECORDS = "/workspace/conversations"  # the engine's records, one folder a conversation
ASIDE = "/workspace/.komet-aside"     # on the disk the folders are on, so that a file is moved whole or not at all
WAIT = 30.0        # seconds the engine has to carry out the `create`: it is the next thing it does
LARGEST = 10 * 1024 * 1024  # what the engine's editor works on
SHOWN = 20_001     # characters of the old text for the page's "was" (komet/hub/view.py cuts them to its size)
LATEST = 60        # events looked through for steps that still wait: one answer's steps are the newest events
IDENT = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
WRITES = ("create", "str_replace", "insert", "undo_edit")
ANSWERS = ("ObservationEvent", "UserRejectObservation", "AgentErrorEvent")

DONE = "KOMET did this step itself, so it is done."  # how the steps of shortname.py begin; komet/hub/view.py knows them by it too
NOT_OURS = ("There is a file at {path} that this conversation did not make, so it was not replaced. Read it with `view` and change "
            "it with `str_replace`, or save yours under another name.")
CHANGED = ("The file at {path} was changed since you wrote it, by the person, a command or another conversation, so it was not "
           "replaced. Read it with `view` and change it with `str_replace`, or save yours under another name.")
FIRST = ("The file at {path} is still needed by a step you asked for before this one, so it was not replaced. Wait for that step, "
         "then send this one again by itself.")


def events(record: str) -> list[str]:
    """The names of a conversation's events, oldest first (event-<number>-<id>.json; the number may outgrow five digits)."""
    names = [name for name in os.listdir(record + "/events") if re.fullmatch(r"event-\d+-[0-9a-fA-F-]+\.json", name)]
    return sorted(names, key=lambda name: int(name.split("-")[1]))


def read(record: str, name: str, about: bytes = b"") -> dict:
    """One event, or {} when it does not hold `about` (most do not, and reading them all as JSON would take long)."""
    with open(f"{record}/events/{name}", "rb") as file:
        data = file.read()
    found = json.loads(data) if about in data else {}
    return found if isinstance(found, dict) else {}


def nearest(text: str, old: str) -> tuple[float, str]:
    """(how like it is, from 0 to 1; the sentence, paragraph or section of a text that is most like `old`). The model quotes a
    paragraph as it once wrote it, and may have changed it since."""
    old, best = old.strip(), (0.0, "")
    parts = re.findall(r"[^\n]+(?:\n(?!\s*\n)[^\n]+)*", text) + re.findall(r"^#+ .*\n(?:(?!#).*\n?)+", text, re.M)
    for one in dict.fromkeys([*parts, *(part for line in text.split("\n") for part in re.split(r"(?<=[.!?]) +", line))]):
        one = one.strip("\n")
        if 0.5 * len(old) < len(one) < 2 * len(old):
            alike = difflib.SequenceMatcher(None, one, old, autojunk=False)
            if alike.quick_ratio() > best[0]:
                best = max(best, (alike.ratio(), one))
    return best


def edited(text: str, given: dict) -> str | None:
    """`text` after a `str_replace` or an `insert`, or None when the edit does not fit it (shortname.py)."""
    new = given.get("new_str")
    if given.get("command") == "str_replace":
        old = given.get("old_str") or given.get("file_text")  # where the model puts it at times (guard.py)
        if not old or text.count(old) == 1:
            return text.replace(old, new) if old else None
        if text.count(old) > 1:
            # Seen on the laptop: nine times in a row a sentence of an essay that was there twice. In a text both are changed, and
            # of a passage that is to go the last one goes; in a program it stays for the model to say which.
            if not str(given.get("path")).endswith(".md") or len(old.strip()) < 20:
                return None
            at = text.rindex(old)
            return text.replace(old, new) if new.strip() else text[:at] + new + text[at + len(old):]
        # Seen on the laptop: a whole essay sent twice more because of one empty line. Empty lines may differ, nothing else.
        parts = [re.escape(part) for part in re.split(r"\n(?:[ \t]*\n)*", old.strip("\n"))]
        found = list(re.finditer(r"\n(?:[ \t]*\n)*".join(parts), text)) if len(old.strip()) >= 20 and len(parts) > 1 else []
        if len(found) == 1:
            return text[:found[0].start()] + new.strip("\n") + text[found[0].end():]
        near, one = nearest(text, old) if str(given.get("path")).endswith(".md") and len(old) >= 60 else (0, "")
        return text.replace(one, new.strip("\n")) if near >= 0.85 and text.count(one) == 1 else None
    lines, at = text.splitlines(keepends=True), given.get("insert_line")
    if type(at) is not int or not 0 <= at <= len(lines):
        return None
    if at and not lines[at - 1].endswith("\n"):
        lines[at - 1] += "\n"
    return "".join(lines[:at]) + new + ("" if new.endswith("\n") else "\n") + "".join(lines[at:])


def left_by_us(record: str, names: list[str], path: str, own: str) -> tuple[bool, str | None]:
    """(did this conversation ever create `path`, the text it left there as far as an unbroken line of its steps says)."""
    made, text, short = False, None, {}
    for name in names:
        event = read(record, name, b'"file_editor"')
        action = event.get("action")
        if event.get("kind") == "ActionEvent" and isinstance(action, dict) and (not str(action.get("path") or "/").startswith("/")
                                                                                or action.get("file_text") and action.get("new_str") is not None):
            short[event.get("tool_call_id")] = action
        done = short.pop(event.get("tool_call_id"), None) if event.get("kind") == "UserRejectObservation" else None
        if done and str(event.get("rejection_reason")).startswith(DONE) and os.path.normpath(os.path.join(own, done["path"])) == path:
            if done.get("command") == "create":
                made, text = True, done.get("file_text")
            elif done.get("command") in WRITES and text is not None:
                text = edited(text.replace("\r\n", "\n"), done)
        seen = event.get("observation")
        if event.get("kind") != "ObservationEvent" or not isinstance(seen, dict) or seen.get("is_error") is True:
            continue
        if seen.get("command") not in WRITES or not isinstance(seen.get("path"), str) or os.path.normpath(seen["path"]) != path:
            continue
        new = seen.get("new_content")
        if seen["command"] == "create":
            made, text = True, new
        else:  # an edit of something else than what was left here goes on from somebody else's text
            text = new if text is not None and seen.get("old_content") == text else None
        text = text if isinstance(text, str) else None
    return made, text


def waiting(record: str, names: list[str]) -> list[dict]:
    """The steps of the model's newest answer that have not come back. The engine asks about all of an answer's steps
    before it carries out the first."""
    asked = {}
    for name in names[-LATEST:]:
        event = read(record, name)
        if event.get("kind") == "ActionEvent":
            asked[event.get("tool_call_id")] = event
        elif event.get("kind") in ANSWERS:
            asked.pop(event.get("tool_call_id"), None)
    return list(asked.values())


def held(path: str) -> bytes | None:
    """What a plain file holds, or None: a link, a folder or a pipe is not read, nor what the editor could not have written."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    with os.fdopen(handle, "rb") as file:
        known = os.fstat(handle)
        return file.read() if stat.S_ISREG(known.st_mode) and known.st_size <= LARGEST else None


def same(data: bytes | None, text: str | None) -> bool:
    if data is None or text is None:
        return False
    try:
        return data in (text.encode(), text.replace("\n", "\r\n").encode())  # the editor keeps a file's own line ends
    except UnicodeEncodeError:
        return False


def beside_ours(path: str) -> bool:
    """Whether this is the text make-document (beside this file) left beside a Word file it made of it, unchanged since."""
    if not path.endswith(".md"):
        return False
    with contextlib.suppress(OSError, KeyError, zipfile.BadZipFile), zipfile.ZipFile(path[:-3] + ".docx") as made:
        return b"komet:" + hashlib.sha256(held(path) or b"").hexdigest().encode() in made.read("docProps/core.xml")
    return False


def whose(path: str, own: str, record: str, names: list[str]) -> tuple[str | None, str | None]:
    """(why the file at `path` may not be replaced, None when it may; the text this conversation left there)."""
    made, was = left_by_us(record, names, path, own)
    if not made and beside_ours(path):
        made, was = True, (held(path) or b"").decode("utf-8", "replace")
    if not made:
        return NOT_OURS.format(path=path), None
    if not same(held(path), was):
        return CHANGED.format(path=path), None
    return (FIRST.format(path=path), None) if awaited(path, own, record, names) else (None, was)


def awaited(path: str, own: str, record: str, names: list[str]) -> bool:
    """Whether a step of the model's newest answer that comes before this one may still need the file."""
    for step in waiting(record, names):
        action = step.get("action")
        where = action.get("path") if step.get("tool_name") == "file_editor" and isinstance(action, dict) else None
        if not isinstance(where, str) or os.path.normpath(os.path.join(own, where)) == path:
            return True
    return False


def needed(path: str, session, own: str) -> bool:
    if not isinstance(session, str) or not IDENT.fullmatch(session):
        return True
    record = f"{RECORDS}/{session.replace('-', '')}"
    return awaited(path, own, record, events(record))


def not_ours(path: str, own: str, session) -> str | None:
    """For shortname.py: why a file that is there is not written anew, or None."""
    if not isinstance(session, str) or not IDENT.fullmatch(session) or held(path) is None:
        return NOT_OURS.format(path=path)
    record = f"{RECORDS}/{session.replace('-', '')}"
    return whose(path, own, record, events(record))[0]


def ask(given: dict, own: str, session) -> tuple[str | None, dict | None]:
    """(why a `create` is refused, what the page is told about one that replaces). Both None: the engine decides alone, as for a
    new file, for a place outside this conversation's folder, and for whatever is not a plain file."""
    path, text = given.get("path"), given.get("file_text")
    if not isinstance(path, str) or not isinstance(text, str) or not path.startswith("/") or not os.path.lexists(path):
        return None, None
    path = os.path.normpath(path)
    if not path.startswith(own + "/") or os.path.isdir(path):
        return None, None
    if os.path.realpath(path) != path:  # a link, or a way through one: where it leads is not looked at
        return NOT_OURS.format(path=path), None
    if not isinstance(session, str) or not IDENT.fullmatch(session):
        return None, None
    record = f"{RECORDS}/{session.replace('-', '')}"
    names = events(record)
    reason, was = whose(path, own, record, names)
    if reason:
        return reason, None
    if not set_aside(path, was, text, session, len(names)):
        return CHANGED.format(path=path), None
    shown = json.dumps({"komet": "replaces", "was": was[:SHOWN]}, ensure_ascii=False)
    return None, json.loads(shown) if len(shown) < 48_000 else None  # the engine keeps 50,000 characters of what is said here


def set_aside(path: str, was: str, text: str, session: str, count: int) -> bool:
    os.makedirs(ASIDE, mode=0o700, exist_ok=True)
    note = f"{ASIDE}/{uuid.uuid4().hex}.json"
    kept = note[:-5] + ".file"
    about = {"path": path, "conversation": session, "events": count, "at": time.time(), "text": text, "mode": stat.S_IMODE(os.lstat(path).st_mode)}
    with open(note + ".part", "w", encoding="utf-8", errors="surrogatepass") as file:
        json.dump(about, file)
    os.rename(note + ".part", note)  # first the note, then the file: one without the other is never a lost file
    try:
        os.rename(path, kept)
    except OSError:
        over(note)
        raise
    if not same(held(kept), was):  # written to between the look and the move
        put_back(note, path)
        return False
    return True


def over(note: str) -> None:
    for each in (note[:-5] + ".file", note):
        with contextlib.suppress(FileNotFoundError):
            os.unlink(each)
    with contextlib.suppress(OSError):  # not empty, or gone
        os.rmdir(ASIDE)


def put_back(note: str, path: str) -> None:
    """The old file under its name again, as it was; never over one that is there now, and through no link."""
    folder = os.path.dirname(path)
    if os.path.isdir(folder) and os.path.realpath(folder) == folder:
        with contextlib.suppress(FileExistsError, FileNotFoundError):
            os.link(note[:-5] + ".file", path, follow_symlinks=False)
    over(note)


def came(about: dict) -> bool:
    """Whether the engine is through with the `create` a file was set aside for, whatever it came to."""
    record = f"{RECORDS}/{about['conversation'].replace('-', '')}"
    names = events(record)[about["events"]:]
    asked = [event for event in (read(record, name, b'"file_editor"') for name in names) if event.get("kind") == "ActionEvent"
             and isinstance(event.get("action"), dict) and event["action"].get("command") == "create"
             and os.path.normpath(str(event["action"].get("path"))) == about["path"]]
    return bool(asked) and asked[0] not in waiting(record, names)


def settle(session=None) -> None:
    """Every file set aside whose `create` is over: gone when the new one is there, else back in its place."""
    try:
        notes = [f"{ASIDE}/{name}" for name in os.listdir(ASIDE) if name.endswith(".json")]
    except OSError:
        return
    for note in notes:
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError):  # one that another process is through with
            with open(note, encoding="utf-8", errors="surrogatepass") as file:
                about = json.load(file)
            path = about["path"]
            if not os.path.lexists(note[:-5] + ".file"):  # its file is on the way here just now, or never came
                if time.time() - about["at"] > WAIT:
                    over(note)
            elif os.path.lexists(path):
                if held(path) == about["text"].encode(errors="surrogatepass"):
                    os.chmod(path, about["mode"])  # the engine makes a new file with a new file's rights: a script stays one that can be run
                over(note)
            elif time.time() - about["at"] > WAIT or (about["conversation"] == session and came(about)):
                put_back(note, path)


def watch(session) -> None:
    """Leaves a process behind that settles what was just set aside, so that a `create` that never comes costs no file."""
    if os.fork():
        return
    try:
        os.setsid()
        nothing = os.open(os.devnull, os.O_RDWR)
        for number in (0, 1, 2):  # the engine waits for whoever holds these
            os.dup2(nothing, number)
        until = time.time() + WAIT + 5
        while time.time() < until and os.path.isdir(ASIDE):
            time.sleep(0.2)
            settle(session)
    finally:
        os._exit(0)


if __name__ == "__main__" and sys.argv[1:] == ["--settle"]:
    settle()
