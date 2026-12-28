# shellcheck shell=bash
# komet-hub.sh check: looks at every part of this KOMET and says in plain words what is
# wrong and what to type. Read in by komet-hub.sh, after komet-backup.sh. It changes, starts and repairs nothing.
#
# "good" is well; "LOOK" is something to see to when there is time; "WRONG" does not work, or is about to stop working.
# It ends with 0 when nothing is WRONG, else with 1, so that another program can ask it too.

CK_WRONG=0 CK_LOOK=0
CK_LOW=20000000000 CK_FULL=5000000000   # bytes free; the same two as in komet/hub/health.py

ck_good() { printf 'good   %-12s %s\n' "$1" "$2"; }
ck_look() { CK_LOOK=$((CK_LOOK + 1)); printf 'LOOK   %-12s %s\n' "$1" "$2"; ck_do "${3:-}"; }
ck_wrong() { CK_WRONG=$((CK_WRONG + 1)); printf 'WRONG  %-12s %s\n' "$1" "$2"; ck_do "${3:-}"; }
ck_do() { [ -z "$1" ] || printf '%20s-> %s\n' "" "$1"; }

ck_disk() {  # $1: what it is called, $2: a folder on it
  local free size says
  read -r free size < <(df -B1 --output=avail,size "$2" 2>/dev/null | tail -1) || true
  case "${free:-x}${size:-x}" in *[!0-9]*) ck_look "$1" "The free space of $2 could not be read." "Look yourself: df -h"; return 0 ;; esac
  says="$(numfmt --to=si --suffix=B "$free") free of $(numfmt --to=si --suffix=B "$size") ($2)"
  if [ "$free" -ge "$CK_LOW" ]; then ck_good "$1" "$says"
  elif [ "$free" -ge "$CK_FULL" ]; then ck_look "$1" "$says: KOMET needs room for backups and updates." "$CK_ROOM"
  else ck_wrong "$1" "$says: a backup or an update can fail at any moment." "$CK_ROOM"; fi
}

ck_device() { df --output=source "$1" 2>/dev/null | tail -1 || true; }

ck_engine() {  # its container can run for half a minute, or for good, without the engine in it answering
  local turns; turns="$(bk_turns)" || turns=""
  case "$turns" in
    ''|*[!0-9]*) ck_wrong "Engine" "The agent engine does not answer." "If KOMET has only just started, ask again in a minute: $0 check   else: $0 logs komet-engine" ;;
    *) ck_good "Engine" "The agent engine answers." ;;
  esac
}

ck_parts() {  # every part compose would start, and how its container is; 1 when the page's own part is not running
  local wanted here part state core=1
  wanted="$(compose config --services 2>/dev/null | sort)"
  here="$(compose ps -a --format '{{.Service}} {{.State}} {{.Health}}' 2>/dev/null)"
  [ -n "$wanted" ] || { ck_wrong "Parts" "Docker could not say which parts KOMET has." "$0 status"; return 1; }
  for part in $wanted; do
    state="$(printf '%s\n' "$here" | sed -n "s/^$part //p" | head -1)"
    case "$state" in
      "running unhealthy"*) ck_wrong "Part" "$part runs, but does not answer Docker's own question whether it is well." "$0 logs $part" ;;
      "running starting"*) ck_look "Part" "$part is only just starting." "Ask again in a minute: $0 check" ;;
      running*) ck_good "Part" "$part runs."; if [ "$part" = komet-core ]; then core=0; fi ;;
      "") ck_wrong "Part" "$part is not there." "Start KOMET: $0 up" ;;
      *) ck_wrong "Part" "$part does not run (${state%% *})." "Start KOMET: $0 up   and if it stops again: $0 logs $part" ;;
    esac
  done
  return "$core"
}

ck_model() {
  local names
  names="$(compose exec -T komet-ollama ollama list </dev/null 2>/dev/null)" || { ck_wrong "Model" "The model server does not answer." "Start KOMET: $0 up"; return 0; }
  if printf '%s\n' "$names" | awk 'NR > 1 {print $1}' | grep -qxE "$MODEL_ALIAS(:latest)?"; then ck_good "Model" "$MODEL_ALIAS is there."
  else ck_wrong "Model" "$MODEL_ALIAS is not there, so KOMET cannot answer." "Make it again; what is missing is fetched$([ "$MODEL_BASE" != "$MODEL_OWN" ] || printf ' (15 GB)'): $0 model"; fi
}

ck_data() {  # SQLite's own look at every database, read only, by komet-core: the files belong to its user
  local said code=0
  said="$(compose exec -T komet-core python -m komet.hub.health </dev/null 2>/dev/null)" || code=$?
  case "$code $said" in
    "0 good "*) ck_good "Data" "All ${said#good } databases are whole." ;;
    "1 "?*) ck_wrong "Data" "Damaged: $(printf '%s' "$said" | paste -sd, - | sed 's/,/, /g')." "Go back to the last backup: $0 restore   lists them. If it happens again, the disk may be failing." ;;
    *) ck_look "Data" "The databases could not be looked at." "$0 logs komet-core" ;;
  esac
}

ck_backup() {
  local made age days failed unit on=0
  if daily_is_on; then on=1; fi
  # The daily one's own note and the page's are written apart; whichever is newer is the last backup.
  made="$(sed -n 's/^{"made": \([0-9]*\),.*/\1/p' "$KOMET_HOME/said/backup.json" 2>/dev/null | head -1)" || made=""; made="${made:-0}"
  if [ "$(bk_time made_at)" -gt "$made" ]; then made="$(bk_time made_at)"; fi
  age=$(($(date +%s) - made)); days=$((age / 86400)); failed="$(bk_time failed_at)"
  if [ "$on" = 1 ] && [ "$failed" -gt 0 ]; then ck_wrong "Backup" "The last daily backup failed, $(bk_when "$failed"): $(bk_note why)" "By hand, now: $0 backup"
  elif [ "$made" = 0 ]; then ck_look "Backup" "None has been made yet." "$0 backup   and every day by itself: $0 backup daily on"
  elif [ "$on" = 1 ] && [ "$age" -gt "$DAILY_LATE" ]; then ck_look "Backup" "The last one is of $(bk_when "$made"), though one is made every day. $(bk_note why)" "By hand, now: $0 backup"
  elif [ "$on" = 0 ] && [ "$days" -ge 14 ]; then ck_look "Backup" "The last one is $days days old." "$0 backup   and every day by itself: $0 backup daily on"
  else ck_good "Backup" "The last one is of $(bk_when "$made")."; fi
  if [ "$on" = 0 ]; then ck_good "Daily backup" "It is off, which is a choice. To turn it on: $0 backup daily on"; return 0; fi
  unit="$(daily_unit).timer"
  if systemctl --user is-active -q "$unit" 2>/dev/null; then ck_good "Daily backup" "It is on, and its timer runs."
  else ck_wrong "Daily backup" "It is on, but its timer ($unit) does not run, so none is made." "$0 backup daily on   (the passphrase stays)"; fi
}

check_now() {
  [ $# -eq 0 ] || die "check"
  local root
  CK_ROOM="Make room: old backups in $KOMET_HOME/backups, files you no longer need, the trash, and what updates left behind: docker image prune"
  [ -f "$ENV_FILE" ] || die "There is no KOMET at $KOMET_HOME yet. Start it once first: $0 up"
  ck_disk "Disk" "$KOMET_HOME"
  if ! command -v docker >/dev/null; then ck_wrong "Docker" "It is not installed." "README.md, Step 9, says how."
  elif ! docker info >/dev/null 2>&1; then ck_wrong "Docker" "It does not answer this user, so no part of KOMET can run." "Start it: sudo systemctl start docker   and see that you are in the docker group: groups"
  else
    prepare
    ck_good "Docker" "It answers."
    # Models and KOMET's folder are on one disk; the workspace and the images can be on another.
    root="$(docker info --format '{{.DockerRootDir}}' 2>/dev/null || true)"
    # Compared by the disk's name: two btrfs subvolumes of one disk have different device numbers and the same room.
    if [ -n "$root" ] && [ -d "$root" ] && [ "$(ck_device "$root")" != "$(ck_device "$KOMET_HOME")" ]; then ck_disk "Docker disk" "$root"; fi
    if ck_parts; then
      if answers 5; then ck_good "Page" "$(address)/hub/ answers."; else ck_wrong "Page" "$(address)/hub/ does not answer." "$0 logs komet-core"; fi
      ck_data
    fi
    if bk_running komet-engine; then ck_engine; fi
    if bk_running komet-ollama; then ck_model; fi
  fi
  ck_backup
  say ""
  if [ "$CK_WRONG" -gt 0 ]; then say "KOMET is not well: $CK_WRONG thing(s) marked WRONG. What to type is under each."; return 1
  elif [ "$CK_LOOK" -gt 0 ]; then say "KOMET works. $CK_LOOK thing(s) marked LOOK are worth seeing to."
  else say "KOMET is well."; fi
}
