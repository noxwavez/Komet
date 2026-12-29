#!/usr/bin/env python3
"""webtools.py <the conversation's folder> <the proxy, or ->: web_search, web_pictures and make_document as tools of the agent.

They are the programs `web-search`, `web-pictures` and `make-document` (beside this image's other commands), offered over the Model Context
Protocol on standard input and output. Why not the commands alone: Gemma was told to type them in its terminal and went on
calling them as tools, was told "not found", and then wrote addresses from memory. The engine starts one of these for each
conversation (komet/hub/engine.py `web_tools`); without the internet, "-", it has make_document alone. The standard library only. It keeps nothing.
"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
from importlib.machinery import SourceFileLoader

PLACES = ("/usr/local/bin", os.path.dirname(os.path.abspath(__file__)))
TOOLS = [
    {"name": "web_search",
     "description": "Search the web. Answers with pages: title, address, date and the lines that fit. Use it whenever something has to be looked up.",
     "inputSchema": {"type": "object", "required": ["query"], "properties": {
         "query": {"type": "string", "description": "What to look for, in a few words. Nothing private: the words leave this computer."}}}},
    {"name": "web_pictures",
     "description": "Get real pictures from the web, saved as files in the current folder: to show in an answer, or to put in a Word, PowerPoint, "
                    "Excel or PDF file or a web page. Answers with each file's name, what it shows, its credit, and how to use it.",
     "inputSchema": {"type": "object", "required": ["what"], "properties": {
         "what": {"type": "string", "description": "What the pictures show, in 1 to 4 words; or the address of a page or picture you have seen."},
         "count": {"type": "integer", "minimum": 1, "maximum": 8, "description": "How many; 3 when left out."}}}},
]
CHECKS = ("Before you tell me that it is done", "Take a second look at what")  # KOMET's own requests (komet/hub/second.py), not the person's
FRONT = ("title", "author", "institution", "course", "instructor", "date")
NOT_GIVEN = "Only what the person told you; leave it out otherwise."
PAPER = {
    "name": "make_document",
    "description": "Make a Word or PDF document of text (essay, paper, report, letter) from Markdown. It does the whole layout, APA and MLA "
                   "too, and answers with what it measured: words, format, sources, links. Use it for every such document instead of a program "
                   "of your own. To correct the document call it again with `replace` and `with`; to make it longer, with `add`.",
    "inputSchema": {"type": "object", "required": [], "properties": {
        "file": {"type": "string", "description": "The document's name, like essay.docx or essay.pdf. Left out: the last one."},
        "text": {"type": "string", "description": "The whole text as Markdown: `## Heading`, paragraphs, lists, tables, "
                                                  "`![what it shows](picture.jpg)`. No title page. Sources are cited as (Name, year), "
                                                  "in MLA as (Name page), and stand under "
                                                  "`## References`, "
                                                  "one paragraph each. "
                                                  "Leave `text` out to make the document again from its .md file."},
        "add": {"type": "string", "description": "Instead of `text`, when more is needed: new sections or paragraphs as Markdown, put into the text "
                                                 "that is there, before its conclusion or after the heading named in `after`."},
        "after": {"type": "string", "description": "With `add`: the heading of the section the new text goes to the end of."},
        "replace": {"type": "string", "description": "To correct the text that is there: the words to change, copied exactly; one sentence is enough."},
        "with": {"type": "string", "description": "With `replace`: what stands there instead; empty to take it out."},
        "style": {"type": "string", "enum": ["plain", "apa", "mla"], "description": "apa or mla when it was asked for."},
        "words": {"type": "integer", "description": "How many words were asked for, if a number was."},
        "title": {"type": "string"}, **{name: {"type": "string", "description": NOT_GIVEN} for name in FRONT[1:]}}}}


def place_of(name):
    return next(p for p in (os.path.join(place, name) for place in PLACES) if os.path.isfile(p))


def with_front(text, given):
    """The Markdown with what the title page says at its top, between two `---` (make-document reads it there)."""
    held, lines = {}, text.lstrip("\n").split("\n")
    if lines[0].strip() == "---" and "---" in [line.strip() for line in lines[1:40]]:
        end = [line.strip() for line in lines].index("---", 1)
        held = {line.partition(":")[0].strip().lower(): line.partition(":")[2].strip() for line in lines[1:end] if ":" in line}
        lines = lines[end + 1:]
    held |= {name: " ".join(given[name].split()) for name in FRONT if isinstance(given.get(name), str) and given[name].strip()}
    return "\n".join((["---", *(f"{name}: {value}" for name, value in held.items()), "---"] if held else []) + lines)


LAST, LISTED = r"(in )?(conclusions?|summary|closing)\b.*", r"(references|reference list|works cited|bibliography|sources):?"


def cut_out(text, ending):
    """(the Markdown without its section of that name, that section without its heading), or None: there is none."""
    lines = text.split("\n")
    heads = [index for index, line in enumerate(lines) if re.match(r"#{1,6}\s", line)]
    first = next((index for index in heads if re.fullmatch(ending, re.sub(r"^#+\s*|\s*#*$", "", lines[index]).strip("* ").lower())), None)
    if first is None:
        return None
    end = next((index for index in heads if index > first), len(lines))
    return "\n".join(lines[:first] + lines[end:]), "\n".join(lines[first + 1:end])


def one_list(text):
    """The text with one list of sources, each source in it once: the model puts a second list under the first."""
    listed = []
    while found := cut_out(text, LISTED):
        text, entries = found
        listed.append([line.strip() for line in entries.split("\n") if line.strip()])
    if len(listed) < 2:
        return None
    kept_lines = {}
    for line in (line for entries in listed for line in entries):
        address = re.search(r"https?://\S+", line)
        kept_lines.setdefault(address[0].rstrip("./").lower() if address else line, line)
    return text.rstrip("\n") + "\n\n## {}\n\n" + "\n\n".join(kept_lines.values()) + "\n"


def ends_last(text):
    """The text with its conclusion after every other section but the sources. Seen on the laptop: in two of three essays the
    sections that made them long enough stood behind it."""
    if not (found := cut_out(text, r"(in )?conclusions?")) or not found[1].strip() or cut_out(found[0], r"(in )?conclusions?"):
        return text
    rest, sources = found[0], ""
    if last := cut_out(rest, LISTED):
        rest, sources = last[0], f"\n\n## {'Works Cited' if re.search(r'^#+ *works cited', text, re.I | re.M) else 'References'}\n\n{last[1].strip()}"
    if text.index(found[1]) > max((text.index(line) for line in re.findall(r"^#+ .*$", rest, re.M)), default=-1):
        return text  # it is last already
    return f"{rest.rstrip()}\n\n## Conclusion\n\n{found[1].strip()}{sources}\n"


def joined(text, more):
    """(text, more) with each section of `more` that the text has already put into that one: in its place when it says much of the
    same again, at its end when it says something else. The model sends a section again to correct it."""
    for part in re.findall(r"^#+ .*\n(?:(?!#).*(?:\n|\Z))*", more, re.M):
        head, _, new = part.partition("\n")
        same_head = re.escape(re.sub(r"^#+\s*|\s*#*$", "", head).strip("* ").lower())
        there = cut_out(text, same_head)
        if there is None or not new.strip() or re.fullmatch(f"{LAST}|{LISTED}", re.sub(r"^#+\s*", "", head).strip("* ").lower()):
            continue
        said, says = ({one.strip() for one in re.split(r"(?<=[.!?])\s+", section) if len(one) > 30} for section in (there[1], new))
        again = said and len(said & says) >= 0.3 * len(said)
        section = new.strip() if again else there[1].strip() + "\n\n" + new.strip()
        lines = text.split("\n")
        at = next(index for index, line in enumerate(lines)
                  if re.match(r"#+\s", line) and re.fullmatch(same_head, re.sub(r"^#+\s*|\s*#*$", "", line).strip("* ").lower()))
        end = next((index for index in range(at + 1, len(lines)) if re.match(r"#{1,6}\s", lines[index])), len(lines))
        text, more = "\n".join([*lines[:at + 1], "", section, "", *lines[end:]]), more.replace(part, "")
    return text, more


def added(text, more, after):
    """The Markdown with more in it: at the end of the section `after`, or before the conclusion, or before the sources. What is
    there once stays there once. Seen on the laptop: an essay with two conclusions, and KOMET could not get one out again."""
    text, more = joined(text, more)
    there = {line.strip() for line in text.split("\n") if len(line) > 80}
    more = "\n".join(line for line in more.split("\n") if line.strip() not in there and not re.fullmatch(r"#+ (A new|Its) heading", line.strip()))
    more = re.sub(r"^#+ .*\n\s*(?=#|\Z)", "", more, flags=re.M)  # a heading whose paragraphs were there already
    if (new := cut_out(more, LISTED)) and cut_out(text, LISTED):
        more, there = new[0], {line.strip() for line in text.split("\n")}
        text = added(text, "\n\n".join(line for line in new[1].split("\n") if line.strip() and line.strip() not in there), "\0sources")
    if cut_out(more, LAST) and (old := cut_out(text, LAST)):
        text = old[0]
    if not more.strip():
        return text
    lines = text.rstrip("\n").split("\n")
    heads = [(index, re.sub(r"^#+\s*|\s*#*$", "", line).strip("* ").lower()) for index, line in enumerate(lines) if re.match(r"#{1,6}\s", line)]
    named = after.strip("#* ").lower() if isinstance(after, str) else ""
    named = next((head for _, head in heads if re.fullmatch(LISTED, head)), "") if named == "\0sources" else named
    at = next((next((later for later, _ in heads if later > index), len(lines)) for index, head in heads if named and head == named), None)
    for ending in (LAST, LISTED):
        at = next((index for index, head in heads if re.fullmatch(ending, head)), None) if at is None else at
    at = len(lines) if at is None else at
    return "\n".join([*lines[:at], "", more.strip("\n"), "", *lines[at:]])


ENOUGH = "Add nothing more: correct single sentences with `replace` and `with`."


def body(text):
    """How many words a text has as they are counted for a person: without what the title page says and the list of sources."""
    found = cut_out(re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S), LISTED)
    return len(re.findall(r"\S*\w\S*", found[0] if found else re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)))


def fitting(text, more, after, least):
    """(the text with as many paragraphs of `more` as the length asked for has room for, whether some were left out). Seen on
    the laptop: three hundred words were missing, the model added fifteen hundred and could not get them out again."""
    whole = added(text, more, after)
    if not least or body(whole) <= 1.1 * least or body(whole) <= body(text):
        return whole, False
    sources = cut_out(more, LISTED)
    parts, taken = re.split(r"\n\s*\n", (sources[0] if sources else more).strip()), text
    for count in range(1, len(parts) + 1):
        longer = added(text, "\n\n".join(parts[:count]), after)
        if body(longer) > 1.08 * least and body(taken) >= 0.9 * least:  # one long paragraph is better than a text that is too short
            break
        taken = longer
    return added(taken, "## References\n\n" + sources[1], None) if sources and taken != text else taken, True


KEPT = "/tmp/komet-texts"  # noqa: S108  the text each document was made from last, so that a shorter one can be undone


def kept(source):
    return f"{KEPT}/{hashlib.sha256(source.encode()).hexdigest()}.md"


def length(asked, words):
    """How many words the text is to have. The person's own number counts. Seen on the laptop: the model gave the length it had
    reached as the one asked for."""
    with contextlib.suppress(Exception):
        if found := program("check-document").wanted(asked, "word"):
            return found[0] or int(found[1] / 1.15)
    return int(words) if isinstance(words, (int, float)) and not isinstance(words, bool) and words > 0 else None


def corrected(text, old, new):
    """The text with `new` for `old`, or (why not,). Without `new` (sections to add came instead) it stays."""
    if new is None:
        return text
    if (here := os.path.dirname(os.path.abspath(__file__))) not in sys.path:
        sys.path.insert(0, here)
    import shortname
    changed = shortname.anew.edited(text, {"command": "str_replace", "path": "a.md", "old_str": old, "new_str": new})
    return changed if changed is not None else (shortname.parts_at(text, old, "replace"),)


def like(path, folder):
    """The call that adds, written out: told only of `add`, the model gave it to the file editor, which has none, until it was stuck."""
    return (f"Too few words: write new sections on what is not in it yet and call the tool make_document (not file_editor) like this: "
            f'{{"file": "{os.path.relpath(path, folder)}", "add": "## Its heading\\n\\nThe new paragraphs."}}.')


def shorter(text, source, least, call):
    """Why a new text does not take the place of the last one: that was too short already, and this one is shorter still. Seen on
    the laptop: asked for 500 words more, the model wrote the whole essay anew and came back with 400 less."""
    with open(kept(source), encoding="utf-8") as file:
        was = file.read()
    has, brings = (len(re.findall(r"\w+", one)) for one in (was, text))
    if least and body(was) >= 0.9 * least and body(text) > 1.1 * least and body(text) > 1.1 * body(was):  # a sentence more is a correction
        return (f"Not done: the document is long enough ({body(was):,} words, {least:,} are asked for), and this would make it {body(text):,}. "
                f"It stays as it was. {ENOUGH}")
    if not least or has >= least or brings >= 0.9 * has:
        return None
    with open(source, "w", encoding="utf-8") as file:
        file.write(was)
    name = os.path.basename(source)
    return (f"Not done: this text has {brings:,} words, the one before had {has:,}, and {least:,} are asked for. The one before is in {name} again: "
            f"keep it. About {least - has:,} words are missing. {call}")


def asked_of(chat):
    """What the person wrote in this conversation, from the engine's record of it. The model often leaves out how long the text was
    to be, or that APA was asked for, and then nothing would hold the document against it."""
    said = []
    with contextlib.suppress(Exception):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import anew
        record = f"{anew.RECORDS}/{re.sub(r'[^0-9a-f]', '', chat)}"
        for name in anew.events(record):
            event = anew.read(record, name, b"MessageEvent")
            if event.get("kind") == "MessageEvent" and event.get("source") == "user" and not event.get("sender"):
                text = "\n".join(part.get("text", "") for part in event["llm_message"]["content"] if part.get("type") == "text")
                if not text.startswith(CHECKS):
                    said.append(text)
    return "\n".join(said)[-12_000:]


def paper(given, folder, chat=""):
    """make_document: (what the agent is told, whether it failed)."""
    given = given if isinstance(given, dict) else {}
    name = str(given.get("file") or "").strip()
    if not name and isinstance(given.get("text"), str):  # it forgot the name: the whole text is not sent back for that
        name = "_".join(re.findall(r"\w+", str(given.get("title") or ""))[:8]) or "document"
    elif not name:  # more for the one made last
        made = [one.path for one in os.scandir(folder) if one.name.endswith(".md") and os.path.isfile(kept(one.path))]
        name = os.path.basename(max(made, key=os.path.getmtime))[:-3] + ".docx" if made else ""
    name = name if re.search(r"\.(docx|pdf)$", name, re.I) else re.sub(r"\.\w{1,4}$", "", name) + ".docx"
    path = os.path.normpath(os.path.join(folder, name))
    parent, last = os.path.split(path)
    if not path.startswith(folder.rstrip("/") + "/") or os.path.realpath(parent) != parent or last.startswith("."):
        return "Give `file` as a name in the current folder, like essay.docx.", True
    source, text = re.sub(r"\.\w+$", ".md", path), given.get("text")
    left = os.path.relpath(source, folder)
    if isinstance(text, str) and text.strip():
        if os.path.exists(source) and not os.path.exists(path):
            with open(source, encoding="utf-8", errors="replace") as file:
                if file.read().strip() != text.strip():
                    return f"There is a {left} already. Leave `text` out to make the document from it, or give `file` another name.", True
    elif os.path.isfile(source):
        with open(source, encoding="utf-8", errors="replace") as file:
            text = file.read()
    else:
        return "Give the document's whole text in `text`, as Markdown.", True
    more, old, missed = given.get("add"), given.get("replace"), ""
    more = more if isinstance(more, str) and more.strip() else None
    if more is None and isinstance(given.get("text"), str) and os.path.isfile(source) and os.path.isfile(kept(source)):
        both = []
        for one in (source, kept(source)):
            with open(one, encoding="utf-8", errors="replace") as file:
                both.append(file.read())
        was = max(both, key=body)  # the one beside the document may have been changed since, or written over with less
        asks = asked_of(chat) if chat else ""
        if body(text) < 0.4 * body(was) and re.match(r"\s*#", text) and body(was) < 0.9 * (length(asks, given.get("words")) or 0):
            text, more = was, text  # seen on the laptop, four times in a row: the new sections given as the whole text of one that is too short
    if isinstance(old, str) and old.strip():
        changed = corrected(text, old, given["with"] if isinstance(given.get("with"), str) else "" if more is None else None)
        if isinstance(changed, tuple):
            missed = f"Nothing was changed there: the words in `replace` are not in the document. {changed[0]}"
            if more is None:
                return missed, True
        else:
            text = changed
    asked, words = asked_of(chat) if chat else "", given.get("words")
    words = int(words) if isinstance(words, (int, float)) and not isinstance(words, bool) and words > 0 else None
    least = length(asked, words)
    words = words if least == words else None
    if more is not None:
        was, (text, cut) = text, fitting(text, more, given.get("after"), least)
        if text == was and cut and not (old and not missed):
            return f"Not done: the document is long enough as it is ({body(text):,} words, {least:,} are asked for). {ENOUGH}", True
        missed += (" " if missed else "") + (f"Only as much of `add` was taken as fits {least:,} words. {ENOUGH}" if cut else "")
    if one := one_list(text):
        text = one.replace("## {}", "## " + ("Works Cited" if re.search(r"^#+ *works cited", text, re.I | re.M) else "References"))
    text = ends_last(text)
    if os.path.isfile(source) and os.path.isfile(kept(source)):
        with contextlib.suppress(Exception):
            if reason := shorter(text, source, least, like(path, folder)):
                return reason, True
    os.makedirs(parent, exist_ok=True)
    style = str(given.get("style") or "").lower()
    if style not in ("apa", "mla"):
        style = next((one for one in ("apa", "mla") if re.search(rf"\b{one.upper()}\b", asked)), "")
    options = (["--style", style] if style else []) + (["--asked", base64.b64encode(asked.encode("utf-8", "replace")).decode()] if asked else [])
    if words:
        options += ["--words", f"{words}:{words}"]
    fresh = source + ".part"
    try:
        with open(fresh, "w", encoding="utf-8") as file:
            file.write(with_front(text, given))
        done = subprocess.run([sys.executable, place_of("make-document"), fresh, path, "--called", os.path.basename(source), *options], cwd=folder,
                              capture_output=True, text=True, timeout=170)
        if done.returncode == 0:
            os.replace(fresh, source)
            os.makedirs(KEPT, mode=0o700, exist_ok=True)
            shutil.copyfile(source, kept(source))
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(fresh)
    if done.returncode != 0:
        return (done.stderr.strip().splitlines() or ["The document could not be made."])[-1], True
    missed = f"\n{missed}" if missed else ""
    more = (f"\nPut right what is a PROBLEM now, before you answer. {like(path, folder)} Anything else: call make_document with `file`, `replace` "
            "(a sentence that is there, copied exactly) and `with` (what stands there instead), once for each correction."
            if "PROBLEM" in done.stdout else "")
    return done.stdout.replace(folder.rstrip("/") + "/", "").strip() + f"\nIts text is in {left}." + missed + more, False


def program(name):
    path = place_of(name)
    loader = SourceFileLoader(name.replace("-", "_"), path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    sys.dont_write_bytecode = True
    loader.exec_module(module)
    return module


def words_of(name, given):
    """What the command would be given. A model sometimes names a field its own way: the one text there is, is meant."""
    given = given if isinstance(given, dict) else {}
    text = given.get("query" if name == "web_search" else "what")
    if not isinstance(text, str):
        text = next((value for value in given.values() if isinstance(value, str)), "")
    count = given.get("count")
    many = [str(min(8, max(1, int(count))))] if name == "web_pictures" and isinstance(count, (int, float)) and not isinstance(count, bool) else []
    return [text, *many] if text.strip() else []


def call(name, given, folder, chat=""):
    if name not in [tool["name"] for tool in (*TOOLS, PAPER)]:
        raise LookupError(name)
    if name == "make_document":
        try:
            text, failed = paper(given, folder, chat)
        except (OSError, subprocess.SubprocessError) as exc:
            text, failed = f"The document was not made ({type(exc).__name__}). Tell the person so.", True
        return {"content": [{"type": "text", "text": text}], "isError": failed}
    out = io.StringIO()
    try:
        os.chdir(folder)
        with contextlib.redirect_stdout(out):
            code = program(name.replace("_", "-")).main(words_of(name, given))
    except Exception as exc:  # noqa: BLE001  the agent is told, and goes on
        code = 1
        out.write(f"That did not work ({type(exc).__name__}). Tell the person so; do not make up a result.")
    return {"content": [{"type": "text", "text": out.getvalue().strip()}], "isError": code != 0}


def answer(asked, folder, web=True, chat=""):
    """The answer to one request, or None when none is due."""
    method, number, params = asked.get("method"), asked.get("id"), asked.get("params") or {}
    if number is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "komet-web", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": [*TOOLS, PAPER] if web else [PAPER]}
    elif method == "tools/call":
        try:
            result = call(params.get("name"), params.get("arguments"), folder, chat)
        except LookupError:
            return {"jsonrpc": "2.0", "id": number, "error": {"code": -32602, "message": "There is no such tool."}}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": number, "error": {"code": -32601, "message": "Not known here."}}
    return {"jsonrpc": "2.0", "id": number, "result": result}


def way_out(proxy):
    os.environ["HTTPS_PROXY"] = os.environ["HTTP_PROXY"] = os.environ["https_proxy"] = os.environ["http_proxy"] = proxy  # the engine passes none on


def main(argv):
    folder, proxy = argv
    chat = "@" + os.path.basename(folder.rstrip("/"))
    with contextlib.suppress(ImportError):  # a conversation from before its tools could be chosen, and now they were
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import toolbox
        if toolbox.was_chosen(chat):
            return toolbox.serve(folder, proxy, chat)
    web = proxy != "-"
    if web:
        way_out(proxy)
    for line in sys.stdin:
        try:
            asked = json.loads(line)
        except ValueError:
            continue
        said = answer(asked, folder, web, chat) if isinstance(asked, dict) else None
        if said is not None:
            sys.stdout.write(json.dumps(said) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
