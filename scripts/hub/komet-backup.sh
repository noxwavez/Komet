# shellcheck shell=bash
# Backup and restore of a KOMET install: read by komet-hub.sh (`backup`, `restore`), never run by itself.
#
# What a backup holds: komet-core's whole data folder (accounts, conversations, projects, memory, settings, tasks,
# the kept copies of folders), the engine's whole workspace volume (its conversation records and every
# conversation's files) and komet-hub.env. Not in it: models and Docker images, which are named with their
# versions so that they can be fetched again, and ~/Komet/Outputs, which are ordinary files of the person's.
#
# KOMET is stopped while it is copied (the gateway and the engine; the model stays loaded). SQLite's own backup call
# would make each database whole by itself, but not the several of them with one another, nor with the engine's records and
# the files, which are plain files: a conversation could be in the list and not in the engine. Stopped, nothing
# writes, and one moment is copied.
#
# A restore is made in this order so that at any point, also after a power cut, what was there can be put back:
# check the backup, stop, back up the present, unpack aside, swap by renames, start, and only then remove the old.

BACKUP_FORMAT=2   # 1: plain; 2: encrypted. A plain one is still written as 1, so that an earlier KOMET takes it
BACKUP_FILES=(README.txt backup.txt core.tar komet-hub.env models.txt versions.lock workspace.tar)
LOCKED_FILES=(README.txt backup.txt contents.txt.gpg core.tar.gpg key.asc komet-hub.env.gpg models.txt versions.lock workspace.tar.gpg)
# Lines of komet-hub.env that describe this computer or this install, not the person's choices: a restore keeps the
# ones that are here. Remote access is among them: a restore never opens or closes that door.
HERE_LINES='^KOMET_(UID|GID|HOME|HUB_PROJECT|HUB_PORT|HUB_REMOTE|HUB_REMOTE_ORIGIN|HUB_REMOTE_PORT|CONVERSATION_RAM_MIB|FIT_TARGET_MIB|ENGINE_MEMORY)='

BK_PARTIAL="" BK_STOPPED="" BK_MADE="" BK_COUNTS=""
BK_LOCK=""      # 1: the backup being written is encrypted
BK_DAILY=""     # 1: it is the daily one
BK_BUSY=1       # the exit code of "not now, KOMET is at work"; 75 for the daily one, which tries again by itself
BK_ABOUT=""     # the folder that holds the small files of the backup being restored, readable
BK_RAM="" BK_PASS="" BK_READER=""
BK_WHY=""      # why an archive was not unpacked whole
bk_marker() { printf '%s' "$KOMET_HOME/.restoring"; }        # there from before a restore changes anything until it is finished
bk_core() { printf '%s' "$KOMET_HOME/data/core"; }
bk_volume() { printf '%s' "$(bk_project)_hub-workspace"; }
bk_project() {  # the file's line wins, as it does in prepare
  local kept; kept="$(sed -n 's/^KOMET_HUB_PROJECT=//p' "$ENV_FILE" 2>/dev/null | tail -1)"
  printf '%s' "${kept:-${KOMET_HUB_PROJECT:-komet-hub}}"
}
bk_size() { numfmt --to=iec --suffix=B "$1"; }

bk_guard() {  # the folder and the containers must be the same install's: a trial must never read or replace another KOMET's data
  local project home user_home container source
  project="$(bk_project)"
  [[ "$project" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "KOMET_HUB_PROJECT is not a name Docker takes: $project"
  home="$(realpath -m "$KOMET_HOME")"
  container="$(docker ps -aq --filter "label=com.docker.compose.project=$project" --filter "label=com.docker.compose.service=komet-core" \
    --filter "label=com.docker.compose.oneoff=False" | head -1)" || die "Docker could not be asked whose containers $project are."
  if [ -n "$container" ]; then
    source="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$container")" || source=""
    [ -n "$source" ] && [ "$(realpath -m "$source")" = "$home/data/core" ] \
      || die "The containers named $project belong to another KOMET (their data is in ${source:-an unknown folder}, not in $home/data/core). Nothing was done."
    return 0
  fi
  # No containers to ask: then only names that belong together are taken. The user's own home is read from the
  # system, not from HOME, which a trial may have changed.
  user_home="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)" || user_home=""
  local own=no; if [ -n "$user_home" ] && [ "$home" = "$(realpath -m "$user_home/Komet")" ]; then own=yes; fi
  if { [ "$own" = yes ] && [ "$project" != komet-hub ]; } || { [ "$own" = no ] && [ "$project" = komet-hub ]; }; then
    die "$home and the containers' name $project do not belong together, and no container is there to say otherwise. Nothing was done. Start this KOMET once ($0 up), or set KOMET_HOME and KOMET_HUB_PROJECT together."
  fi
}

bk_ready() {  # what both commands need, before anything is touched
  local tool
  for tool in git flock numfmt sha256sum tar; do command -v "$tool" >/dev/null || die "$tool is needed for this."; done
  [ -f "$ENV_FILE" ] || die "There is no KOMET at $KOMET_HOME yet. Start it once first: $0 up"
  if [ -d "$APP/.git" ] && [ "$REPO" != "$APP" ]; then die "KOMET is installed. Use its own script: $APP/scripts/hub/komet-hub.sh"; fi
  git -C "$REPO" rev-parse --verify -q 'HEAD^{commit}' >/dev/null || die "This needs KOMET from a git checkout, which says what version it is."
  bk_guard
  prepare
  docker volume inspect "$(bk_volume)" >/dev/null 2>&1 || die "KOMET's workspace volume $(bk_volume) is not there. Start KOMET once first: $0 up"
}

bk_inside() {  # run a small shell script in one folder or volume ($1), read-only or not ($2), as the root of a container with no network
  local rights=(--cap-add DAC_READ_SEARCH) how=":ro"
  if [ "$2" = rw ]; then rights=(--cap-add CHOWN --cap-add DAC_OVERRIDE --cap-add FOWNER --cap-add FSETID); how=""; fi
  docker run --rm -i --network none --cap-drop ALL "${rights[@]}" --security-opt no-new-privileges:true \
    -v "$1:/at$how" -w /at --entrypoint sh "$(image_of komet-ollama)" -c "$3"
}

bk_measure() {  # "<bytes a tar of it takes at most> <entries>"; sockets are left out, as tar leaves them out
  bk_inside "$1" ro 'find . ! -type s -printf "%s\n" | awk "{ n++; b += \$1 + 2048 } END { printf \"%.0f %d\n\", b + 1048576, n }"' </dev/null
}

bk_running() { [ -n "$(compose ps -q --status running "$1" 2>/dev/null)" ]; }

bk_turns() {  # in how many conversations the engine works; nothing when it does not answer
  compose exec -T komet-engine python -c '
import os, urllib.request
ask = urllib.request.Request("http://127.0.0.1:8000/api/conversations/count?status=running", headers={"X-Session-API-Key": os.environ["OH_SESSION_API_KEYS_0"]})
print(int(urllib.request.urlopen(ask, timeout=10).read()))' </dev/null 2>/dev/null
}

bk_not_working() {  # refuse while the agent works: stopping the engine would cut the turn off
  bk_running komet-engine || return 0
  local turns
  turns="$(bk_turns)" || turns=""
  case "$turns" in
    0) turns="$(beginning)"
       [ "$turns" = 0 ] || bk_later "KOMET is just beginning in $turns conversation(s). Wait until it has finished, then run this again." ;;
    ''|*[!0-9]*) bk_later "The engine could not be asked whether KOMET is working, so nothing was stopped. If KOMET has only just started, try again in half a minute. To go on all the same, stop KOMET first: $0 down" ;;
    *) bk_later "KOMET is working in $turns conversation(s). Wait until it has finished or press Stop, then run this again." ;;
  esac
}
bk_later() { say "komet-hub: $*" >&2; exit "$BK_BUSY"; }

bk_count() {  # what a person would call the contents; empty when KOMET is not running
  bk_running komet-core || return 0
  compose exec -T komet-core python - <<'PY' 2>/dev/null || true
import os, pathlib, sqlite3
hub = pathlib.Path(os.environ.get("KOMET_DATA_DIR", "/data")) / "hub"
said = []
for file, table, word in (("accounts", "accounts", "accounts"), ("conversations", "conversations", "conversations"), ("conversations", "projects", "projects"),
                          ("memory", "notes", "memory notes"), ("tasks", "tasks", "tasks")):
    if (hub / (file + ".sqlite")).is_file():
        try:
            where = " WHERE gone=0" if table == "notes" else ""  # a forgotten note leaves an empty row
            said.append("%d %s" % (sqlite3.connect(str(hub / (file + ".sqlite"))).execute("SELECT count(*) FROM " + table + where).fetchone()[0], word))
        except sqlite3.Error:
            pass
print(", ".join(said))
PY
}

bk_stop() {  # the gateway first, so that nothing new is started; the model server and the rest stay up
  if bk_running komet-core || bk_running komet-engine; then BK_STOPPED=1; fi
  compose stop komet-core >/dev/null 2>&1 || die "KOMET's gateway could not be stopped."
  bk_not_working   # a turn may have begun since it was asked
  compose stop komet-engine >/dev/null 2>&1 || die "KOMET's engine could not be stopped."
}

bk_up() {  # start KOMET with the lines komet-hub.env has now and none this process read before
  local name
  ( while IFS= read -r name; do unset "$name"; done < <(cat "$ENV_FILE" "$KOMET_HOME/.komet-hub.env.old" 2>/dev/null | sed -n 's/^\(KOMET_[A-Z0-9_]*\)=.*/\1/p' | grep -vE '^KOMET_(HOME|HUB_PROJECT)$')
    unset KOMET_HUB_CONTEXT KOMET_HUB_MODEL KOMET_HUB_MODEL_BASE KOMET_HUB_LOADED
    if [ "$1" = up ]; then KOMET_HUB_LOCKED=1 bash "$REPO/scripts/hub/komet-hub.sh" up >&2 && answers "${KOMET_HUB_START_WAIT:-120}"
    else prepare >/dev/null; compose run --rm --no-deps -T komet-core python -m komet.hub.accounts end-all </dev/null >/dev/null; fi )
}

bk_start_again() {  # after a copy: the same containers, untouched
  [ -n "$BK_STOPPED" ] || return 0
  if compose start komet-engine komet-core >/dev/null 2>&1 && answers "${KOMET_HUB_START_WAIT:-120}"; then BK_STOPPED=""; return 0; fi
  return 1
}

bk_leave() {  # every way out, also ctrl-c: no half backup, no half restore, and KOMET running if it was
  local code=$?; trap - EXIT; trap '' INT TERM HUP; set +e
  if [ -n "$BK_PARTIAL" ]; then rm -rf -- "$BK_PARTIAL"; fi
  bk_forget
  if [ -f "$(bk_marker)" ]; then
    # Not started when that failed: KOMET would run on half of each. The next command tries again (one_at_a_time).
    if bk_settle && [ -n "$BK_STOPPED" ]; then
      if bk_up up >/dev/null 2>&1; then BK_STOPPED=""; say "KOMET is running again." >&2; fi
    fi
  elif [ -n "$BK_STOPPED" ] && bk_start_again; then say "KOMET is running again." >&2
  fi
  if [ -n "$BK_STOPPED" ]; then say "KOMET was stopped for this and did not start again. Try: $0 up" >&2; fi
  exit "$code"
}

# ---- Encryption --------------------------------------------------------
# GnuPG, with nothing of the person's own keyring: a public key in KOMET_HOME/vault that anything here may encrypt to, and
# the private key that opens it, locked with the person's passphrase, beside it and in every encrypted backup. The
# passphrase is typed, never written down: it is held in a variable that no other program is given, and handed to gpg on
# a pipe. What gpg needs a folder for is in memory (XDG_RUNTIME_DIR), and is removed on every way out.
bk_vault() { printf '%s' "$KOMET_HOME/vault"; }
bk_has_key() { [ -n "$(bk_note key)" ]; }                          # the name of the folder that holds the pair in use
bk_pair() { printf '%s' "$(bk_vault)/$(bk_note key)"; }
bk_note() { cat "$(bk_vault)/$1" 2>/dev/null || true; }
bk_keep() { printf '%s\n' "$2" > "$(bk_vault)/$1.new" && mv -f "$(bk_vault)/$1.new" "$(bk_vault)/$1"; }

bk_ram() {  # a folder in memory for gpg's own files and for the small readable parts of a backup
  [ -z "$BK_RAM" ] || return 0
  local in=""
  for in in "${XDG_RUNTIME_DIR:-}" /dev/shm; do
    if [ -n "$in" ] && [ -d "$in" ] && [ -w "$in" ] && [ "$(stat -f -c %T "$in" 2>/dev/null)" = tmpfs ]; then break; fi
    in=""
  done
  [ -n "$in" ] || die "There is no folder in memory (XDG_RUNTIME_DIR or /dev/shm) to open or make a key in. Nothing was done."
  BK_RAM="$(mktemp -d "$in/komet-backup.XXXXXX")" || die "No folder could be made in $in."
  mkdir -m 700 "$BK_RAM/gpg"
  printf 's2k-count 65011712\n' > "$BK_RAM/gpg/gpg-agent.conf"   # the most gpg offers: each guess at the passphrase costs that much
}

bk_forget() {
  if [ -n "$BK_READER" ]; then kill "$BK_READER" 2>/dev/null || true; BK_READER=""; fi
  BK_PASS=""
  if [ -n "$BK_RAM" ]; then
    gpgconf --homedir "$BK_RAM/gpg" --kill all >/dev/null 2>&1 || true; gpgconf --homedir "$BK_RAM/gpg" --remove-socketdir >/dev/null 2>&1 || true
    rm -rf -- "$BK_RAM"; BK_RAM=""
  fi
  return 0
}

# In English whatever the computer speaks: what it says is looked at below, and is shown when a step fails.
bk_gpg() { LC_ALL=C gpg --homedir "$BK_RAM/gpg" --no-options --batch --no-tty --quiet "$@"; }
bk_gpg_open() { bk_gpg --pinentry-mode loopback --passphrase-fd 3 "$@" 3< <(printf '%s' "$BK_PASS"); }
bk_agent() {  # gpg keeps an opened key in a helper of its own, gpg-agent. Started and answering before gpg asks for it: gpg gives
  # up when the helper is not there in time. Not fatal: gpg starts one too, and says itself what is wrong if it cannot.
  local left=6
  gpgconf --homedir "$BK_RAM/gpg" --create-socketdir >/dev/null 2>&1 || true
  while [ "$left" -gt 0 ]; do
    gpgconf --homedir "$BK_RAM/gpg" --launch gpg-agent >/dev/null 2>&1 || true
    # It ends with 0 also when nobody is there, so the answer is what counts.
    case "$(gpg-connect-agent --homedir "$BK_RAM/gpg" --no-autostart 'GETINFO pid' /bye 2>/dev/null)" in *OK*) return 0 ;; esac
    left=$((left - 1)); sleep 0.5
  done
}
bk_sure() {  # $1: the file for its output, then the step. Up to three times: only for steps that read, or write in memory alone
  local to="$1" left=3; shift
  while ! "$@" > "$to" 2> "$BK_RAM/said"; do
    left=$((left - 1))
    if [ "$left" -eq 0 ] || bk_wrong_words; then return 1; fi
    sleep 1; bk_agent
  done
}
bk_wrong_words() { grep -qE 'Bad passphrase|No passphrase given' "$BK_RAM/said"; }   # the only failure that is the person's typing
bk_said() {  # gpg's own last words, for the message of a step that failed; nothing when it had none
  if [ -z "$BK_RAM" ] || [ ! -s "$BK_RAM/said" ]; then return 0; fi
  printf ' gpg said: %s' "$(tail -n 3 "$BK_RAM/said" | tr '\n' ' ' | LC_ALL=C tr -cd '[:print:]' | cut -c1-400)"
}
bk_lock() {  # standard input to standard output, encrypted. --rfc4880: any gpg of the last twenty years opens it
  bk_gpg --no-autostart --trust-model always --rfc4880 --cipher-algo AES256 --compress-algo none --recipient-file "$1" --encrypt
}

bk_hidden() {  # $1: what is asked. The answer in BK_PASS; typed without echo, or a line of standard input
  BK_PASS=""
  if [ -t 0 ]; then read -r -s -p "$1" BK_PASS || BK_PASS=""; say "" >&2; else IFS= read -r BK_PASS || true; fi
}

bk_set_key() {  # a new pair of keys. The old one is in use until the new one has been tried
  local vault first try pair old
  command -v gpg >/dev/null && command -v gpgconf >/dev/null || die "gpg (GnuPG) is needed for encrypted backups. Nothing was changed."
  [ -t 0 ] || die "The passphrase is typed at a terminal. Nothing was changed."
  umask 077; bk_ram
  say "A passphrase for the backups. Without it no encrypted backup can be opened, by you or by anybody: it is not kept"
  say "anywhere, and nobody can give it back. Write it down on paper. Four or more words that have nothing to do with each"
  say "other are good; at least 12 characters."
  bk_hidden "Passphrase: "; first="$BK_PASS"
  [ "${#first}" -ge 12 ] || die "That is shorter than 12 characters. Nothing was changed."
  bk_hidden "The same once more: "
  [ "$first" = "$BK_PASS" ] || die "The two were not the same. Nothing was changed."
  first=""
  bk_agent
  bk_sure /dev/null bk_gpg_open --quick-gen-key "KOMET backup" default default never || die "gpg could not make a key. Nothing was changed.$(bk_said)"
  bk_gpg --export > "$BK_RAM/public.gpg" && bk_sure "$BK_RAM/key.asc" bk_gpg_open --armor --export-secret-keys \
    && [ -s "$BK_RAM/public.gpg" ] && [ -s "$BK_RAM/key.asc" ] || die "gpg did not give its key out. Nothing was changed.$(bk_said)"
  # Tried as a restore will do it: another gpg folder, the two files and the passphrase, nothing else.
  gpgconf --homedir "$BK_RAM/gpg" --kill all >/dev/null 2>&1 || true
  rm -rf -- "$BK_RAM/gpg"; mkdir -m 700 "$BK_RAM/gpg"; bk_agent
  printf 'opened' | bk_lock "$BK_RAM/public.gpg" > "$BK_RAM/try.gpg" && bk_sure /dev/null bk_gpg --import "$BK_RAM/key.asc" || die "The new key could not be used. Nothing was changed.$(bk_said)"
  if bk_sure "$BK_RAM/try" bk_gpg_open --decrypt "$BK_RAM/try.gpg"; then try="$(cat "$BK_RAM/try")"; else try=""; fi
  [ "$try" = opened ] || die "The new key did not open what it had locked. Nothing was changed.$(bk_said)"
  vault="$(bk_vault)"; mkdir -p "$vault"; chmod 700 "$vault"
  # A folder of its own for each pair, and one word that says which is in use: a power cut leaves the old pair or the new
  # one in use, never half of one, and never a KOMET that takes itself for one without a passphrase.
  pair="key-$(date +%s)-$$"; old="$(bk_note key)"
  mkdir "$vault/$pair" && cp "$BK_RAM/public.gpg" "$BK_RAM/key.asc" "$vault/$pair/" && sync -f "$vault/$pair" && bk_keep key "$pair" || die "The key could not be written. Nothing was changed."
  if [[ "$old" =~ ^key-[0-9-]+$ ]]; then rm -f "$vault/$old/public.gpg" "$vault/$old/key.asc"; rmdir "$vault/$old" 2>/dev/null || true; fi
  bk_forget
  say "The passphrase is set. Backups are encrypted from now on."
}

bk_unlock() {  # $1: an encrypted backup, its checksums checked. Ask for its passphrase and lay its small files open in memory
  local from="$1" tries=1
  command -v gpg >/dev/null && command -v gpgconf >/dev/null || die "This backup is encrypted, and gpg (GnuPG) is needed to open it. Nothing was changed."
  bk_ram; if [ -t 0 ]; then tries=3; fi
  bk_agent
  bk_sure /dev/null bk_gpg --import "$from/key.asc" || die "The key in this backup cannot be read. Nothing was changed.$(bk_said)"
  while :; do
    bk_hidden "The passphrase of this backup: "
    if bk_sure "$BK_RAM/contents.txt" bk_gpg_open --decrypt "$from/contents.txt.gpg"; then break; fi
    # Said apart: somebody whose passphrase is right must not be told that it is wrong.
    bk_wrong_words || die "This backup does not open, and it is not the passphrase. Nothing was changed.$(bk_said)"
    tries=$((tries - 1))
    [ "$tries" -gt 0 ] || die "That passphrase does not open this backup. Nothing was changed."
    say "That passphrase does not open this backup. Once more." >&2
  done
  bk_sure "$BK_RAM/komet-hub.env" bk_gpg_open --decrypt "$from/komet-hub.env.gpg" || die "The backup is damaged: its settings cannot be opened. Nothing was changed.$(bk_said)"
  cat "$from/backup.txt" "$BK_RAM/contents.txt" > "$BK_RAM/backup.txt"
  BK_ABOUT="$BK_RAM"
}

bk_tar() {  # an archive of a backup ($1: folder, $2: core or workspace), readable, on standard output
  if [ -f "$1/$2.tar.gpg" ]; then bk_gpg_open --decrypt "$1/$2.tar.gpg" 2> "$BK_RAM/said"; else cat "$1/$2.tar"; fi
}

bk_entries() {  # how many entries it has; fails when it does not end as it should or was altered
  ( set -o pipefail; bk_tar "$1" "$2" | { tar -tf - 2>/dev/null | wc -l; cat >/dev/null; } )
}

# ---- Making a backup --------------------------------------------------------------------------------------------
bk_place() {  # the folder backups go to; an answer or a refusal
  local folder="${1:-$KOMET_HOME/backups}" inside
  if [ -z "${1:-}" ]; then mkdir -p "$folder"; chmod 700 "$folder"; fi
  [ -d "$folder" ] || die "$folder is not a folder that exists. Make it first (or is the disk not connected?)."
  folder="$(realpath "$folder")"
  for inside in app data models; do
    case "$folder/" in "$(realpath -m "$KOMET_HOME")/$inside/"*) die "A backup does not go inside KOMET's own $inside folder." ;; esac
  done
  [ -w "$folder" ] || die "$folder cannot be written to."
  printf '%s' "$folder"
}

bk_free() { df -B1 --output=avail "$1" | tail -1 | tr -d ' '; }

bk_copy() {  # $1: folder or volume, $2: the tar to write, $3: entries expected. The checksum is of what was sent, not of what the disk kept.
  local sum count
  if [ -n "$BK_LOCK" ]; then   # the readable tar is never on the disk: it goes through a pipe to gpg, and through another to be counted
    [ -p "$BK_RAM/count" ] || mkfifo "$BK_RAM/count"
    { tar -tf - 2>/dev/null | wc -l > "$BK_RAM/counted"; cat >/dev/null; } < "$BK_RAM/count" & BK_READER=$!
    sum="$(set -o pipefail; bk_inside "$1" ro 'tar --numeric-owner --sort=name -cf - .' </dev/null | tee "$BK_RAM/count" | bk_lock "$(bk_pair)/public.gpg" | tee "$2" | sha256sum)" || return 1
    wait "$BK_READER" || return 1
    BK_READER=""; count="$(tr -d ' ' < "$BK_RAM/counted")"
    printf '%s  %s\n' "${sum%% *}" "$(basename "$2")" >> "$(dirname "$2")/SHA256SUMS"
    [ "$count" = "$3" ]; return
  fi
  sum="$(set -o pipefail; bk_inside "$1" ro 'tar --numeric-owner --sort=name -cf - .' </dev/null | tee "$2" | sha256sum)" || return 1
  printf '%s  %s\n' "${sum%% *}" "$(basename "$2")" >> "$(dirname "$2")/SHA256SUMS"
  [ "$(tar -tf "$2" | wc -l)" = "$3" ]
}

bk_models() {  # the models by name and version: what to fetch again
  local folder file
  printf '# Not in this backup; KOMET fetches them again. versions.lock beside this file names every image by its digest.\n'
  for folder in "$KOMET_HOME/models/manifests" "$KOMET_HOME/models/manifests-v2"; do   # fetched ones; and since Ollama 0.40 also those made here
    [ -d "$folder" ] || continue
    find "$folder" -type f 2>/dev/null | sort | while IFS= read -r file; do
      printf 'model %s manifest-sha256:%s\n' "${file#"$folder"/}" "$(sha256sum "$file" 2>/dev/null | cut -d' ' -f1)"
    done
  done
  printf 'drafting-file %s revision:%s %s sha256:%s\n' "$(lock_value agent_draft repo)" "$(lock_value agent_draft revision)" "$(lock_value agent_draft file)" "$(lock_value agent_draft sha256)"
}

bk_write() {  # $1: folder, $2: what is added to the name. KOMET is stopped, bk_locked has been asked. Leaves the unnamed copy in BK_PARTIAL and its name in BK_MADE
  local folder="$1" name core work commit end=""
  commit="$(git -C "$REPO" rev-parse HEAD)"
  name="komet-$(date -u +%Y%m%d-%H%M%S)-${commit:0:7}${2:-}"
  while [ -e "$folder/$name" ]; do sleep 1; name="komet-$(date -u +%Y%m%d-%H%M%S)-${commit:0:7}${2:-}"; done   # made within the same second
  BK_MADE="$folder/$name"
  rm -rf -- "$folder"/.komet-*.partial   # a copy a power cut left behind; no other is being made, or the lock would be held
  BK_PARTIAL="$folder/.$name.partial"
  mkdir -m 700 "$BK_PARTIAL" || die "$folder cannot be written to."
  : > "$BK_PARTIAL/SHA256SUMS"; chmod 600 "$BK_PARTIAL/SHA256SUMS"
  [ "$(stat -c '%a %u' "$BK_PARTIAL")" = "700 $(id -u)" ] && [ "$(stat -c '%a %u' "$BK_PARTIAL/SHA256SUMS")" = "600 $(id -u)" ] \
    || die "The disk at $folder cannot keep a file readable by you alone, and a backup holds secrets. Use a disk with a Linux file system."
  core="$(bk_measure "$(bk_core)")" && work="$(bk_measure "$(bk_volume)")" || die "KOMET's data could not be read."
  if [ -n "$BK_LOCK" ]; then end=.gpg; fi
  bk_copy "$(bk_core)" "$BK_PARTIAL/core.tar$end" "${core#* }" || die "KOMET's data could not be copied whole. No backup was made."
  bk_copy "$(bk_volume)" "$BK_PARTIAL/workspace.tar$end" "${work#* }" || die "The engine's workspace could not be copied whole. No backup was made."
  cp "$REPO/versions.lock" "$BK_PARTIAL/versions.lock" && bk_models > "$BK_PARTIAL/models.txt" || die "The backup could not be written."
  if [ -n "$BK_LOCK" ]; then
    bk_write_locked "$commit" "${core#* }" "${work#* }"; return 0
  fi
  cp "$ENV_FILE" "$BK_PARTIAL/komet-hub.env" || die "The backup could not be written."
  { printf 'format=1\nmade=%s\ncommit=%s\n' "$(date -u +'%Y-%m-%d %H:%M UTC')" "$commit"
    printf 'version=%s\n' "$(git -C "$REPO" log -1 --format='%h, %cs')"
    printf 'core_entries=%s\nworkspace_entries=%s\ncontents=%s\n' "${core#* }" "${work#* }" "$BK_COUNTS"
  } > "$BK_PARTIAL/backup.txt"
  cat > "$BK_PARTIAL/README.txt" <<TEXT
A backup of KOMET, made $(date -u +'%Y-%m-%d %H:%M UTC'). It holds secrets and private conversations: whoever can read this
folder can read everything KOMET holds for every account. It is not encrypted. Keep it where only you can read it.

core.tar        accounts, conversation list, projects, memory, settings, kept copies of files
workspace.tar   the engine's records of the conversations, and every conversation's and project's files
komet-hub.env   the settings of the install and the engine's key
models.txt      the models that are not in here, by name and version; versions.lock names the images
SHA256SUMS      checksums of the above; restore checks them first

To put it back, on a computer where KOMET of this version or a newer one is installed:
  ~/Komet/app/scripts/hub/komet-hub.sh restore <this folder>
TEXT
  chmod 600 "$BK_PARTIAL"/*
  ( cd "$BK_PARTIAL" && sha256sum README.txt backup.txt komet-hub.env models.txt versions.lock >> SHA256SUMS ) || die "The backup could not be written."
}

bk_write_locked() {  # the small files of an encrypted one. What is not encrypted tells its time, its version and nothing of the contents
  local commit="$1" files=(README.txt backup.txt contents.txt.gpg key.asc komet-hub.env.gpg models.txt versions.lock)
  local public; public="$(bk_pair)/public.gpg"
  printf 'core_entries=%s\nworkspace_entries=%s\ncontents=%s\n' "$2" "$3" "$BK_COUNTS" | bk_lock "$public" > "$BK_PARTIAL/contents.txt.gpg" \
    && bk_lock "$public" < "$ENV_FILE" > "$BK_PARTIAL/komet-hub.env.gpg" && cp "$(bk_pair)/key.asc" "$BK_PARTIAL/key.asc" || die "The backup could not be written."
  { printf 'format=2\nencrypted=yes\nmade=%s\ncommit=%s\n' "$(date -u +'%Y-%m-%d %H:%M UTC')" "$commit"
    printf 'version=%s\n' "$(git -C "$REPO" log -1 --format='%h, %cs')"
    if [ -n "$BK_DAILY" ]; then printf 'daily=%s\n' "$(cat "$(bk_vault)/keeper")"; fi
  } > "$BK_PARTIAL/backup.txt" || die "The backup could not be written."
  cat > "$BK_PARTIAL/README.txt" <<TEXT || die "The backup could not be written."
A backup of KOMET, made $(date -u +'%Y-%m-%d %H:%M UTC'). It is encrypted: it opens with the passphrase that was typed on the computer
that made it, and with nothing else. Nobody can give a forgotten passphrase back.

core.tar.gpg        accounts, conversation list, projects, memory, settings, kept copies of files
workspace.tar.gpg   the engine's records of the conversations, and every conversation's and project's files
komet-hub.env.gpg   the settings of the install and the engine's key
contents.txt.gpg    how much is in it
key.asc             the key that opens the four above, itself locked with the passphrase
models.txt          the models that are not in here, by name and version; versions.lock names the images
SHA256SUMS          checksums of the above; restore checks them first

To put it back, on a computer where KOMET of this version or a newer one is installed:
  ~/Komet/app/scripts/hub/komet-hub.sh restore <this folder>
To look inside without KOMET, on any computer with GnuPG:
  gpg --import key.asc && gpg --decrypt core.tar.gpg > core.tar
TEXT
  chmod 600 "$BK_PARTIAL"/*
  ( cd "$BK_PARTIAL" && sha256sum "${files[@]}" >> SHA256SUMS ) || die "The backup could not be written."
}

bk_name_it() {  # read it all back from the disk, and only then give it its name
  sync -f "$BK_PARTIAL" || die "The disk did not take the backup. No backup was made."
  ( cd "$BK_PARTIAL" && sha256sum --quiet --strict -c SHA256SUMS ) >/dev/null 2>&1 || die "The backup did not read back as it was written. The disk may be failing. No backup was made."
  mv -T "$BK_PARTIAL" "$BK_MADE" || die "The backup could not be given its name. No backup was made."
  BK_PARTIAL=""; sync -f "$BK_MADE" || true
  # For the page's Settings: when the last one was made and whether it is encrypted. Nothing else, and komet-core only reads it.
  mkdir -p "$KOMET_HOME/said" && chmod 755 "$KOMET_HOME/said" \
    && printf '{"made": %s, "encrypted": %s}\n' "$(date +%s)" "$([ -n "$BK_LOCK" ] && printf true || printf false)" > "$KOMET_HOME/said/backup.json.new" \
    && chmod 644 "$KOMET_HOME/said/backup.json.new" && mv -f "$KOMET_HOME/said/backup.json.new" "$KOMET_HOME/said/backup.json" || true
}

backup_now() {
  local folder="" core work need free word plain=""
  case "${1:-}" in
    daily) shift; daily "$@"; return ;;
    passphrase) [ $# -eq 1 ] || die "backup passphrase"; bk_new_passphrase; return ;;
  esac
  for word in "$@"; do case "$word" in --plain) plain=1 ;; -*) die "backup [folder] [--plain]" ;; *) [ -z "$folder" ] || die "backup [folder] [--plain]"; folder="$word" ;; esac; done
  if [ "${KOMET_BACKUP_DAILY:-}" = 1 ]; then BK_DAILY=1; BK_BUSY=75; fi
  umask 077
  bk_ready
  folder="$(bk_place "$folder")" || exit 1
  if [ -z "$plain" ]; then bk_locked; fi
  if [ -n "$BK_DAILY" ] && [ -z "$BK_LOCK" ]; then die "The daily backup is encrypted, and no passphrase is set. Set one: $0 backup passphrase"; fi
  trap bk_leave EXIT; trap 'exit 130' INT TERM HUP
  bk_not_working
  BK_COUNTS="$(bk_count)"
  core="$(bk_measure "$(bk_core)")" && work="$(bk_measure "$(bk_volume)")" || die "KOMET's data could not be read."
  need=$(( ${core% *} + ${work% *} + 67108864 )); free="$(bk_free "$folder")"
  [ "$free" -ge "$need" ] || die "There is not enough room in $folder: up to $(bk_size "$need") is needed, $(bk_size "$free") is free. Nothing was done."
  say "Backing up ${BK_COUNTS:-KOMET} (up to $(bk_size "$need")). KOMET is stopped while it is copied."
  if [ -n "$BK_LOCK" ]; then bk_ram; fi
  bk_stop
  bk_write "$folder" "${BK_DAILY:+-daily}"
  local started=yes; bk_start_again || started=no   # KOMET waits for the copying only, not for the reading back
  bk_name_it
  say "Backup made: $BK_MADE ($(du -sh --apparent-size "$BK_MADE" | cut -f1))"
  if [ -n "$BK_LOCK" ]; then say "It is encrypted: it opens with your backup passphrase, on this computer or another, and with nothing else."
  else say "It holds every account's conversations and the install's secrets, not encrypted, readable by you alone. Keep it that way."; fi
  say "Not in it: the models (named in models.txt) and the files saved under $KOMET_HOME/Outputs."
  [ "$started" = yes ] || die "The backup is good, but KOMET did not start again."
}

bk_locked() {  # encrypted, once a passphrase was set
  bk_has_key || return 0
  command -v gpg >/dev/null && command -v gpgconf >/dev/null || die "Backups are encrypted here, and gpg (GnuPG) is not installed any more. For one that is not encrypted: $0 backup --plain"
  [ -s "$(bk_pair)/public.gpg" ] && [ -s "$(bk_pair)/key.asc" ] || die "A passphrase was set, but its key is gone from $(bk_vault). Set one again: $0 backup passphrase"
  BK_LOCK=1
}

bk_new_passphrase() {
  trap bk_leave EXIT; trap 'exit 130' INT TERM HUP
  if bk_has_key; then say "Backups made so far still open with the passphrase of their day, and only with that."; fi
  bk_set_key
}

# ---- Every day --------------------------------------------------------------------------------------------------
# A systemd user timer looks every quarter of an hour whether today's backup is still to be made (from DAILY_AT on). So
# "the laptop was off", "KOMET was working", "the disk was not there" and "Docker was not up yet" are one case: it is
# still to be made, and the next look tries again. What there is to remember is in KOMET_HOME/vault, one word a file.
DAILY_AT=03:30
DAILY_KEEP=7
DAILY_WAIT=21600    # seconds before another try after a failure that had already stopped KOMET, or that repeating will not mend
DAILY_LATE=158400   # 44 hours without one, whatever the reason: said on the desktop
DAILY_MARK=.komet-backups   # in another folder: that it is the one that was named, and not the empty place of a disk that is away

bk_time() { local value; value="$(bk_note "$1")"; case "$value" in ''|*[!0-9]*) printf 0 ;; *) printf '%s' "$value" ;; esac; }
bk_when() { date -d "@$1" +'%Y-%m-%d %H:%M'; }
daily_is_on() { [ "$(bk_note daily)" = on ]; }
daily_folder() { local folder; folder="$(bk_note folder)"; printf '%s' "${folder:-$KOMET_HOME/backups}"; }
daily_unit() { local project; project="$(bk_project)"; if [ "$project" = komet-hub ]; then printf komet-backup; else printf 'komet-backup-%s' "$project"; fi; }
daily_units() { printf '%s/systemd/user' "${XDG_CONFIG_HOME:-$HOME/.config}"; }

daily_due() {  # is one to be made now? Asked before the lock and before Docker, so that the quarter-hourly look touches nothing
  daily_is_on || return 1
  local now at; now="$(date +%s)"; at="$(date -d "today $DAILY_AT" +%s)"
  [ "$at" -le "$now" ] || at="$(date -d "yesterday $DAILY_AT" +%s)"
  [ "$(bk_time made_at)" -lt "$at" ] || return 1
  [ $((now - $(bk_time failed_at))) -ge "$DAILY_WAIT" ] || [ -n "$(bk_note soon)" ]
}

daily() {
  case "${1:-}" in
    on) [ $# -le 2 ] || die "backup daily on [folder]"; daily_on "${2:-}" ;;
    off) [ $# -eq 1 ] || die "backup daily off"; daily_off ;;
    run) daily_run ;;
    "") daily_says ;;
    *) die "backup daily on [folder] | off" ;;
  esac
}

daily_tells_page() {  # for the page's Settings: whether it is on, and when the last try failed if it did. Not why: that can name a folder
  mkdir -p "$KOMET_HOME/said" && chmod 755 "$KOMET_HOME/said" \
    && printf '{"on": %s, "failed": %s}\n' "$(if daily_is_on; then printf true; else printf false; fi)" "$(bk_time failed_at)" > "$KOMET_HOME/said/daily.json.new" \
    && chmod 644 "$KOMET_HOME/said/daily.json.new" && mv -f "$KOMET_HOME/said/daily.json.new" "$KOMET_HOME/said/daily.json" || true
}

daily_on() {
  local folder="$1" vault units unit mark
  [ "$REPO" = "$APP" ] || die "Daily backups belong to the installed KOMET: $0 install, then $APP/scripts/hub/komet-hub.sh backup daily on"
  systemctl --user show-environment >/dev/null 2>&1 || die "This computer has no systemd for your user, which the daily backup needs. Nothing was changed."
  umask 077
  bk_ready
  if [ -n "$folder" ]; then folder="$(bk_place "$folder")" || exit 1; else bk_place "" >/dev/null; fi
  if [ "$folder" = "$(realpath "$KOMET_HOME/backups" 2>/dev/null)" ]; then folder=""; fi
  case "$folder" in *$'\n'*) die "A folder with a line break in its name is not taken." ;; esac
  trap bk_leave EXIT; trap 'exit 130' INT TERM HUP
  if bk_has_key; then say "The passphrase that was set before stays. Another one: $0 backup passphrase"; else bk_set_key; fi
  vault="$(bk_vault)"
  [ -s "$vault/keeper" ] || bk_keep keeper "$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"   # so that it only ever removes its own
  if [ -n "$folder" ]; then
    mark="$folder/$DAILY_MARK"
    if [ ! -f "$mark" ] || ! grep -qxF "$(bk_note keeper)" "$mark"; then bk_note keeper >> "$mark" || die "$folder cannot be written to."; fi
  fi
  bk_keep folder "$folder"; bk_keep daily on; bk_keep on_at "$(date +%s)"; rm -f "$vault/failed_at" "$vault/why" "$vault/told_at" "$vault/soon"
  units="$(daily_units)"; unit="$(daily_unit)"; mkdir -p "$units"
  printf '%s\n' '[Unit]' "Description=KOMET: today's backup, if it is still to be made" '' '[Service]' 'Type=oneshot' 'TimeoutStartSec=6h' \
    "Environment=\"KOMET_HOME=${KOMET_HOME//%/%%}\"" "ExecStart=bash \"${REPO//%/%%}/scripts/hub/komet-hub.sh\" backup daily run" > "$units/$unit.service"
  printf '%s\n' '[Unit]' "Description=KOMET: look whether today's backup is still to be made" '' '[Timer]' 'OnActiveSec=1min' 'OnCalendar=*:0/15' \
    '' '[Install]' 'WantedBy=timers.target' > "$units/$unit.timer"
  systemctl --user daemon-reload
  systemctl --user enable -q "$unit.timer" && systemctl --user restart "$unit.timer" || { bk_keep daily off; die "The timer $unit could not be started, so daily backups are off. See: systemctl --user status $unit.timer"; }
  daily_tells_page
  say "Daily backups are on: encrypted, once a day after $DAILY_AT, or as soon after that as this computer is on, you are"
  say "signed in to it and KOMET is not working. KOMET stops for some seconds meanwhile. The newest $DAILY_KEEP are kept, in $(daily_folder)."
  say "The first one is made in a minute or two. See: $0 backup daily"
}

daily_off() {
  local units unit file; units="$(daily_units)"; unit="$(daily_unit)"
  if [ -f "$units/$unit.timer" ]; then
    systemctl --user disable -q --now "$unit.timer" 2>/dev/null || true
    rm -f "$units/$unit.timer" "$units/$unit.service"; systemctl --user daemon-reload 2>/dev/null || true
  fi
  if [ -d "$(bk_vault)" ]; then bk_keep daily off; for file in failed_at why told_at soon; do rm -f "$(bk_vault)/$file"; done; fi
  daily_tells_page
  say "Daily backups are off. The ones that were made stay where they are, and so does the passphrase: $0 backup makes an encrypted one by hand."
}

daily_says() {
  local made failed; made="$(bk_time made_at)"; failed="$(bk_time failed_at)"
  if ! daily_is_on; then
    say "Daily backups are off."
    if bk_has_key; then say "Backups by hand are encrypted, with the passphrase that was set."; fi
    return 0
  fi
  say "Daily backups are on, encrypted, into $(daily_folder). The newest $DAILY_KEEP are kept."
  if [ "$made" -gt 0 ]; then say "The last one: $(bk_when "$made")."; else say "None has been made yet."; fi
  if [ "$failed" -gt 0 ]; then say "THE LAST TRY FAILED, $(bk_when "$failed"): $(bk_note why)"
  elif [ -n "$(bk_note why)" ]; then say "Today's is still to be made: $(bk_note why)"; fi
}

daily_tell() {  # $1: a sentence for the person, on the desktop; the same trouble once a day, not every quarter of an hour
  local now; now="$(date +%s)"
  [ $((now - $(bk_time told_at))) -ge 72000 ] || return 0
  bk_keep told_at "$now" || true
  limited 10 notify-send --app-name=KOMET --urgency=critical "KOMET: no backup today" "$1" >/dev/null 2>&1 </dev/null || true
}

daily_run() {
  daily_due || return 0
  umask 077
  local folder code=0 now since why words; folder="$(daily_folder)"; now="$(date +%s)"
  if [ -n "$(bk_note folder)" ] && ! grep -qxF "$(bk_note keeper)" "$folder/$DAILY_MARK" 2>/dev/null; then
    # Not written anywhere else instead: a backup on the disk it is meant to outlive would look like one that is safe.
    code=2; why="The other disk is not there ($folder). Connect it, and the backup is made within a quarter of an hour. Nothing was written anywhere else."
  elif ! docker info >/dev/null 2>&1; then code=75; why="Docker is not running yet."
  else
    # A program of its own under this one's lock: whatever ends it, what came of it is written down here.
    words=(backup); if [ -n "$(bk_note folder)" ]; then words+=("$folder"); fi
    why="$(KOMET_HUB_LOCKED=1 KOMET_BACKUP_DAILY=1 bash "$REPO/scripts/hub/komet-hub.sh" "${words[@]}" 2>&1 >/dev/null </dev/null)" || code=$?
    why="$(printf '%s\n' "$why" | sed -n 's/^komet-hub: //p' | tail -1)"
  fi
  case "$code" in
    0)
      bk_keep made_at "$(date +%s)"; rm -f "$(bk_vault)/failed_at" "$(bk_vault)/why" "$(bk_vault)/told_at" "$(bk_vault)/soon"
      daily_tells_page
      daily_tidy "$folder"; say "Today's backup is made." ;;
    75)
      [ "$(bk_time failed_at)" -gt 0 ] || bk_keep why "$why"   # a failure stays to be seen until one was made
      say "Not now: $why"
      since="$(bk_time made_at)"; if [ "$since" = 0 ]; then since="$(bk_time on_at)"; fi
      if [ $((now - since)) -ge "$DAILY_LATE" ]; then daily_tell "There has been none since $(bk_when "$since"). The last reason: $why"; fi ;;
    *)
      why="${why:-It ended without saying why. See: journalctl --user -u $(daily_unit)}"
      bk_keep failed_at "$now" || true; bk_keep why "$why" || true   # on a full disk it is still said on the desktop
      if [ "$code" = 2 ]; then bk_keep soon 1 || true; else rm -f "$(bk_vault)/soon"; fi   # a disk that is connected is noticed at once
      daily_tells_page
      daily_tell "$why"; say "Failed: $why" >&2; return 1 ;;
  esac
}

daily_tidy() {  # keep the newest DAILY_KEEP of its own. Its own: the name, this install's mark in it, and no file that is not a backup's
  local folder="$1" keeper one file; keeper="$(bk_note keeper)"; [ -n "$keeper" ] || return 0
  for one in "$folder"/komet-*-daily; do
    [[ "$(basename "$one")" =~ ^komet-[0-9]{8}-[0-9]{6}-[0-9a-f]{7}-daily$ ]] && [ -d "$one" ] && [ ! -L "$one" ] || continue
    [ -f "$one/backup.txt" ] && grep -qxF "daily=$keeper" "$one/backup.txt" || continue
    printf '%s\n' "$one"
  done | LC_ALL=C sort -r | tail -n +$((DAILY_KEEP + 1)) | while IFS= read -r one; do
    if [ -n "$(find "$one" -mindepth 1 -maxdepth 1 $(printf ' ! -name %s' "${LOCKED_FILES[@]}" SHA256SUMS) -print -quit)" ]; then continue; fi   # something was put into it
    for file in "${LOCKED_FILES[@]}" SHA256SUMS; do rm -f -- "$one/$file"; done
    rmdir -- "$one" 2>/dev/null || true
  done
  return 0
}

# ---- Putting one back -------------------------------------------------------------------------------------------
bk_line() { sed -n "s/^$2=//p" "$1/backup.txt" | head -1; }

bk_check() {  # is $1 a whole backup this KOMET can take? Nothing is changed by asking
  local from="$1" file commit format count part want files=("${BACKUP_FILES[@]}")
  BK_ABOUT="$from"
  if [ -e "$from/core.tar.gpg" ] || [ -e "$from/key.asc" ]; then files=("${LOCKED_FILES[@]}"); fi
  for file in "${files[@]}" SHA256SUMS; do
    [ -f "$from/$file" ] && [ ! -L "$from/$file" ] || die "$from is not a whole backup of KOMET: $file is missing."
  done
  [ "$(sed -E 's/^[0-9a-f]{64}  //' "$from/SHA256SUMS" | LC_ALL=C sort | tr '\n' ' ')" = "$(printf '%s\n' "${files[@]}" | LC_ALL=C sort | tr '\n' ' ')" ] \
    || die "$from is not a whole backup of KOMET: its list of checksums is not the one KOMET writes."
  format="$(bk_line "$from" format)"
  case "$format" in ''|*[!0-9]*) die "$from does not say what kind of backup it is." ;; esac
  [ "$format" -le "$BACKUP_FORMAT" ] || die "This backup was made by a newer KOMET. Update KOMET first: $0 update"
  commit="$(bk_line "$from" commit)"
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || die "$from does not say which version of KOMET made it."
  git -C "$REPO" merge-base --is-ancestor "$commit" HEAD 2>/dev/null \
    || die "This backup was made by a version of KOMET (${commit:0:7}) that this one does not include: it is newer, or from another line. Update KOMET first: $0 update"
  say "Checking the backup..."
  ( cd "$from" && sha256sum --quiet --strict -c SHA256SUMS ) >/dev/null 2>&1 || die "The backup is damaged: a file does not have the checksum it was made with. Nothing was changed."
  if [ -f "$from/key.asc" ]; then bk_unlock "$from"; say "Opened. Checking what is in it..."; fi
  for part in core workspace; do
    want="$(bk_line "$BK_ABOUT" "${part}_entries")"
    count="$(bk_entries "$from" "$part")" && [ "$count" = "$want" ] \
      || die "The backup is damaged: an archive in it is not whole ($part: ${count:-0} entries read, $want expected). Nothing was changed.$(bk_said)"
  done
  # komet-hub.env is read by the shell: a line that is anything but NAME=plain value could run a command.
  if LC_ALL=C grep -qvE '^(KOMET_[A-Z0-9_]+=[A-Za-z0-9._:/@,+-]*|#.*|)$' "$BK_ABOUT/komet-hub.env"; then die "The backup's komet-hub.env has a line KOMET does not write. Nothing was changed."; fi
  grep -qE '^KOMET_ENGINE_KEY=.' "$BK_ABOUT/komet-hub.env" || die "The backup's komet-hub.env has no engine key. Nothing was changed."
}

bk_unpack() {  # $1: folder or volume, $2: the backup, $3: core or workspace, $4: entries. Beside what is there, which stays as it is
  # What comes after the archive's end is read too: a writer cut off in its last words would count as a failure.
  local count
  # shellcheck disable=SC2016
  count="$(set -o pipefail; bk_tar "$2" "$3" | bk_inside "$1" rw 'set -e; rm -rf .komet-new; mkdir -m 700 .komet-new; tar -C .komet-new --numeric-owner -xpf -; cat >/dev/null; find .komet-new -printf "x\n" | wc -l')" || { BK_WHY="reading or unpacking it failed.$(bk_said)"; return 1; }
  count="$(printf '%s' "$count" | tr -d ' ')"; BK_WHY="$count entries unpacked, $4 expected."
  [ "$count" = "$4" ]
}

# Swap by renames. .komet-old-whole says that everything old has left, so that putting back knows whose the rest is.
BK_SWAP='set -e; mkdir .komet-old; find . -mindepth 1 -maxdepth 1 ! -name ".komet-*" -exec mv -t .komet-old -- {} +; : > .komet-old-whole; sync .
find .komet-new -mindepth 1 -maxdepth 1 -exec mv -t . -- {} +; rmdir .komet-new'
BK_BACK='set -e; if [ -d .komet-old ]; then
if [ -e .komet-old-whole ]; then find . -mindepth 1 -maxdepth 1 ! -name ".komet-*" -exec rm -rf -- {} +; rm -f .komet-old-whole; fi
find .komet-old -mindepth 1 -maxdepth 1 -exec mv -t . -- {} +; rmdir .komet-old; fi; rm -rf .komet-new'

bk_settle() {  # a restore that was cut off: finish the tidying if it had worked, else put back what was there
  [ -f "$(bk_marker)" ] || return 0
  local place
  if [ "$(cat "$(bk_marker)")" = done ]; then
    for place in "$(bk_core)" "$(bk_volume)"; do bk_inside "$place" rw 'rm -rf .komet-old .komet-old-whole .komet-new' </dev/null || return 1; done
  else
    compose stop komet-core komet-engine >/dev/null 2>&1 || true
    for place in "$(bk_core)" "$(bk_volume)"; do
      bk_inside "$place" rw "$BK_BACK" </dev/null || { say "What was there before could not be put back yet. Run this again: $0 up" >&2; return 1; }
    done
    if [ -f "$KOMET_HOME/.komet-hub.env.old" ]; then mv "$KOMET_HOME/.komet-hub.env.old" "$ENV_FILE"; fi
    say "The restore was not finished. What was there before has been put back." >&2
  fi
  rm -f "$KOMET_HOME/.komet-hub.env.old" "$KOMET_HOME/.komet-hub.env.new" "$(bk_marker)"
}

bk_list() {
  local one any="" folder said
  for folder in "$KOMET_HOME/backups" "$(bk_note folder)"; do
    [ -n "$folder" ] || continue
    said=""
    for one in "$folder"/komet-*/; do
      [ -f "$one/backup.txt" ] || continue
      [ -n "$said" ] || say "Backups in $folder (restore <name>):"
      any=1; said=1; one="${one%/}"
      say "  $(basename "$one")   $(bk_line "$one" made)   $(if [ "$(bk_line "$one" encrypted)" = yes ]; then printf encrypted; else bk_line "$one" contents; fi)"
    done
  done
  [ -n "$any" ] || say "No backups in $KOMET_HOME/backups. Make one: $0 backup"
}

restore_now() {
  local from="" agreed="" word core work now_core now_work need free place answer kept
  for word in "$@"; do case "$word" in --yes) agreed=1 ;; -*) die "restore <backup> [--yes]" ;; *) [ -z "$from" ] || die "restore <backup> [--yes]"; from="$word" ;; esac; done
  if [ -z "$from" ]; then bk_list; return 0; fi
  if [ ! -e "$from" ] && [[ "$from" != */* ]] && [ -d "$KOMET_HOME/backups/$from" ]; then from="$KOMET_HOME/backups/$from"
  elif [ ! -e "$from" ] && [[ "$from" != */* ]] && [ -n "$(bk_note folder)" ] && [ -d "$(bk_note folder)/$from" ]; then from="$(bk_note folder)/$from"; fi
  if [ -f "$from" ]; then
    case "$(basename "$from")" in hub-*.tar) die "That is the copy KOMET keeps before an update: the accounts, the conversation list and the memory alone, without the conversations themselves. It is not a backup, and restore does not take it." ;; esac
  fi
  [ -d "$from" ] || die "There is no backup at $from."
  from="$(realpath "$from")"
  umask 077
  bk_ready
  trap bk_leave EXIT; trap 'exit 130' INT TERM HUP   # from here on: a key may be open in memory
  bk_check "$from"
  bk_locked   # what is here now is kept encrypted too, where a passphrase was set
  if [ -f "$from/key.asc" ]; then core="$(stat -c %s "$from/core.tar.gpg")"; work="$(stat -c %s "$from/workspace.tar.gpg")"
  else core="$(stat -c %s "$from/core.tar")"; work="$(stat -c %s "$from/workspace.tar")"; fi
  place="$(bk_place "")" || exit 1
  now_core="$(bk_measure "$(bk_core)")" && now_work="$(bk_measure "$(bk_volume)")" || die "KOMET's data could not be read."
  # Room for the backup of the present and for the unpacked one beside the present. They are often one disk, so each place must have room for all.
  need=$(( core + work + ${now_core% *} + ${now_work% *} + 67108864 ))
  for free in "$(bk_free "$place")" "$(bk_inside "$(bk_core)" ro 'df -B1 --output=avail . | tail -1' </dev/null | tr -d ' ')" "$(bk_inside "$(bk_volume)" ro 'df -B1 --output=avail . | tail -1' </dev/null | tr -d ' ')"; do
    [ "${free:-0}" -ge "$need" ] || die "There is not enough room: up to $(bk_size "$need") is needed to keep the present beside the restored, $(bk_size "${free:-0}") is free. Nothing was changed."
  done
  bk_not_working
  BK_COUNTS="$(bk_count)"
  say "This backup was made $(bk_line "$from" made) by KOMET $(bk_line "$from" version), and holds: $(bk_line "$BK_ABOUT" contents | sed 's/^$/(not counted)/')."
  say "It REPLACES what KOMET has now: ${BK_COUNTS:-(not counted, KOMET is not running)}."
  say "  - every account, its password, conversations, projects, memory, settings and kept copies"
  say "  - every conversation's and project's files, and the engine's records"
  say "  - KOMET's switches (context, internet, browser) and the engine's key"
  say "Whatever was made since that backup is gone from KOMET afterwards. Everyone signs in again."
  say "Kept as it is here: remote access, the port, this computer's memory settings, the models, $KOMET_HOME/Outputs."
  say "Before that the present is backed up into $place, so that this can be undone."
  if [ -z "$agreed" ]; then
    [ -t 0 ] || die "Nothing was changed. To do it without being asked: restore <backup> --yes"
    read -r -p "Type restore to go on: " answer || answer=""
    [ "$answer" = restore ] || die "Nothing was changed."
  fi
  bk_stop
  local was_running="$BK_STOPPED"
  if [ -n "$BK_LOCK" ]; then bk_ram; fi
  say "Keeping the present first..."
  bk_write "$place" "-before-restore"; bk_name_it
  kept="$BK_MADE"
  say "Kept: $kept"
  printf 'swapping\n' > "$(bk_marker)"; sync -f "$(bk_marker)"
  bk_unpack "$(bk_core)" "$from" core "$(bk_line "$BK_ABOUT" core_entries)" || die "The backup's data could not be unpacked whole: $BK_WHY"
  bk_unpack "$(bk_volume)" "$from" workspace "$(bk_line "$BK_ABOUT" workspace_entries)" || die "The backup's workspace could not be unpacked whole: $BK_WHY"
  cp -p "$ENV_FILE" "$KOMET_HOME/.komet-hub.env.old"
  { grep -vE "$HERE_LINES" "$BK_ABOUT/komet-hub.env" || true; grep -E "$HERE_LINES" "$ENV_FILE" || true; } > "$KOMET_HOME/.komet-hub.env.new"
  bk_inside "$(bk_core)" rw "$BK_SWAP" </dev/null || die "The data could not be swapped."
  bk_inside "$(bk_volume)" rw "$BK_SWAP" </dev/null || die "The workspace could not be swapped."
  mv "$KOMET_HOME/.komet-hub.env.new" "$ENV_FILE"
  # Sign-ins of the backup's day would be good again, also ones ended since (a lost phone, a changed password).
  bk_up end-sign-ins || die "The sign-ins in the backup could not be ended."
  if [ -n "$was_running" ]; then bk_up up || die "KOMET did not start with the restored data."; fi
  printf 'done\n' > "$(bk_marker)"; BK_STOPPED=""
  local place_done
  for place_done in "$(bk_core)" "$(bk_volume)"; do bk_inside "$place_done" rw 'rm -rf .komet-old .komet-old-whole' </dev/null || die "Restored, but the old data beside it could not be removed yet. It goes with the next start: $0 up"; done
  rm -f "$KOMET_HOME/.komet-hub.env.old" "$(bk_marker)"
  say "Restored: KOMET is as it was on $(bk_line "$from" made). Sign in again, with the password of that day."
  if [ -z "$was_running" ]; then say "KOMET was not running and still is not. Start it: $0 up"; fi
  say "To undo this: $0 restore $(basename "$kept")"
}
