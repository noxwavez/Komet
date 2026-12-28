"""komet-hub.sh model: the agent's model, KOMET's own or a chosen one, with its drafting file and without, and an
update from a KOMET with another own model.

The real script with stand-ins for docker, curl and df. The model server's stand-in keeps a file for each model it has."""
import hashlib

import pytest
from test_hub_install import Bench

OWN = "gemma4:26b-a4b-it-qat"
MADE = f"FROM {OWN}\nPARAMETER num_ctx {{}}\nPARAMETER num_batch 2048\n"
DATA = b"the finer drafting layer" * 40
SUM = hashlib.sha256(DATA).hexdigest()
NAME = "mtp-model-Q8_0.gguf"
URL = f"https://huggingface.co/someone/model-GGUF/resolve/rev-m/MTP/{NAME}"
DRAFT = f"FROM {OWN}\nDRAFT /models/komet-draft/{NAME}\nPARAMETER num_ctx {{}}\nPARAMETER num_batch 2048\n"
DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$STUB/docker.log"
have="$STUB/has"; mkdir -p "$have"
while [ $# -gt 0 ] && [ "$1" != ollama ]; do
  case "$1" in
    komet-engine) [ ! -f "$STUB/turns" ] || cat "$STUB/turns"; exit 0 ;;
    komet-core) case "$*" in *api/generate*) [ -f "$STUB/silent" ] || echo answered ;; *working*) echo 0 ;; esac; exit 0 ;;
  esac
  shift
done
[ $# -gt 0 ] || exit 0
case "$2" in
  list) [ ! -f "$STUB/down" ] || exit 1; echo 'NAME ID SIZE MODIFIED'; ls "$have" | sed 's/$/ abc 15 GB now/; /^komet-/s/ /:latest /' ;;
  show) if [ "$3" = --modelfile ]; then cat "$have/$4"; exit; fi
      [ -f "$have/$3" ] || exit 1
      printf '  Model\\n    context length      %s\\n\\n  Capabilities\\n    completion\\n' "$(cat "$STUB/reads" 2>/dev/null || echo 262144)"
      [ -f "$STUB/no-tools" ] || echo '    tools'
      printf '\\n  Parameters\\n    stop    tools\\n' ;;
  pull) [ ! -f "$STUB/no-pull" ] && echo pulled > "$have/$3" ;;
  create)
    file="$KOMET_HOME/models/$(basename "$5")"
    if grep -q '^DRAFT ' "$file"; then  # `show` names the file by its checksum, as the real one does
      [ ! -f "$STUB/refuses" ] && [ -f "$KOMET_HOME$(sed -n 's/^DRAFT //p' "$file")" ] || exit 1
      { cat "$file"; echo "# sha256-$(sha256sum "$KOMET_HOME$(sed -n 's/^DRAFT //p' "$file")" | cut -d' ' -f1)"; } > "$have/$3"
    else cp "$file" "$have/$3"; fi ;;
esac
"""
CURL = """#!/usr/bin/env bash
# A fetch goes on from what is there, as curl -C - does, and stops where the test cuts it off.
out=""; url=""; on=""
while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -C) on=1; shift ;; http*) url="$1" ;; esac; shift; done
[ "$out" != /dev/null ] || exit 0
printf '%s\\n' "$url" >> "$STUB/curl.log"
[ -n "$on" ] && [ -f "$STUB/file" ] || exit 6
from=0; [ ! -f "$out" ] || from="$(stat -c %s "$out")"
if [ -f "$STUB/cut" ]; then tail -c +$((from + 1)) "$STUB/file" | head -c 100 >> "$out"; exit 18; fi
tail -c +$((from + 1)) "$STUB/file" >> "$out"
"""


class House(Bench):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        (self.stub / "docker").write_text(DOCKER, encoding="utf-8")
        (self.stub / "curl").write_text(CURL, encoding="utf-8")
        (self.stub / "file").write_bytes(DATA)
        self.lock(SUM)
        self.has, self.file = self.stub / "has", self.komet / "komet-hub.env"
        self.folder, self.log = self.komet / "models/komet-draft", self.stub / "curl.log"
        self.has.mkdir()

    def lock(self, total):
        (self.source / "versions.lock").write_text(
            f"agent_model:\n  base: gemma4:26b-a4b-it-qat\nagent_draft:\n  repo: someone/model-GGUF   # a note\n  revision: rev-m\n  file: MTP/{NAME}\n"
            f"  bytes: {len(DATA)}\n  sha256: {total}\npython_base: x\n", encoding="utf-8")

    def installed(self):
        """The plain model and its alias, as when the drafting file could not be fetched."""
        (self.has / OWN).write_text("pulled")
        (self.has / "komet-gemma-128k").write_text(MADE.format(131072))

    def alias(self, size="128k"):
        return (self.has / f"komet-gemma-{size}").read_text().split("# sha256-")[0]

    def room(self, free):
        (self.stub / "df").write_text(f"#!/bin/sh\necho Avail\necho {free}\n")
        (self.stub / "df").chmod(0o700)

    def pulls(self):
        return [line.split(" ollama pull ")[1] for line in self.asked() if " ollama pull " in line]


@pytest.fixture
def house(tmp_path):
    return House(tmp_path)


def env_of(house):
    return dict(line.split("=", 1) for line in house.file.read_text().splitlines() if "=" in line)


# ---- KOMET's own model -----------------------------------------------------------------------------------------------------
def test_a_new_computer_gets_the_model(house):
    code, out, err = house.run("up")
    assert code == 0, err
    assert house.alias() == DRAFT.format(131072) and house.pulls() == [OWN] and "(15 GB)" in out
    assert house.run("up")[0] == 0 and house.pulls() == [OWN]


def test_every_context_gets_its_alias_and_nothing_is_fetched_again(house):
    house.installed()
    for size, tokens in (("64k", 65536), ("256k", 262144), ("32k", 32768)):
        assert house.run("context", size)[0] == 0 and house.alias(size) == MADE.format(tokens)
    assert house.pulls() == []


def test_a_model_that_cannot_be_fetched_is_said_and_no_alias_is_made(house):
    (house.stub / "no-pull").touch()
    code, _, err = house.run("up")
    assert code == 1 and f"{OWN} could not be fetched" in err and not (house.has / "komet-gemma-128k").exists()


def test_the_model_is_not_changed_under_a_conversation_nor_while_komet_is_stopped(house):
    house.installed()
    (house.stub / "turns").write_text("1")
    before = len(house.asked()) if (house.stub / "docker.log").exists() else 0
    code, _, err = house.run("model")
    assert code == 1 and "working in 1 conversation" in err and not [line for line in house.asked()[before:] if " ollama create " in line]
    assert house.run("model", "--now")[0] == 0 and [line for line in house.asked() if " ollama create komet-gemma-128k " in line]
    (house.stub / "turns").unlink()
    (house.stub / "down").touch()
    code, _, err = house.run("model")
    assert code == 1 and "not running" in err


@pytest.mark.parametrize("word", ["fast", "faster"])
def test_another_word_after_model_changes_nothing(house, word):
    house.installed()
    code, _, err = house.run("model", word)
    assert code == 1 and "model | model plain" in err and not [line for line in house.asked() if " ollama create " in line]


# ---- the drafting file ------------------------------------------------------------------------------------------------------
def test_a_start_and_so_an_update_says_the_one_line_and_fetches_nothing(house):
    house.installed()
    code, out, err = house.run("up")
    assert code == 0, err
    assert "answers can come faster" in out and "komet-hub.sh model\n" in out
    assert not house.log.exists() and house.alias() == MADE.format(131072)
    assert house.run("context", "64k")[0] == 0 and not house.log.exists() and house.alias("64k") == MADE.format(65536)


def test_the_file_is_fetched_from_the_pinned_revision_and_goes_on_where_it_was_cut_off(house):
    house.installed()
    (house.stub / "cut").touch()
    code, out, err = house.run("model")
    assert code == 0, err
    assert "could not be fetched" in out and "plain model" in out and house.alias() == MADE.format(131072)
    part = house.folder / f"{NAME}.part"
    assert part.read_bytes() == DATA[:100] and not (house.folder / NAME).exists()
    (house.stub / "cut").unlink()
    (house.komet / "models/blobs").mkdir()
    assert "with its drafting file" in house.run("model")[1] and house.alias() == DRAFT.format(131072)
    assert (house.folder / NAME).read_bytes() == DATA and not part.exists() and set(house.log.read_text().splitlines()) == {URL}
    assert (house.komet / f"models/blobs/sha256-{SUM}").samefile(house.folder / NAME)  # the model server needs no second copy
    before = len(house.log.read_text().splitlines())
    assert house.run("model")[0] == 0 and len(house.log.read_text().splitlines()) == before  # there and checked: not fetched again


def test_a_file_that_is_not_the_pinned_one_is_removed_and_the_plain_model_is_used(house):
    house.installed()
    house.lock("0" * 64)
    code, out, _ = house.run("model")
    assert code == 0 and "SHA-256 differs" in out and "plain model" in out and house.alias() == MADE.format(131072)
    assert list(house.folder.iterdir()) == []


def test_a_new_computer_gets_the_drafting_file_with_the_model_and_is_told_nothing_more(house):
    code, out, err = house.run("up")
    assert code == 0, err
    assert house.alias() == DRAFT.format(131072) and "can come faster" not in out and house.log.read_text() == URL + "\n"
    assert "can come faster" not in house.run("up")[1] and house.log.read_text() == URL + "\n"


def test_every_context_follows_the_choice_also_one_made_before_it(house):
    house.installed()
    assert house.run("context", "64k")[0] == 0 and house.alias("64k") == MADE.format(65536)
    assert house.run("context", "128k")[0] == 0 and house.run("model")[0] == 0 and house.alias() == DRAFT.format(131072)
    assert house.run("context", "64k")[0] == 0 and house.alias("64k") == DRAFT.format(65536)
    assert house.run("context", "256k")[0] == 0 and house.alias("256k") == DRAFT.format(262144)
    assert house.run("model", "plain")[0] == 0 and house.alias("256k") == MADE.format(262144)
    assert house.run("context", "64k")[0] == 0 and house.alias("64k") == MADE.format(65536)
    assert house.log.read_text() == URL + "\n" and not any(" ollama pull " in line or " ollama rm " in line for line in house.asked())


@pytest.mark.parametrize("trouble, said", [("refuses", "did not take"), ("silent", "did not answer")])
def test_a_drafting_file_that_does_not_work_gives_way_to_the_plain_model_and_a_start_does_not_try_it_again(house, trouble, said):
    house.installed()
    (house.stub / trouble).touch()
    code, out, err = house.run("model")
    assert code == 0, err
    assert said in out and "plain model" in out and house.alias() == MADE.format(131072)
    (house.stub / trouble).unlink()
    assert house.run("up")[0] == 0 and house.alias() == MADE.format(131072)
    assert house.run("model")[0] == 0 and house.alias() == DRAFT.format(131072)
    assert house.log.read_text() == URL + "\n"  # the file was looked at again, not fetched again


def test_without_a_network_a_new_computer_that_has_the_model_works_with_the_plain_one(house):
    (house.stub / "file").unlink()
    code, out, err = house.run("up")
    assert code == 0, err
    assert "could not be fetched" in out and "To try again" in out and house.alias() == MADE.format(131072)


def test_without_the_room_nothing_is_fetched(house):
    house.installed()
    house.room(1073741824)
    code, out, _ = house.run("model")
    assert code == 0 and "GB free" in out and "plain model" in out and not house.log.exists() and house.alias() == MADE.format(131072)


def test_plain_is_remembered_and_then_neither_fetched_nor_spoken_of(house):
    house.installed()
    code, out, err = house.run("model", "plain")
    assert code == 0, err
    env = house.komet / "komet-hub.env"
    assert "until you type" in out and "KOMET_HUB_MODEL_PLAIN=1\n" in env.read_text() and house.alias() == MADE.format(131072)
    assert "faster" not in house.run("up")[1] and not house.log.exists()
    assert house.run("model")[0] == 0 and "KOMET_HUB_MODEL_PLAIN=0\n" in env.read_text() and env.read_text().count("MODEL_PLAIN") == 1
    assert house.alias() == DRAFT.format(131072)


def test_a_model_that_is_loaded_is_let_go_so_that_the_new_one_answers(house):
    """The model server goes on with a loaded model when only its DRAFT line changed."""
    house.installed()
    for words in (["model"], ["model", "plain"]):
        before = len(house.asked())
        assert house.run(*words)[0] == 0
        asked = house.asked()[before:]
        made, let_go = (next(n for n, line in enumerate(asked) if f" ollama {word} komet-gemma-128k" in line) for word in ("create", "stop"))
        assert made < let_go and all(let_go < n for n, line in enumerate(asked) if "api/generate" in line)


def test_a_context_and_a_model_that_were_chosen_stay_and_the_file_alone_says_them(house):
    house.installed()
    (house.has / "other:1b").write_text("pulled")
    house.komet.mkdir(exist_ok=True)
    house.file.write_text("KOMET_ENGINE_KEY=secret\nKOMET_UID=1000\nKOMET_GID=1000\nKOMET_HUB_MODEL_BASE=other:1b\nKOMET_HUB_CONTEXT=65536\n")
    # an update starts this script from another version's, which hands on what it holds for itself
    house.env |= {"KOMET_HUB_MODEL_BASE": "third:1b", "KOMET_HUB_CONTEXT": "32768"}
    assert house.run("up")[0] == 0 and house.pulls() == []
    assert env_of(house)["KOMET_HUB_MODEL_BASE"] == "other:1b" and env_of(house)["KOMET_HUB_CONTEXT"] == "65536"
    made = [one.name for one in house.has.iterdir() if one.name.startswith("komet-use-")]
    assert len(made) == 1 and made[0].startswith("komet-use-other-1b-") and made[0].endswith("-64k")
    assert house.run("model", "own")[0] == 0 and house.alias("64k") == MADE.format(65536)
    assert "KOMET_HUB_MODEL_BASE" not in env_of(house)  # KOMET's own is not written down


# ---- another model than KOMET's own (Settings, Advanced) ----------------------------------------------------------------
def other(house, reads=40960):
    house.installed()
    (house.has / "granite4:350m").write_text("pulled")
    (house.stub / "reads").write_text(str(reads))


def test_a_chosen_model_gets_an_alias_with_what_it_can_read_and_is_there_after_the_next_start(house):
    other(house)
    code, out, err = house.run("model", "use", "granite4:350m")
    assert code == 0, err
    now = env_of(house)
    assert now["KOMET_HUB_MODEL_BASE"] == "granite4:350m" and now["KOMET_HUB_CONTEXT"] == "32768" and "tested with its own model only" in out
    made = [one.name for one in house.has.iterdir() if one.name.startswith("komet-use-")]
    assert len(made) == 1 and made[0].startswith("komet-use-granite4-350m-") and made[0].endswith("-32k")
    assert "FROM granite4:350m" in (house.has / made[0]).read_text()
    (house.has / made[0]).unlink()  # as when it was made on another day: `up` makes what is missing
    assert house.run("up")[0] == 0 and (house.has / made[0]).exists() and env_of(house)["KOMET_HUB_MODEL_BASE"] == "granite4:350m"
    assert house.pulls() == []
    (house.stub / "reads").unlink()
    assert house.run("model", "own", "256k")[0] == 0
    assert "KOMET_HUB_MODEL_BASE" not in env_of(house) and env_of(house)["KOMET_HUB_CONTEXT"] == "262144"


@pytest.mark.parametrize(("words", "says"), [(["use", "granite4:350m", "64k"], "reads at most 40K"), (["use", "missing:1b"], "is not on this computer"),
                                             (["use", "$(touch x)"], "not a model's name"),
                                             (["use", "komet-gemma-128k"], "not a model's name"), (["use"], "not a model's name")])
def test_a_model_that_cannot_be_used_changes_nothing(house, words, says):
    other(house)
    code, _, err = house.run("model", *words)
    assert code == 1 and says in err and "KOMET_HUB_MODEL_BASE" not in env_of(house)


def test_a_model_without_tools_is_refused_also_when_the_word_stands_elsewhere(house):
    other(house)
    (house.stub / "no-tools").touch()
    code, _, err = house.run("model", "use", "granite4:350m")
    assert code == 1 and "cannot use tools" in err and "KOMET_HUB_MODEL_BASE" not in env_of(house)


def test_a_model_that_does_not_answer_gives_way_to_the_one_before(house):
    other(house)
    (house.stub / "silent").touch()
    code, _, err = house.run("model", "use", "granite4:350m")
    assert code == 1 and f"works with {OWN} as before" in err
    assert "KOMET_HUB_MODEL_BASE" not in env_of(house) and env_of(house)["KOMET_HUB_CONTEXT"] == "131072"


def test_how_long_it_stays_loaded_is_remembered_and_nothing_else_is_taken(house):
    house.installed()
    assert house.run("loaded", "1h")[0] == 0 and env_of(house)["KOMET_HUB_LOADED"] == "1h"
    assert house.run("loaded", "9h")[0] == 1 and env_of(house)["KOMET_HUB_LOADED"] == "1h"
    assert house.run("loaded", "always")[0] == 0 and env_of(house)["KOMET_HUB_LOADED"] == "-1"
