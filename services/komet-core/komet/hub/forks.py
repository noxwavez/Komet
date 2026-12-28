"""Fork chat: a conversation copied with everything said in it, to go on from in another way while the first stays as it is.

What a fork is given: the original's messages, steps and answers (all, up to and with one of KOMET's answers, or up to
before one of the person's messages: that is how Try again and Edit ask once more and lose nothing), the
tools it began with, and outside a project a folder of its own with a copy of the files as they are at that moment.
Inside a project the folder is the project's, as for every conversation there. How the copy is laid down is in
services/komet-engine/copychat.py.

What a fork is not given: the copied history is read, never carried out. A note KOMET asked to remember, a task it
asked for and a hand-off to a specialist were dealt with in the original, so the hub reads the fork's events up to the
last copied one without acting on any (`_Events` in komet/hub/app.py). It does not lean on the original's own records
for that: those go when the original is deleted, and the fork is to stay as quiet then."""
import json

_THEN = " The files in the current folder are as they were when it was copied and may be newer than what was said so far: look before you " \
        "rely on them.]"
COPIED = "[KOMET: this conversation was copied from another one, up to here." + _THEN
COPIED_WAS = "[KOMET: this conversation was copied from another one at the answer above." + _THEN  # as it was worded at first; still in histories


def told_of(extra: dict, seen: set[str]) -> str:
    """What the page showed at the copied events beside the engine's own words (`_Events.extra`), to be kept with the fork."""
    return json.dumps({key: value for key, value in extra.items() if key in seen}, ensure_ascii=False)


def past_of(row: dict | None) -> tuple[str, dict] | None:
    """(the last copied event, what to show at the copied ones) of a fork's row; None for a conversation that is none."""
    if row is None or not row["last"]:
        return None
    try:
        kept = json.loads(row["kept"])
    except ValueError:
        kept = {}
    return row["last"], kept if isinstance(kept, dict) else {}


def fork_title(title: str, room: int) -> str:
    """`<title> (fork)`, the title cut where the two would be too long for a name."""
    end = " (fork)"
    return (title if len(title) + len(end) <= room else title[: room - len(end) - 1].rstrip() + "…") + end


def with_model(agent, now: dict) -> dict | None:
    """The original's agent (its tools and what it was told when it began) with the model as the hub reaches it now: the
    engine gives no key out, so the copy's own words about the model are not usable. None when it cannot be read."""
    if not isinstance(agent, dict) or not isinstance(agent.get("tools"), list):
        return None
    out = {**agent, "llm": now["llm"]}
    out["condenser"] = now["condenser"]
    return out
