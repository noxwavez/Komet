"""What the hub page is given of an engine event: a small, fixed shape. Nothing else of an event leaves komet-core.

kinds: user, assistant, thought, command, output, file, tool, result, error, note. Texts are cut to a size the
page can hold; a cut text says so. System prompts, tool schemas, keys and engine paths are not passed on.
A command, a file step and a tool step also carry, when the engine has them: `title` (the few words the model gave the
step), `why` (what it was thinking before it) and, for a file, the text that was written or changed (`made`, or `was`
and `now`), so that the terminal panel can show each step as a thing of its own.
A note is KOMET's own fixed sentence about something the engine did (it summarised the earlier part).

A step of the agent's browser is a tool item with `browser: true` and a plain line ("open https://...", "click 3");
its result says where the browser is (`url`, `title`) when the engine told, and names the event that holds a picture
of the page (`shot`) when the agent took one. The picture itself is not passed on here: the page asks for it by that
name (komet/hub/app.py, .../shots/{event}).
"""
from __future__ import annotations

import json
import re

from .halt import STOPPED, UNFINISHED, lifted_cut, lifted_handoff
from .moves import lifted
from .projects import untold

TEXT, OUTPUT, LINE, WHY, CODE = 20_000, 12_000, 400, 6_000, 20_000
DONE = "KOMET did this step itself, so it is done."  # services/komet-engine/anew.py
SUMMARISED = "KOMET summarised the earlier part of this conversation to make room. It works from that summary now."
CUT = "\n[... cut ...]\n"


def _clip(text, limit: int, *, tail: bool = False) -> str:
    text = text if isinstance(text, str) else ""
    text = "".join(ch for ch in text if ch in "\n\t" or ch >= " ")
    if len(text) <= limit:
        return text
    return (CUT + text[-limit:]) if tail else (text[:limit] + CUT)


def _parts(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict) and isinstance(part.get("text"), str))
    return ""


def _item(event, kind: str, text: str, **more) -> dict:
    at = event.get("timestamp")
    return {"kind": kind, "at": at if isinstance(at, str) and len(at) <= 40 else "", "text": text, **more}


def _step(event: dict) -> dict:
    """What the model said about the step it takes: a few words, and its thinking before them. Only what there is."""
    more, title, why = {}, event.get("summary"), event.get("reasoning_content")
    # without a name of the model's the engine puts the tool and all it was given there: "file_editor: {...}"
    if isinstance(title, str) and title.strip() and not title.lstrip().startswith(f"{event.get('tool_name')}: {{"):
        more["title"] = " ".join(_clip(title, LINE).split())
    if isinstance(why, str) and why.strip():
        more["why"] = _clip(why.strip(), WHY)
    return more


def _written(action: dict) -> dict:
    """The text a file step writes: all of a new file, or what was there and what takes its place."""
    if action.get("command") == "create":
        return {"made": _clip(action.get("file_text"), CODE)}
    if action.get("command") == "str_replace":
        return {"was": _clip(action.get("old_str"), CODE), "now": _clip(action.get("new_str"), CODE)}
    if action.get("command") == "insert":
        return {"was": "", "now": _clip(action.get("new_str"), CODE)}
    return {}


def replaces(event) -> tuple[str, str] | None:
    """(the step's id, the text that was there) when KOMET's guard let a `create` replace a file this conversation wrote
    itself. The engine keeps what the guard said just before the step (services/komet-engine/anew.py)."""
    if not isinstance(event, dict) or event.get("kind") != "HookExecutionEvent" or event.get("tool_name") != "file_editor":
        return None
    if event.get("blocked") is True:
        return None
    try:
        said = json.loads(event.get("stdout") or "")
    except (TypeError, ValueError):
        return None
    step = event.get("action_id")
    good = isinstance(said, dict) and said.get("komet") == "replaces" and isinstance(said.get("was"), str) and isinstance(step, str)
    return (step, said["was"]) if good else None


def with_replaced(items: list[dict], was: str | None) -> list[dict]:
    """The items of a step that writes a file anew: shown as the change it is, not as one more new file."""
    if was is None:
        return items
    return [{**{key: value for key, value in item.items() if key != "made"}, "text": "replace " + item["text"].removeprefix("create "),
             "was": _clip(was, CODE), "now": item["made"]} if item["kind"] == "file" and "made" in item else item for item in items]


def _no_echo(command, text: str) -> str:
    """What a command printed, without the command itself. The engine's terminal types a command of several lines line by
    line and prints it back before anything else, so a script of 300 lines stood in the panel twice, run together with
    its result. Its lines are taken off the top while they are the command's own, in order; blank lines are lost on the
    way and a first letter is sometimes doubled or changed. When the top is not the command, nothing is taken."""
    if not isinstance(command, str) or "\n" not in command.strip():
        return text
    asked, said = [line.rstrip() for line in command.split("\n") if line.strip()], text.split("\n")
    at = taken = 0
    for number, line in enumerate(said):
        line = line.rstrip()
        if not line.strip() or line.strip() == ">":
            continue
        ahead = next((n for n in range(at, min(at + 3, len(asked))) if line in (asked[n], "> " + asked[n]) or line[1:] == asked[n]
                      or (len(line) > 8 and line[1:] == asked[n][1:])), None)
        if ahead is None:
            break
        at, taken = ahead + 1, number + 1
        if at == len(asked):
            break
    if at < min(2, len(asked)) or at < len(asked) - 2:  # not the whole of it: better twice than a line of the result lost
        return text
    return "\n".join(said[taken:]).lstrip("\n")


def _file_line(action: dict) -> str:
    command, path = action.get("command"), action.get("path")
    verb = {"create": "create", "str_replace": "edit", "insert": "edit", "view": "view", "undo_edit": "undo"}.get(command, "file")
    return _clip(f"{verb} {path if isinstance(path, str) else ''}".strip(), LINE)


EVENT_ID = re.compile(r"[0-9a-fA-F-]{8,64}")
_AT = re.compile(r"\A\s*<url>\s*(\S[^\n<]{0,2000}?)\s*</url>")


def _browser_line(tool: str, action: dict) -> str:
    """One plain line for a step of the agent's browser."""
    def of(key):
        value = action.get(key)
        return value if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    name = tool[len("browser_"):]
    line = {
        "navigate": f"open {of('url')}" + (" in a new tab" if action.get("new_tab") is True else ""),
        "click": f"click {of('index')}", "type": f"type \"{of('text')}\" into {of('index')}", "scroll": f"scroll {of('direction')}",
        "go_back": "go back", "get_content": "read the page", "list_tabs": "list the tabs",
        "get_state": "take a picture of the page" if action.get("include_screenshot") is True else "look at the page",
        "switch_tab": f"switch to tab {of('tab_id')}", "close_tab": f"close tab {of('tab_id')}",
        "get_storage": "read what the page keeps in the browser", "set_storage": "change what the page keeps in the browser",
        "start_recording": "start recording the page", "stop_recording": "stop recording the page",
    }.get(name, name.replace("_", " "))
    return _clip("browser: " + line.strip(), LINE)


def _browser_result(event: dict, tool: str, observation: dict, failed: bool) -> dict:
    """What a browser step came to: one short line, where the browser is when the engine said, and the picture's name."""
    text, more = _parts(observation.get("content")), {}
    if tool == "browser_get_state" and not failed:
        try:
            state = json.loads(text)
        except ValueError:
            state = None
        if isinstance(state, dict) and isinstance(state.get("url"), str):
            more["url"] = _clip(state["url"], LINE)
            title = state.get("title")
            more["title"] = _clip(title, LINE) if isinstance(title, str) else ""
            found = state.get("interactive_elements")
            things = f" ({len(found)} thing{'' if len(found) == 1 else 's'} to click or type into)" if isinstance(found, list) else ""
            text = f"at {more['url']}" + things
    elif tool == "browser_get_content" and not failed:
        at = _AT.match(text)
        if at:
            more["url"] = _clip(at.group(1), LINE)
            text = f"read {more['url']}"
    shot, key = observation.get("screenshot_data"), event.get("id")
    text = _clip(text, LINE)
    if isinstance(shot, str) and shot and isinstance(key, str) and EVENT_ID.fullmatch(key):
        more["shot"] = key
        text += "; picture taken"  # said in words too: the terminal command and the terminal panel show no picture
    return _item(event, "result", text, failed=failed, browser=True, **more)


def with_cut(items: list[dict], event: dict, text: str | None) -> list[dict]:
    """The items at the engine's mark of a stop, with the unfinished answer the hub kept for it (komet/hub/halt.py), if any."""
    if not text or event.get("kind") != "InterruptEvent":
        return items
    return [_item(event, "assistant", _clip(text, TEXT), cut=True), _item(event, "note", UNFINISHED)]


# KOMET's own tools (services/komet-engine/webtools.py)
WEB_LINES = {"web_search": "web search: ", "web_pictures": "web pictures: ", "make_document": "document: "}


def view(event) -> list[dict]:
    """The page items of one raw engine event (none for events the page has no use for)."""
    if not isinstance(event, dict):
        return []
    kind, source = event.get("kind"), event.get("source")
    if kind == "MessageEvent":
        text = _parts((event.get("llm_message") or {}).get("content"))
        if not text.strip():
            return []
        if source not in ("user", "agent"):  # the engine's own reminders to the model are neither's words
            return []
        if source == "user" and event.get("sender"):  # sent by another conversation (a specialist's report), not by the person
            return []
        if source == "user":  # what went along with it about the project and the folder is KOMET's words, not the person's
            text, told = untold(text)
            text, notes = lifted(text)
            for taken in (lifted_cut, lifted_handoff):
                text, more = taken(text)
                notes += more
            return [_item(event, "note", note) for note in notes] \
                + ([_item(event, "note", "KOMET was told this project's settings as they are now.")] if told else []) \
                + ([_item(event, "user", _clip(text, TEXT))] if text.strip() else [])
        return [_item(event, "assistant", _clip(text, TEXT))]
    if kind == "ActionEvent":
        out, action, tool = [], event.get("action"), event.get("tool_name")
        action = action if isinstance(action, dict) else {}
        thought = _parts(event.get("thought"))
        if thought.strip():
            out.append(_item(event, "thought", _clip(thought, TEXT)))
        if tool == "terminal":
            out.append(_item(event, "command", _clip(action.get("command"), TEXT), **_step(event)))
        elif tool == "file_editor":
            out.append(_item(event, "file", _file_line(action), **_step(event), **_written(action)))
        elif tool == "finish":
            message = action.get("message")
            if isinstance(message, str) and message.strip():
                out.append(_item(event, "assistant", _clip(message, TEXT)))
        elif isinstance(tool, str) and tool.startswith("browser_"):
            out.append(_item(event, "tool", _browser_line(tool, action), browser=True, **_step(event)))
        elif tool in WEB_LINES:
            given = action.get("data") if isinstance(action.get("data"), dict) else {}
            words = next((value for value in (given.get("file"), *given.values()) if isinstance(value, str)), "")
            out.append(_item(event, "tool", _clip(WEB_LINES[tool] + " ".join(words.split()), LINE), **_step(event)))
        else:
            given = action.get("data") if isinstance(action.get("data"), dict) else {}  # a tool the person added (komet/hub/tools.py)
            words = next((value for value in given.values() if isinstance(value, str) and value.strip()), "")
            line = str(tool or "tool") + (": " + " ".join(words.split()) if words else "")
            out.append(_item(event, "tool", _clip(line, LINE), **_step(event)))
        return out
    if kind == "ObservationEvent":
        observation, tool = event.get("observation"), event.get("tool_name")
        observation = observation if isinstance(observation, dict) else {}
        failed = observation.get("is_error") is True
        if tool == "terminal":
            code = observation.get("exit_code")
            failed = failed or (isinstance(code, int) and not isinstance(code, bool) and code != 0)
            printed = _no_echo(observation.get("command"), _parts(observation.get("content")))
            return [_item(event, "output", _clip(printed, OUTPUT, tail=True), failed=failed,
                          exit=code if isinstance(code, int) and not isinstance(code, bool) else None)]
        if tool == "finish":
            return []
        if isinstance(tool, str) and tool.startswith("browser_"):
            return [_browser_result(event, tool, observation, failed)]
        return [_item(event, "result", _clip(_parts(observation.get("content")), LINE), failed=failed)]
    if kind == "UserRejectObservation":  # a step that was not run: KOMET's guard refused it, or the person did
        reason = event.get("rejection_reason")
        if isinstance(reason, str) and reason.startswith(DONE):  # refused to the engine, but done (services/komet-engine/shortname.py)
            return [_item(event, "result", _clip(reason[len(DONE):].split(" Do not send this step again")[0].strip(), LINE), failed=False)]
        return [_item(event, "result", _clip("Not run. " + (reason if isinstance(reason, str) else ""), LINE).strip(), failed=True)]
    if kind == "Condensation":  # the summary itself is the model's working note and stays in the engine
        return [_item(event, "note", SUMMARISED)]
    if kind == "InterruptEvent":  # the person pressed Stop
        return [_item(event, "note", STOPPED)]
    if kind == "AgentErrorEvent" and str(event.get("error") or "").startswith("Tool call interrupted"):  # a step that Stop ended: no fault
        return [_item(event, "output" if event.get("tool_name") == "terminal" else "result", "Stopped before it had finished.", failed=True)]
    if kind in ("AgentErrorEvent", "ConversationErrorEvent"):
        return [_item(event, "error", _clip(event.get("error") or event.get("detail") or "The agent reported an error.", LINE))]
    return []


def shot(event) -> str | None:
    """The picture of a page an event holds, as the engine wrote it (base64), or None when it holds none."""
    if not isinstance(event, dict) or event.get("kind") != "ObservationEvent":
        return None
    tool, observation = event.get("tool_name"), event.get("observation")
    if not isinstance(tool, str) or not tool.startswith("browser_") or not isinstance(observation, dict):
        return None
    data = observation.get("screenshot_data")
    return data if isinstance(data, str) and data else None


def usage(event) -> dict | None:
    """How full the model's context was at its last call, from the engine's running count; None for other events.

    {"used": tokens the last call read and wrote, "of": the context the engine was told}. The engine's count
    was about an eighth below the model server's own on the laptop, so this is a guide, not a measurement.
    """
    if not isinstance(event, dict) or event.get("kind") != "ConversationStateUpdateEvent" or event.get("key") != "stats":
        return None
    try:
        counts = event["value"]["usage_to_metrics"]["agent"]["accumulated_token_usage"]
        used, window = counts["per_turn_token"], counts["context_window"]
    except (KeyError, TypeError):
        return None
    if not all(isinstance(n, int) and not isinstance(n, bool) for n in (used, window)) or used < 0 or window <= 0:
        return None
    return {"used": used, "of": window}
