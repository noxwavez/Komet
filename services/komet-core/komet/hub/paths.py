"""Engine paths in what the page and the `komet` command are given.

The agent works in a folder inside the engine (/workspace/hub/<account>/<conversation>). That is no place on the
person's computer: the owner was told a document was "saved at" such a path, went there and found nothing. So:

* `shown` is for the agent's steps (commands, their output, file lines): the terminal's own view, where the
  conversation's folder is "." as in any terminal.
* `said` is for KOMET's own words (its answers and its thoughts). A file of the conversation's folder is named by
  its path inside that folder, which is how Files lists it; the folder itself is "Files"; and any other engine path
  (another folder, the engine's own records, the workspace's root) becomes one fixed phrase, because the person
  cannot go there and it is not under Files either.

Nothing here decides what the agent may read or write: that is the guard's (services/komet-engine/guard.py).
"""
from __future__ import annotations

import re

ROOT = "/workspace"  # everything of the engine is under here (the guard's ROOT)
FILES = "Files"  # the panel's name in the page
ELSEWHERE = "[a place inside KOMET, not under Files]"

# An engine path as it stands in a sentence: from /workspace to the next blank, quote, bracket or comma. `file://`
# and `sandbox:` are forms models put in front of a path when they write a link. A longer path that only contains
# the word (my/workspace/x, /workspaces) is not one.
_PATH = re.compile(r"(?<![\w./~-])(?:file://|sandbox:)?" + re.escape(ROOT) + r"(?![\w-]|\.\w)(?:/[^\s\"'`<>()\[\]{}|*,;]*)?")
_CUT = re.compile(r"(?<![\w./~-])(?:file://|sandbox:)?(/[a-z]{0,9})\Z")  # the start of one, at the end of a text still being written
_GOING = "cd . && "


def shown(text: str, folder: str, *, command: bool = False) -> str:
    """A step's text with the conversation's folder as the terminal would show it."""
    if not folder:
        return text
    text = text.replace(folder + "/", "").replace(folder, ".")
    return text[len(_GOING):] if command and text.startswith(_GOING) else text  # the agent goes to its folder before every command


def _named(path: str, folder: str) -> str:
    path = path[path.index(ROOT):]
    if folder and (path == folder or path.startswith(folder + "/")):
        return path[len(folder):].strip("/") or FILES
    return ELSEWHERE


def said(text: str, folder: str, *, unfinished: bool = False) -> str:
    """KOMET's words with no engine path in them. `unfinished` is for words still being written: a path at their end
    may still grow, so it is held back until what follows it has come."""
    def swap(match: re.Match) -> str:
        path = match.group(0)
        bare = path.rstrip(".:!?")  # the end of a sentence is not part of the path
        if "/.." in path:  # a way out of a folder, whose dots cannot be told from a sentence's end: a place elsewhere
            return ELSEWHERE + path[len(bare):].lstrip(".")
        return _named(bare, folder) + path[len(bare):]

    if unfinished:
        found = list(_PATH.finditer(text))
        if found and found[-1].end() == len(text):
            text = text[:found[-1].start()]
        else:
            start = _CUT.search(text)
            if start and ROOT.startswith(start.group(1)):
                text = text[:start.start()]
    return _PATH.sub(swap, text)
