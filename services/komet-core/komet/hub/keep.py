"""The hub's own copies of a conversation's files, kept where the agent cannot reach them.

The agent works in a folder inside the engine's container, and a wrong command there can remove files.
When a turn ends, komet-core asks the engine for an archive of the conversation's
folder and stores it under its own data folder, which the engine's container does not have. A few copies are
kept; one that holds nothing, or the same as the newest, is not stored, so an emptied folder never pushes out
the copies of what was there. Restoring puts a copy's files back into the folder: it overwrites, it deletes
nothing. The copies sit under data/core/hub with the hub's other data, the part of the KOMET home a backup covers.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import io
import json
import re
import shutil
import tarfile
import time
import weakref
import zlib
from pathlib import Path

from .engine import UUID, Engine, EngineError, relative

KEPT, MAX_COPY, MAX_UNPACKED, MAX_MEMBERS = 5, 200 * 1024 * 1024, 500 * 1024 * 1024, 5000
ACCOUNT = re.compile(r"[0-9a-f]{8,64}")
COPY = re.compile(r"[0-9]{10,14}")
MANIFEST = "archive_manifest.json"  # the engine adds this to the top of every archive; it is not the person's file


class KeepError(RuntimeError):
    pass


def _members(path: Path):
    """(path inside the conversation's folder, size, tar member) of each regular file in a copy; nothing else is trusted."""
    count = total = 0
    with tarfile.open(path, mode="r:gz") as archive:
        for member in archive:
            if not member.isfile():
                continue
            top, _, inner = member.name.partition("/")  # the archive's top folder is the conversation's own
            try:
                inner = relative(inner)
            except EngineError:
                continue
            if not top or inner == MANIFEST:
                continue
            count, total = count + 1, total + member.size
            if count > MAX_MEMBERS or total > MAX_UNPACKED:
                raise KeepError("That copy is too large to read.")
            yield inner, member.size, archive.extractfile(member)


def describe(path: Path) -> dict:
    """How many files a stored archive holds, their size, and a mark that is the same for the same content."""
    seen, size = [], 0
    for inner, length, handle in _members(path):
        digest = hashlib.sha256()
        while block := handle.read(1024 * 1024):
            digest.update(block)
        seen.append(inner.encode("utf-8") + b"\0" + digest.digest())
        size += length
    return {"files": len(seen), "size": size, "mark": hashlib.sha256(b"".join(sorted(seen))).hexdigest()}


class Keeper:
    def __init__(self, folder, engine: Engine, *, clock=time.time):
        self.folder, self.engine, self.clock = Path(folder), engine, clock
        self._busy: dict[str, asyncio.Task] = {}
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()

    def lock(self, conversation: str) -> asyncio.Lock:
        """Held while a copy is taken, and while files are deleted for good (komet/hub/lifetime.py): a copy begun before
        the deletion would otherwise bring the files back after it."""
        found = self._locks.get(conversation)
        if found is None:
            found = self._locks[conversation] = asyncio.Lock()
        return found

    def _home(self, account: str, conversation: str) -> Path:
        if not isinstance(account, str) or not ACCOUNT.fullmatch(account) or not isinstance(conversation, str) or not UUID.fullmatch(conversation):
            raise KeepError("That is not a conversation.")
        return self.folder / account / conversation

    def copies(self, account: str, conversation: str) -> list[dict]:
        """The kept copies, newest first: {id, at, files, size}."""
        out = []
        for note in sorted(self._home(account, conversation).glob("*.json"), reverse=True):
            try:
                data = json.loads(note.read_text(encoding="utf-8"))
                out.append({"id": note.stem, "at": float(data["at"]), "files": int(data["files"]), "size": int(data["size"]),
                            "mark": str(data["mark"])})
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return out

    def later(self, account: str, conversation: str, working_dir: str) -> None:
        """Take a copy in the background; one at a time for a conversation."""
        running = self._busy.get(conversation)
        if running is None or running.done():
            self._busy[conversation] = asyncio.get_running_loop().create_task(self._quietly(account, conversation, working_dir))

    async def _quietly(self, account: str, conversation: str, working_dir: str) -> None:
        try:
            await self.save(account, conversation, working_dir)
        except (KeepError, EngineError, OSError, tarfile.TarError):
            pass  # a copy that could not be taken is tried again when the next turn ends
        finally:
            self._busy.pop(conversation, None)

    async def save(self, account: str, conversation: str, working_dir: str) -> dict | None:
        """Store a copy of the folder as it is now. None when it holds no file or nothing changed since the newest copy."""
        home = self._home(account, conversation)
        async with self.lock(conversation):
            return await self._save(account, conversation, working_dir, home)

    async def _save(self, account: str, conversation: str, working_dir: str, home: Path) -> dict | None:
        home.mkdir(parents=True, exist_ok=True)
        incoming = home / "incoming.tmp"
        try:
            source = await self.engine.archive(working_dir)
            try:
                size = 0
                with incoming.open("wb") as out:
                    async for chunk in source.aiter_bytes():
                        size += len(chunk)
                        if size > MAX_COPY:
                            raise KeepError("The folder is too large to keep a copy of.")
                        out.write(chunk)
            finally:
                await source.aclose()
            found = await asyncio.to_thread(describe, incoming)
            kept = self.copies(account, conversation)
            if not found["files"] or (kept and kept[0]["mark"] == found["mark"]):
                return None
            name = str(int(self.clock() * 1000)).rjust(13, "0")
            incoming.replace(home / f"{name}.tar.gz")
            entry = {"at": self.clock(), **found}
            (home / f"{name}.json").write_text(json.dumps(entry), encoding="utf-8")
            for old in self.copies(account, conversation)[KEPT:]:
                (home / f"{old['id']}.tar.gz").unlink(missing_ok=True)
                (home / f"{old['id']}.json").unlink(missing_ok=True)
            return {"id": name, **entry}
        finally:
            incoming.unlink(missing_ok=True)

    async def restore(self, account: str, conversation: str, working_dir: str, copy) -> int:
        """Put a copy's files back into the folder (overwriting, deleting nothing). The number of files written."""
        if not isinstance(copy, str) or not COPY.fullmatch(copy):
            raise KeepError("There is no such copy.")
        path = self._home(account, conversation) / f"{copy}.tar.gz"
        if not path.is_file():
            raise KeepError("There is no such copy.")
        async with self.lock(conversation):
            if not path.is_file():  # it went while this waited
                raise KeepError("There is no such copy.")
            files = await asyncio.to_thread(lambda: [(inner, handle.read()) for inner, _, handle in _members(path)])
            for inner, data in files:
                await self.engine.write_file(working_dir, inner, data)
        return len(files)

    def without(self, account: str, conversation: str, names: set[str], old: set[str] = frozenset(), held: set[str] = frozenset()) -> bool:
        """Takes these files out of every kept copy. Of the copies named in `old` nothing stays but the files in `held`.
        A copy with no file left goes. One that cannot be read goes too: nobody could restore it, and it may hold them.
        False when one could not be written anew (a full disk, say): that one stays as it was."""
        whole = True
        home = self._home(account, conversation)
        for copy in self.copies(account, conversation):
            path, note, made = home / f"{copy['id']}.tar.gz", home / f"{copy['id']}.json", home / "smaller.tmp"
            try:
                kept = dropped = 0
                with tarfile.open(made, mode="w:gz") as out:
                    for inner, length, handle in _members(path):
                        if inner in names or (copy["id"] in old and inner not in held):
                            dropped += 1
                            continue
                        member = tarfile.TarInfo(f"{conversation}/{inner}")
                        member.size = length
                        out.addfile(member, handle or io.BytesIO())
                        kept += 1
                if kept and dropped:
                    entry = {"at": copy["at"], **describe(made)}
                    made.replace(path)
                    note.write_text(json.dumps(entry), encoding="utf-8")
            except (gzip.BadGzipFile, EOFError, zlib.error, tarfile.TarError, KeepError):
                kept = 0
            except OSError:
                whole = False
                continue
            finally:
                made.unlink(missing_ok=True)
            if not kept:
                path.unlink(missing_ok=True)
                note.unlink(missing_ok=True)
        return whole

    def forget(self, account: str, conversation: str) -> None:
        shutil.rmtree(self._home(account, conversation), ignore_errors=True)
