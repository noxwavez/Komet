"""What KOMET is only just beginning, for the commands that stop or restart it (scripts/hub/komet-hub.sh, backup, remove).

They ask the engine how many conversations it is working in. Between a person's pressing Send and the engine's first
step the engine's answer is still nought, and so it is between a specialist's end and the message that reports it: a
restart in that moment cuts the person off all the same. komet-core knows of both, so it is asked too:

    python -m komet.hub.working        prints how many are beginning

It only reads. What a crash left behind in such a state must not hold up every update after it: each counts for a
short time only, and a time in the future counts for nothing."""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path

BEGINNING = 180.0  # a conversation being made: the engine's own answer takes seconds, a first one after a start longer
SENT = 20.0        # a message the engine has taken; from then on its own count has it
HANDED = 3600.0    # a hand-off that has not come to its end: a specialist may work long, and the row has only its beginning
MOVED = 600.0      # a conversation on its way into or out of a project, since its last stage: files are copied meanwhile


def _count(file: Path, question: str, values: tuple) -> int:
    try:
        with closing(sqlite3.connect(f"{file.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            return int(db.execute(question, values).fetchone()[0])
    except sqlite3.Error:  # no such file, or a store from before this column: it has nothing to say
        return 0


def beginning(folder, now: float | None = None) -> int:
    """How many conversations are being started, sent to, moved, or passed between KOMET and a specialist right now."""
    now, talks = time.time() if now is None else now, Path(folder) / "conversations.sqlite"
    return (_count(talks, "SELECT count(*) FROM conversations WHERE state='starting' AND created BETWEEN ? AND ?", (now - BEGINNING, now + 1))
            + _count(talks, "SELECT count(*) FROM conversations WHERE state<>'starting' AND turn='working' AND turned BETWEEN ? AND ?",
                     (now - SENT, now + 1))
            # `running` is the engine's to count: the specialist's own conversation is one of its own
            + _count(talks, "SELECT count(*) FROM handoffs WHERE state IN ('starting', 'stopping', 'reporting') AND created BETWEEN ? AND ?",
                     (now - HANDED, now + 1))
            # `tell` and `moved` are over: all that is left is a word to the model with the next message
            + _count(talks, "SELECT count(*) FROM moves WHERE stage NOT IN ('tell', 'moved') AND at BETWEEN ? AND ?", (now - MOVED, now + 1)))


if __name__ == "__main__":
    print(beginning(Path(os.environ.get("KOMET_DATA_DIR", "/data")) / "hub"))
