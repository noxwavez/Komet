"""A conversation as a Markdown text, for the person to keep: what was said by whom, and one line for each step KOMET took.

What a step printed or a page showed is not in it: that can be long, and hold what one does not want to pass on. It has the
same shape as `komet session export` in cli/komet.py, which is one file with no part of the hub in it and so has its own."""
import re

from .second import DONE as CHECKED

MARKS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")  # what drives a terminal or turns the order of the letters round


def as_markdown(title: str, items: list[dict]) -> str:
    out = ["# " + (" ".join(MARKS.sub("", title or "").split()) or "A conversation with KOMET"), ""]
    for item in items:
        kind, text = item["kind"], MARKS.sub("", item["text"]).strip()
        if kind == "user":
            out += ["## You", "", text, ""]
        elif kind == "assistant":
            out += [f"## KOMET's {item['who']}" if item.get("who") else "## KOMET", "", text, ""]
            if item.get("cut"):  # Stop ended it (komet/hub/halt.py)
                out += ["(Stopped here: this answer is not finished.)", ""]
        elif item.get("check"):  # KOMET's own request to itself (komet/hub/second.py): why a second answer follows
            out += [f"({CHECKED}.)", ""]
        elif kind in ("command", "file", "tool", "error") and text:
            out += [f"- {kind}: `" + " ".join(text.split()).replace("`", "'") + "`", ""]
    return "\n".join(out).rstrip() + "\n"


def file_name(title: str) -> str:
    """A name every file system takes, from the conversation's."""
    plain = " ".join(re.sub(r'[\\/:*?"<>|]', " ", MARKS.sub("", title or "")).split()).strip(". ")[:80].rstrip(". ")
    return (plain or "KOMET conversation") + ".md"
