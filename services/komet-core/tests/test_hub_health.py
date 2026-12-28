"""Is KOMET well: what komet-core sees (komet/hub/health.py), what only just begins (working.py), and `komet-hub.sh check`.

The script runs with stand-ins for docker, systemctl and df: what is tested is what it says about each trouble and what
it ends with. Docker itself is a stand-in."""
import asyncio
import json
import shutil
import sqlite3
import stat
import subprocess
import time

import httpx
import pytest
from test_hub_gateway import BROWSER, ORIGIN, PASSWORD, FakeEngine, cheap_hash, run  # noqa: F401  (cheap_hash is a fixture)
from test_hub_install import CURL, REPO, Bench

from komet.hub.accounts import AccountStore
from komet.hub.app import create_hub
from komet.hub.backups import daily_backup
from komet.hub.engine import Engine
from komet.hub.health import FULL, GB, LOW, Health, backup_line, damaged, data_line, disk_line, main
from komet.hub.store import ConversationStore
from komet.hub.working import BEGINNING, SENT, beginning

NOW = 1_798_400_000.0


# ---- what is only just beginning -------------------------------------------------------------------------------------
@pytest.fixture
def talks(tmp_path):
    clock = [NOW]
    store = ConversationStore(tmp_path / "conversations.sqlite", clock=lambda: clock[0])
    store.at = clock
    yield store
    store.close()


def test_a_conversation_counts_from_its_first_moment_until_the_engine_has_it(tmp_path, talks):
    assert beginning(tmp_path, NOW) == 0
    one = talks.create("a", "words")
    assert beginning(tmp_path, NOW + 1) == 1
    talks.mark(one, "ready")
    assert beginning(tmp_path, NOW + 1) == 0  # made and held back: nothing was sent
    talks.at[0] = NOW + 30
    talks.turn_begins(one)
    assert beginning(tmp_path, NOW + 31) == 1 and beginning(tmp_path, NOW + 31 + SENT) == 0  # then the engine's own count has it


def test_what_a_crash_or_a_wrong_clock_left_behind_does_not_hold_up_an_update_for_ever(tmp_path, talks):
    talks.create("a", "left in the middle")
    assert beginning(tmp_path, NOW + BEGINNING - 1) == 1 and beginning(tmp_path, NOW + BEGINNING + 1) == 0
    assert beginning(tmp_path, NOW - 3600) == 0  # begun in an hour's time: the clock was put back


@pytest.mark.parametrize("state, counts", [("starting", 1), ("reporting", 1), ("stopping", 1), ("running", 0), ("asked", 0), ("reported", 0)])
def test_work_on_its_way_between_komet_and_a_specialist_counts(tmp_path, talks, state, counts):
    talks._db.execute("INSERT INTO handoffs (step, parent, account, folder, who, task, turn, child, state, created) "
                      "VALUES ('s','p','a','f','coder','t','1','c',?,?)", (state, NOW))
    assert beginning(tmp_path, NOW + 60) == counts and beginning(tmp_path, NOW + 4000) == 0


@pytest.mark.parametrize("stage, counts", [("ready", 1), ("copied", 1), ("tell", 0), ("moved", 0)])
def test_a_conversation_on_its_way_into_a_project_counts_until_it_is_there_or_was_left_behind(tmp_path, stage, counts):
    with sqlite3.connect(tmp_path / "conversations.sqlite") as db:
        db.execute("CREATE TABLE moves (conversation TEXT, stage TEXT)")
        db.execute("INSERT INTO moves VALUES ('x', ?)", (stage,))
        db.commit()
        assert beginning(tmp_path, NOW) == 0  # a table without the time: it could be of any day, and must not hold up every update
        db.execute("ALTER TABLE moves ADD COLUMN at REAL NOT NULL DEFAULT 0")
        db.commit()
        assert beginning(tmp_path, NOW) == 0
        db.execute("UPDATE moves SET at=?", (NOW,))
    assert beginning(tmp_path, NOW + 300) == counts and beginning(tmp_path, NOW + 601) == 0 and beginning(tmp_path, NOW - 3600) == 0


def test_no_store_or_an_old_one_has_nothing_to_say_and_none_is_made(tmp_path):
    assert beginning(tmp_path, NOW) == 0 and list(tmp_path.iterdir()) == []
    with sqlite3.connect(tmp_path / "conversations.sqlite") as db:
        db.execute("CREATE TABLE conversations (id TEXT, state TEXT, created REAL)")
        db.execute("INSERT INTO conversations VALUES ('x', 'starting', ?)", (NOW,))
    assert beginning(tmp_path, NOW) == 1


# ---- what komet-core sees --------------------------------------------------------------------------------------------
def spoil(path):
    """A database whose first pages are whole and whose table is not."""
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE t (a TEXT)")
        db.executemany("INSERT INTO t VALUES (?)", [("words " * 50,)] * 500)
    data = bytearray(path.read_bytes())
    data[8192:40960] = b"\x07" * (40960 - 8192)
    path.write_bytes(data)


def test_a_damaged_database_is_named_and_a_whole_one_in_use_is_not(tmp_path, talks, monkeypatch, capsys):
    talks.create("a", "words")
    talks._db.execute("BEGIN IMMEDIATE")  # somebody is writing right now
    assert damaged(tmp_path) == ([], 1)
    talks._db.execute("COMMIT")
    spoil(tmp_path / "memory.sqlite")
    (tmp_path / "settings.sqlite").write_bytes(b"not a database at all" * 100)
    before = {path.name: path.read_bytes() for path in tmp_path.glob("*.sqlite")}
    assert damaged(tmp_path) == (["memory", "settings"], 3)
    assert before == {path.name: path.read_bytes() for path in tmp_path.glob("*.sqlite")}
    line = data_line(["memory", "settings"], 3)
    assert line["state"] == "wrong" and "what KOMET remembers, the settings" in line["says"] and "restore" in line["do"]
    monkeypatch.setenv("KOMET_DATA_DIR", str(tmp_path.parent / "data"))
    shutil.copytree(tmp_path, tmp_path.parent / "data" / "hub")
    assert main() == 1 and capsys.readouterr().out == "what KOMET remembers\nthe settings\n"
    for name in ("memory", "settings"):
        (tmp_path.parent / "data" / "hub" / f"{name}.sqlite").unlink()
    assert main() == 0 and capsys.readouterr().out == "good 1\n"


@pytest.mark.parametrize("free, state", [(LOW, "good"), (LOW - 1, "look"), (FULL, "look"), (FULL - 1, "wrong"), (0, "wrong")])
def test_little_room_is_said_with_what_can_be_done(free, state):
    line = disk_line({"free": free, "total": 1000 * GB})
    assert line["state"] == state and bool(line["do"]) is (state != "good")
    assert disk_line(None)["state"] == "look"


DAY = 86400


@pytest.mark.parametrize("made, daily, state, word", [
    (None, None, "look", "None has been made"), (1 * DAY, {"on": True, "failed": 0}, "good", "24 hours"),
    (3 * DAY, {"on": True, "failed": 0}, "look", "3 days"),
    (3 * DAY, {"on": False, "failed": 0}, "good", "3 days"), (3 * DAY, None, "good", "3 days"), (15 * DAY, None, "look", "15 days"),
    (1 * DAY, {"on": True, "failed": 5}, "wrong", "failed"), (1 * DAY, {"on": False, "failed": 5}, "good", "24 hours"),
    (-DAY, None, "good", "less than an hour")])
def test_a_backup_that_is_missing_late_or_failed_is_said(made, daily, state, word):
    line = backup_line(None if made is None else {"made": NOW - made, "encrypted": True}, daily, NOW)
    assert line["state"] == state and word in line["says"]


def test_what_the_daily_backup_wrote_is_read_and_anything_else_is_taken_for_nothing(tmp_path):
    file = tmp_path / "daily.json"
    assert daily_backup(tmp_path) is None
    for text, want in (('{"on": true, "failed": 0}', {"on": True, "failed": 0}),
                       ('{"on": false, "failed": 1798300000}', {"on": False, "failed": 1798300000}),
                       ('{"on": 1, "failed": 0}', None), ('{"on": true, "failed": "0"}', None), ('{"on": true, "failed": -5}', None),
                       ('{"on": true}', None), ("[]", None), ('{"on": true, "failed": false}', None), ("", None)):
        file.write_text(text)
        assert daily_backup(tmp_path) == want, text
    file.unlink()
    (tmp_path / "far.json").write_text('{"on": true, "failed": 0}')
    file.symlink_to(tmp_path / "far.json")
    assert daily_backup(tmp_path) is None


class Page:
    def __init__(self, folder, answer=None):
        self.asked, self.clock = 0, [NOW]
        self.answer = answer or (lambda request: httpx.Response(200, json={"models": [{"name": "komet-gemma-32k:latest"}]}))
        self.accounts, self.conversations = AccountStore(folder / "accounts.sqlite"), ConversationStore(folder / "conversations.sqlite")
        self.accounts.add("guest@example.org", PASSWORD)
        self.engine = FakeEngine()

        def tags(request):
            self.asked += 1
            return self.answer(request)

        health = Health(folder, ollama="http://ollama:11434", model="komet-gemma-32k", last=lambda: {"made": NOW - 60, "encrypted": True},
                        transport=httpx.MockTransport(tags), clock=lambda: self.clock[0])
        self.hub = create_hub(accounts=self.accounts, conversations=self.conversations, origin=ORIGIN, model="komet-gemma-32k",
                              model_url="http://ollama:11434/v1", health=health, prefix="",
                              engine=Engine("http://komet-engine:8000", "k" * 40, transport=httpx.MockTransport(self.engine)))

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.hub), base_url=ORIGIN)


@pytest.fixture
def page(tmp_path):
    (tmp_path / "hub").mkdir()
    made = Page(tmp_path / "hub")
    yield made
    made.accounts.close()
    made.conversations.close()


def test_settings_is_told_how_each_part_is_and_the_page_of_the_room_on_the_disk(page, monkeypatch):
    async def scenario():
        async with page.client() as client:
            assert (await client.get("/api/health")).status_code == 401 and page.asked == 0
            await client.post("/api/login", json={"name": "guest@example.org", "password": PASSWORD}, headers=BROWSER)
            lines = {line["name"]: line for line in (await client.get("/api/health")).json()["lines"]}
            assert list(lines) == ["Disk", "Engine", "Model", "Data", "Backup"] and lines["Engine"]["state"] == lines["Model"]["state"] == "good"
            assert "2 databases" in lines["Data"]["says"]
            await asyncio.gather(*(client.get("/api/health") for _ in range(5)))
            assert page.asked == 1  # opening Settings again and again does not read every database again
            page.answer = lambda request: httpx.Response(200, json={"models": [{"name": "another"}, "odd", {}]})
            page.clock[0] += 60
            assert (await client.get("/api/health")).json()["lines"][2]["state"] == "wrong"
            page.answer = lambda request: httpx.Response(200, json={"models": [{"name": "another"}]})
            page.clock[0] += 60
            model = (await client.get("/api/health")).json()["lines"][2]
            assert model["state"] == "wrong" and "komet-hub.sh model" in model["do"]
            monkeypatch.setattr("komet.hub.health.shutil.disk_usage", lambda folder: shutil._ntuple_diskusage(1000 * GB, 988 * GB, 12 * GB))
            assert (await client.get("/api/system")).json()["disk"] == {"free": 12 * GB, "total": 1000 * GB, "low": True}
    run(scenario())


# ---- komet-hub.sh check ----------------------------------------------------------------------------------------------
DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB/docker.log"
case " $* " in
  *" info --format "*) if [ -f "$STUB/root" ]; then cat "$STUB/root"; else printf '%s' "$KOMET_HOME"; fi ;;
  *"/api/conversations/count"*) cat "$STUB/turns" ;;
  " info ") [ ! -f "$STUB/no-docker" ] || exit 1 ;;
  *" config --services "*) printf 'komet-core\\nkomet-engine\\nkomet-ollama\\n' ;;
  *" ps -a --format "*) cat "$STUB/parts" ;;
  *" ps -q --status running "*) grep -q "^${*: -1} running" "$STUB/parts" && printf 'c1' ;;
  *" ollama list "*) cat "$STUB/models" ;;
  *" komet.hub.health "*) cat "$STUB/data"; [ "$(head -c 4 "$STUB/data")" = good ] || exit 1 ;;
esac
exit 0
"""
# Every folder is on the disk of its own name's first letter, so "other" is another disk than "Komet".
DF = ('#!/usr/bin/env bash\ncase "$*" in *source*) printf "Filesystem\\n%.1s\\n" "$(basename "${@: -1}")"; exit ;; esac\n'
      'printf "Avail Size\\n%s 1000000000000\\n" "$(cat "$STUB/free")"\n')
SYSTEMCTL = '#!/usr/bin/env bash\n[ -f "$STUB/timer" ]\n'
FINE = "komet-core running \nkomet-engine running \nkomet-ollama running healthy\n"


class Well(Bench):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        for name, text in (("docker", DOCKER), ("curl", CURL), ("df", DF), ("systemctl", SYSTEMCTL)):
            (self.stub / name).write_text(text, encoding="utf-8")
            (self.stub / name).chmod(stat.S_IRWXU)
        shutil.copy(REPO / "scripts/hub/komet-check.sh", self.source / "scripts/hub/komet-check.sh")
        self.komet.mkdir()
        (self.komet / "komet-hub.env").write_text("KOMET_ENGINE_KEY=secret\nKOMET_HUB_CONTEXT=65536\n")
        for name, text in (("parts", FINE), ("models", "NAME ID\nkomet-gemma-64k:latest abc 15 GB\n"),
                           ("data", "good 9\n"), ("free", "500000000000"), ("timer", ""), ("turns", "2")):
            (self.stub / name).write_text(text)
        (self.komet / "said").mkdir()
        (self.komet / "said/backup.json").write_text(json.dumps({"made": int(time.time()) - 3600, "encrypted": True}))
        (self.komet / "vault").mkdir()
        (self.komet / "vault/daily").write_text("on\n")

    def check(self):
        code, out, err = self.run("check")
        return code, out, err


@pytest.fixture
def well(tmp_path):
    if not shutil.which("git") or not shutil.which("flock"):
        pytest.skip("git and flock are needed")
    return Well(tmp_path)


def test_a_komet_that_is_well_is_called_well_and_nothing_was_changed(well):
    code, out, err = well.check()
    assert code == 0 and out.rstrip().endswith("KOMET is well.") and "WRONG" not in out and "LOOK" not in out, out + err
    changes = ("up", "stop", "rm", "restart", "start")
    assert "secret" not in out + err and not [line for line in well.asked() if any(f" {word} " in f" {line} " for word in changes)]


@pytest.mark.parametrize("name, text, code, says, types", [
    ("parts", FINE.replace("komet-engine running", "komet-engine exited"), 1, "komet-engine does not run (exited)", " up"),
    ("parts", "komet-core running \nkomet-engine running \n", 1, "komet-ollama is not there", " up"),
    ("parts", FINE.replace("running healthy", "running unhealthy"), 1, "komet-ollama runs, but", "logs komet-ollama"),
    ("parts", "", 1, "komet-core is not there", " up"),
    ("models", "NAME ID\ngemma4:26b-a4b-it-qat abc 15 GB\nkomet-gemma-128k:latest x\n", 1, "komet-gemma-64k is not there", " model"),
    ("data", "what KOMET remembers\nthe tasks\n", 1, "Damaged: what KOMET remembers, the tasks.", " restore"),
    ("data", "", 0, "could not be looked at", "logs komet-core"),
    ("free", "12000000000", 0, "12GB free", "docker image prune"), ("free", "900000000", 1, "900MB free", "docker image prune"),
    ("turns", "", 1, "The agent engine does not answer", "logs komet-engine"), ("turns", "oops", 1, "engine does not answer", " check"),
    ("free", "x", 0, "could not be read", "df -h"),
    ("no-docker", "", 1, "does not answer this user", "systemctl start docker"), ("no-answer", "", 1, "does not answer", "logs komet-core"),
])
def test_each_trouble_is_said_with_what_to_type(well, name, text, code, says, types):
    (well.stub / name).write_text(text)
    done, out, err = well.check()
    assert done == code, out + err
    marked = out.splitlines()
    at = next(n for n, line in enumerate(marked) if says in line)
    assert marked[at].startswith("WRONG" if code else "LOOK") and types in marked[at + 1] and "KOMET is well" not in out


def test_backups_that_are_off_late_failed_or_without_a_timer_are_said(well):
    note = lambda name, text: (well.komet / "vault" / name).write_text(f"{text}\n")  # noqa: E731
    (well.stub / "timer").unlink()
    assert (lambda done: done[0] == 1 and "its timer (komet-backup.timer) does not run" in done[1])(well.check())
    (well.stub / "timer").touch()
    (well.komet / "said/backup.json").write_text(json.dumps({"made": int(time.time()) - 3 * DAY, "encrypted": True}))
    assert (lambda done: done[0] == 0 and "though one is made every day" in done[1])(well.check())
    note("failed_at", int(time.time()))
    note("why", "The disk is full.")
    assert (lambda done: done[0] == 1 and "The last daily backup failed" in done[1] and "The disk is full." in done[1])(well.check())
    note("daily", "off")
    code, out, _ = well.check()
    assert code == 0 and "It is off" in out and "The last one is of" in out
    (well.komet / "said/backup.json").unlink()
    assert "None has been made yet" in well.check()[1]


def test_dockers_disk_is_named_only_when_it_is_another_one(well):
    assert "Docker disk" not in well.check()[1]
    for name, count in (("Komet-elsewhere", 0), ("other", 1)):
        (well.stub / name).mkdir()
        (well.stub / "root").write_text(str(well.stub / name))
        assert well.check()[1].count("Docker disk") == count


def test_where_there_is_no_komet_none_is_made(well):
    shutil.rmtree(well.komet)
    code, _, err = well.check()
    assert code == 1 and "There is no KOMET" in err and not (well.komet / "komet-hub.env").exists()


def test_the_check_ends_with_words_a_person_can_read_when_a_backup_is_at_work(well):
    lock = subprocess.Popen(["flock", str(well.komet / ".komet-hub.lock"), "sh", "-c", "echo there; read end"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert lock.stdout.readline() == "there\n"
    code, _, err = well.check()
    lock.communicate("\n", timeout=10)
    assert code == 1 and "A backup or a restore is at work" in err
