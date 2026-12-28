"""The name of the folder on the person's computer that a conversation's files are saved into.

The agent's files live inside the engine (a Docker volume): a path there is no place a person can go to. When
the person opens or saves a file, KOMET's window puts it under Outputs in the KOMET home, in one folder for the
conversation, or for the project when the conversation belongs to one (a project's conversations share their
files). The name of that folder is made here, by the hub, from the title and the id it holds itself: the page
is given it with the list of files and hands it back on a download, where it is checked again, so nothing the
page sends ever names a folder of its own choosing. komet-core writes nothing there: the window does, as the
person's own user (desktop/komet_window.py).
"""
from __future__ import annotations

import re

LENGTH, MARK = 60, 6
ALLOWED = " -_.,()'&+"
_SPACES = re.compile(r"\s+")


def folder_name(title, ident) -> str:
    """One plain folder name: the title's letters, digits and a few marks, then the first of the id in brackets.

    Never empty, never begins with a dot or a dash, never ends with a dot or a space, holds no slash and nothing a file
    manager or a shell reads as more than a name. The id's start keeps two conversations with the same title apart."""
    words = "".join(ch if ch.isalnum() or ch in ALLOWED else " " for ch in title) if isinstance(title, str) else ""
    words = _SPACES.sub(" ", words).lstrip(" .-")[:LENGTH].strip(" .")  # no leading dash either: a command would read it as an option
    mark = "".join(ch for ch in ident.lower() if ch in "0123456789abcdef")[:MARK] if isinstance(ident, str) else ""
    if not mark:
        raise ValueError("A conversation or a project is required.")
    return f"{words or 'Conversation'} ({mark})"
