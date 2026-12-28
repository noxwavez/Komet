#!/usr/bin/env python3
"""Lists and deletes the files of conversations, for komet-core's clean-up and its Flush (komet/hub/lifetime.py).

    sweep.py list <account folder>                      what lies in each conversation's folder under it
    sweep.py remove <account folder> <conversation> <json>    deletes the files named, one by one

Who asks is komet-core, never the agent; the guard keeps the agent to its own folder. This program does the least
that can be done with a wrong word: it goes into a folder step by step and through no link, the folder must be one
conversation's (an id in the form komet-core makes, so never a project's, an account's or the workspace), and a
file goes only when it is named and is still the very file komet-core saw: one that was changed since stays.

What can hold a deleted file's content goes with it: the version record (.git) beside or above it, which is begun
anew at the top of the folder because the engine expects one there, and Python's caches. Installed packages (.venv,
node_modules) and links go when no file is left. Answers in JSON; names that are not text come as Python writes them.
"""
import contextlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys

CONVERSATION = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
CACHES, PACKAGES = ("__pycache__", ".pytest_cache"), ("node_modules", ".venv")
APART = (".git", *CACHES, *PACKAGES)  # what Files does not list (LIST in komet/hub/engine.py)
FRESH = re.compile(r"HEAD|config|description|info/exclude|hooks/[a-z-]+\.sample")  # what `git init` writes: no content of anybody's
INTO = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def enter(path, inside=None):
    """A handle on a folder, reached step by step: a link anywhere on the way is an error."""
    at = os.open("/", INTO) if inside is None else os.dup(inside)
    for part in path.strip("/").split("/") if path.strip("/") else []:
        if part in ("", ".", ".."):
            os.close(at)
            raise OSError("not a plain path")
        try:
            step = os.open(part, INTO, dir_fd=at)
        finally:
            os.close(at)
        at = step
    return at


def look(folder):
    """(files, apart, links, folders) under a folder's handle, as paths: the files Files lists as [path, size, changed,
    stamp], the parts it does not list, the links (and whatever else is no file), and the folders, deepest last."""
    files, apart, links, folders = [], [], [], []
    for top, inner, names, handle in os.fwalk(".", dir_fd=folder, follow_symlinks=False):
        place = "" if top == "." else top[2:] + "/"
        for name in list(inner):
            if stat.S_ISLNK(os.lstat(name, dir_fd=handle).st_mode):
                links.append(place + name)
            elif name in APART:
                apart.append(place + name)
                inner.remove(name)
            else:
                folders.append(place + name)
        for name in names:
            if name in APART:  # a .git that is a file only says where a record is
                apart.append(place + name)
                continue
            try:
                known = os.lstat(name, dir_fd=handle)
            except FileNotFoundError:
                continue
            if stat.S_ISREG(known.st_mode):
                files.append([place + name, known.st_size, known.st_mtime, known.st_ctime_ns])
            else:
                links.append(place + name)
    return files, apart, links, folders


def fresh(folder):
    """Whether the folder's own version record is as `git init` made it: nobody's content is in it."""
    try:
        record = os.open(".git", INTO, dir_fd=folder)
    except OSError:
        return False
    try:
        for top, inner, names, handle in os.fwalk(".", dir_fd=record, follow_symlinks=False):
            place = "" if top == "." else top[2:] + "/"
            if any(not FRESH.fullmatch(place + name) for name in names) or any(stat.S_ISLNK(os.lstat(n, dir_fd=handle).st_mode) for n in inner):
                return False
        return True
    finally:
        os.close(record)


def away(path, folder):
    """Takes one thing out of the folder, with all that is in it when it is a folder; a link goes as a link."""
    above, _, name = path.rpartition("/")
    parent = enter(above, folder)
    try:
        if stat.S_ISDIR(os.lstat(name, dir_fd=parent).st_mode):
            shutil.rmtree(name, dir_fd=parent)
        else:
            os.unlink(name, dir_fd=parent)
    finally:
        os.close(parent)


def remove(folder, where, asked):
    gone, left, size = [], [], 0
    for path, stamp in asked:
        if path.startswith("/"):  # every name is one under the folder
            left.append(path)
            continue
        try:
            above, _, name = path.rpartition("/")
            parent = enter(above, folder)
        except FileNotFoundError:
            gone.append(path)
            continue
        except OSError:
            left.append(path)
            continue
        try:
            known = os.lstat(name, dir_fd=parent)
            if not stat.S_ISREG(known.st_mode) or known.st_ctime_ns != stamp or set(path.split("/")) & set(APART):
                left.append(path)
                continue
            os.unlink(name, dir_fd=parent)
            gone.append(path)
            size += known.st_size
        except FileNotFoundError:
            gone.append(path)
        except OSError:
            left.append(path)
        finally:
            os.close(parent)
    files, apart, links, folders = look(folder)
    whole = True
    for path in apart:
        above, _, name = path.rpartition("/")
        touched = not files or any(not above or one.startswith(above + "/") for one in gone)
        if (name in PACKAGES and files) or not touched or (path == ".git" and fresh(folder)):
            continue
        try:
            away(path, folder)
        except OSError:
            whole = False
        if path == ".git":
            whole = subprocess.run(["git", "init", "-q", "."], cwd=where, capture_output=True, check=False, timeout=15).returncode == 0 and whole
    for path in links if not files else []:
        try:
            away(path, folder)
        except OSError:
            whole = False
    for path in sorted(folders, key=len, reverse=True):  # those that are empty now
        if not files or any(one.startswith(path + "/") for one in gone):
            with contextlib.suppress(OSError):
                away_empty(path, folder)
    return {"gone": gone, "left": left, "size": size, "whole": whole}


def away_empty(path, folder):
    above, _, name = path.rpartition("/")
    parent = enter(above, folder)
    try:
        os.rmdir(name, dir_fd=parent)
    finally:
        os.close(parent)


def main(args):
    if len(args) == 2 and args[0] == "list":
        found = {}
        try:
            account = enter(args[1])
        except FileNotFoundError:
            print("{}")  # nothing was ever made here
            return 0
        for name in sorted(os.listdir(account)):
            if not CONVERSATION.fullmatch(name):
                continue
            try:
                folder = os.open(name, INTO, dir_fd=account)
            except OSError:
                continue
            try:
                files, apart, links, folders = look(folder)
                more = bool(links or folders or [one for one in apart if one != ".git"] or (".git" in apart and not fresh(folder)))
                found[name] = {"files": files, "more": more}
            finally:
                os.close(folder)
        print(json.dumps(found))
        return 0
    if len(args) == 4 and args[0] == "remove" and CONVERSATION.fullmatch(args[2]):
        asked = json.loads(args[3])
        if not isinstance(asked, list) or not all(isinstance(one, list) and len(one) == 2 and isinstance(one[0], str) and one[0]
                                                  and type(one[1]) is int for one in asked):
            return 2
        try:
            folder = enter(args[2], enter(args[1]))
        except FileNotFoundError:  # no such folder any more: nothing of it is left
            print(json.dumps({"gone": [path for path, _ in asked], "left": [], "size": 0, "whole": True}))
            return 0
        print(json.dumps(remove(folder, f"{args[1]}/{args[2]}", asked)))
        return 0
    print("sweep.py list <account folder> | remove <account folder> <conversation> <json>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError) as error:
        print(type(error).__name__, file=sys.stderr)
        sys.exit(1)
