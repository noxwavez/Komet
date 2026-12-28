"""What a person has chosen about how KOMET's page behaves: a few named choices per account, held by komet-core.

The page keeps nothing in the browser, so a choice made in one window is there in the next and after signing
in again. Almost every choice has a fixed list of values and the first of each list is what holds until the person
chooses; a name or a value that is not on the lists is refused, never stored. None of these choices changes
what KOMET may do: they are about how the page looks, what it shows of the work, how KOMET speaks to the person,
and whether it checks a program it wrote a second time. A choice kept from an
earlier KOMET that is no longer on the lists is passed over, not an error.

Three are the person's own words (WORDS): what to call them, the line on the opening page, and what KOMET should know or
keep to in every new conversation. They are length-limited text, given to the agent as the person's wishes (`wishes`).

One thing kept here is not a choice from a list: the project the page was showing (`project`), so that a reload
comes back to it. It is a project's id or nothing; whether the account still has such a project is asked where
the projects are kept (komet/hub/app.py), not here.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from pathlib import Path

CHOICES: dict[str, tuple] = {
    "theme": ("dark", "grey", "light", "system", "black", "paper", "forest", "plum"),   # "system": dark or light as the computer is set
    "text": ("normal", "small", "large"),        # how large the page is written
    "accent": ("theme", "teal", "blue", "violet", "pink", "red", "orange", "gold", "green", "plain"),  # what stands out
    "font": ("sans", "serif", "mono", "round"),  # the page's letters, from the fonts the computer has
    "width": ("normal", "narrow", "wide"),       # how wide a conversation is
    "spacing": ("normal", "tight", "airy"),      # the room between its parts
    "bubble": ("round", "square", "line", "colour"),  # how what the person said is drawn
    "orb": ("sphere", "ring", "wave", "galaxy"),  # the moving figure
    "terminal": ("theme", "night", "green", "amber", "paper"),  # the terminal panel's own colours
    "code": ("folded", "open"),                  # long code in the terminal panel
    "length": ("normal", "short", "long"),       # how much KOMET writes in an answer
    "tone": ("normal", "warm", "direct", "playful", "formal", "teacher"),  # how it speaks
    "motion": ("full", "calm", "off"),           # the sphere: free, slow, or not shown
    "work": ("auto", "open", "closed"),          # the terminal and files beside the conversation
    "steps": ("folded", "open", "hidden"),       # what KOMET did before it answered, in the conversation itself
    "thoughts": (True, False),                   # what KOMET says to itself between steps
    "recheck": (True, False),                    # KOMET checks a program it wrote a second time (komet/hub/second.py)
    "dictate": (True, False),                    # the microphone in the message box, where this computer has the speech service
    "enter": ("send", "newline"),                # what the Enter key does in the message box
}
PLACES: dict[str, str] = {"project": ""}  # where the page was: the id of the project it showed, "" for none
WORDS: dict[str, int] = {"called": 40, "greeting": 80, "about": 1500}  # the person's own words, and the most characters of each
_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")  # as komet/hub/store.py makes them
_SCHEMA = "CREATE TABLE IF NOT EXISTS settings (account TEXT PRIMARY KEY, choices TEXT NOT NULL)"


class SettingsRefused(ValueError):
    pass


def _fits(key, value) -> bool:
    """A value of the list, of the list's own type: True is not 1 and "true" is not True. A place: an id, or nothing."""
    if key in WORDS:
        return isinstance(value, str) and len(value) <= WORDS[key] and all(ch >= " " or (ch == "\n" and key == "about") for ch in value)
    if key in PLACES:
        return isinstance(value, str) and (value == "" or _ID.fullmatch(value) is not None)
    return key in CHOICES and any(value == allowed and type(value) is type(allowed) for allowed in CHOICES[key])


class SettingsStore:
    def __init__(self, path):
        self._first = {key: values[0] for key, values in CHOICES.items()} | PLACES | dict.fromkeys(WORDS, "")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._db.execute(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _kept(self, account: str) -> dict:
        row = self._db.execute("SELECT choices FROM settings WHERE account=?", (account,)).fetchone()
        try:
            kept = json.loads(row[0]) if row else {}
        except ValueError:
            kept = {}
        return {key: value for key, value in kept.items() if _fits(key, value)} if isinstance(kept, dict) else {}

    def get(self, account: str) -> dict:
        """Every choice of the account: what it chose, and the first of the list for what it has not."""
        with self._lock:
            return self._first | self._kept(account)

    def put(self, account: str, change) -> dict:
        """Take some choices; all of them or none. The account's choices afterwards."""
        if not isinstance(change, dict) or not change:
            raise SettingsRefused("Name a setting and what it should be.")
        for key, value in change.items():
            if key not in CHOICES and key not in PLACES and key not in WORDS:
                raise SettingsRefused("That is not one of KOMET's settings.")
            if not _fits(key, value):
                raise SettingsRefused("That setting cannot be set to that.")
        with self._lock:
            kept = self._kept(account) | change
            self._db.execute("INSERT INTO settings (account, choices) VALUES (?,?) ON CONFLICT(account) DO UPDATE SET choices=excluded.choices",
                             (account, json.dumps(kept, sort_keys=True)))
            return self._first | kept


LENGTHS = {"short": "Keep answers short: the result first, a few sentences, no recap.",
           "long": "Give full answers: explain the reasoning, the alternatives and the details."}
TONES = {"warm": "Speak warmly and encouragingly.", "direct": "Speak plainly and directly, without pleasantries.",
         "playful": "Speak with light humour where it fits.", "formal": "Speak formally and precisely.",
         "teacher": "Speak like a patient teacher: say why, and define a term the first time it is used."}


def wishes(chosen: dict) -> str:
    """What a new conversation is told of how the person wants to be spoken to; "" when nothing was chosen. It is about
    manner only: the person's own words are quoted as theirs, below KOMET's rules, and widen nothing KOMET may do."""
    lines = [line for line in (LENGTHS.get(chosen.get("length")), TONES.get(chosen.get("tone"))) if line]
    if chosen.get("called", "").strip():
        lines.insert(0, f"The person likes to be called {chosen['called'].strip()}.")
    if chosen.get("about", "").strip():
        lines += ["What the person wrote about themselves and how they like things done:", chosen["about"].strip()]
    head = "HOW THE PERSON LIKES IT (their choices in Settings; the documents and code you make follow the task, not this)"
    return "\n".join([head, *lines]) if lines else ""
