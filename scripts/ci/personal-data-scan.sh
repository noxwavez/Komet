#!/usr/bin/env bash
# Nothing personal in the repository: fails on personal paths, computers' names and numbers, private addresses, real e-mail
# addresses, course codes and links to private tasks. It knows kinds of data only, never anybody's own values.
# Your own terms can be given, one per line, in KOMET_PRIVATE_TERMS (a repository secret at GitHub, or the environment);
# they are never written to the repository or the log.
set -uo pipefail
cd "$(git rev-parse --show-toplevel)" || exit 1
fail=0
check() {  # label, extended regex; new files that are not committed yet are looked at too
  hits=$(git ls-files -z --cached --others --exclude-standard | xargs -0 grep -nIE "$2" -- 2>/dev/null | grep -vE "$ALLOW")
  if [ -n "$hits" ]; then echo "::error::$1"; echo "$hits" | cut -c1-160; fail=1; fi
}
# Made-up names that examples and tests use.
ALLOW='(Users.{1,2}someone|/home/(someone|somebody|user|a|p)/|<you>|<user>|\$env:|%USERPROFILE%|example\.(com|org|ts\.net)|example-net\.ts\.net|100\.64\.0\.|komet\.test|users\.noreply\.github\.com|noreply@perplexity\.ai|allow-personal-scan)'
check "Windows user path"      '[A-Za-z]:\\\\?Users\\\\?[A-Za-z0-9._-]+'
check "Linux home path"        '/home/[a-z][a-z0-9._-]+/'
check "Windows hostname"       '\b(DESKTOP|LAPTOP)-[A-Z0-9]{6,}\b'
check "Tailscale name"         '\b[a-z0-9-]+\.(tail[0-9a-f]{4,}|[a-z]+-[a-z]+)\.ts\.net\b'
check "Tailscale address"      '\b100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}\b[^/]'
check "Device id"              '\bdevice-[0-9a-f]{8}-[0-9a-f]{4}-'
check "Link to a private task" 'perplexity\.ai/(computer|search|spaces|page)/'
check "Hardware address"       '\b([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}\b'
check "Serial number"          '([Ss]erial ?([Nn]umber|[Nn]o\.?)|[Ss]ervice [Tt]ag) ?[:=] ?[A-Z0-9]{7,}'
check "E-mail address"         '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.(com|net|org|edu|mil|gov|io)\b'
check "Course code"            '\b(BIT|SYM|ITT|CST|CYB)-[0-9]{3}\b'
if [ -n "${KOMET_PRIVATE_TERMS:-}" ]; then
  while IFS= read -r term; do
    [ -z "$term" ] && continue
    # The one place for a person's name is the copyright line of LICENSE.
    if git ls-files -z --cached --others --exclude-standard | xargs -0 grep -HIiF -- "$term" 2>/dev/null \
       | grep -vE '^LICENSE:Copyright \(c\) ' | grep -q .; then echo "::error::a private term was found (value hidden)"; fail=1; fi
  done <<< "$KOMET_PRIVATE_TERMS"
fi
[ $fail -eq 0 ] && echo "personal-data scan: clean"
exit $fail
