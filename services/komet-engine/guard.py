#!/usr/bin/env python3
"""KOMET's guard: looks at each step the agent is about to take and refuses the few that must not happen.

The engine runs this before every terminal command and file edit (a PreToolUse hook) and gives it the step
as JSON on standard input. Exit 0 lets the step run; exit 2 stops it, and the sentence on standard error is
what the agent is told. Refused:

* touching another conversation's folder: any path under the workspace root that is outside this
  conversation's own folder (reading, writing, deleting, or going there);
* a file edit that names no full path, which the editor would refuse anyway: the refusal says the path to use;
* deleting folders outside this conversation's folder and the temporary folders;
* a whole Word document typed into the terminal, where long text arrives damaged: make-document is there for it;
* working as the administrator (sudo, su, doas, pkexec);
* writing to a disk device (dd of=/dev/..., mkfs);
* writing a file with `create` over one this conversation did not make, or that somebody changed since; its own is set
  aside for the new one (anew.py, beside this file);
* a browser step while another conversation holds the engine's one browser (browsershot.py; a conversation that
  takes the browser over gets it cleared first);
* with `--without internet`, for a conversation whose project does without it: a command that names the
  address they are reached at, or reads it out of another program's surroundings (/proc/.../environ). The terminal of
  such a conversation is not given that address in the first place (komet/hub/agent.py).

It reads the step's text. It is a seat belt against mistakes, not a wall: a program the agent writes can still
do what a command may not. Whatever goes wrong inside the guard, the step runs (it must never stop KOMET from
working); the hub keeps its own copy of a conversation's files for that reason.

Standard library only. The same file is unit-tested in the repository and copied into the engine's image.
"""
from __future__ import annotations

import contextlib
import json
import os
import posixpath
import re
import sys
from urllib.parse import parse_qs, urlsplit

ROOT = "/workspace"                      # everything of every conversation is under here
ASIDE = "/workspace/.komet-aside"       # anew.py: where a file waits while its new text is written
KEYS = "/workspace/.komet-tools"         # toolbox.py: the tools a person added, with their keys
CHATS = KEYS + "/.chats"                 # which tools the person chose in a conversation
TEMPORARY = ("/tmp", "/var/tmp", "/dev/shm")  # noqa: S108  named to be compared with, never written to
ADMIN = {"sudo", "su", "doas", "pkexec"}
FOLDER_ID = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}", re.I)  # a conversation's, project's or account's
SEGMENT = re.compile(r"\|\||&&|[;|&\n(){}]")
WRAPPERS = {"command", "exec", "env", "nohup", "time", "nice", "xargs", "then", "else", "do", "if", "while", "!"}

NOBODY = "KOMET's browser is handed to one conversation at a time, and this step named none. Go on without the browser."
UNSURE = "KOMET could not make sure its browser is free for this conversation, so the step was not run. Go on without the browser."
SEARCH = ('That search page stops an automated browser with a captcha, or gives it wrong results, so it was not opened. Use '
          'the tool `web_search` instead, or `web_pictures` for pictures.')
NO_BROWSER = "The person turned the browser off for this conversation. Go on without it."
OTHER = "KOMET keeps each conversation to its own folder: that path belongs to another one. Work in the current folder."
KEPT = "KOMET's added tools and their keys are not for the terminal. Call the tool itself, or go on without it."
FULL = "The file editor needs the full path."
USE = "For a file in the current folder give exactly this path: {path}"
NO_EDIT = ("Not run: a Word or PDF file is not text. To correct one that make_document made, call the tool make_document with `file`, `replace` "
           "(a sentence that is there, copied exactly) and `with` (what stands there instead).")
NO_OLD = ("This edit says no `old_str`, the text to replace, so nothing was changed. Give `old_str` and `new_str`, "
          "or write the whole file anew with `create`. To add lines, use `insert` with `insert_line`, the line they go after.")
NO_NEW = ("This edit says no `new_str`, so nothing was changed. The text that comes in belongs in `new_str`; `file_text` is for "
          "`create` only. Send the edit again with `old_str` and `new_str`.")
DELETE = "KOMET does not delete folders outside this conversation's folder. Name a path inside the current folder."
UNCLEAR = "KOMET could not tell what that delete would remove. Write the folder's path out, inside the current folder."
ROOTLESS = "KOMET does not work as the administrator here. Do it without sudo, or say what is missing."
TYPED = ("A long document typed into the terminal arrives damaged, so nothing was run. Call the tool `make_document` with the text as Markdown: "
         "it does the layout, APA and MLA too, and measures the result.")
LONG = 1500  # characters of a command that makes a Word document: more is the document's text
DISK = "KOMET does not write to disk devices."
WITHOUT = "The person set this project to do without {what}. Go on without, and say what was missing."


def words(segment: str) -> list[str]:
    """A segment's words with their quotes taken off. Tolerant: text that is not plain shell still gives words."""
    out, word, quote, started = [], [], "", False
    for ch in segment:
        if quote:
            if ch == quote:
                quote = ""
            else:
                word.append(ch)
        elif ch in "'\"":
            quote, started = ch, True
        elif ch in " \t":
            if word or started:
                out.append("".join(word))
            word, started = [], False
        else:
            word.append(ch)
    if word or started:
        out.append("".join(word))
    return out


def resolve(path: str, base: str, home: str) -> str | None:
    """Where a word leads as a path, or None when it is not a path the guard can read (a variable, a pattern at its start)."""
    if path == "~" or path.startswith("~/"):
        path = home + path[1:]
    elif path.startswith(("$HOME", "${HOME}")):
        path = home + path[len("${HOME}") if path.startswith("${HOME}") else len("$HOME"):]
    if "$" in path or "`" in path or path.startswith("~"):
        return None
    real = posixpath.normpath(posixpath.join(base, path))
    return "/" + real.lstrip("/") if real.startswith("//") else real  # normpath keeps two strokes at the start; Linux reads one


def inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def foreign(path: str, own: str) -> bool:
    """Under the workspace root (or the root itself) and not this conversation's own folder."""
    return inside(path, ROOT) and not inside(path, own)


def looks_like_path(word: str) -> bool:
    return word.startswith(("/", "./", "../", "~")) or word in (".", "..") or "/" in word


SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def without_written_text(command: str) -> str:
    """The command without the text it only writes somewhere (a here-document that is not fed to a shell)."""
    lines, out, at = command.split("\n"), [], 0
    while at < len(lines):
        line = lines[at]
        out.append(line)
        at += 1
        found = HEREDOC.search(line)
        if not found:
            continue
        first = words(SEGMENT.split(line[:found.start()])[-1])
        runs = bool(first) and posixpath.basename(first[0]) in SHELLS
        while at < len(lines) and lines[at].strip() != found.group(2):
            if runs:
                out.append(lines[at])
            at += 1
        at += 1  # the line that ends it
    return "\n".join(out)


def check_command(command: str, own: str, home: str = "/home/openhands") -> str | None:
    """The sentence that refuses a terminal command, or None to let it run."""
    if posixpath.basename(KEYS) in command:  # by name, inside a program written on the spot too
        return KEPT
    here = own  # where the shell is as far as this command says; a `cd` in an earlier command is not known
    for segment in SEGMENT.split(without_written_text(command)):
        parts, redirected, pending = [], [], False
        for word in words(segment):  # where output goes is a path to look at, not something the command acts on
            found = re.fullmatch(r"[0-9&]*[<>]+&?(.*)", word)
            if pending or found:
                target = found.group(1) if found else word
                pending = found is not None and not target
                if target:
                    redirected.append(target)
            else:
                parts.append(word)
        while parts and (parts[0] in WRAPPERS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", parts[0])):
            parts = parts[1:]
        if not parts:
            continue
        name, rest = posixpath.basename(parts[0]), parts[1:]
        if name in ADMIN:
            return ROOTLESS
        if name.startswith("mkfs") or (name == "dd" and any(re.match(r"of=/dev/(?!null$|zero$|stdout$|stderr$|shm/|tty$)", w) for w in rest)):
            return DISK
        if re.search(r">\s*/dev/(?:sd|nvme|vd|hd|mmcblk|loop|dm-)", segment):
            return DISK
        targets = [w for w in rest if not w.startswith("-")]
        recursive = name == "rm" and any(re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*|--recursive", w) for w in rest)
        recursive = recursive or (name == "find" and ("-delete" in rest or any(w in ("rm", "/bin/rm") for w in rest)))
        if recursive:
            if name == "find":
                targets = [w for w in targets[:1] if looks_like_path(w) or w.isalnum()] or ["."]
            for target in targets:
                real = resolve(target, here, home)
                if real is None:
                    return UNCLEAR
                if not inside(real, own) and not any(inside(real, t) and real != t for t in TEMPORARY):
                    return DELETE
        for word in rest + redirected:
            for piece in ([word.split("=", 1)[1]] if re.match(r"--?[\w-]+=", word) else [word]):
                if looks_like_path(piece):
                    real = resolve(piece, here, home)
                    if real is not None and foreign(real, own):
                        return OTHER
        if name == "cd" and targets:
            real = resolve(targets[0], here, home)
            if real is not None:
                here = real
    return None


def to_use(real: str, own: str) -> str:
    """The sentence with the path to use instead of `real`, a file under the root but not in `own`; "" when that would be a guess.

    Every conversation's folder is equally deep. What stands below that depth is a file in some conversation's folder and
    keeps its subfolders. Higher up only a name with an ending is taken for a file: the others are folders of conversations
    and accounts. A name that holds such a folder's id is never said."""
    deep = len(own.split("/"))
    rest = "/".join(real.split("/")[deep:])
    if not rest and re.search(r"[^.]\.[^.]+$", posixpath.basename(real)):
        rest = posixpath.basename(real)
    return USE.format(path=posixpath.join(own, rest)) if rest and not FOLDER_ID.search(rest) else ""


def check_file(path, own: str, home: str = "/home/openhands") -> str | None:
    """The sentence that refuses a file step, or None. Another conversation's files are neither read nor written.

    The editor takes full paths only, and the folder's name is long: seen on the laptop, the model gave the bare name, or
    copied the folder wrong again and again. So the refusal says the path to use, and the model has it before it to copy.
    Not for a path from the home folder or one with `..`: nobody wrote those by mistake for a file here."""
    if not isinstance(path, str) or not path:
        return None
    real = resolve(path, own, home)
    if real is None:
        return None
    if path.startswith(("~", "$")) or ".." in path.split("/"):
        return OTHER if foreign(real, own) else None
    if not path.startswith("/"):
        meant = posixpath.normpath("/" + path.strip().lstrip("/"))
        if inside(meant, ROOT + "/hub"):  # a full path without its first stroke, or with a blank before it
            real = meant
        elif path != path.strip():
            return None  # the editor's to refuse, as before
        if inside(real, own):
            return None if FOLDER_ID.search(real[len(own):]) else f"{FULL} {USE.format(path=real)}"
    return f"{OTHER} {to_use(real, own)}".rstrip() if foreign(real, own) else None


def ways(what: str, environment) -> set[str]:
    """The names of the machines `what` is reached at, from the engine's own surroundings, and the names it always has."""
    keys, known = {"internet": (("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"), "komet-egress")}.get(what, ((), ""))
    found = {re.sub(r"^[a-z]+://|[:/].*$", "", environment.get(key) or "") for key in keys} | {known}
    return {name for name in found if len(name) > 3}


def lacking(command: str, without, environment=os.environ) -> str | None:
    """Why a command is refused in a conversation that does without the internet, else None."""
    for what in without:
        names = ways(what, environment)
        if names and (any(name in command for name in names) or re.search(r"/proc/[^\s/]+/environ", command)):
            return WITHOUT.format(what="the internet" if what == "internet" else what)
    return None


def decide(step: dict, without=()) -> str | None:
    own, tool = step.get("working_dir"), step.get("tool_name")
    browser = isinstance(tool, str) and tool.startswith("browser_")
    if not isinstance(own, str) or not own.startswith("/"):
        return NOBODY if browser else None
    own = posixpath.normpath(own)
    if not inside(own, ROOT) or own == ROOT:  # not a conversation of the hub: nothing here is the guard's to judge,
        return NOBODY if browser else None    # except the one browser, which is handed to a known conversation only
    given = step.get("tool_input")
    given = given if isinstance(given, dict) else {}
    home = os.environ.get("HOME") or "/home/openhands"
    if tool == "terminal" and isinstance(given.get("command"), str):
        if len(given["command"]) > LONG and re.search(r"^\s*(?:from|import)\s+docx\b", given["command"], re.M):
            return TYPED  # seen on the laptop: a whole essay in `python3 <<EOF`, garbled, and written anew four times
        return check_command(given["command"], own, home) or lacking(given["command"], without)
    if tool == "file_editor":
        reason = check_file(given.get("path"), own, home)
        here = reason is None or reason.startswith(FULL)  # a file of this conversation's, by its full or its short name
        if given.get("command") == "str_replace" and not given.get("old_str") and here and given.get("file_text") and given.get("new_str") is not None:
            # Seen on the laptop, thirty times in a row: the text to replace in `file_text`. What is meant is plain, so it is done.
            meant = {**given, "old_str": given["file_text"], "path": posixpath.relpath(posixpath.join(own, given["path"]), own)}
            return by_short_name(meant, own, step.get("session_id")) or NO_OLD
        if given.get("command") == "str_replace" and not given.get("old_str") and here:
            return NO_OLD  # the editor says so too, but not what else to do: seen on the laptop, the model then repeats it
        misplaced = given.get("new_str") is None and given.get("file_text") is not None  # the engine sends a field left out as null
        if given.get("command") == "str_replace" and misplaced and here:
            return NO_NEW  # seen on the laptop: the new text in `file_text`, again and again
        if given.get("command") in ("str_replace", "insert") and here and re.search(r"\.(docx|pdf)$", given["path"], re.I):
            return NO_EDIT
        if given.get("command") == "create" and here:
            no_folder_there(given.get("path"), own)
            if re.search(r"\.(docx|pdf|xlsx|pptx|odt|ods|odp)$", given["path"], re.I):
                return not_as_text(given, own, step.get("session_id"))
        if reason and reason.startswith(FULL):
            return by_short_name(given, own, step.get("session_id")) or reason
        return reason or (written_anew(given, own, step.get("session_id")) if given.get("command") == "create" else None)
    if browser:
        if browser_off(step.get("session_id")):
            return NO_BROWSER
        return (SEARCH if search_page(given.get("url")) else None) or browser_turn(own)
    return None


# Search engines' own pages, by host. Tried from the engine's browser on 2026-12-28: all but Bing's ask for a captcha or refuse,
# and Bing's web search answers with results for one word of the question. Its pictures and news are other paths, and open.
SEARCHERS = re.compile(r"((www|images)\.)?google(\.com?)?\.[a-z]{2,3}|((www|html|lite)\.)?duckduckgo\.com|search\.brave\.com|(www\.)?startpage\.com"
                       r"|(www\.)?ecosia\.org|(www\.)?bing\.com")


def search_page(url) -> bool:
    """Is this address the search page of an engine that keeps KOMET's browser out? Its other pages are not."""
    if not isinstance(url, str):
        return False
    with contextlib.suppress(ValueError):
        at = urlsplit(url.strip() if "://" in url else "https://" + url.strip())
        if not SEARCHERS.fullmatch((at.hostname or "").rstrip(".")):
            return False
        path, asked = at.path.rstrip("/"), parse_qs(at.query)
        if path in ("", "/search", "/webhp", "/imghp"):
            return True
        return "bing.com" not in at.hostname and ("q" in asked or "query" in asked)
    return False


def browser_off(session) -> bool:
    try:
        with open(f"{CHATS}/{re.sub(r'[^0-9a-f]', '', str(session))}.json", encoding="utf-8") as file:
            return "browser" not in json.load(file)["tools"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def look_beside() -> None:
    """KOMET's programs that lie beside this file can be imported from here on."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)


def written_anew(given: dict, own: str, session) -> str | None:
    """A `create` where there is a file: the sentence that refuses it, or None after this conversation's own file was set
    aside for it. What the page shows about that goes to standard output, which the engine keeps with the step."""
    if not isinstance(given.get("path"), str) or not os.path.lexists(given["path"]):
        return None
    look_beside()
    import anew
    reason, said = anew.ask(given, own, session)
    if reason is None and os.path.isdir(anew.ASIDE):
        anew.watch(session)
    if said is not None:
        sys.stdout.write(json.dumps(said, ensure_ascii=False) + "\n")
    return reason


def no_folder_there(path, own: str) -> None:
    """An empty folder under the name a file is to have: the model made it by mistake (`mkdir -p essay.md`), and it is in the way."""
    if not isinstance(path, str):
        return
    real = posixpath.normpath(posixpath.join(own, path))
    if real != own and inside(real, own) and "." in posixpath.basename(real)[1:] and os.path.realpath(real) == real:
        with contextlib.suppress(OSError):  # not a folder, or not empty: it stays
            os.rmdir(real)


def not_as_text(given: dict, own: str, session) -> str:
    """Seen on the laptop: an essay typed into essay.docx with the file editor, which Word cannot open. The text is kept, as
    the .md file that make_document makes the document from."""
    name = posixpath.relpath(posixpath.join(own, given["path"]), own)
    if not name.lower().endswith((".docx", ".pdf")):
        return f"Not written: {name} would be plain text, which no office program opens. Write a Python program that makes it, and run it."
    text = posixpath.splitext(name)[0] + ".md"
    if not os.path.lexists(posixpath.join(own, text)) and str(by_short_name({**given, "path": text}, own, session)).startswith("KOMET did"):
        return (f'{name} cannot be typed as text. Your text is kept in {text}. '
                f'Now call the tool make_document with {{"file": "{name}"}}: it makes {name} from it.')
    return f"Not written: {name} cannot be typed as text. Give the text to the tool make_document, with `file` {name} and the text in `text`."


def by_short_name(given: dict, own: str, session) -> str | None:
    """The step done with the file's short name (shortname.py), which the engine's editor does not take; None: it was not."""
    if not isinstance(given.get("path"), str) or inside(posixpath.normpath("/" + given["path"].strip().lstrip("/")), ROOT):
        return None
    try:
        look_beside()
        import shortname
        return shortname.step(given, own, session)
    except Exception:  # noqa: BLE001  the refusal with the full path is what is left
        return None


def browser_turn(own: str) -> str | None:
    """The engine has one browser for all conversations: this one may use it when it holds it or can take over a
    cleared one (browsershot.py, beside this file). Unlike the rest of the guard this fails closed: when the browser
    cannot be cleared the step is refused, because it would show another conversation's pages."""
    try:
        look_beside()
        import browsershot
        return browsershot.take(own)
    except Exception:  # noqa: BLE001  whatever goes wrong here, the browser is not handed on unchecked
        return UNSURE


def main() -> int:
    step = None
    try:
        step = json.loads(sys.stdin.read())
        if os.path.isdir(ASIDE):  # hardly ever there: a file that was set aside waits for its new text, or to be put back
            with contextlib.suppress(Exception):
                look_beside()
                import anew
                anew.settle(step.get("session_id"))
        without = sys.argv[2].split(",") if len(sys.argv) == 3 and sys.argv[1] == "--without" else ()
        reason = decide(step, without)
    except Exception:  # noqa: BLE001  whatever goes wrong inside the guard, the step runs: except a browser step
        if not (isinstance(step, dict) and str(step.get("tool_name") or "").startswith("browser_")):
            return 0
        reason = UNSURE
    if reason is None:
        return 0
    sys.stderr.write(reason + "\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
