#!/usr/bin/env python3
"""Fork chat: lays a copied conversation down beside the engine's others, with files of its own.

The engine's own fork (POST /api/conversations/{id}/fork) copies the events rightly and can cut at one of them, but the
copy keeps the original's folder, and nothing in the engine changes a conversation's folder. komet-core therefore lets
the engine make a passing copy, and this program writes that copy down once more under the new id, with the folder's
name changed wherever it stands: in the history the agent reads (its first instructions name the folder it works in)
and in the files (a script or a Python environment that names its own folder would otherwise go on working in the
original's). komet-core then starts the new conversation the way it starts every one, with its folder and its guard,
and the engine finds the history lying there.

  copychat.py <the passing copy's id> <the new id> <old folder> <new folder> [<files>]
  copychat.py --drop <the new id> [<files>]

<files> is where a copy of the old folder's files is put; without it no file is copied (a project's folder is shared).
It is never written over: when something is there already, a number is put behind the name. The last line printed is
{"files": <where they went, or null>, "copied": <how many>, "left": <how many could not be copied>}. Whatever fails,
nothing of the new conversation is left behind and nothing of the old one was touched: exit code 1 and one line.
`--drop` removes what a copy laid down that was never started; one the engine has started is not touched by it.

A conversation that is moved into a project or out of one keeps its id, so its history can only be laid down once the
engine has let go of it. Everything that can fail is therefore done before that, beside it:

  copychat.py --ready <the passing copy's id> <the id> <old folder> <new folder> [<files>]
  copychat.py --place <the id>
  copychat.py --back <the id> [<passing id>]   (or --clear, while the engine still has the conversation)
  copychat.py --done <the id>

`--ready` writes the history and the copy of the files under names nothing else has, `--place` gives both their names,
`--back` takes away whatever of the two there is, `--done` forgets that a move was under way. What `--ready` made is
known afterwards by the folder itself (its number on the disk), never by its name: `--back` cannot take another's.

Only komet-core runs this, and gives it nothing of a page's. No link is followed: a link into the old folder is made to
lead into the new one, any other is copied as it is."""
import json
import os
import re
import shutil
import stat
import sys

CONVERSATIONS = "/workspace/conversations"
FOLDER = re.compile(r"/workspace/[^\x00-\x1f\"'\\$`]{1,400}")
IDENT = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# where the terminal's command `brain` finds the pages of a project (komet-core, komet/hub/app.py brain_at): each conversation's
# are its own, laid down for its turns. The engine goes on with the tools as the history has them, so it is changed here.
BRAIN = re.compile(r'("KOMET_BRAIN":\s*"/workspace/[^"\\]*/brain-)[0-9a-f-]{36}(?=/pages\.json")')
LARGE = 8 * 1024 * 1024  # a file above this is copied as it is: what names its own folder is a script or a setting, and small


class Refused(Exception):
    pass


def folder(text: str) -> str:
    """A folder under /workspace, named plainly: no way up, and not the engine's own records."""
    if not FOLDER.fullmatch(text) or os.path.normpath(text) != text or text == CONVERSATIONS or text.startswith(CONVERSATIONS + "/"):
        raise Refused("That is not a folder of a conversation.")
    return text


def ident(text: str) -> str:
    if not IDENT.fullmatch(text):
        raise Refused("That is not a conversation's id.")
    return text


def renamed(data: bytes, old: str, new: str) -> bytes:
    """The folder's name changed in a file. In a file that is not text only a name of the same length can be changed."""
    a, b = old.encode(), new.encode()
    if a not in data or (b"\0" in data and len(a) != len(b)):
        return data
    # the whole name only: a longer one that begins the same way is another folder's
    return re.sub(re.escape(a) + rb"(?![A-Za-z0-9_-])", lambda _: b, data)


def link(path: str, target: str, old: str, new: str, placed: str) -> str:
    """Where a copied link leads. `path` is the link in the old folder and `placed` the same one in the new."""
    leads = os.path.normpath(os.path.join(os.path.dirname(path), target))
    if leads != old and not leads.startswith(old + "/"):
        return target
    leads = new + leads[len(old):]
    return leads if os.path.isabs(target) else os.path.relpath(leads, os.path.dirname(placed))


def unused_git(path: str) -> bool:
    """The engine makes a repository in every folder it works in. One with nothing in it is not the person's, and inside
    a project's folder it would only make git refuse to add the folder around it."""
    if os.path.basename(path) != ".git" or not os.path.isdir(path) or os.path.islink(path) or os.path.lexists(path + "/index"):
        return False
    kept = (each for part in ("objects", "refs") for _, _, files in os.walk(f"{path}/{part}") for each in files)
    return next(kept, None) is None and not os.path.lexists(path + "/packed-refs")


def copy_files(old: str, new: str, named: str | None = None, *, whole: bool = False) -> tuple[int, int]:
    """(copied, left). `new` is made here. What cannot be read, and what is no file, folder or link, is left out; with
    `whole` a file that cannot be read stops the copy. `named` is the name the folder will have, when it is another; it
    is there already then."""
    copied = left = 0
    if named is None:
        os.mkdir(new)
        named = new
    todo = [""]
    while todo:
        inner = todo.pop()
        for entry in os.scandir(os.path.join(old, inner)):
            name = os.path.join(inner, entry.name)
            here, there = os.path.join(old, name), os.path.join(new, name)
            if entry.is_symlink():
                os.symlink(link(here, os.readlink(here), old, named, os.path.join(named, name)), there)
            elif entry.is_dir(follow_symlinks=False):
                if whole and not inner and unused_git(here):
                    continue
                os.mkdir(there)
                todo.append(name)
                continue
            elif not entry.is_file(follow_symlinks=False):
                left += 1  # a socket or a pipe: it belongs to a program, not to the person
                continue
            else:
                try:
                    shutil.copy2(here, there, follow_symlinks=False)
                except PermissionError:
                    if whole:
                        raise Refused("A file could not be read.") from None
                    left += 1
                    continue
                had = os.stat(there)
                if had.st_size <= LARGE:
                    with open(there, "rb") as file:
                        data = file.read()
                    changed = renamed(data, old, named)
                    if changed != data:
                        os.chmod(there, stat.S_IMODE(had.st_mode) | stat.S_IWUSR)
                        with open(there, "wb") as file:
                            file.write(changed)
                        os.chmod(there, stat.S_IMODE(had.st_mode))
                        os.utime(there, ns=(had.st_atime_ns, had.st_mtime_ns))
            copied += 1
    return copied, left


def free(wanted: str) -> str:
    """The name itself, or the first with a number that nothing has yet."""
    for number in range(1, 1000):
        name = wanted if number == 1 else f"{wanted} ({number})"
        if not os.path.lexists(name):
            return name
    raise Refused("There is no free name for the folder.")


def copy_history(source: str, target: str, change, first=None) -> None:
    """`first` changes the records that say where the agent works now: the state, and its first instructions."""
    os.makedirs(target + "/events")
    names = sorted(name for name in os.listdir(source + "/events") if name.startswith("event-") and name.endswith(".json"))
    for name in ["base_state.json"] + ["events/" + name for name in names]:
        with open(f"{source}/{name}", encoding="utf-8") as file:
            text = file.read()
        about = first is not None and (name == "base_state.json" or json.loads(text).get("kind") == "SystemPromptEvent")
        text = first(text) if about else change(text)
        json.loads(text)  # a name that would break a record breaks the copy here, not the conversation later
        with open(f"{target}/{name}", "w", encoding="utf-8") as file:
            file.write(text)


def changer(old: str, becomes: str, passing: str, fresh: str):
    def change(text: str) -> str:
        for a, b in ((old, becomes), (passing, fresh), (passing.replace("-", ""), fresh.replace("-", ""))):
            text = renamed(text.encode(), a, b).decode() if a != b else text
        return BRAIN.sub(lambda hit: hit[1] + fresh, text)
    return change


def lay(passing: str, fresh: str, old: str, new: str, files: str | None) -> dict:
    source, target = (f"{CONVERSATIONS}/{ident(each).replace('-', '')}" for each in (passing, fresh))
    folder(old), folder(new)
    if not os.path.isdir(old) or os.path.islink(old) or os.path.realpath(old) != old:
        raise Refused("The conversation's folder is not there.")
    if os.path.lexists(target):
        raise Refused("There is a conversation with that id.")
    part, placed, copied, left = target + ".part", None, 0, 0
    try:
        if files is not None:
            wanted = free(folder(files))
            if (wanted + "/").startswith(old + "/"):
                raise Refused("The copy would lie in the folder that is copied.")
            os.makedirs(os.path.dirname(wanted), exist_ok=True)
            if os.path.realpath(os.path.dirname(wanted)) != os.path.dirname(wanted):
                raise Refused("The new folder would lie behind a link.")
            placed = wanted
            copied, left = copy_files(old, wanted)
        os.makedirs(new, exist_ok=True)
        copy_history(source, part, changer(old, placed or new, passing, fresh))
        os.rename(part, target)
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        if placed:
            shutil.rmtree(placed, ignore_errors=True)
        raise
    return {"files": placed, "copied": copied, "left": left}


def drop(fresh: str, files: str | None) -> dict:
    target = f"{CONVERSATIONS}/{ident(fresh).replace('-', '')}"
    if os.path.exists(target + "/meta.json"):
        raise Refused("That conversation was started.")
    for each in (target, target + ".part", *([folder(files)] if files else [])):
        if os.path.isdir(each) and not os.path.islink(each) and os.path.realpath(each) == each:
            shutil.rmtree(each)
    return {"dropped": True}


def waiting(one: str) -> tuple[str, str, str]:
    """(the conversation's place, where its new history waits, the note about the move)."""
    target = f"{CONVERSATIONS}/{ident(one).replace('-', '')}"
    return target, target + ".moving", target + ".move.json"


def number(path: str) -> list[int]:
    had = os.lstat(path)
    return [had.st_dev, had.st_ino]


def ready(passing: str, one: str, old: str, new: str, files: str | None) -> dict:
    """The history as it will be after the move, and the files in `files`, both under passing names. Without a file to
    copy no folder is made. The old folder and the conversation itself are only read."""
    target, part, note = waiting(one)
    source = f"{CONVERSATIONS}/{ident(passing).replace('-', '')}"
    folder(old), folder(new)
    if not os.path.isdir(old) or os.path.islink(old) or os.path.realpath(old) != old:
        raise Refused("The conversation's folder is not there.")
    if os.path.lexists(part) or os.path.lexists(note):
        raise Refused("A move of that conversation is under way.")
    wanted, copied, left = None, 0, 0
    try:
        os.makedirs(new, exist_ok=True)
        if os.path.realpath(new) != new:
            raise Refused("The new folder lies behind a link.")
        if files is not None:
            wanted = free(folder(files))
            if os.path.dirname(wanted) != new:
                raise Refused("The files go into the new folder.")
            held = f"{new}/.moving-{one}"
            os.mkdir(held)
            write_note(note, held, wanted)  # before the first file: a copy that is cut off can be found and taken away
            copied, left = copy_files(old, held, wanted, whole=True)
            if not copied:
                shutil.rmtree(held)
                wanted = None
        if wanted is None:
            write_note(note, None, None)
        copy_history(source, part, changer(old, wanted or new, passing, one), changer(old, new, passing, one))
    except BaseException:
        clear(one)
        raise
    return {"files": wanted, "copied": copied, "left": left}


def write_note(note: str, held: str | None, files: str | None) -> None:
    with open(note, "w", encoding="utf-8") as file:
        json.dump({"held": held, "files": files, "number": number(held) if held else None}, file)


def clear(one: str) -> None:
    """What `--ready` made goes, under either name; the conversation itself is not looked at."""
    _, part, note = waiting(one)
    if os.path.lexists(note):
        with open(note, encoding="utf-8") as file:
            said = json.load(file)
        for each in (said["held"], said["files"]):
            if each and os.path.lexists(each) and number(each) == said["number"] and os.path.realpath(each) == folder(each):
                shutil.rmtree(each)
    if os.path.isdir(part) and not os.path.islink(part):
        shutil.rmtree(part)
    done(one)


def place(one: str) -> dict:
    """The two get their names. The engine has let go of the conversation by now."""
    target, part, note = waiting(one)
    if os.path.lexists(target):
        raise Refused("The conversation is still there.")
    with open(note, encoding="utf-8") as file:
        said = json.load(file)
    if said["held"]:
        if os.path.lexists(said["files"]):
            raise Refused("There is something of that name now.")
        os.rename(said["held"], said["files"])
    os.rename(part, target)
    return {"placed": True}


def cleared(one: str) -> dict:
    """The same for a conversation the engine still has: only what was made ready beside it goes."""
    clear(one)
    return {"cleared": True}


def events_in(place: str) -> set[str]:
    """The ids of the events kept there: a file is event-<number>-<id>.json, and a copy may be numbered anew."""
    names = os.listdir(place + "/events") if os.path.isdir(place + "/events") else []
    return {name.split("-", 2)[-1] for name in names if name.startswith("event-") and name.endswith(".json")}


def back(one: str, passing: str | None = None) -> dict:
    """An engine that was stopped while it deleted the conversation can leave a part of it, which it does not take up any
    more. That part goes only when every event in it is in the passing copy."""
    target = waiting(one)[0]
    spare = f"{CONVERSATIONS}/{ident(passing).replace('-', '')}" if passing else None
    if os.path.exists(target + "/meta.json") and not (spare and events_in(spare) and events_in(target) <= events_in(spare)):
        raise Refused("That conversation was started.")
    clear(one)
    if os.path.isdir(target) and not os.path.islink(target):
        shutil.rmtree(target)
    return {"back": True}


def done(one: str) -> dict:
    note = waiting(one)[2]
    if os.path.lexists(note):
        os.unlink(note)
    return {"done": True}


STEPS = {"--place": place, "--back": back, "--clear": cleared, "--done": done}


def main(argv: list[str]) -> int:
    try:
        if len(argv) in (3, 4) and argv[1] == "--drop":
            said = drop(argv[2], argv[3] if len(argv) == 4 else None)
        elif len(argv) == 3 and argv[1] in STEPS:
            said = STEPS[argv[1]](argv[2])
        elif len(argv) == 4 and argv[1] == "--back":
            said = back(argv[2], argv[3])
        elif len(argv) in (6, 7) and argv[1] == "--ready":
            said = ready(*argv[2:6], argv[6] if len(argv) == 7 else None)
        elif len(argv) in (5, 6):
            said = lay(*argv[1:5], argv[5] if len(argv) == 6 else None)
        else:
            raise Refused("usage: copychat.py <passing id> <new id> <old folder> <new folder> [<files>]")
    except Refused as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, ValueError, shutil.Error) as exc:
        print(f"The copy failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(json.dumps(said))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
