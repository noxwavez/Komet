# shellcheck shell=bash
# komet-hub.sh remove-everything: KOMET and all of its files off this computer.
# Read in by komet-hub.sh; it uses that script's names (KOMET_HOME, ENV_FILE, APP, say, die) and komet-backup.sh's guard.
#
# Two rules. Nothing is removed that was not first put on the list, by exact name; the list is made from what Docker says
# belongs to this install's containers' name, and from the names KOMET itself gives in its folder. And what is not on it
# stays, also inside KOMET's folder: then the folder stays too, and the end says so.
# No sudo: files that belong to a container's user are removed by a container that sees that one folder and no network.
# The work is done by a copy of these scripts outside KOMET's folder, because the folder goes.

RM_PHRASE="DELETE KOMET"
RM_LABEL="com.docker.compose.project"
# A container inherits the labels of its image, so somebody else's container made from an image of KOMET's says "komet-hub"
# too. This label is put on a container by compose alone, when it makes one of this install's.
RM_MADE="com.docker.compose.config-hash"
# What KOMET makes in its folder, and what a person would call it. komet-hub.env is near the end: a removal that was cut
# off is known by it and can be run again. The lock is last.
RM_PARTS=(
  "app|KOMET's program"
  "app.previous|the note of the version before"
  "data|accounts, conversations' list, memory, tasks, kept copies of files"
  "models|the models"
  "said|notes for the page"
  "switch|the switches' notes"
  "vault|the key of encrypted backups"
  "backups|backups on this computer"
  "Outputs|saved files"
  ".komet-hub.env.new|settings and keys, a half-written copy"
  ".komet-hub.env.old|settings and keys, the copy before"
  ".restoring|a note of a restore"
  "komet-hub.env|settings and keys"
  ".komet-hub.lock|a lock"
)

rm_begin() {  # which install this is; refuses whatever is not plainly one KOMET folder and its own containers
  local tool user_home
  for tool in docker flock realpath python3 stat; do command -v "$tool" >/dev/null || die "$tool is needed for this."; done
  docker info >/dev/null 2>&1 || die "Docker is not reachable, so KOMET's containers could not be removed. Nothing was done."
  [ -f "$ENV_FILE" ] && [ ! -L "$ENV_FILE" ] && grep -q '^KOMET_ENGINE_KEY=' "$ENV_FILE" || die "There is no KOMET at $KOMET_HOME. Nothing was done."
  RM_HOME="$(realpath -e "$KOMET_HOME")" || die "$KOMET_HOME could not be read. Nothing was done."
  user_home="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)" || user_home=""
  case "$(realpath -m "$HOME")/" in "$RM_HOME"/*) die "KOMET_HOME is $RM_HOME, which holds your own home folder. Nothing was done." ;; esac
  case "$(realpath -m "${user_home:-$HOME}")/" in "$RM_HOME"/*) die "KOMET_HOME is $RM_HOME, which holds your own home folder. Nothing was done." ;; esac
  case "$RM_HOME" in /|/*/*) ;; *) die "KOMET_HOME is $RM_HOME, which is not a folder of KOMET's own. Nothing was done." ;; esac
  [ "$RM_HOME" != / ] || die "KOMET_HOME is the whole disk. Nothing was done."
  case "$RM_HOME" in *[[:cntrl:]]*) die "KOMET_HOME has a line break or a tab in its name, which the list cannot show. Nothing was done." ;; esac
  [ "$(stat -c %u "$RM_HOME")" = "$(id -u)" ] || die "$RM_HOME belongs to another user. Nothing was done."
  bk_guard
  RM_PROJECT="$(bk_project)"
  # Only the lines this needs are read from the file, as text: nothing in it is run.
  KOMET_HUB_PROJECT="$(rm_line KOMET_HUB_PROJECT)"; KOMET_HUB_REMOTE_PORT="$(rm_line KOMET_HUB_REMOTE_PORT)"
  RM_DATA="${XDG_DATA_HOME:-$HOME/.local/share}"; RM_CONFIG="${XDG_CONFIG_HOME:-$HOME/.config}"; RM_CACHE="${XDG_CACHE_HOME:-$HOME/.cache}"
  RM_STAMP="$(date +%Y-%m-%d)"
  RM_KEPT="$HOME/KOMET-kept-$RM_STAMP"
  [ ! -e "$RM_KEPT" ] && [ ! -L "$RM_KEPT" ] || RM_KEPT="$RM_KEPT-$(date +%H%M%S)"
}
rm_line() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -1; }

rm_helper() {  # an image that is here already and can remove files; nothing is fetched for this
  local image
  for image in "$(image_of komet-ollama)" $(docker image ls -q --filter "label=$RM_LABEL=$RM_PROJECT" --filter "label=com.docker.compose.service=komet-core"); do
    if docker image inspect "$image" >/dev/null 2>&1; then printf '%s' "$image"; return 0; fi
  done
  return 1
}
rm_inside() {  # $1: one folder of KOMET's or one of its volumes, $2: ro or rw, $3: a small shell script, run there as a container's root
  local image rights=(--cap-add DAC_READ_SEARCH) how=":ro"
  image="$(rm_helper)" || return 1
  if [ "$2" = rw ]; then rights=(--cap-add DAC_OVERRIDE --cap-add FOWNER); how=""; fi
  docker run --rm --network none --cap-drop ALL "${rights[@]}" --security-opt no-new-privileges:true --user 0:0 \
    -v "$1:/at$how" -w /at --entrypoint sh "$image" -c "$3" </dev/null
}
rm_size() {  # bytes on the disk; empty when it cannot be told
  local size=""
  if [ -d "$1" ] && [ ! -L "$1" ]; then
    size="$(du -sx --block-size=1 -- "$1" 2>/dev/null)" || size="$(rm_inside "$1" ro 'du -sx --block-size=1 .' 2>/dev/null)" || size=""
  else size="$(stat -c %s -- "$1" 2>/dev/null)" || size=""; fi
  printf '%s' "${size%%[!0-9]*}"
}

rm_row() { RM_LIST+=("$1"$'\t'"$2"$'\t'"$3"$'\t'"$4"$'\t'"$5"); }   # goes or stays, kind, exact name, bytes or nothing, words

rm_list() {  # everything that goes and what stays. Only looks
  RM_LIST=()
  local line name part words id tags tag other unit file entry=no command=no folder digest service
  while IFS=$'\t' read -r id name service; do
    [ -n "$id" ] || continue
    rm_row goes container "$name" "" "container of $service"
  done < <(docker ps -a --filter "label=$RM_LABEL=$RM_PROJECT" --filter "label=$RM_MADE" --format '{{.ID}}\t{{.Names}}\t{{.Label "com.docker.compose.service"}}')
  while IFS= read -r name; do
    case "$name" in '') ;; "$RM_PROJECT"_*) rm_row goes network "$name" "" "network between the containers" ;; *) rm_row stays network "$name" "" "not a name KOMET gives" ;; esac
  done < <(docker network ls --filter "label=$RM_LABEL=$RM_PROJECT" --format '{{.Name}}')
  while IFS= read -r name; do
    case "$name" in
      '') ;;
      "$RM_PROJECT"_*) rm_row goes volume "$name" "$(rm_inside "$name" ro 'du -sx --block-size=1 .' 2>/dev/null | cut -f1)" "volume: conversations, projects and their files" ;;
      *) rm_row stays volume "$name" "" "not a name KOMET gives" ;;
    esac
  done < <(docker volume ls -q --filter "label=$RM_LABEL=$RM_PROJECT")

  for line in "${RM_PARTS[@]}"; do
    part="${line%%|*}"; words="${line#*|}"
    if [ -L "$RM_HOME/$part" ]; then rm_row goes file "$RM_HOME/$part" 0 "$words: a link, which goes; what it leads to stays"
      rm_row stays folder "$(readlink -f "$RM_HOME/$part" || readlink "$RM_HOME/$part")" "" "outside KOMET's folder, $part leads to it"
    elif [ -e "$RM_HOME/$part" ]; then rm_row goes file "$RM_HOME/$part" "$(rm_size "$RM_HOME/$part")" "$words"; fi
  done
  while IFS= read -r -d '' name; do
    for line in "${RM_PARTS[@]}"; do [ "$RM_HOME/${line%%|*}" != "$name" ] || continue 2; done
    rm_row stays file "${name//[[:cntrl:]]/?}" "$(rm_size "$name")" "KOMET did not make it, so its folder $RM_HOME stays too"
  done < <(find "$RM_HOME" -mindepth 1 -maxdepth 1 -print0)

  # The images KOMET built carry its name on a label. The two it fetched are known by their digest; another program may use them.
  while IFS= read -r id; do
    [ -n "$id" ] || continue
    tags="$(docker image inspect --format '{{range .RepoTags}}{{println .}}{{end}}' "$id" 2>/dev/null)" || continue
    other="$(rm_users "$id")"; tag="$(printf '%s\n' "$tags" | sed '/^$/d' | head -1)"
    if [ -n "$other" ]; then rm_row stays image "${tag:-$id}" "" "in use by $other"
    elif [ -n "$(printf '%s\n' "$tags" | sed '/^$/d;/^komet\//d')" ]; then rm_row stays image "$(printf '%s\n' "$tags" | sed '/^$/d;/^komet\//d' | head -1)" "" "somebody gave it another name"
    elif [ -z "$tag" ]; then rm_row goes image "$id" "$(docker image inspect --format '{{.Size}}' "$id")" "an earlier build of KOMET's"
    else while IFS= read -r tag; do if [ -n "$tag" ]; then rm_row goes image "$tag" "$(docker image inspect --format '{{.Size}}' "$id")" "KOMET's own image"; fi; done <<< "$tags"; fi
  done < <(docker image ls -a -q --no-trunc --filter "label=$RM_LABEL=$RM_PROJECT" | sort -u)
  while IFS= read -r digest; do
    docker image inspect "$digest" >/dev/null 2>&1 || continue
    other="$(rm_users "$digest")"; tags="$(docker image inspect --format '{{range .RepoTags}}{{println .}}{{end}}' "$digest" | sed '/^$/d;/@sha256:/d')"
    # The model server's image is several GB and the very one KOMET names; a version name from the same maker (fetched by
    # hand, say) does not make it another program's. Any other name does, and so does a container that is not KOMET's.
    case "$digest" in ollama/ollama@*) tag="$(printf '%s\n' "$tags" | sed '/^$/d;/^ollama\/ollama:/d' | head -1)" ;; *) tag="$(printf '%s\n' "$tags" | head -1)" ;; esac
    if [ -n "$other" ]; then rm_row stays image "$digest" "" "in use by $other"
    elif [ -n "$tag" ]; then rm_row stays image "$tag" "" "it has a name KOMET did not give, so another program may use it. To remove it: docker image rm $tag"
    else
      while IFS= read -r tag; do if [ -n "$tag" ]; then rm_row goes image "$tag" "" "another name of the image that follows"; fi; done <<< "$tags"
      rm_row goes image "$digest" "$(docker image inspect --format '{{.Size}}' "$digest")" "fetched for KOMET; no container of another program uses it"
    fi
  done < <(sed -n 's/^    image: *\([^ $]*@sha256:[0-9a-f]\{64\}\) *$/\1/p' "$REPO"/compose/docker-compose.hub*.yml | sort -u)

  for unit in "$(switch_unit)" "$(daily_unit).timer" "$(daily_unit).service"; do
    file="$RM_CONFIG/systemd/user/$unit"
    if [ -f "$file" ] && rm_ours_unit "$unit"; then rm_row goes unit "$file" "" "service or timer of your user"; fi
  done
  file="$RM_DATA/applications/komet.desktop"
  if grep -qsF "\"$APP/scripts/hub/komet-hub.sh\"" "$file"; then entry=yes; rm_row goes entry "$file" "" "KOMET in the applications menu"; fi
  file="$RM_DATA/applications/komet-terminal.desktop"
  if grep -qsF "\"$APP/cli/komet.py\"" "$file"; then rm_row goes entry "$file" "" "KOMET Terminal in the applications menu"; fi
  if [ "$entry" = yes ]; then
    file="$RM_DATA/icons/hicolor/scalable/apps/komet.svg"; if [ -f "$file" ]; then rm_row goes entry "$file" "" "KOMET's icon"; fi
    for folder in "$RM_DATA/Komet/Komet" "$RM_CACHE/Komet/Komet"; do   # what KOMET's window keeps: its sign-in and its size
      if [ -d "$folder/QtWebEngine" ] && [ ! -L "$folder" ]; then rm_row goes window "$folder" "$(rm_size "$folder")" "kept by KOMET's window"; fi
    done
    file="$RM_CONFIG/Komet/Komet.conf"; if [ -f "$file" ]; then rm_row goes window "$file" "" "kept by KOMET's window"; fi
  fi
  file="$HOME/.local/bin/komet"
  if [ -L "$file" ] && [ "$(readlink "$file")" = "$APP/cli/komet.py" ]; then command=yes; rm_row goes entry "$file" "" "the komet command"; fi
  if [ "$command" = yes ]; then
    for file in "$RM_CONFIG/komet/cli.json" "$RM_CONFIG/komet/cli-history.json"; do
      if [ -f "$file" ]; then rm_row goes entry "$file" "" "the komet command's sign-in and history"; fi
    done
  fi
  case "$(tailscale_says)" in
    ready*|nocert*|down|signedout)
      case "$(tailscale_mapping)" in
        komet) rm_row goes serve "https port $REMOTE_HTTPS to 127.0.0.1:$(remote_port)" "" "KOMET's entry in Tailscale" ;;
        other) rm_row stays serve "https port $REMOTE_HTTPS" "" "Tailscale serves something on it that is not KOMET alone. See: tailscale serve status" ;;
        funnel|unknown) rm_row stays serve "https port $REMOTE_HTTPS" "" "it could not be told whether KOMET's entry is there alone. See: tailscale serve status" ;;
      esac ;;
    stopped) if [ "$(rm_line KOMET_HUB_REMOTE)" = 1 ]; then rm_row stays serve "https port $REMOTE_HTTPS" "" "Tailscale is not running, so KOMET's entry cannot be taken away now. Later: tailscale serve --https=$REMOTE_HTTPS off"; fi ;;
  esac
  folder="$(daily_folder)"
  if [ -n "$folder" ] && [ -d "$folder" ]; then case "$(realpath -m "$folder")/" in "$RM_HOME"/*) ;; *) rm_row stays folder "$folder" "" "your daily backups outside KOMET's folder" ;; esac; fi
  folder="$HOME/Komet-source"   # the clone script 2 makes, to install from
  if [ -d "$folder/.git" ] && [ -f "$folder/scripts/hub/komet-hub.sh" ]; then rm_row stays folder "$folder" "$(rm_size "$folder")" "the copy of the program KOMET was installed from. To delete it: rm -rf ~/Komet-source"; fi
  rm_row stays programs "Docker, the graphics driver, Tailscale, and this system" "" "KOMET uses them and did not make them"
  rm_row stays copies "backups on other disks, files you downloaded, the copy of the program on GitHub" "" "they are yours"
  rm_row stays cache "what Docker keeps from building images" "" "it cannot be told apart by program. docker builder prune   clears all of it"
}
rm_users() {  # the containers, not of this install, that use an image
  local names; names="$(docker ps -a --filter "ancestor=$1" --format '{{.Names}}\t{{.Label "'"$RM_LABEL"'"}}\t{{.Label "'"$RM_MADE"'"}}' \
    | awk -F'\t' -v ours="$RM_PROJECT" '$2 != ours || $3 == "" {printf "%s%s", (n++ ? ", " : ""), $1}')"
  printf '%s' "$names"
}
rm_ours_unit() { grep -qsF "\"KOMET_HOME=${KOMET_HOME//%/%%}\"" "$RM_CONFIG/systemd/user/$1"; }   # it says whose folder it serves

rm_json() {  # the list for the page, as data
  printf '%s\0' "${RM_LIST[@]}" | python3 -c '
import json, sys, time
rows = [row.split("\t") for row in sys.stdin.buffer.read().decode("utf-8", "replace").split("\0") if row]
part = lambda want: [{"kind": k, "name": n, "size": int(s) if s else None, "words": w} for way, k, n, s, w in rows if way == want]
print(json.dumps({"at": int(time.time()), "home": sys.argv[1], "kept": sys.argv[2], "goes": part("goes"), "stays": part("stays")}))' "$RM_HOME" "$RM_KEPT"
}
rm_print() {
  local row way kind name size words want total=0
  for want in goes stays; do
    if [ "$want" = goes ]; then say "What goes:"; else say "" ; say "What stays:"; fi
    for row in "${RM_LIST[@]}"; do
      way="${row%%$'\t'*}"; [ "$way" = "$want" ] || continue
      row="${row#*$'\t'}"; kind="${row%%$'\t'*}"; row="${row#*$'\t'}"; name="${row%%$'\t'*}"; row="${row#*$'\t'}"; size="${row%%$'\t'*}"; words="${row#*$'\t'}"
      printf '  %-9s %8s  %s  (%s)\n' "$kind" "$( [ -z "$size" ] || bk_size "$size")" "$name" "$words"
      if [ "$want" = goes ] && [ -n "$size" ]; then total=$((total + size)); fi
    done
  done
  say ""; say "Together about $(bk_size "$total") (images share parts with each other, so it can be less)."
}

rm_not_working() {  # $1: 1 to cut KOMET off all the same
  [ "$1" = 0 ] || return 0
  local engine turns
  engine="$(docker ps -q --filter "label=$RM_LABEL=$RM_PROJECT" --filter "label=$RM_MADE" --filter "label=com.docker.compose.service=komet-engine" --filter status=running | head -1)"
  [ -n "$engine" ] || return 0
  turns="$(docker exec "$engine" python -c '
import os, urllib.request
ask = urllib.request.Request("http://127.0.0.1:8000/api/conversations/count?status=running", headers={"X-Session-API-Key": os.environ["OH_SESSION_API_KEYS_0"]})
print(int(urllib.request.urlopen(ask, timeout=10).read()))' </dev/null 2>/dev/null)" || turns=""
  case "$turns" in
    0) turns="$(beginning)"
       [ "$turns" = 0 ] || die "KOMET is just beginning in $turns conversation(s). Wait until it has finished, then try again. Nothing was deleted." ;;
    ''|*[!0-9]*) die "The engine could not be asked whether KOMET is working. Nothing was deleted. To go on all the same, add --now." ;;
    *) die "KOMET is working in $turns conversation(s). Wait until it has finished or press Stop, then try again. Nothing was deleted." ;;
  esac
}
rm_can_keep() {  # the kept folder must be on the same disk: then keeping is a new name, not a copy that can fail half way
  local part
  for part in Outputs backups; do
    [ -e "$RM_HOME/$part" ] && [ ! -L "$RM_HOME/$part" ] || continue
    [ "$(stat -c %d "$RM_HOME/$part")" = "$(stat -c %d "$HOME")" ] || die "$RM_HOME/$part is on another disk than $HOME, so it cannot simply be moved. Copy it yourself first. Nothing was deleted."
  done
}

rm_did() { RM_DONE=$((RM_DONE + 1)); rm_log "gone:       $1"; }
rm_not() { RM_LEFT+=("$1: $2"); rm_log "not removed: $1: $2"; }
rm_log() { printf '%s\n' "$*" >> "$RM_LOG"; if [ "$RM_QUIET" = 0 ]; then say "  $*"; fi; }
rm_try() {  # $1: its name for the log, then the command. Its own words are kept when it fails
  local name="$1" wrote; shift
  if wrote="$("$@" 2>&1)"; then rm_did "$name"; else rm_not "$name" "$(printf '%s' "$wrote" | tr '\n' ' ' | tail -c 300)"; fi
}
rm_path() {  # one file or folder that is on the list. A link is removed, never followed; another disk mounted inside is not entered
  local path="$1"
  case "$path" in /*/*) ;; *) rm_not "$path" "not a name this removes"; return 0 ;; esac
  if [ -d "$path" ] && [ ! -L "$path" ]; then
    rm -rf --one-file-system -- "$path" 2>/dev/null || true
    if [ -d "$path" ] && [ ! -L "$path" ]; then   # files of a container's user are left: removed as that container's root, in this folder alone
      case "$path" in "$RM_HOME"/*) rm_inside "$path" rw 'find . -xdev -mindepth 1 -delete' >/dev/null 2>&1 || true ;; esac
      rm -rf --one-file-system -- "$path" 2>/dev/null || true
    fi
  else rm -f -- "$path" 2>/dev/null || true; fi
  if [ -e "$path" ] || [ -L "$path" ]; then rm_not "$path" "some of it could not be removed. With administrator rights: sudo rm -rf --one-file-system '$path'"; else rm_did "$path"; fi
}
rm_close_windows() {  # KOMET's window would try to start KOMET again. Known by the exact path of its program, never by a pattern
  local pid word
  for pid in /proc/[0-9]*; do
    [ -O "$pid" ] || continue
    while IFS= read -r -d '' word; do
      if [ "$word" = "$APP/desktop/komet_window.py" ]; then kill -TERM "${pid#/proc/}" 2>/dev/null || true; break; fi
    done 2>/dev/null < "$pid/cmdline" || true
  done
}
rm_each() {  # $1: a kind; $2: a function that takes the name
  local row name
  for row in "${RM_LIST[@]}"; do
    case "$row" in goes$'\t'"$1"$'\t'*) row="${row#*$'\t'*$'\t'}"; name="${row%%$'\t'*}"; "$2" "$name" ;; esac
  done
}
rm_container() { rm_try "container $1" docker rm -f "$1"; }
rm_network() { rm_try "network $1" docker network rm "$1"; }
rm_volume() { rm_try "volume $1" docker volume rm "$1"; }
rm_image() {  # no force: Docker itself refuses one that is in use. One that went with its other name is gone already
  if docker image inspect "$1" >/dev/null 2>&1; then rm_try "image $1" docker image rm "$1"; else rm_did "image $1"; fi
}
rm_unit() {
  local unit="${1##*/}"
  case "$unit" in *.timer|komet-switch*) systemctl --user disable -q --now "$unit" >/dev/null 2>&1 || true ;; esac
  rm_path "$1"
}
rm_serve() {
  limited 15 tailscale serve --https="$REMOTE_HTTPS" off </dev/null >/dev/null 2>&1 || true
  if [ "$(tailscale_mapping)" = none ]; then rm_did "Tailscale, $1"; else rm_not "Tailscale, $1" "Take it away with: tailscale serve --https=$REMOTE_HTTPS off"; fi
}
rm_file() { case "$1" in "$RM_HOME"/.komet-hub.lock|"$RM_HOME"/komet-hub.env) ;; *) rm_path "$1" ;; esac; }   # those two after the images

rm_carry_out() {  # $1: keep or all, $2: now. Runs from the copy
  local part name
  exec 9> "$RM_HOME/.komet-hub.lock"
  flock -w 20 9 || die "Another komet-hub.sh command is at work (a backup, an update). Wait until it has ended. Nothing was deleted."
  rm_not_working "$2"
  RM_LOG="$HOME/KOMET-removed-$(date +%Y-%m-%d-%H%M%S).txt"; RM_DONE=0; RM_LEFT=()
  ( umask 077; set -C; : > "$RM_LOG" ) || die "$RM_LOG could not be written. Nothing was deleted."
  rm_log "KOMET is being removed from this computer, $(date '+%Y-%m-%d %H:%M'). Its folder: $RM_HOME"
  if [ "$1" = keep ]; then
    rm_can_keep
    mkdir -m 700 "$RM_KEPT" || die "$RM_KEPT could not be made. Nothing was deleted."
    for part in Outputs backups; do
      [ -e "$RM_HOME/$part" ] || [ -L "$RM_HOME/$part" ] || continue
      mv -T -- "$RM_HOME/$part" "$RM_KEPT/$part" || die "$part could not be moved to $RM_KEPT. Nothing was deleted; look there for what was moved before it."
      rm_log "kept:       $RM_KEPT/$part"
    done
  fi
  rm_list   # what is there now, after what is kept has left
  rm_each unit rm_unit; systemctl --user daemon-reload >/dev/null 2>&1 || true
  rm_each serve rm_serve
  rm_each container rm_container
  rm_close_windows
  rm_each network rm_network
  rm_each volume rm_volume
  rm_each file rm_file
  rm_each image rm_image
  rm_each entry rm_path
  rm_each window rm_path
  for name in "$RM_DATA/Komet" "$RM_CACHE/Komet" "$RM_CONFIG/Komet" "$RM_CONFIG/komet"; do rmdir "$name" 2>/dev/null || true; done   # only when empty
  command -v update-desktop-database >/dev/null && update-desktop-database "$RM_DATA/applications" >/dev/null 2>&1 || true
  if [ "${#RM_LEFT[@]}" = 0 ]; then rm_path "$RM_HOME/komet-hub.env"; else rm_log "kept:       $RM_HOME/komet-hub.env, so that this can be run again"; fi
  rm_path "$RM_HOME/.komet-hub.lock"
  if rmdir "$RM_HOME" 2>/dev/null; then
    rm_did "$RM_HOME"; if [ -L "${KOMET_HOME%/}" ]; then rm_path "${KOMET_HOME%/}"; fi
  else rm_log "stays:      $RM_HOME, which is not empty: $(find "$RM_HOME" -mindepth 1 -maxdepth 1 -printf '%f  ' 2>/dev/null)"; fi
  rm_end "$1"
}
rm_end() {
  local text
  if [ "${#RM_LEFT[@]}" = 0 ]; then text="KOMET is gone from this computer: $RM_DONE things were removed."
  else text="KOMET was removed, but ${#RM_LEFT[@]} thing(s) could not be: $(printf '%s; ' "${RM_LEFT[@]}" | head -c 700)"; fi
  [ "${#RM_LEFT[@]}" = 0 ] || text="$text"$'\n\n'"To try those again: komet-hub.sh remove-everything from a copy of the program (docs/TROUBLESHOOTING.md, \"Remove KOMET\")."
  if [ "$1" = keep ]; then text="$text"$'\n\n'"Your saved files and backups are in $RM_KEPT."; fi
  text="$text"$'\n\n'"The whole list of what was removed is in $RM_LOG. That file is outside KOMET's folder and is the last thing left of KOMET: you can delete it."
  rm_log ""; printf '%s\n' "$text" >> "$RM_LOG"
  if [ "$RM_QUIET" = 1 ]; then python3 "$REPO/scripts/hub/komet_switch.py" --tell "$text" >/dev/null 2>&1 || true; else say ""; say "$text"; fi
  [ "${#RM_LEFT[@]}" = 0 ]
}

rm_from_copy() {  # these scripts copied out of KOMET's folder, and the copy run in place of this
  local copy; copy="$(mktemp -d "${TMPDIR:-/tmp}/komet-remove.XXXXXXXX")" || die "There is no room for a copy of this program. Nothing was deleted."
  mkdir -p "$copy/scripts" "$copy/compose"
  cp -R "$REPO/scripts/hub" "$copy/scripts/hub" && cp "$REPO"/compose/docker-compose.hub*.yml "$copy/compose/" && cp "$REPO/versions.lock" "$copy/" \
    || { rm -rf -- "$copy"; die "The program could not be copied out of KOMET's folder. Nothing was deleted."; }
  cd /
  KOMET_REMOVE_COPY="$copy" exec bash "$copy/scripts/hub/komet-hub.sh" remove-everything "$@"
}

remove_everything() {
  local how="" keep="" now=0 word answer
  RM_QUIET=0
  for word in "$@"; do
    case "$word" in
      --list|--json|--ready|--carry-out) how="$word" ;;
      --keep) keep=keep ;;
      --now) now=1 ;;
      *) die "remove-everything [--list] [--keep] [--now]" ;;
    esac
  done
  if [ -n "${KOMET_REMOVE_COPY:-}" ]; then
    [ "$REPO" = "$KOMET_REMOVE_COPY" ] || die "KOMET_REMOVE_COPY is set by this script alone. Nothing was done."
    trap 'cd /; case "$KOMET_REMOVE_COPY" in */komet-remove.????????) rm -rf -- "$KOMET_REMOVE_COPY" ;; esac' EXIT
  elif [ -d "$APP/.git" ] && [ "$REPO" != "$APP" ]; then die "KOMET is installed. Use its own script: $APP/scripts/hub/komet-hub.sh remove-everything"; fi
  rm_begin
  case "$how" in
    --list) rm_list; rm_print; return 0 ;;
    --json) rm_list; rm_json; return 0 ;;
    --ready) rm_not_working "$now"; if [ -n "$keep" ]; then rm_can_keep; fi; return 0 ;;
    --carry-out)   # from the page, after the question on this computer's desktop (komet_switch.py)
      if [ -z "${KOMET_REMOVE_COPY:-}" ]; then rm_from_copy "$@"; fi
      RM_QUIET=1; [ -z "${KOMET_REMOVE_TERMINAL:-}" ] || RM_QUIET=0
      rm_carry_out "${keep:-all}" "$now"; return ;;
  esac
  rm_not_working "$now"
  say "This deletes KOMET and all of its files from this computer: $RM_HOME"; say ""
  rm_list; rm_print; say ""
  if [ -z "$keep" ] && { [ -d "$RM_HOME/Outputs" ] || [ -d "$RM_HOME/backups" ]; }; then
    printf 'First move your saved files and backups to %s? Type yes or no: ' "$RM_KEPT"; IFS= read -r answer || answer=""
    case "$answer" in yes) keep=keep ;; no) ;; *) die "That was neither yes nor no. Nothing was deleted." ;; esac
  fi
  if [ -n "$keep" ]; then rm_can_keep; say "Your saved files and backups are moved to $RM_KEPT first."; else say "Your saved files and the backups in $RM_HOME are deleted too."; fi
  printf 'This cannot be undone. To go on, type %s: ' "$RM_PHRASE"; IFS= read -r answer || answer=""
  [ "$answer" = "$RM_PHRASE" ] || die "Nothing was deleted."
  say ""
  export KOMET_REMOVE_TERMINAL=1
  local words=(--carry-out); [ -z "$keep" ] || words+=(--keep); [ "$now" = 0 ] || words+=(--now)
  rm_from_copy "${words[@]}"
}
