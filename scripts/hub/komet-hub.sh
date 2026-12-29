#!/usr/bin/env bash
# KOMET's hub stack on Linux (and anywhere with bash and Docker): start, stop, status, accounts, the agent model.
#
#   komet-hub.sh up [--internet]     start (first run makes KOMET_HOME, the engine key and the model alias)
#   komet-hub.sh internet on|off     let the agent reach the public internet through KOMET's proxy, or not; remembered
#   komet-hub.sh browser on|off      give the agent the engine's own browser (pages that need one, and a look at pages it
#                                    made); what it does appears under Work, Browser; remembered
#   komet-hub.sh remote on|off       let your other devices reach KOMET's page over your own Tailscale network, or not;
#                                    remembered; `remote` alone says which, the address and who is signed in from outside
#   komet-hub.sh team on|off         let KOMET hand a part of the work to a specialist (researcher, coder, writer,
#                                    reviewer) that reports back to it, in the same conversation; on until turned off, remembered
#   komet-hub.sh tasks on|off        let KOMET run people's tasks by itself at their times (each account also has its own
#                                    switch, in Settings); off: tasks are kept and listed, none runs; remembered
#   komet-hub.sh switches on|off     let an administrator turn the switches above and the context size in the page's
#                                    Settings: a small service of this user on this computer makes the change; remembered
#   komet-hub.sh context [size]      how much the model reads at a time: 32k, 64k, 128k or 256k (larger is slower); remembered
#   komet-hub.sh model use <name> [size]   work with another model that is on this computer (Settings, Advanced fetches
#                                    one); it must be able to use tools and read 32k or more; remembered
#   komet-hub.sh model own [size]    work with KOMET's own model again
#   komet-hub.sh loaded [always|1h|10m]    how long the model stays loaded after the last use; remembered
#   komet-hub.sh down                stop; data, models and the workspace are kept
#   komet-hub.sh status              containers and the model that is loaded
#   komet-hub.sh check               looks at disk, containers, model, databases and backups; says what is wrong and what to type
#   komet-hub.sh account add <name> [--admin] | password <name> | disable <name> | enable <name> | list
#   komet-hub.sh model [plain]       make the agent's model with the chosen context and its drafting file again, which makes
#                                    answers faster; what is missing is fetched; plain: without that file
#   komet-hub.sh desktop             put KOMET in the applications menu: a window of its own (desktop/komet_window.py),
#                                    and KOMET Terminal, the `komet` command in a terminal
#   komet-hub.sh open                start KOMET if it is not running, then show its window (or the browser)
#   komet-hub.sh install             install this checkout's commit: a copy of its own at KOMET_HOME/app, started,
#                                    with the komet command and the menu entry pointing at it
#   komet-hub.sh update [version]    move the installed copy to the newest main (or a commit or tag) and restart;
#                                    if the new version does not start, the old one is put back and started
#   komet-hub.sh update release      the same, to the newest release: what Settings, "Update KOMET" does
#   komet-hub.sh back                return to the version before the last install, update or back
#   komet-hub.sh backup [folder]     copy everything of yours (accounts, conversations, files, memory, settings, secrets) into
#                                    a new folder there, or under KOMET_HOME/backups; KOMET is stopped while it is copied.
#                                    Encrypted once a passphrase was set, unless --plain is given
#   komet-hub.sh backup daily on [folder] | off
#                                    an encrypted one every day by itself, the newest 7 kept; asks for a passphrase the
#                                    first time; remembered; `backup daily` alone says which it is and how the last one went
#   komet-hub.sh backup passphrase   set the backups' passphrase, or another one for those to come
#   komet-hub.sh restore [backup]    put one back, after a question; the present is backed up first. Alone: lists them
#   komet-hub.sh remove-everything   delete KOMET and all of its files from this computer: says what goes and what stays,
#                                    offers to keep saved files and backups, and asks; --list only says it
#
# A command that restarts KOMET (install, update, back, and the switches with a value) is refused while KOMET is working
# in a conversation, because the restart would cut the answer off. `--now` at the end does it all the same.
#
# KOMET_HOME (default ~/Komet) holds data, models and komet-hub.env. Secrets are made here, kept in that file
# (readable by this user only) and never printed. A password is typed without echo or read from standard input.
# KOMET_HOME/app is the installed copy: nobody edits it; install, update and back are the only things that move it.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export KOMET_HOME="${KOMET_HOME:-$HOME/Komet}"
ENV_FILE="$KOMET_HOME/komet-hub.env"
APP="$KOMET_HOME/app"
MODEL_OWN="gemma4:26b-a4b-it-qat"   # versions.lock agent_model.base: KOMET's own model, Gemma 4 by Google
MODEL_BASE="$MODEL_OWN"          # the model in use; `model use` changes it for this computer (KOMET_HUB_MODEL_BASE)
CONTEXT_DEFAULT=131072           # versions.lock agent_model.context; `context` changes it for this computer
MODEL_ALIAS=""                   # the model with that context: komet-gemma-128k, made when missing (set by prepare)

say() { printf '%s\n' "$*"; }
die() { say "komet-hub: $*" >&2; exit 1; }

# With sudo, HOME is root's: a second, empty KOMET would be made there and started in place of the person's (nothing
# would be lost, but the page would take no sign-in). An install that is root's own is left alone.
if [ "$(id -u)" = 0 ] && [ "$(stat -c %u "$REPO")" != 0 ]; then
  die "Run this without sudo, as the user KOMET belongs to ($(stat -c %U "$REPO")). Nothing was done."
fi

compose() {
  local files=(-f "$REPO/compose/docker-compose.hub.yml")
  if [ "${KOMET_HUB_INTERNET:-}" = "1" ]; then files+=(-f "$REPO/compose/docker-compose.hub.internet.yml"); fi
  if [ "${KOMET_HUB_REMOTE:-}" = "1" ] && [ -n "${KOMET_HUB_REMOTE_ORIGIN:-}" ]; then files+=(-f "$REPO/compose/docker-compose.hub.remote.yml"); fi
  if [ "${KOMET_HUB_SWITCHES:-}" = "1" ]; then files+=(-f "$REPO/compose/docker-compose.hub.switches.yml"); fi
  docker compose --env-file "$ENV_FILE" "${files[@]}" "$@"
}

tell_version() {  # for the page's Settings: the commit that was just started, its day, and whether this is the installed copy
  local about; about="$(git -C "$REPO" log -1 --abbrev=7 --format='"commit": "%h", "date": "%cs"' 2>/dev/null)" || about=""
  if [ -z "$about" ]; then rm -f "$KOMET_HOME/said/version.json"; return 0; fi   # not a git checkout: nothing is better than an old answer
  { printf '{%s, "installed": %s}\n' "$about" "$(if [ "$REPO" = "$APP" ]; then printf true; else printf false; fi)" > "$KOMET_HOME/said/version.json.new" \
    && chmod 644 "$KOMET_HOME/said/version.json.new" && mv -f "$KOMET_HOME/said/version.json.new" "$KOMET_HOME/said/version.json"; } || true
  tell_computer
}

tell_computer() {  # for Settings, Support and Advanced: the system, the graphics card, its driver and its memory. No name of the computer or of anybody
  local system card="" LC_ALL=C
  system="$(. /etc/os-release 2>/dev/null && printf '%s, ' "${PRETTY_NAME:-}")$(uname -sr)"
  if command -v nvidia-smi >/dev/null; then card="$(limited 10 nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1)" || card=""; fi
  { printf '%s\n%s\n' "$system" "$card" | tr -d '"\\' | tr -c ' -~\n' '?' | awk 'NR == 1 {s=$0} NR == 2 {split($0, c, /, */)} END {
      printf "{\"system\": \"%s\", \"card\": \"%s\", \"driver\": \"%s\", \"card_mib\": %d}\n", substr(s, 1, 120), substr(c[1], 1, 80), substr(c[2], 1, 40), c[3]}' > "$KOMET_HOME/said/computer.json.new" \
    && chmod 644 "$KOMET_HOME/said/computer.json.new" && mv -f "$KOMET_HOME/said/computer.json.new" "$KOMET_HOME/said/computer.json"; } || true
}

prepare() {
  command -v docker >/dev/null || die "Docker is not installed."
  docker info >/dev/null 2>&1 || die "Docker is not reachable for this user (is the service running, and is the user in the docker group?)."
  mkdir -p "$KOMET_HOME/models" "$KOMET_HOME/data/core" "$KOMET_HOME/said"   # said: what komet-core may read from this side
  chmod 755 "$KOMET_HOME/said"
  if [ ! -f "$ENV_FILE" ]; then
    ( umask 077
      { printf 'KOMET_ENGINE_KEY=%s\n' "$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
        printf 'KOMET_UID=%s\nKOMET_GID=%s\n' "$(id -u)" "$(id -g "$(id -un)")"
        printf 'KOMET_HUB_PORT=3090\nKOMET_HUB_INTERNET=0\n'
        if [ -n "${KOMET_HUB_PROJECT:-}" ]; then printf 'KOMET_HUB_PROJECT=%s\n' "$KOMET_HUB_PROJECT"; fi   # a folder remembers its containers' name
      } > "$ENV_FILE" )
    say "Made $ENV_FILE"
  fi
  chmod 600 "$ENV_FILE"
  # The memory for conversations already read (compose: LLAMA_ARG_CACHE_RAM). Chosen once, where the computer has the
  # room: 49152 MiB was measured on 128 GB (docs/PERFORMANCE.md). A line already in the file is left as it is.
  if ! grep -q '^KOMET_CONVERSATION_RAM_MIB=' "$ENV_FILE"; then
    total_kb="$(awk '/^MemTotal:/{print $2}' "${KOMET_MEMINFO:-/proc/meminfo}" 2>/dev/null || true)"
    if [ "${total_kb:-0}" -ge $((96 * 1024 * 1024)) ] 2>/dev/null; then printf 'KOMET_CONVERSATION_RAM_MIB=49152\n' >> "$ENV_FILE"; fi
  fi
  # komet-core runs as uid 10003 and writes its data folder
  if [ "$(stat -c %u "$KOMET_HOME/data/core")" != "10003" ]; then
    docker run --rm -v "$KOMET_HOME/data/core:/data" --entrypoint chown "$(image_of komet-ollama)" -R 10003:10003 /data
  fi
  # The file alone says these: an update or `back` starts this script from another version's, which hands on its own defaults
  unset KOMET_HUB_MODEL_BASE KOMET_HUB_CONTEXT KOMET_HUB_LOADED
  # shellcheck disable=SC1090
  set -a; . "$ENV_FILE"; set +a
  export KOMET_HOME
  export KOMET_HUB_CONTEXT="${KOMET_HUB_CONTEXT:-$CONTEXT_DEFAULT}"
  # The times of tasks are wall-clock times: the gateway is told this computer's time zone at every start (not kept in
  # the file, so a computer that moves is followed). A line KOMET_HUB_TZ= in the file wins; unknown means UTC.
  if [ -z "${KOMET_HUB_TZ:-}" ]; then
    KOMET_HUB_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
    if [ -z "$KOMET_HUB_TZ" ]; then KOMET_HUB_TZ="$(readlink -f /etc/localtime 2>/dev/null | sed -n 's|^.*/zoneinfo/||p')"; fi
  fi
  export KOMET_HUB_TZ="${KOMET_HUB_TZ:-UTC}"
  if [ "${KOMET_HUB_SWITCHES:-0}" = 1 ]; then switch_folders; fi
  # A name in the file that is not a model's name is not used: KOMET's own model is.
  if [ -n "${KOMET_HUB_MODEL_BASE:-}" ] && model_name "$KOMET_HUB_MODEL_BASE"; then MODEL_BASE="$KOMET_HUB_MODEL_BASE"; else MODEL_BASE="$MODEL_OWN"; fi
  export KOMET_HUB_MODEL_BASE="$MODEL_BASE" KOMET_HUB_MODEL_OWN="$MODEL_OWN" KOMET_HUB_LOADED="${KOMET_HUB_LOADED:--1}"
  MODEL_ALIAS="$(alias_of "$MODEL_BASE" "$((KOMET_HUB_CONTEXT / 1024))")"
  export KOMET_HUB_MODEL="$MODEL_ALIAS"
}

model_name() {  # $1 is a name of Ollama's library (gpt-oss:20b) or of a GGUF file at Hugging Face (hf.co/user/repo:quant), and nothing else
  local LC_ALL=C part='[A-Za-z0-9][A-Za-z0-9._-]*'
  [ "${#1}" -le 160 ] && [[ "$1" != komet-* ]] && [[ "$1" != *..* ]] \
    && [[ "$1" =~ ^(hf\.co/$part/$part|([a-z0-9][a-z0-9_-]*/)?[a-z0-9][a-z0-9._-]*)(:$part)?$ ]]
}

alias_of() {  # the name the model $1 has with a context of $2 K. komet/hub/models.py makes the same one
  if [ "$1" = "$MODEL_OWN" ]; then printf 'komet-gemma-%sk' "$2"; return 0; fi
  local plain; plain="$(printf '%s' "$1" | LC_ALL=C tr 'A-Z' 'a-z' | LC_ALL=C tr -cs 'a-z0-9' '-' | cut -c1-40)"
  # Two names that differ in a mark only (a:b and a-b) must not share one, so the name's checksum is in it
  printf 'komet-use-%s-%s-%sk' "${plain%-}" "$(printf '%s' "$1" | sha256sum | cut -c1-8)" "$2"
}

lock_value() { awk -v part="$1:" -v key="$2:" '$0 ~ "^" part {on=1; next} on && /^[a-z]/{on=0} on && $1 == key {print $2; exit}' "$REPO/versions.lock" 2>/dev/null; }

image_of() { sed -n "/^  $1:/,/^  [a-z]/s/^    image: *//p" "$REPO/compose/docker-compose.hub.yml" | head -1; }

# ---- The agent's model (docs/PERFORMANCE.md) --------------------------------------------------------------------
# The model can guess several words ahead with a small second file and checks every guess, so good guesses are faster and
# change nothing in what it answers. versions.lock agent_draft names that file. Whatever goes wrong with it, KOMET works
# with the plain model: every step here is asked for its result, and nothing is ended by it.
draft_folder() { printf '%s' "$KOMET_HOME/models/komet-draft"; }

draft_here() {  # the checked file is on this computer
  local file; file="$(draft_folder)/$(basename "$(lock_value agent_draft file)")"
  [ -f "$file" ] && [ "$(stat -c %s "$file")" = "$(lock_value agent_draft bytes)" ] && [ "$(cat "$file.sha256" 2>/dev/null)" = "$(lock_value agent_draft sha256)" ]
}

draft_fetch() {  # the file as versions.lock names it: a fetch that was cut off goes on where it stopped; kept only when size and SHA-256 fit
  local folder repo revision file bytes sum name have=0 room
  if draft_here; then return 0; fi
  folder="$(draft_folder)"; repo="$(lock_value agent_draft repo)"; revision="$(lock_value agent_draft revision)"
  file="$(lock_value agent_draft file)"; bytes="$(lock_value agent_draft bytes)"; sum="$(lock_value agent_draft sha256)"
  [ -n "$repo" ] && [ -n "$revision" ] && [ -n "$file" ] && [ -n "$bytes" ] && [ -n "$sum" ] || { say "versions.lock does not name the drafting file."; return 1; }
  command -v curl >/dev/null || { say "curl is needed to fetch the drafting file."; return 1; }
  name="$(basename "$file")"
  mkdir -p "$folder" || return 1
  if [ -f "$folder/$name" ]; then mv -f "$folder/$name" "$folder/$name.part" || return 1; fi   # there, but not known to be good: looked at again below
  if [ -f "$folder/$name.part" ]; then have="$(stat -c %s "$folder/$name.part")"; fi
  if [ "$have" -gt "$bytes" ]; then rm -f -- "$folder/$name.part"; have=0; fi
  room="$(df --output=avail -B1 "$folder" 2>/dev/null | tail -1 | tr -d ' ')"
  if [ "${room:-0}" -lt $((bytes - have + 1073741824)) ]; then   # and a gigabyte that stays free
    say "The drafting file needs $(((bytes - have + 1073741824) / 1000000000 + 1)) GB free under $KOMET_HOME; $((${room:-0} / 1000000000)) GB are."; return 1
  fi
  if [ "$have" != "$bytes" ]; then
    say "Fetching the drafting file $name ($((bytes / 1000000)) MB) from huggingface.co ..."
    curl -fL --retry 3 -C - -o "$folder/$name.part" "https://huggingface.co/$repo/resolve/$revision/$file" || { say "The drafting file could not be fetched."; return 1; }
  fi
  if [ "$(stat -c %s "$folder/$name.part")" != "$bytes" ] || [ "$(sha256sum "$folder/$name.part" | cut -d' ' -f1)" != "$sum" ]; then
    rm -f -- "$folder/$name.part"   # going on from it would only give the same wrong file again
    say "What was fetched is not the drafting file versions.lock names (size or SHA-256 differs). It was removed."; return 1
  fi
  mv -f "$folder/$name.part" "$folder/$name" && printf '%s\n' "$sum" > "$folder/$name.sha256" && chmod a+rx "$folder" && chmod a+r "$folder/$name"
}

ollama_in() { compose exec -T komet-ollama ollama "$@"; }

has_draft() {  # the model named $1 was made with the drafting file
  local text sum; sum="$(lock_value agent_draft sha256)"
  text="$(ollama_in show --modelfile "$1" </dev/null 2>/dev/null)" && [ -n "$sum" ] && [[ "$text" == *"$sum"* ]]
}

write_model() {  # $1: plain, or draft. Makes the alias with the chosen context
  local file="$KOMET_HOME/models/Modelfile.$MODEL_ALIAS" name blob
  if [ "$1" = draft ]; then   # the same file under the name the model server gives it: it then makes no second copy
    name="$(basename "$(lock_value agent_draft file)")"; blob="$KOMET_HOME/models/blobs/sha256-$(lock_value agent_draft sha256)"
    [ -e "$blob" ] || ln "$(draft_folder)/$name" "$blob" 2>/dev/null || true
  fi
  # DRAFT on top of a model by its name keeps its picture reader, template, parameters and licence (looked at with Ollama 0.40.26)
  { printf 'FROM %s\n' "$MODEL_BASE"
    if [ "$1" = draft ]; then printf 'DRAFT /models/komet-draft/%s\n' "$name"; fi
    printf 'PARAMETER num_ctx %s\nPARAMETER num_batch 2048\n' "$KOMET_HUB_CONTEXT"; } > "$file" || return 1
  ollama_in create "$MODEL_ALIAS" -f "/models/Modelfile.$MODEL_ALIAS" </dev/null >/dev/null || return 1
  # One that is loaded goes on as it was made before: the model server does not see that only the DRAFT line changed.
  ollama_in stop "$MODEL_ALIAS" </dev/null >/dev/null 2>&1 || true
}

draft_wanted() { [ "$MODEL_BASE" = "$MODEL_OWN" ] && [ "${KOMET_HUB_MODEL_PLAIN:-0}" != 1 ] && draft_here; }

model_fits() {  # the alias is there and made the way it is wanted now: one for another context may be from before `model` or `model plain`
  ollama_in show "$MODEL_ALIAS" </dev/null >/dev/null 2>&1 || return 1
  if draft_wanted; then has_draft "$MODEL_ALIAS"; else ! has_draft "$MODEL_ALIAS"; fi
}

model_answers() {  # the model is loaded and writes a few words; asked by komet-core, as people's messages are
  compose exec -T komet-core python -c '
import json, os, sys, urllib.request
body = json.dumps({"model": sys.argv[1], "prompt": "Say hello.", "stream": False, "options": {"num_predict": 16}}).encode()
ask = urllib.request.Request(os.environ["KOMET_HUB_OLLAMA_URL"] + "/api/generate", body, {"Content-Type": "application/json"})
print("answered" if json.load(urllib.request.urlopen(ask, timeout=600)).get("eval_count", 0) > 0 else "nothing")' "$MODEL_ALIAS" </dev/null 2>/dev/null | grep -qx answered
}

make_model() {  # $1: asked, when a person typed `model`: only then, and for a computer that has no model yet, is the drafting file fetched
  local fetch="${1:-}" why="KOMET uses the plain model: it works as before, only slower. To try again: $0 model"
  if ! ollama_in show "$MODEL_BASE" </dev/null >/dev/null 2>&1; then
    if [ "$MODEL_BASE" = "$MODEL_OWN" ]; then say "Fetching $MODEL_BASE (15 GB)..."; else say "Fetching $MODEL_BASE..."; fi
    ollama_in pull "$MODEL_BASE" </dev/null || die "$MODEL_BASE could not be fetched. To try again, going on where it stopped: $0 model"
    fetch=asked
  fi
  if [ "$MODEL_BASE" = "$MODEL_OWN" ] && [ "${KOMET_HUB_MODEL_PLAIN:-0}" != 1 ] && { [ "$fetch" = asked ] || draft_wanted; }; then
    if draft_fetch; then
      if [ "${1:-}" = asked ]; then cut_nobody_off; fi   # somebody may have begun while it was fetched
      if ! write_model draft; then say "The model server did not take the drafting file."
      elif [ "$fetch" = asked ] && ! model_answers; then say "The model did not answer with its drafting file."
      else say "Model alias $MODEL_ALIAS is ready, with its drafting file."; return 0; fi
      rm -f -- "$(draft_folder)/$(basename "$(lock_value agent_draft file)").sha256"   # so that a later start does not take it up by itself; `model` looks at the file again
    fi
    say "$why"
  fi
  write_model plain || die "The model server did not make $MODEL_ALIAS. See: $0 logs komet-ollama"
  say "Model alias $MODEL_ALIAS is ready."
}

ready_model() { model_fits || make_model; }   # after a start: the alias is made when it is missing

model_reads() {  # the most tokens the model $1 can read at a time, as the model server says; nothing when it does not say
  ollama_in show "$1" </dev/null 2>/dev/null | awk '$1 == "context" && $2 == "length" {print $3; exit}' | grep -xE '[0-9]+' || true
}

model_to() {  # $1: a model that is here, $2: 32k, 64k, 128k or 256k. KOMET works with it from now on, or goes on as it was
  local base="$1" size="$2" want reads before="$MODEL_BASE" context="$KOMET_HUB_CONTEXT" old="$MODEL_ALIAS"
  ollama_in show "$base" </dev/null >/dev/null 2>&1 || die "$base is not on this computer. Settings, Advanced fetches it. Nothing was changed."
  ollama_in show "$base" </dev/null | awk 'NF == 0 {on=0} on && $1 == "tools" {found=1} $1 == "Capabilities" {on=1} END {exit !found}' \
    || die "$base cannot use tools, so KOMET cannot work with it. Nothing was changed."
  reads="$(model_reads "$base")"
  if [ -z "$size" ]; then   # as now, or less when the model cannot read that much
    want="$KOMET_HUB_CONTEXT"
    while [ -n "$reads" ] && [ "$want" -gt "$reads" ] && [ "$want" -gt 32768 ]; do want=$((want / 2)); done
  else
    case "$size" in 32k|64k|128k|256k) want=$(( ${size%k} * 1024 )) ;; *) die "model use <name> [32k | 64k | 128k | 256k]" ;; esac
  fi
  [ -z "$reads" ] || [ "$want" -le "$reads" ] || die "$base reads at most $((reads / 1024))K tokens at a time. Nothing was changed."
  cut_nobody_off
  use_model "$base" "$want"
  if (make_model) && compose up -d --build --remove-orphans && answers "${KOMET_HUB_START_WAIT:-120}" && model_answers; then
    [ "$old" = "$MODEL_ALIAS" ] || ollama_in stop "$old" </dev/null >/dev/null 2>&1 || true
    say "KOMET works with $base now and reads up to $((want / 1024))K tokens at a time. A conversation goes on with it from its next message."
    [ "$base" = "$MODEL_OWN" ] || say "KOMET was tested with its own model only ($MODEL_OWN). To go back to it: $0 model own"
    return 0
  fi
  use_model "$before" "$context"
  compose up -d --build --remove-orphans || true
  die "$base did not answer, so KOMET works with $before as before."
}

use_model() {  # remember the model $1 with a context of $2 tokens, for this run and every later one
  MODEL_BASE="$1"; set_line KOMET_HUB_CONTEXT "$2"
  # KOMET's own is not written down: so a version with another own model, a later one or the one `back` returns to, works with its own
  if [ "$1" = "$MODEL_OWN" ]; then drop_line KOMET_HUB_MODEL_BASE
  else set_line KOMET_HUB_MODEL_BASE "$1"; fi
  MODEL_ALIAS="$(alias_of "$1" "$(($2 / 1024))")"
  export KOMET_HUB_MODEL_BASE="$1" KOMET_HUB_CONTEXT="$2" KOMET_HUB_MODEL="$MODEL_ALIAS"
}

model_command() {  # komet-hub.sh model [plain | use <name> [size] | own [size]]
  ollama_in list </dev/null >/dev/null 2>&1 || die "KOMET is not running. Start it first: $0 up"
  case "${1:-}" in
    use) model_name "${2:-}" || die "That is not a model's name. Like: gpt-oss:20b, or hf.co/user/repo:quant. Nothing was changed."
      model_to "$2" "${3:-}"; return 0 ;;
    own) model_to "$MODEL_OWN" "${2:-}"; return 0 ;;
    plain) [ "$MODEL_BASE" = "$MODEL_OWN" ] || die "KOMET works with $MODEL_BASE now, which has no drafting file. For KOMET's own model: $0 model own" ;;
  esac
  cut_nobody_off
  case "${1:-}" in
    plain) set_line KOMET_HUB_MODEL_PLAIN 1; KOMET_HUB_MODEL_PLAIN=1; make_model asked
      say "KOMET uses the plain model until you type: $0 model" ;;
    "") set_line KOMET_HUB_MODEL_PLAIN 0; KOMET_HUB_MODEL_PLAIN=0; make_model asked ;;
    *) die "model | model plain | model use <name> [size] | model own [size]" ;;
  esac
}

model_hint() {  # after a start: that one line makes KOMET faster. Nothing is fetched unasked
  if [ "$MODEL_BASE" != "$MODEL_OWN" ] || [ "${KOMET_HUB_MODEL_PLAIN:-0}" = 1 ] || [ -z "$(lock_value agent_draft sha256)" ] || has_draft "$MODEL_ALIAS"; then return 0; fi
  say "KOMET's answers can come faster: this fetches a 0.5 GB file once and uses it: $0 model"
}

account() {
  local action="${1:-}"; shift || true
  case "$action" in
    list|disable|enable) compose exec -T komet-core python -m komet.hub.accounts "$action" "$@" ;;
    add|password)
      [ -n "${1:-}" ] || die "a name is needed"
      local password
      if [ -t 0 ]; then read -r -s -p "Password for $1: " password; echo; else IFS= read -r password; fi
      printf '%s\n' "$password" | compose exec -T komet-core python -m komet.hub.accounts "$action" "$@"
      unset password ;;
    *) die "account add <name> [--admin] | password <name> | disable <name> | enable <name> | list" ;;
  esac
}

address() {
  local port; port="$(sed -n 's/^KOMET_HUB_PORT=//p' "$ENV_FILE" 2>/dev/null | head -1)"
  printf 'http://localhost:%s' "${port:-3090}"
}

answers() {  # the hub's page comes within $1 seconds
  local where; where="$(address)/hub/"
  for _ in $(seq "$1"); do curl -fsS -o /dev/null --max-time 3 "$where" 2>/dev/null && return 0; sleep 1; done
  return 1
}

# ---- Remote access ---------------------------------------------------------------
# Tailscale's program on this computer takes the owner's devices' requests (https, tailnet only) and hands them to
# komet-core's remote door, a port published to this computer alone. This script never installs Tailscale, never
# signs in to it, never runs sudo and never turns on Funnel (the public internet): it asks Tailscale what is true,
# and refuses with the one command the person has to run. Tailscale's answers are JSON, read with python3.
REMOTE_HTTPS=443   # the address has no port in it: https://<this computer>.<tailnet>.ts.net
remote_port() { printf '%s' "${KOMET_HUB_REMOTE_PORT:-3091}"; }
set_line() { if grep -q "^$1=" "$ENV_FILE"; then sed -i "s|^$1=.*|$1=$2|" "$ENV_FILE"; else printf '%s=%s\n' "$1" "$2" >> "$ENV_FILE"; fi; }
drop_line() { sed -i "/^$1=/d" "$ENV_FILE"; }
limited() { if command -v timeout >/dev/null 2>&1; then timeout "$@"; else shift; "$@"; fi; }   # Tailscale's command can wait for a person; never here

tailscale_says() {  # one word about Tailscale on this computer; after "ready" and "nocert", this computer's name there
  command -v tailscale >/dev/null 2>&1 || { printf 'missing'; return 0; }
  command -v python3 >/dev/null 2>&1 || { printf 'nopython'; return 0; }
  local text; text="$(limited 15 tailscale status --json </dev/null 2>/dev/null || true)"
  [ -n "$text" ] || { printf 'stopped'; return 0; }
  printf '%s' "$text" | python3 -c '
import json, sys
try:
    told = json.load(sys.stdin)
except ValueError:
    told = None
if not isinstance(told, dict):
    print("stopped")
    raise SystemExit
state = told.get("BackendState")
name = str((told.get("Self") or {}).get("DNSName") or "").rstrip(".").lower()
certificates = [str(item).lower() for item in told.get("CertDomains") or []]
if state in ("NeedsLogin", "NoState", "NeedsMachineAuth"):
    print("signedout")
elif state != "Running":
    print("down")
elif not name:
    print("signedout")
elif name not in certificates:
    print("nocert", name)
else:
    print("ready", name)
'
}

tailscale_mapping() {  # what Tailscale serves on the https port of this computer: none, komet (ours and nothing else), other, funnel, unknown
  local text; text="$(limited 15 tailscale serve status --json </dev/null 2>/dev/null)" || { printf 'unknown'; return 0; }
  [ -n "$text" ] || text='{}'
  printf '%s' "$text" | python3 -c '
import json, sys
port, ours = sys.argv[1], "http://127.0.0.1:" + sys.argv[2]
try:
    told = json.load(sys.stdin)
except ValueError:
    print("unknown")
    raise SystemExit
told = told if isinstance(told, dict) else {}
komet = other = funnel = False
for part in [told] + [item for item in (told.get("Foreground") or {}).values() if isinstance(item, dict)]:
    for where, site in (part.get("Web") or {}).items():
        if not where.endswith(":" + port):
            continue
        handlers = (site or {}).get("Handlers") or {}
        if list(handlers) == ["/"] and (handlers["/"] or {}).get("Proxy") == ours:
            komet = True
        else:
            other = True
    forward = (part.get("TCP") or {}).get(port) or {}
    if forward and not forward.get("HTTPS"):
        other = True
    if any(on and where.endswith(":" + port) for where, on in (part.get("AllowFunnel") or {}).items()):
        funnel = True
print("funnel" if funnel else "other" if other else "komet" if komet else "none")
' "$REMOTE_HTTPS" "$(remote_port)"
}

remote_is_on() { [ "${KOMET_HUB_REMOTE:-0}" = 1 ] && [ -n "${KOMET_HUB_REMOTE_ORIGIN:-}" ]; }

remote_note() {  # what is true about remote access, and every difference between the switch and Tailscale; "brief": say nothing when it is simply off
  local told word name mapping
  told="$(tailscale_says)"; word="${told%% *}"; name="${told#* }"
  if remote_is_on; then
    say "Remote access is on: $KOMET_HUB_REMOTE_ORIGIN/hub/ (for the devices of your Tailscale network, after KOMET's own sign-in)."
    case "$word" in
      missing) say "  But Tailscale is not installed on this computer any more, so KOMET cannot be reached from outside." ;;
      nopython) say "  python3 is needed to ask Tailscale whether that still holds." ;;
      stopped) say "  But Tailscale's service is not running, so KOMET cannot be reached from outside until it runs (sudo systemctl enable --now tailscaled)." ;;
      signedout) say "  But this computer is not signed in to Tailscale, so KOMET cannot be reached from outside until it is (sudo tailscale up --operator=\$USER)." ;;
      down) say "  But Tailscale is switched off on this computer, so KOMET cannot be reached from outside until it is on (sudo tailscale up --operator=\$USER)." ;;
      *)
        [ "https://$name" = "$KOMET_HUB_REMOTE_ORIGIN" ] || say "  But this computer is called $name on Tailscale now, and KOMET answers to the old name only. Run: $0 remote on"
        [ "$word" = ready ] || say "  But HTTPS certificates are turned off for your Tailscale network, so the address does not work until they are on again."
        mapping="$(tailscale_mapping)"
        case "$mapping" in
          none) say "  But Tailscale holds no mapping to KOMET (it was removed outside KOMET), so the address does not answer. Run: $0 remote on" ;;
          other) say "  But Tailscale serves something else on this computer's https port, not KOMET alone. See: tailscale serve status" ;;
          funnel) say "  WARNING: Tailscale Funnel is on for this address, which offers it to the public internet. KOMET refuses such requests, but turn it off: tailscale funnel --https=$REMOTE_HTTPS off" ;;
          unknown) say "  Tailscale could not be asked what it serves." ;;
        esac ;;
    esac
    return 0
  fi
  [ "${1:-}" = brief ] || say "Remote access is off."
  case "$word" in ready|nocert|down|signedout) ;; *) return 0 ;; esac
  if [ "$(tailscale_mapping)" = komet ]; then
    say "Remote access is off, but Tailscale still holds a mapping to KOMET's remote port. It leads nowhere. Remove it: tailscale serve --https=$REMOTE_HTTPS off"
  fi
}

remote_on() {
  local told word name mapping answer
  told="$(tailscale_says)"; word="${told%% *}"; name="${told#* }"
  case "$word" in
    missing) die "Tailscale is not installed on this computer, so remote access stays off. README.md, Step 11, has the steps." ;;
    nopython) die "python3 is needed to read what Tailscale says. Remote access stays off." ;;
    stopped) die "Tailscale is installed but its service is not running, so remote access stays off. Start it: sudo systemctl enable --now tailscaled" ;;
    signedout) die "This computer is not signed in to Tailscale, so remote access stays off. Sign in: sudo tailscale up --operator=\$USER" ;;
    down) die "Tailscale is switched off on this computer, so remote access stays off. Switch it on: sudo tailscale up --operator=\$USER" ;;
    nocert) die "HTTPS certificates are not turned on for your Tailscale network, so remote access stays off. Turn them on at https://login.tailscale.com/admin/dns (HTTPS Certificates, Enable HTTPS) and run this again." ;;
  esac
  [[ "$name" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?\.[a-z0-9]([a-z0-9-]*[a-z0-9])?\.ts\.net$ ]] \
    || die "This computer's name on Tailscale ($name) is not a ts.net name, which is the only kind KOMET answers to. Remote access stays off."
  mapping="$(tailscale_mapping)"
  case "$mapping" in
    funnel) die "Tailscale Funnel is on for this computer's https port: KOMET's sign-in page would be offered to the public internet. Remote access stays off. Turn Funnel off first: tailscale funnel --https=$REMOTE_HTTPS off" ;;
    other) die "Tailscale already serves something else on this computer's https port (see: tailscale serve status). KOMET does not replace it; remote access stays off." ;;
    unknown) die "Tailscale could not be asked what it serves. Remote access stays off." ;;
  esac
  # The mapping first: it is the step that can be refused, and until komet-core has its remote door it leads to a closed port.
  if ! answer="$(limited 30 tailscale serve --bg --https="$REMOTE_HTTPS" "http://127.0.0.1:$(remote_port)" </dev/null 2>&1)"; then
    case "$answer" in
      *[Dd]enied*|*operator*) die "Tailscale did not let this user change what it serves, so remote access stays off. Allow it once: sudo tailscale set --operator=\$USER   and run this again, itself without sudo." ;;
      *) die "Tailscale did not take the mapping to KOMET, so remote access stays off. It said: $(printf '%s' "$answer" | head -1)" ;;
    esac
  fi
  if [ "$(tailscale_mapping)" != komet ]; then
    limited 15 tailscale serve --https="$REMOTE_HTTPS" off </dev/null >/dev/null 2>&1 || true
    die "Tailscale took the command but does not show the mapping to KOMET alone, so it was taken away again. Remote access stays off."
  fi
  set_line KOMET_HUB_REMOTE 1; set_line KOMET_HUB_REMOTE_ORIGIN "https://$name"
  export KOMET_HUB_REMOTE=1 KOMET_HUB_REMOTE_ORIGIN="https://$name"
  if ! compose up -d --build --remove-orphans; then   # komet-core is made again with its remote door
    limited 15 tailscale serve --https="$REMOTE_HTTPS" off </dev/null >/dev/null 2>&1 || true
    set_line KOMET_HUB_REMOTE 0; sed -i '/^KOMET_HUB_REMOTE_ORIGIN=/d' "$ENV_FILE"
    export KOMET_HUB_REMOTE=0; unset KOMET_HUB_REMOTE_ORIGIN
    compose up -d --build --remove-orphans >/dev/null 2>&1 || true
    die "KOMET did not start with its remote door, so the mapping was removed and remote access is off again."
  fi
  say "Remote access is on. On a device of your Tailscale network, open: https://$name/hub/"
  say "From another computer's terminal: komet login --hub https://$name"
  say "KOMET's own sign-in is asked for there as here. Only devices of your Tailscale network reach the address; nothing is opened on the home network."
}

remote_off() {
  local word left="" ended
  word="$(tailscale_says)"; word="${word%% *}"
  case "$word" in
    missing) ;;   # no Tailscale, no mapping
    ready|nocert|down|signedout)
      case "$(tailscale_mapping)" in
        komet)
          limited 15 tailscale serve --https="$REMOTE_HTTPS" off </dev/null >/dev/null 2>&1 || true
          [ "$(tailscale_mapping)" = none ] || left=1 ;;
        none) ;;
        *) left=1 ;;   # something else is there, or it could not be read: not KOMET's to remove, and said below
      esac ;;
    *) left=1 ;;
  esac
  set_line KOMET_HUB_REMOTE 0; sed -i '/^KOMET_HUB_REMOTE_ORIGIN=/d' "$ENV_FILE"
  export KOMET_HUB_REMOTE=0; unset KOMET_HUB_REMOTE_ORIGIN
  compose up -d --build --remove-orphans   # komet-core is made again without its remote door: the port is gone from this computer
  for _ in $(seq 20); do   # the sign-ins made from outside are good at the remote door only; they are removed as well
    ended="$(compose exec -T komet-core python -m komet.hub.accounts end-remote 2>/dev/null | tail -1)" && break; sleep 1
  done
  say "Remote access is off: KOMET's remote door is closed and its port is no longer on this computer."
  case "${ended:-}" in ''|0|*[!0-9]*) ;; *) say "Sign-ins made from outside that were ended: $ended." ;; esac
  if [ -n "$left" ]; then
    say "Tailscale could not be shown to hold no mapping on its https port (it is not running, or serves something else). A mapping to KOMET would lead nowhere now; when Tailscale runs, look with: tailscale serve status   and remove KOMET's with: tailscale serve --https=$REMOTE_HTTPS off"
  fi
}

remote_sign_ins() {  # who is signed in from outside: the account, when, and when last used
  local rows; rows="$(compose exec -T komet-core python -m komet.hub.accounts remote 2>/dev/null)" || { say "Signed in from outside: KOMET is not running, so this could not be asked."; return 0; }
  if [ -z "$rows" ]; then say "Signed in from outside: nobody."; return 0; fi
  say "Signed in from outside (account, signed in, last used); end them all with: $0 remote end"
  printf '%s\n' "$rows" | sed 's/^/  /'
}

# ---- The switches in the page's Settings -----------------------------------
# komet-core leaves a request in switch/ask and reads switch/said; scripts/hub/komet_switch.py, a systemd user service,
# does the rest. komet-core runs as another user, so `ask` is open to all, inside a folder only this user can enter.
switch_folders() {
  mkdir -p "$KOMET_HOME/switch/ask" "$KOMET_HOME/switch/said"
  chmod 700 "$KOMET_HOME/switch"; chmod 777 "$KOMET_HOME/switch/ask"; chmod 755 "$KOMET_HOME/switch/said"
}
switch_unit() { printf 'komet-switch%s.service' "${KOMET_HUB_PROJECT:+-$KOMET_HUB_PROJECT}"; }
switch_unit_file() { printf '%s/systemd/user/%s' "${XDG_CONFIG_HOME:-$HOME/.config}" "$(switch_unit)"; }

switches_on() {
  [ "$REPO" = "$APP" ] || die "The switches belong to the installed KOMET: $0 install, then $APP/scripts/hub/komet-hub.sh switches on"
  command -v python3 >/dev/null || die "python3 is needed for the switches."
  systemctl --user show-environment >/dev/null 2>&1 || die "This computer has no systemd for your user, which the switches need. Nothing was changed."
  local file; file="$(switch_unit_file)"
  mkdir -p "$(dirname "$file")"; switch_folders
  printf '%s\n' '[Unit]' "Description=KOMET: the switches in its page's Settings" '' '[Service]' \
    "Environment=\"KOMET_HOME=${KOMET_HOME//%/%%}\"" "ExecStart=python3 \"${REPO//%/%%}/scripts/hub/komet_switch.py\"" \
    'Restart=always' 'RestartSec=5' '' '[Install]' 'WantedBy=default.target' > "$file"
  systemctl --user daemon-reload
  systemctl --user enable -q "$(switch_unit)" && systemctl --user restart "$(switch_unit)" || die "The service $(switch_unit) could not be started. See: systemctl --user status $(switch_unit)"
  set_line KOMET_HUB_SWITCHES 1; export KOMET_HUB_SWITCHES=1
  compose up -d --build --remove-orphans
  say "An administrator can change KOMET's switches in the page now (Settings, Switches), at this computer only."
}

switches_off() {
  set_line KOMET_HUB_SWITCHES 0; export KOMET_HUB_SWITCHES=0
  local file; file="$(switch_unit_file)"
  if [ -f "$file" ]; then
    systemctl --user disable -q --now "$(switch_unit)" 2>/dev/null || true
    rm -f "$file"; systemctl --user daemon-reload 2>/dev/null || true
  fi
  compose up -d --build --remove-orphans
  rm -rf "$KOMET_HOME/switch"
  say "KOMET's switches are changed with this command only now. The service is gone."
}

short() { git -C "$APP" rev-parse --short "$1"; }
installed() {  # the installed copy's own script, which may be of another version: what this one holds for the model is not handed on
  env -u KOMET_HUB_MODEL_BASE -u KOMET_HUB_MODEL_OWN -u KOMET_HUB_MODEL -u KOMET_HUB_CONTEXT -u KOMET_HUB_LOADED \
    bash "$APP/scripts/hub/komet-hub.sh" "$@"
}

untouched() {  # the installed copy is moved by this script alone
  [ -z "$(git -C "$APP" status --porcelain --untracked-files=no)" ] \
    || die "$APP has changes of its own. It is not edited by hand: undo them (git -C \"$APP\" checkout -- .) and run this again."
}

keep_data() {  # a copy of the accounts, the conversation list and the memory, taken while komet-core is stopped
  [ -d "$KOMET_HOME/data/core/hub" ] || return 0
  mkdir -p "$KOMET_HOME/backups"; chmod 700 "$KOMET_HOME/backups"
  local file; file="$KOMET_HOME/backups/hub-$(date -u +%Y%m%d-%H%M%S)-$1.tar"
  ( umask 077
    docker run --rm --user 10003:10003 -v "$KOMET_HOME/data/core:/data:ro" --entrypoint tar "$(image_of komet-ollama)" \
      -C /data --exclude=hub/keep -cf - hub > "$file" ) || { rm -f "$file"; return 1; }
  # shellcheck disable=SC2012
  ls -1t "$KOMET_HOME/backups"/hub-*.tar | tail -n +6 | while IFS= read -r old; do rm -f "$old"; done
  say "Kept a copy of KOMET's accounts, conversation list and memory: $file"
}

beginning() {  # how many conversations are only just being started: the engine does not count those yet (komet/hub/working.py)
  # A KOMET from before that question, or one whose gateway does not run, has none to tell of.
  local count; count="$(compose exec -T komet-core python -m komet.hub.working </dev/null 2>/dev/null | tail -1)" || count=0
  case "$count" in ''|*[!0-9]*) count=0 ;; esac
  printf '%s' "$count"
}

cut_nobody_off() {  # before a restart: refuse while KOMET works in a conversation
  [ "$NOW" = 0 ] || return 0
  local turns
  # An engine that cannot be asked has no turn to lose, and an update may be what repairs it: then the command goes on.
  turns="$(compose exec -T komet-engine python -c '
import os, urllib.request
ask = urllib.request.Request("http://127.0.0.1:8000/api/conversations/count?status=running", headers={"X-Session-API-Key": os.environ["OH_SESSION_API_KEYS_0"]})
print(int(urllib.request.urlopen(ask, timeout=10).read()))' </dev/null 2>/dev/null)" || turns=""
  case "$turns" in
    ''|*[!0-9]*) return 0 ;;
    0) turns="$(beginning)"
       [ "$turns" = 0 ] || die "KOMET is just beginning in $turns conversation(s), and this restarts it. Wait until it has finished, then run this again. To cut it off all the same, add --now. Nothing was changed." ;;
    *) die "KOMET is working in $turns conversation(s), and this restarts it. Wait until it has finished or press Stop, then run this again. To cut it off all the same, add --now. Nothing was changed." ;;
  esac
}

move_to() {  # run KOMET from the commit $1 of the installed copy; put the old one back if the new one does not start
  local new="$1" old
  old="$(git -C "$APP" rev-parse HEAD)"
  prepare
  cut_nobody_off
  compose stop komet-core >/dev/null 2>&1 || true
  if ! keep_data "$(short "$old")"; then
    installed up >/dev/null 2>&1 || true
    die "KOMET's data could not be copied first, so nothing was changed."
  fi
  git -C "$APP" checkout -q --detach "$new" || { installed up >/dev/null 2>&1 || true; die "that version could not be checked out; nothing was changed."; }
  if installed up && answers "${KOMET_HUB_START_WAIT:-120}"; then
    printf '%s\n' "$old" > "$KOMET_HOME/app.previous"
    installed cli >/dev/null; installed desktop >/dev/null
    say "KOMET is at $(short "$new") now (before: $(short "$old")). To return to it: $APP/scripts/hub/komet-hub.sh back"
  else
    say "The new version did not start. Putting $(short "$old") back." >&2
    git -C "$APP" checkout -q --detach "$old"
    { installed up && answers "${KOMET_HUB_START_WAIT:-120}"; } \
      || die "KOMET did not start at $(short "$old") either. See: $APP/scripts/hub/komet-hub.sh logs"
    die "KOMET is at $(short "$old") again and running. The start of $(short "$new") failed; your data was not changed."
  fi
}

# ---- Backup and restore ---------------------------------------------------------------
# Neither may meet a command that starts, stops or moves KOMET (its window starts it by itself when the page does not
# answer). Those hold the lock together; a backup or a restore holds it alone.
one_at_a_time() {  # $1: the command, $2: its other words
  [ -z "${KOMET_HUB_LOCKED:-}" ] && [ -d "$KOMET_HOME" ] || return 0
  local quiet_exit=""
  case "$1" in ''|status|account|logs|cli|desktop|open|remove-everything) return 0 ;; esac   # the last takes the lock itself, from its copy
  case "$1 ${2:-}" in
    "backup daily") return 0 ;;   # only says how it stands
    "backup daily run") quiet_exit=1 ;;   # the timer's: it looks again in a quarter of an hour
  esac
  command -v flock >/dev/null || return 0
  exec 9> "$KOMET_HOME/.komet-hub.lock"
  case "$1" in
    backup|restore) flock -n 9 || { [ -z "$quiet_exit" ] || exit 0; false; } || die "Another komet-hub.sh command is at work. Wait until it has ended." ;;
    *) flock -s -n 9 || die "A backup or a restore is at work, and KOMET starts again when it has ended. Nothing was done." ;;
  esac
  if [ -f "$KOMET_HOME/.restoring" ]; then   # a power cut in the middle of a restore: put back what was there before anything starts
    # shellcheck source=scripts/hub/komet-backup.sh
    . "$REPO/scripts/hub/komet-backup.sh"
    ( bk_guard; prepare; bk_settle ) || die "A restore was cut off and could not be put right. Nothing was started."
  fi
}

command="${1:-}"; shift || true
NOW=0
case "$command" in
  install|update|back|remote|internet|browser|team|tasks|switches|context|loaded|model)
    if [ $# -gt 0 ] && [ "${!#}" = --now ]; then NOW=1; set -- "${@:1:$#-1}"; fi ;;
esac
if [ "$command $*" = "backup daily run" ]; then   # the timer's quarter-hourly look: nearly always there is nothing to do
  # shellcheck source=scripts/hub/komet-backup.sh
  . "$REPO/scripts/hub/komet-backup.sh"
  daily_due || exit 0
fi
one_at_a_time "$command" "$*"
case "$command ${1:-}" in
  "remote on"|"remote off"|"internet on"|"internet off"|"browser on"|"browser off"|"team on"|"team off"|"tasks on"|"tasks off"|"switches on"|"switches off"|"context "*k|"loaded always"|"loaded 1h"|"loaded 10m")
    prepare; cut_nobody_off ;;
esac
case "$command" in
  backup|restore)
    # shellcheck source=scripts/hub/komet-backup.sh
    . "$REPO/scripts/hub/komet-backup.sh"
    "${command}_now" "$@" ;;
  remove-everything)
    # shellcheck source=scripts/hub/komet-backup.sh
    . "$REPO/scripts/hub/komet-backup.sh"
    # shellcheck source=scripts/hub/komet-remove.sh
    . "$REPO/scripts/hub/komet-remove.sh"
    remove_everything "$@" ;;
  up)
    prepare
    if [ "${1:-}" = "--internet" ]; then export KOMET_HUB_INTERNET=1; fi
    compose up -d --build --remove-orphans
    tell_version
    for _ in $(seq 60); do compose exec -T komet-ollama ollama list >/dev/null 2>&1 && break; sleep 1; done
    ready_model
    model_hint
    say "KOMET hub: http://localhost:${KOMET_HUB_PORT:-3090}/hub/"
    [ "$(compose exec -T komet-core python -m komet.hub.accounts list | wc -l)" -gt 0 ] || say "No account yet: $0 account add <name> --admin"
    remote_note brief ;;   # remote access: said when it is on, and when Tailscale and the switch differ
  down)
    prepare; compose down
    # The mapping in Tailscale is kept: it leads to a closed port of this computer and publishes nothing, and so
    # stopping, updating and going back neither depend on Tailscale nor come back without remote access.
    if remote_is_on; then say "Remote access stays switched on: until KOMET is started again, $KOMET_HUB_REMOTE_ORIGIN/hub/ answers with an error. To close it: $0 remote off"; fi ;;
  remote)
    prepare
    case "${1:-}" in
      on) remote_on ;;
      off) remote_off ;;
      end)
        ended="$(compose exec -T komet-core python -m komet.hub.accounts end-remote | tail -1)" || die "KOMET is not running, so nothing could be ended. Start it: $0 up"
        say "Sign-ins made from outside that were ended: ${ended:-0}." ;;
      "") remote_note; if remote_is_on; then remote_sign_ins; fi ;;
      *) die "remote on | off | end" ;;
    esac ;;
  internet)
    prepare
    case "${1:-}" in
      on|off)
        want=0; [ "$1" = off ] || want=1
        if grep -q '^KOMET_HUB_INTERNET=' "$ENV_FILE"; then sed -i "s/^KOMET_HUB_INTERNET=.*/KOMET_HUB_INTERNET=$want/" "$ENV_FILE"
        else printf 'KOMET_HUB_INTERNET=%s\n' "$want" >> "$ENV_FILE"; fi
        export KOMET_HUB_INTERNET="$want"
        compose up -d --build --remove-orphans   # the engine and the gateway are made again with or without the way out
        if [ "$want" = 1 ]; then say "The agent can reach public web addresses now (ports 80 and 443, through KOMET's proxy). New conversations are told."
        else say "The agent has no way out to the internet now."; fi ;;
      "") if [ "${KOMET_HUB_INTERNET:-0}" = 1 ]; then say "The agent's internet is on."; else say "The agent's internet is off."; fi ;;
      *) die "internet on | off" ;;
    esac ;;
  browser)
    prepare
    case "${1:-}" in
      on|off)
        want=0; [ "$1" = off ] || want=1
        if grep -q '^KOMET_HUB_BROWSER=' "$ENV_FILE"; then sed -i "s/^KOMET_HUB_BROWSER=.*/KOMET_HUB_BROWSER=$want/" "$ENV_FILE"
        else printf 'KOMET_HUB_BROWSER=%s\n' "$want" >> "$ENV_FILE"; fi
        export KOMET_HUB_BROWSER="$want"
        compose up -d --build --remove-orphans   # the gateway is made again and tells new conversations
        if [ "$want" = 1 ]; then say "KOMET has its own browser now, inside the engine. New conversations are told. What it opens appears under Work, Browser."
        else say "KOMET has no browser now."; fi ;;
      "") if [ "${KOMET_HUB_BROWSER:-0}" = 1 ]; then say "The agent's browser is on."; else say "The agent's browser is off."; fi ;;
      *) die "browser on | off" ;;
    esac ;;
  team)
    prepare
    case "${1:-}" in
      on|off)
        want=0; [ "$1" = off ] || want=1
        if grep -q '^KOMET_HUB_TEAM=' "$ENV_FILE"; then sed -i "s/^KOMET_HUB_TEAM=.*/KOMET_HUB_TEAM=$want/" "$ENV_FILE"
        else printf 'KOMET_HUB_TEAM=%s\n' "$want" >> "$ENV_FILE"; fi
        export KOMET_HUB_TEAM="$want"
        compose up -d --build --remove-orphans   # the engine and the gateway are made again and told
        if [ "$want" = 1 ]; then say "KOMET can hand work to its specialists now: a researcher, a coder, a writer and a reviewer. New conversations are told. Their work shows in the same conversation."
        else say "KOMET works alone now. A hand-off that was under way is stopped and the conversation says so."; fi ;;
      "") if [ "${KOMET_HUB_TEAM:-1}" = 1 ]; then say "KOMET's specialists are on."; else say "KOMET's specialists are off."; fi ;;
      *) die "team on | off" ;;
    esac ;;
  tasks)
    prepare
    case "${1:-}" in
      on|off)
        want=0; [ "$1" = off ] || want=1
        if grep -q '^KOMET_HUB_TASKS=' "$ENV_FILE"; then sed -i "s/^KOMET_HUB_TASKS=.*/KOMET_HUB_TASKS=$want/" "$ENV_FILE"
        else printf 'KOMET_HUB_TASKS=%s\n' "$want" >> "$ENV_FILE"; fi
        export KOMET_HUB_TASKS="$want"
        compose up -d --build --remove-orphans   # the gateway is made again: its scheduler starts runs, or starts none
        if [ "$want" = 1 ]; then say "KOMET may run tasks at their times now, for each account that turned its own switch on (Settings, Tasks). New conversations are told how to note a task."
        else say "KOMET runs no tasks now. They are kept and listed; nothing starts by itself."; fi ;;
      "") if [ "${KOMET_HUB_TASKS:-0}" = 1 ]; then say "Tasks are on."; else say "Tasks are off."; fi ;;
      *) die "tasks on | off" ;;
    esac ;;
  switches)
    prepare
    case "${1:-}" in
      on) switches_on ;;
      off) switches_off ;;
      "") if [ "${KOMET_HUB_SWITCHES:-0}" = 1 ]; then say "The switches in the page's Settings are on."; else say "The switches in the page's Settings are off."; fi ;;
      *) die "switches on | off" ;;
    esac ;;
  context)
    prepare
    case "${1:-}" in
      32k|64k|128k|256k)
        want=$(( ${1%k} * 1024 )); reads="$(model_reads "$MODEL_BASE")"
        [ -z "$reads" ] || [ "$want" -le "$reads" ] || die "$MODEL_BASE reads at most $((reads / 1024))K tokens at a time. Nothing was changed."
        if grep -q '^KOMET_HUB_CONTEXT=' "$ENV_FILE"; then sed -i "s/^KOMET_HUB_CONTEXT=.*/KOMET_HUB_CONTEXT=$want/" "$ENV_FILE"
        else printf 'KOMET_HUB_CONTEXT=%s\n' "$want" >> "$ENV_FILE"; fi
        export KOMET_HUB_CONTEXT="$want"; MODEL_ALIAS="$(alias_of "$MODEL_BASE" "${1%k}")"; export KOMET_HUB_MODEL="$MODEL_ALIAS"
        compose up -d --build --remove-orphans   # the gateway is made again and told the new size
        for _ in $(seq 60); do compose exec -T komet-ollama ollama list >/dev/null 2>&1 && break; sleep 1; done
        model_fits || make_model
        say "KOMET reads up to $1 tokens at a time now. The model is loaded again with the next message; new conversations use the new size." ;;
      "") say "KOMET reads up to $((KOMET_HUB_CONTEXT / 1024))K tokens at a time ($MODEL_ALIAS). Others: context 32k | 64k | 128k | 256k (larger is slower: docs/PERFORMANCE.md)." ;;
      *) die "context 32k | 64k | 128k | 256k" ;;
    esac ;;
  loaded)
    prepare
    case "${1:-}" in
      always|1h|10m)
        want="$1"; [ "$want" != always ] || want=-1
        set_line KOMET_HUB_LOADED "$want"; export KOMET_HUB_LOADED="$want"
        compose up -d --build --remove-orphans   # the model server and the gateway are made again and told
        for _ in $(seq 60); do compose exec -T komet-ollama ollama list >/dev/null 2>&1 && break; sleep 1; done
        if [ "$want" = -1 ]; then say "The model stays loaded now."; else say "The model leaves memory $want after its last use now. The first message after that waits until it is loaded again."; fi ;;
      "") if [ "$KOMET_HUB_LOADED" = -1 ]; then say "The model stays loaded."; else say "The model leaves memory $KOMET_HUB_LOADED after its last use."; fi ;;
      *) die "loaded always | 1h | 10m" ;;
    esac ;;
  check)
    # shellcheck source=scripts/hub/komet-backup.sh
    . "$REPO/scripts/hub/komet-backup.sh"
    # shellcheck source=scripts/hub/komet-check.sh
    . "$REPO/scripts/hub/komet-check.sh"
    check_now "$@" ;;
  status)
    prepare; compose ps; compose exec -T komet-ollama ollama ps
    if [ -d "$APP/.git" ]; then say "Installed: $(git -C "$APP" log -1 --format='%h, %cs, %s')"; else say "Not installed: this runs from $REPO."; fi
    # shellcheck source=scripts/hub/komet-backup.sh
    . "$REPO/scripts/hub/komet-backup.sh"; daily_says
    remote_note ;;
  account) prepare; account "$@" ;;
  model)   prepare; model_command "$@" ;;
  logs)    prepare; compose logs --tail 100 "$@" ;;
  cli)
    command -v python3 >/dev/null || die "python3 is needed for the komet command"
    mkdir -p "$HOME/.local/bin"
    ln -sfn "$REPO/cli/komet.py" "$HOME/.local/bin/komet"
    say "komet is at $HOME/.local/bin/komet. Sign in with: komet login"
    case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) say "Add $HOME/.local/bin to PATH to run it by name." ;; esac ;;
  desktop)
    command -v python3 >/dev/null || die "python3 is needed for KOMET's window"
    apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"; icons="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
    mkdir -p "$apps" "$icons"
    cp "$REPO/overlay/komet-icon.svg" "$icons/komet.svg"
    python3 "$REPO/desktop/komet_window.py" --entry | sed "s|^Exec=.*|Exec=bash \"$REPO/scripts/hub/komet-hub.sh\" open|" > "$apps/komet.desktop"
    # a second entry: the `komet` command in a terminal of its own
    printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=KOMET Terminal' 'Comment=KOMET in a terminal: the same assistant, typed' \
      "Exec=python3 \"$REPO/cli/komet.py\"" 'Icon=komet' 'Terminal=true' 'Categories=Utility;' > "$apps/komet-terminal.desktop"
    command -v update-desktop-database >/dev/null && update-desktop-database "$apps" >/dev/null 2>&1 || true
    say "KOMET and KOMET Terminal are in the applications menu ($apps/komet.desktop, komet-terminal.desktop)."
    python3 "$REPO/desktop/komet_window.py" --check >/dev/null 2>&1 \
      || say "This computer has no PyQt6 with WebEngine (python-pyqt6-webengine): the entry opens KOMET in the browser until it is installed." ;;
  open)
    address="$(address)"
    if python3 "$REPO/desktop/komet_window.py" --check >/dev/null 2>&1; then
      exec python3 "$REPO/desktop/komet_window.py" "$address/hub/"   # the window starts the stack itself when the hub does not answer
    fi
    curl -fsS -o /dev/null --max-time 3 "$address/hub/" 2>/dev/null || "${BASH_SOURCE[0]}" up
    exec xdg-open "$address/hub/" ;;
  install)
    command -v git >/dev/null || die "git is needed to install"
    [ "$REPO" != "$APP" ] || die "This is the installed copy. For a newer version: $0 update"
    new="$(git -C "$REPO" rev-parse --verify -q 'HEAD^{commit}')" || die "install needs a git checkout of KOMET"
    [ -z "$(git -C "$REPO" status --porcelain --untracked-files=no)" ] || die "this checkout has changes that are not committed; install takes a commit"
    if [ -d "$APP/.git" ]; then
      untouched
      if [ "$(git -C "$APP" rev-parse HEAD)" = "$new" ]; then  # nothing to move; an install that stopped half way is finished here
        installed up || die "KOMET did not start from $APP. See: $APP/scripts/hub/komet-hub.sh logs"
        installed cli >/dev/null; installed desktop >/dev/null
        say "KOMET is at $(short "$new") already."; exit 0
      fi
      git -C "$APP" fetch -q "$REPO" HEAD || die "the installed copy could not take this checkout's commit"
      move_to "$new"
    else
      [ ! -e "$APP" ] || die "$APP exists and is not KOMET's installed copy"
      mkdir -p "$KOMET_HOME"
      git clone -q --no-checkout "$REPO" "$APP" || die "could not make $APP"
      origin="$(git -C "$REPO" remote get-url origin 2>/dev/null || true)"   # updates come from where this checkout came from
      if [ -n "$origin" ]; then git -C "$APP" remote set-url origin "$origin"; else git -C "$APP" remote remove origin; fi
      git -C "$APP" checkout -q --detach "$new"
      installed up || die "KOMET did not start from $APP. See: $APP/scripts/hub/komet-hub.sh logs"
      installed cli >/dev/null; installed desktop >/dev/null
      say "KOMET is installed at $APP ($(short "$new")). The komet command and the menu entry use it."
    fi ;;
  update)
    [ -d "$APP/.git" ] || die "KOMET is not installed yet: $0 install"
    untouched
    git -C "$APP" remote get-url origin >/dev/null 2>&1 || die "this install has nowhere to fetch from; run install from a newer checkout instead"
    git -C "$APP" fetch -q --tags origin '+refs/heads/*:refs/remotes/origin/*' || die "could not fetch from where KOMET came from; nothing was changed"
    want="${1:-origin/main}"
    if [ "$want" = release ]; then   # the newest release, never an older state than the one here
      want="$(git -C "$APP" tag -l 'v[0-9]*' --sort=-v:refname | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | head -1)" || true
      [ -n "$want" ] || die "there is no release to update to"
      if git -C "$APP" merge-base --is-ancestor "$want^{commit}" HEAD; then say "KOMET is at $want or later already: nothing newer."; exit 0; fi
    fi
    new="$(git -C "$APP" rev-parse --verify -q "$want^{commit}")" || die "no such version: $want"
    [ "$(git -C "$APP" rev-parse HEAD)" != "$new" ] || { say "KOMET is at $(short "$new") already: nothing newer."; exit 0; }
    move_to "$new" ;;
  back)
    [ -d "$APP/.git" ] && [ -s "$KOMET_HOME/app.previous" ] || die "There is no earlier version to return to."
    untouched
    move_to "$(head -1 "$KOMET_HOME/app.previous")" ;;
  *) sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//;/^set -euo/d'; exit 2 ;;
esac
