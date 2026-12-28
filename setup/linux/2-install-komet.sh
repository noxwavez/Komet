#!/usr/bin/env bash
# KOMET setup, part 2: from a fresh CachyOS to KOMET running, step by step.
#
#   bash 2-install-komet.sh             the guided steps; each is explained and asks first
#   bash 2-install-komet.sh --check     only looks at this laptop; changes nothing
#   bash 2-install-komet.sh --dry-run   goes through every step and says what it would do; changes nothing
#
# Run it as yourself, not with sudo. It can be stopped (Ctrl-C) and started again: each step looks at the laptop to see
# whether it is done. What needs administrator rights is said first and asked for by sudo itself. Your passwords go to
# sudo, Tailscale and KOMET, never through this script. The same steps by hand: README.md, Steps 9 to 11.
set -Eeuo pipefail

KOMET_REPO="${KOMET_REPO:-noxwavez/Komet}"                   # the repository, as GitHub writes it
SOURCE="${KOMET_SOURCE:-$HOME/Komet-source}"                 # the copy that is installed from
KOMET_HOME="${KOMET_HOME:-$HOME/Komet}"
HUB="$KOMET_HOME/app/scripts/hub/komet-hub.sh"
PAGE="http://localhost:3090/hub/"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/komet-setup"
NEED_GB=105      # computed: 101 GB were in use on the tested laptop with a model of 38 GB, so about 79 with this one; work comes on top
MODE=go
REDS=0
STEP="the start"

PACKAGES=(git python curl docker docker-compose docker-buildx nvidia-container-toolkit python-pyqt6 python-pyqt6-webengine)

# ---------------------------------------------------------------- talking to the person

if [ -t 1 ]; then BOLD=$'\e[1m'; RED=$'\e[31m'; GREEN=$'\e[32m'; YELLOW=$'\e[33m'; BLUE=$'\e[36m'; OFF=$'\e[0m'
else BOLD=''; RED=''; GREEN=''; YELLOW=''; BLUE=''; OFF=''; fi

say() { printf '%s\n' "$*"; }
good() { say "${GREEN}  $*${OFF}"; }
warn() { say "${YELLOW}  $*${OFF}"; }
title() { STEP="$*"; say; say "${BLUE}${BOLD}== $* ==${OFF}"; note "step: $*"; }
note() {  # the log holds this script's own sentences: no answers, no addresses, no names, nothing a program printed
  [ "$MODE" = go ] || return 0
  mkdir -p "$STATE"; ( umask 077; printf '%s  %s\n' "$(date '+%F %T')" "$*" >> "$STATE/setup.log" )
}
stop() { say; say "${RED}STOPPED: $*${OFF}" >&2; note "stopped in: $STEP"; exit 1; }
come_back() { say; say "${YELLOW}${BOLD}$*${OFF}"; note "waiting for the person in: $STEP"; exit 3; }

yes_to() {  # only the word yes is a yes
  if [ "$MODE" = dry ]; then say "  (would ask) $*"; return 0; fi
  local answer=''
  read -r -p "$*  Type yes, or press Enter for no: " answer || true
  [ "${answer,,}" = yes ]
}

change() {  # change "what in words" command...: the one door for everything that changes something
  local what="$1"; shift
  if [ "$MODE" = dry ]; then say "  WOULD DO: $what"; say "            $*"; return 0; fi
  [ "$MODE" = go ] || { say "A change was asked for while only looking: $what" >&2; exit 1; }
  say "  Doing: $what"; note "doing: $what"
  "$@" || stop "\"$what\" failed. Nothing after it was done. Read the lines above, then docs/TROUBLESHOOTING.md; starting this again goes on from here."
  note "done:  $what"
}
as_admin() {  # as_admin "why" command...: says the command before sudo asks for the password
  local why="$1"; shift
  say "  Needs administrator rights, to $why:"; say "      sudo $*"
  change "$why" sudo "$@"
}
asked_before() { [ -f "$STATE/asked" ] && grep -qxF -- "$1" "$STATE/asked"; }
remember() { [ "$MODE" = go ] || return 0; mkdir -p "$STATE"; asked_before "$1" || printf '%s\n' "$1" >> "$STATE/asked"; }

# ---------------------------------------------------------------- looking (reads only)

row() {  # row GREEN|YELLOW|RED what found [what to do]
  local color=$GREEN; case "$1" in YELLOW) color=$YELLOW ;; RED) color=$RED; REDS=$((REDS + 1)) ;; esac
  printf '%s  %-7s %-15s %s%s\n' "$color" "$1" "$2" "$3" "$OFF"
  if [ -n "${4:-}" ]; then say "          -> $4"; fi
}
have() { command -v "$1" >/dev/null 2>&1; }
memory_gb() { awk '/^MemTotal:/{printf "%d", $2 / 1048576 + 0.5}' "${KOMET_MEMINFO:-/proc/meminfo}"; }
free_gb() { df -Pk "$1" | awk 'NR==2{printf "%d", $4 / 1048576}'; }
card() { have nvidia-smi && timeout 30 nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits 2>/dev/null | head -1; }
kernel_whole() { [ -d "${KOMET_MODULES:-/usr/lib/modules}/$(uname -r)" ]; }   # false after a kernel update until the restart
online() { curl -fsS -o /dev/null --max-time 15 https://github.com; }
docker_works() { have docker && timeout 30 docker info >/dev/null 2>&1; }
in_docker_group() { [[ " $(id -nG) " == *" docker "* ]]; }
listed_in_docker_group() { local all; all="$(getent group docker 2>/dev/null)" || return 1; [[ ",${all##*:}," == *",$(id -un),"* ]]; }
page_answers() { curl -fsS -o /dev/null --max-time 5 "$PAGE"; }
nvidia_in_docker() { [[ " $(docker info --format '{{range $k, $v := .Runtimes}}{{$k}} {{end}}' 2>/dev/null) " == *" nvidia "* ]]; }
on_mains() { local f; for f in "${KOMET_POWER:-/sys/class/power_supply}"/A*/online; do [ -e "$f" ] || continue; [ "$(cat "$f")" = 1 ] && return 0; done; return 1; }

screening() {
  title "Looking at this laptop (nothing is changed)"
  REDS=0
  local id='' gb name mib rest
  # shellcheck disable=SC1090  # the system's own file
  id="$(. "${KOMET_OS_RELEASE:-/etc/os-release}" 2>/dev/null && printf '%s' "${ID:-}")" || true
  if [ "$id" = cachyos ]; then row GREEN System CachyOS
  elif have pacman; then row YELLOW System "${id:-unknown}, with pacman" "Made for CachyOS. Package names can differ here."
  else row RED System "${id:-unknown}" "This script is for CachyOS, the system of README.md, Step 7."; fi
  gb="$(memory_gb)"
  if [ "$gb" -ge 120 ]; then row GREEN Memory "$gb GB"
  elif [ "$gb" -ge 60 ]; then row YELLOW Memory "$gb GB" "KOMET was only ever run with 128 GB. Expect less, or trouble."
  else row RED Memory "$gb GB" "Too little for the 15 GB model and the rest."; fi
  rest="$(card || true)"; name="${rest%,*}"; mib="${rest##*,}"; mib="${mib// /}"
  if [ -z "$rest" ] || ! [[ "$mib" =~ ^[0-9]+$ ]]; then
    if grep -qsi '^0x10de$' "${KOMET_PCI:-/sys/bus/pci/devices}"/*/vendor; then row YELLOW "Graphics card" "NVIDIA, its driver does not answer" "The step \"The graphics card's driver\" deals with it."
    else row RED "Graphics card" "no NVIDIA card found" "KOMET needs an NVIDIA card with 12 GB."; fi
  elif [ "$mib" -lt 11000 ]; then row RED "Graphics card" "$name, $mib MiB" "12 GB of card memory are needed."
  else row GREEN "Graphics card" "$name, $mib MiB"; fi
  gb="$(free_gb "$HOME")"
  if [ -x "$HUB" ] || [ "$gb" -ge "$NEED_GB" ]; then row GREEN "Free space" "$gb GB"
  else row RED "Free space" "$gb GB" "$NEED_GB GB are needed: the model 15 GB, KOMET's images and their build about 45 GB, and room to work."; fi
  if on_mains; then row GREEN "Mains power" "plugged in"; else row YELLOW "Mains power" "not seen" "Plug the charger in before the long downloads."; fi
  if online; then row GREEN Internet "GitHub answers"; else row RED Internet "GitHub does not answer" "Connect to a network first."; fi
  if kernel_whole; then row GREEN Kernel "$(uname -r)"; else row YELLOW Kernel "updated since the last start" "Restart the laptop, then start this again."; fi
  if docker_works; then
    if nvidia_in_docker; then row GREEN Docker "works, and knows the NVIDIA card"; else row YELLOW Docker "works, without the NVIDIA card" "The Docker step sets that up."; fi
  elif have docker; then row YELLOW Docker "installed, not reachable for you" "The Docker step sets that up."
  else row YELLOW Docker "not installed" "The Docker step installs it."; fi
  if [ -x "$HUB" ]; then if page_answers; then row GREEN KOMET "installed, its page answers"; else row YELLOW KOMET "installed, its page does not answer" "$HUB up"; fi
  else row YELLOW KOMET "not installed yet"; fi
  say
  if [ "$REDS" -gt 0 ]; then say "${RED}  $REDS line(s) are red: this laptop is not ready.${OFF}"; else good "Nothing is red."; fi
}

# ---------------------------------------------------------------- the steps

step_update() {
  title "1. Bring CachyOS up to date"
  if [ "$MODE" = go ] && [ -f "$STATE/updated" ] && [ -n "$(find "$STATE/updated" -mmin -1440 2>/dev/null)" ]; then good "Done within the last day."
  else
    say "New packages must fit the installed ones, so everything is updated once before anything is added."
    say "pacman shows what it would install and asks you itself. This can bring a new kernel; then a restart is needed."
    yes_to "Update the system?" || stop "Nothing was changed. The packages KOMET needs must not be put on an outdated system."
    as_admin "update all packages" pacman -Syu
    if [ "$MODE" = go ]; then mkdir -p "$STATE"; touch "$STATE/updated"; fi
  fi
  [ "$MODE" = dry ] || kernel_whole || come_back "A new kernel was installed. Restart the laptop now, then start this script again. It goes on from here."
}

step_driver() {
  title "2. The graphics card's driver"
  if [ -n "$(card || true)" ]; then good "The driver answers: $(card)"; return 0; fi
  say "The NVIDIA driver does not answer. CachyOS' own tool chwd finds and installs the driver that fits."
  have chwd || [ "$MODE" = dry ] || stop "chwd is not here. See docs/TROUBLESHOOTING.md, \"Black screen, or no NVIDIA driver\"."
  yes_to "Let chwd install the driver?" || stop "Nothing was changed. KOMET needs the card."
  as_admin "install the graphics driver" chwd -a
  [ "$MODE" = dry ] || come_back "Restart the laptop now, so that the driver is loaded. Then start this script again."
}

missing_packages() { local p; for p in "$@"; do pacman -Qq "$p" >/dev/null 2>&1 || printf '%s\n' "$p"; done; }

step_packages() {
  title "3. The programs KOMET needs"
  local -a missing; mapfile -t missing < <(missing_packages "${PACKAGES[@]}")
  if [ "${#missing[@]}" -eq 0 ]; then good "All are here."
  else
    say "From CachyOS' own package servers: ${missing[*]}"
    say "Docker runs KOMET's parts in containers; the NVIDIA toolkit lets a container use the card; PyQt6 is KOMET's window."
    say "pacman asks once more itself. When it wants you to choose between providers, Enter takes its own choice."
    yes_to "Install them?" || stop "Nothing was installed. KOMET cannot run without them."
    as_admin "install these programs" pacman -S --needed "${missing[@]}"
  fi
  if [ -z "$(missing_packages onlyoffice-bin)" ] || [ -z "$(missing_packages libreoffice-fresh)" ]; then good "An office program is here."
  elif ! asked_before office; then
    say; say "KOMET makes Word, Excel and PowerPoint files. To open them you need an office program; LibreOffice is a free one."
    if yes_to "Install LibreOffice?"; then as_admin "install LibreOffice" pacman -S --needed libreoffice-fresh; fi
    remember office
  fi
}

step_docker() {
  title "4. Docker, and the card inside containers"
  if ! { [ "$(systemctl is-enabled docker.service 2>/dev/null)" = enabled ] && systemctl is-active -q docker.service; }; then
    say "Docker's service is started now and with every start of the laptop."
    yes_to "Turn it on?" || stop "Nothing was changed."
    as_admin "start Docker now and at every start" systemctl enable --now docker.service
  fi
  if ! grep -qs nvidia-container-runtime "${KOMET_DAEMON_JSON:-/etc/docker/daemon.json}"; then
    say "Docker is told about the NVIDIA card. This adds a few lines to /etc/docker/daemon.json and restarts Docker."
    yes_to "Do that?" || stop "Nothing was changed. Without it KOMET's model cannot use the card."
    as_admin "tell Docker about the card" nvidia-ctk runtime configure --runtime=docker
    as_admin "restart Docker" systemctl restart docker.service
  fi
  if ! in_docker_group; then
    if [ "$MODE" = dry ] || ! listed_in_docker_group; then
      say "Your user is let use Docker without sudo, by joining the group \"docker\"."
      warn "Know what that means: a program running as you could then, through Docker, do anything an administrator can."
      yes_to "Add your user to the docker group?" || stop "Nothing was changed. KOMET is run by your user, so it needs this."
      as_admin "add you to the group docker" usermod -aG docker "$(id -un)"
    fi
    [ "$MODE" = dry ] || come_back "The group counts from your next sign-in. Restart the laptop now, then start this script again. It goes on from here."
  fi
  if [ "$MODE" = dry ]; then say "  WOULD DO: start a small container and ask it for the card"; return 0; fi
  docker_works || stop "Docker does not answer. See: systemctl status docker, and docs/TROUBLESHOOTING.md, \"Docker\"."
  if ! asked_before container-card; then
    say "A small container (Ubuntu, about 30 MB to download) is asked whether it sees the card."
    if docker run --rm --gpus all ubuntu:24.04 nvidia-smi -L; then good "It does."; remember container-card
    else stop "The container does not see the card. See docs/TROUBLESHOOTING.md, \"No graphics card in containers\"."; fi
  else good "Works, and a container has seen the card."; fi
}

step_options() {
  title "5. Settings for the laptop (optional)"
  if ! asked_before performance; then
    if have powerprofilesctl; then
      say "Power profile \"performance\": more speed under load, more heat and noise. Now: $(powerprofilesctl get 2>/dev/null || echo unknown)."
      say "Back: powerprofilesctl set balanced"
      if yes_to "Set it?"; then change "set the power profile to performance" powerprofilesctl set performance; fi
    fi
    remember performance
  fi
  if ! asked_before sleep; then
    if have kwriteconfig6; then
      say "No sleep while on mains: KOMET keeps answering, also your phone, while nobody is at the laptop. On battery it still sleeps."
      say "Back: System Settings, Power Management, On AC Power."
      if yes_to "Keep the laptop awake while it is plugged in?"; then
        change "turn off sleep on mains" kwriteconfig6 --file powerdevilrc --group AC --group SuspendAndShutdown --key AutoSuspendAction 0
        say "  This counts from the next sign-in."
      fi
    fi
    remember sleep
  fi
  good "Done. To be asked again: rm $STATE/asked"
}

step_source() {
  title "6. Get KOMET"
  if [ -d "$SOURCE/.git" ]; then
    local from; from="$(git -C "$SOURCE" remote get-url origin 2>/dev/null || true)"
    case "$from" in "https://github.com/$KOMET_REPO"|"https://github.com/$KOMET_REPO.git") ;; *) stop "$SOURCE is a copy of something else. Move it away and start this again." ;; esac
    [ -z "$(git -C "$SOURCE" status --porcelain)" ] || stop "$SOURCE has changes of its own. Move it away and start this again."
    good "Already here: $SOURCE"
    if [ ! -x "$HUB" ]; then change "fetch its newest version" git -C "$SOURCE" pull --ff-only; fi
    return 0
  fi
  [ ! -e "$SOURCE" ] || stop "$SOURCE exists and is not a copy of KOMET. Move it away and start this again."
  say "KOMET's program text is copied from GitHub to $SOURCE. The install and every later update come from there."
  say "No account and no sign-in is needed for that."
  yes_to "Copy it?" || stop "Nothing was copied."
  change "copy KOMET from GitHub" git clone "https://github.com/$KOMET_REPO.git" "$SOURCE"
}

step_install() {
  title "7. Install KOMET"
  if [ -x "$HUB" ] && [ -f "$KOMET_HOME/komet-hub.env" ] && page_answers && asked_before installed; then good "Installed, and its page answers."; return 0; fi
  local gb; gb="$(free_gb "$HOME")"
  say "Now KOMET's parts are built and started, and its model is downloaded: 15 GB. That is the long part. On the first"
  say "laptop's Wi-Fi, downloads ran at 16 to 82 MB a second; at that speed 15 GB take 3 to 16 minutes. The building comes on"
  say "top and was not timed. If it breaks off, start this again: what has arrived is kept."
  say "Everything goes to $KOMET_HOME. Free now: $gb GB."
  if [ ! -x "$HUB" ] && [ "$gb" -lt "$NEED_GB" ]; then
    [ "$MODE" = dry ] || stop "$NEED_GB GB must be free for this. Nothing was downloaded."
  fi
  yes_to "Install KOMET now?" || stop "Nothing was installed."
  change "install and start KOMET" bash "$SOURCE/scripts/hub/komet-hub.sh" install
  if [ "$MODE" = go ]; then
    [ -x "$HUB" ] || stop "The install ended without an error, but $HUB is not there."
    local _; for _ in $(seq 60); do if page_answers; then break; fi; sleep 2; done
    page_answers || stop "KOMET was installed, but its page does not answer. See docs/TROUBLESHOOTING.md, \"KOMET's page does not answer\"."
    remember installed; good "KOMET runs. Its page: $PAGE"
  fi
  step_path
}

# shellcheck disable=SC2016  # fish reads $HOME itself
step_path() {  # the komet command is a link in ~/.local/bin, which a fresh CachyOS may not look in
  local shell; shell="$(basename "${SHELL:-bash}")"
  case ":$PATH:" in *":$HOME/.local/bin:"*) return 0 ;; esac
  case "$shell" in
    fish) change "let your terminal find the komet command" fish -c 'fish_add_path $HOME/.local/bin' ;;
    bash) if ! grep -qs 'local/bin' "$HOME/.bashrc"; then change "let your terminal find the komet command (one line in ~/.bashrc)" add_line "$HOME/.bashrc"; fi ;;
    *) warn "Add ~/.local/bin to the PATH of $shell, so that the terminal finds the komet command." ;;
  esac
}
# shellcheck disable=SC2016  # $HOME and $PATH are for the shell that reads the line later
add_line() { printf '\n%s\n' 'export PATH="$HOME/.local/bin:$PATH"' >> "$1"; }

has_admin() { bash "$HUB" account list 2>/dev/null | awk -F'\t' '$2 == "admin" && $3 == "active" {found = 1} END {exit !found}'; }

step_account() {
  title "8. Your KOMET account"
  if [ "$MODE" = go ] && has_admin; then good "There is an administrator account already."; return 0; fi
  say "KOMET has its own accounts, apart from your laptop's. The first one is the administrator's. KOMET itself asks for the"
  say "password and shows nothing while you type: 10 characters or more, and not one you use elsewhere."
  if [ "$MODE" = dry ]; then say "  WOULD DO: $HUB account add <the name you type> --admin"; return 0; fi
  local name _
  for _ in 1 2 3; do
    name=''; read -r -p "A name for your account (small letters, digits, . _ - @): " name || true
    if ! [[ "$name" =~ ^[A-Za-z0-9]([A-Za-z0-9._@+-]{0,126}[A-Za-z0-9])?$ ]]; then warn "Please use only those characters."; continue; fi
    note "making the first account"
    if bash "$HUB" account add "$name" --admin && has_admin; then good "Made."; return 0; fi
    warn "That did not work; the line above says why."
  done
  stop "No account was made. By hand: $HUB account add <name> --admin"
}

switch_state() {  # specialists are on unless the file says otherwise
  if [ "$1" = KOMET_HUB_TEAM ]; then
    if grep -qs "^$1=0$" "$KOMET_HOME/komet-hub.env"; then return 1; else return 0; fi
  fi
  grep -qs "^$1=1$" "$KOMET_HOME/komet-hub.env"
}
offer() {  # offer word KEY "what it is and what it costs"
  if [ "$MODE" = go ] && { switch_state "$2" || asked_before "switch-$1"; }; then return 0; fi
  say; say "$3"
  if yes_to "Turn it on?"; then change "turn on: $1" bash "$HUB" "$1" on; fi
  remember "switch-$1"
}

step_switches() {
  title "9. What KOMET may do (each can be changed later)"
  say "The way back is always the same command with off: $HUB <word> off"
  offer internet KOMET_HUB_INTERNET "INTERNET. KOMET may open public web addresses while it works. Useful for research. It also means that something it reads could make it send out what is in your conversation. Off, nothing gets out."
  if [ "$MODE" = dry ] || switch_state KOMET_HUB_INTERNET; then
    offer browser KOMET_HUB_BROWSER "BROWSER. KOMET opens pages in a browser of its own and you can watch it. It has none of your own browser's sign-ins."
  fi
  say; say "SPECIALISTS are on from the start: KOMET may hand parts of a job to helpers, all on this laptop. Off: $HUB team off"
  offer tasks KOMET_HUB_TASKS "TASKS. KOMET does something at a time you set, for example every morning. It needs the laptop to be on."
  offer switches KOMET_HUB_SWITCHES "SWITCHES IN SETTINGS. An administrator can change the switches above in KOMET's page, at this laptop only, instead of with commands."
}

step_backup() {  # only when the installed KOMET has the command; one from before it does not
  [ "$MODE" = dry ] || grep -qs '^#   komet-hub\.sh backup daily on' "$HUB" || return 0
  title "10. A backup every day (optional)"
  if [ "$MODE" = go ] && grep -qsx on "$KOMET_HOME/vault/daily"; then good "Daily backups are on already."; return 0; fi
  if asked_before backup-daily; then say "You did not want this earlier. By hand: $HUB backup daily on"; return 0; fi
  say "KOMET can copy everything of yours once a day, encrypted, and keep the newest seven. It stops for some seconds meanwhile,"
  say "never in the middle of an answer. A backup on this laptop's own disk helps against mistakes, not against a broken or"
  say "stolen laptop; for that name a folder on a second disk."
  warn "KOMET asks for a passphrase, 12 characters or more. WRITE IT ON PAPER. It is kept nowhere, and without it nobody can"
  warn "open a backup, not even you."
  if ! yes_to "Turn daily backups on?"; then remember backup-daily; return 0; fi
  local folder=''
  if [ "$MODE" = go ]; then read -r -p "A folder on a second disk (like /run/media/...), or Enter for this laptop's own disk: " folder || true; fi
  if [ -n "$folder" ] && [ ! -d "$folder" ]; then stop "There is no such folder. Connect the disk, open it once in the file manager, and start this again."; fi
  change "turn daily backups on (KOMET asks for the passphrase)" bash "$HUB" backup daily on ${folder:+"$folder"}
}

tailnet_ready() { have tailscale && timeout 15 tailscale status >/dev/null 2>&1; }

step_tailscale() {
  title "11. KOMET on your phone, through Tailscale (optional)"
  if [ "$MODE" = go ] && switch_state KOMET_HUB_REMOTE; then good "Remote access is on already."; return 0; fi
  if asked_before no-tailscale; then say "You did not want this earlier. To be asked again: rm $STATE/asked"; return 0; fi
  say "Tailscale is a private network between your own devices; the free plan is enough. With it your phone reaches KOMET from"
  say "anywhere, and nobody outside that network does. No port is opened and the firewall stays as it is."
  say "Two things to know: Tailscale's company knows which devices you have (not what you say to KOMET), and this laptop's"
  say "name is written into a public list of certificates. Everyone you let into your Tailscale network reaches KOMET's sign-in."
  if ! yes_to "Set it up?"; then remember no-tailscale; return 0; fi
  if ! have tailscale || [ "$MODE" = dry ]; then as_admin "install Tailscale" pacman -S --needed tailscale; fi
  if [ "$MODE" = dry ] || ! systemctl is-active -q tailscaled.service; then as_admin "start Tailscale now and at every start" systemctl enable --now tailscaled.service; fi
  if [ "$MODE" = dry ] || ! tailnet_ready; then
    say "Tailscale now prints a web address. Open it and sign in, or make an account there. Then this goes on by itself."
    as_admin "join your Tailscale network, and let your user manage it" tailscale up --operator="$(id -un)"
  fi
  say; say "Now two switches on Tailscale's own page, while signed in there: https://login.tailscale.com/admin/dns"
  say "  - \"MagicDNS\": on"
  say "  - \"HTTPS Certificates\": \"Enable HTTPS\". It warns that names become public. This laptop's name can be changed first,"
  say "    on the page Machines."
  yes_to "Are both on?" || come_back "Turn both on, then start this script again."
  if [ "$MODE" = dry ]; then say "  WOULD DO: $HUB remote on"; return 0; fi
  note "turning remote access on"
  if ! bash "$HUB" remote on; then stop "Remote access is off, and the lines above say why. Put that right and start this again. See README.md, Step 11."; fi
  say; say "On your phone: install the Tailscale app, sign in with the SAME account, leave it on, and open the address above."
}

health() {
  title "What works now"
  local bad=0 c
  tell() { if "${@:2}" >/dev/null 2>&1; then good "works         $1"; else warn "DOES NOT WORK $1"; bad=$((bad + 1)); fi; }
  tell "the graphics card's driver" test -n "$(card || true)"
  tell "Docker, for your user" docker_works
  tell "Docker knows the card" nvidia_in_docker
  tell "KOMET is installed" test -x "$HUB"
  tell "KOMET's page answers" page_answers
  tell "KOMET has an administrator account" has_admin
  tell "the komet command is there" test -e "$HOME/.local/bin/komet"
  for c in INTERNET BROWSER TEAM TASKS SWITCHES REMOTE; do
    if switch_state "KOMET_HUB_$c"; then say "  on            ${c,,}"; else say "  off           ${c,,}"; fi
  done
  say
  if [ "$bad" = 0 ]; then
    good "KOMET is ready. Open it from the applications menu, or: $PAGE"
    say "  In a terminal, once: komet login       then: komet       and to check everything: komet doctor"
    say "  First question to try: \"Which files are in your folder? Make a small text file and show it to me.\" The first answer"
    say "  takes longer, because the model is loaded onto the card."
    say "  Paused BitLocker on the Windows side? docs/TROUBLESHOOTING.md says when to turn it on again."
  else warn "$bad line(s) do not work. docs/TROUBLESHOOTING.md has each of them; starting this script again repeats the check."; fi
  return "$((bad > 0))"
}

main() {
  case "${1:-}" in
    '') MODE=go ;;
    --check) MODE=check ;;
    --dry-run) MODE=dry ;;
    -h|--help) sed -n '2,/^set -/{/^set -/!s/^# \{0,1\}//p}' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) say "Not known: $1. See --help." >&2; exit 2 ;;
  esac
  [ "$(id -u)" != 0 ] || { say "Run this as yourself, without sudo. It asks for administrator rights where a step needs them." >&2; exit 1; }
  say "${BOLD}KOMET setup, part 2: from CachyOS to KOMET${OFF}"
  if [ "$MODE" = go ] && ! [ -t 0 ] && [ "${KOMET_SETUP_TEST:-}" != 1 ]; then say "This asks questions, so it needs a terminal: bash 2-install-komet.sh" >&2; exit 1; fi
  trap 'say; say "${RED}STOPPED in \"$STEP\" (line $LINENO). Nothing after it was done.${OFF}" >&2; note "broke off in: $STEP"' ERR
  trap 'say; say "Stopped by you in \"$STEP\". Start this again whenever you like."; note "stopped by the person in: $STEP"; exit 130' INT
  screening
  if [ "$MODE" = check ]; then if [ "$REDS" -gt 0 ]; then exit 1; fi; exit 0; fi
  if [ "$REDS" -gt 0 ] && [ "$MODE" = go ]; then stop "The red lines say what to do. Nothing was changed."; fi
  say "Every step below is explained and does nothing until you type yes."
  yes_to "Go on?" || stop "Nothing was changed."
  step_update; step_driver; step_packages; step_docker; step_options; step_source; step_install; step_account; step_switches; step_backup; step_tailscale
  if [ "$MODE" = dry ]; then say; good "That was a dry run. Nothing was changed."; exit 0; fi
  trap - ERR
  if health; then exit 0; else exit 1; fi
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
