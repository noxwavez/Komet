"""When the last backup of this KOMET was made, and which version it is, for Settings, System.

The backups are made on the computer (scripts/hub/komet-backup.sh). komet-core is given three small files to read,
in a folder it cannot write to, and learns nothing else from them: not where the backups are, not why one failed, and no
way to ask for one."""
from __future__ import annotations

import json
import math
import os
import re
import stat
from pathlib import Path


def _written(folder, name: str) -> dict:
    """What komet-hub.sh wrote in one small file; empty when it is not there or not what KOMET writes."""
    try:
        # Never followed and never waited for: a link or a pipe put in its place is as good as no file.
        handle = os.open(Path(folder) / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(handle, "rb") as file:
            data = json.loads(file.read(1024)) if stat.S_ISREG(os.fstat(file.fileno()).st_mode) else {}
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _time(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and 0 < value < 1e11


def last_backup(folder) -> dict | None:
    """{"made": seconds, "encrypted": yes or no}; None when none was noted or the file is not what KOMET writes."""
    data = _written(folder, "backup.json")
    made, encrypted = data.get("made"), data.get("encrypted")
    return {"made": int(made), "encrypted": encrypted} if _time(made) and type(encrypted) is bool else None


def daily_backup(folder) -> dict | None:
    """{"on": yes or no, "failed": seconds or 0}: whether daily backups are on, and when the last try failed if it did."""
    data = _written(folder, "daily.json")
    on, failed = data.get("on"), data.get("failed")
    return {"on": on, "failed": int(failed)} if type(on) is bool and (_time(failed) or (type(failed) is int and failed == 0)) else None


def version(folder) -> dict | None:
    """{"commit": short id, "date": its day, "installed": yes or no}: what `up` wrote when it started this KOMET."""
    data = _written(folder, "version.json")
    commit, date, installed = data.get("commit"), data.get("date"), data.get("installed")
    if not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{7,40}", commit) and type(installed) is bool
            and isinstance(date, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date)):
        return None
    return {"commit": commit, "date": date, "installed": installed}


def computer(folder) -> dict:
    """What `up` noted of this computer: {"system", "card", "driver": words, "card_mib": the card's memory}. {} from a KOMET before that."""
    data = _written(folder, "computer.json")
    words = {key: data[key] for key in ("system", "card", "driver") if isinstance(data.get(key), str) and len(data[key]) <= 200}
    return words | ({"card_mib": data["card_mib"]} if type(data.get("card_mib")) is int and data["card_mib"] >= 0 else {})
