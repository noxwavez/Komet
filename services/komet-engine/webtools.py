#!/usr/bin/env python3
"""webtools.py <the conversation's folder> <the proxy>: web_search and web_pictures as tools of the agent.

They are the programs `web-search` and `web-pictures` (beside this image's other commands), offered over the Model Context
Protocol on standard input and output. Why not the commands alone: Gemma was told to type them in its terminal and went on
calling them as tools, was told "not found", and then wrote addresses from memory. The engine starts one of these for each
conversation that may use the internet (komet/hub/engine.py `web_tools`). The standard library only. It keeps nothing.
"""
import contextlib
import importlib.util
import io
import json
import os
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


def program(name):
    path = next(p for p in (os.path.join(place, name) for place in PLACES) if os.path.isfile(p))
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


def call(name, given, folder):
    if name not in [tool["name"] for tool in TOOLS]:
        raise LookupError(name)
    out = io.StringIO()
    try:
        os.chdir(folder)
        with contextlib.redirect_stdout(out):
            code = program(name.replace("_", "-")).main(words_of(name, given))
    except Exception as exc:  # noqa: BLE001  the agent is told, and goes on
        code = 1
        out.write(f"That did not work ({type(exc).__name__}). Tell the person so; do not make up a result.")
    return {"content": [{"type": "text", "text": out.getvalue().strip()}], "isError": code != 0}


def answer(asked, folder):
    """The answer to one request, or None when none is due."""
    method, number, params = asked.get("method"), asked.get("id"), asked.get("params") or {}
    if number is None:
        return None
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "komet-web", "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            result = call(params.get("name"), params.get("arguments"), folder)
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
    way_out(proxy)
    for line in sys.stdin:
        try:
            asked = json.loads(line)
        except ValueError:
            continue
        said = answer(asked, folder) if isinstance(asked, dict) else None
        if said is not None:
            sys.stdout.write(json.dumps(said) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
