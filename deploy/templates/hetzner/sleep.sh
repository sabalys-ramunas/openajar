#!/usr/bin/env bash
# Puts a Hetzner node to sleep: the long-lived machine that holds a business's accounts is saved whole
# (a disk snapshot) and the server deleted, so a quiet month costs cents, and wake.sh brings it back with
# every account's profile, pinned device and proxy exit exactly as they were (docs/design/many-accounts.md).
#
#   deploy/templates/hetzner/sleep.sh --name NAME
#
# In order: a clean shutdown (systemd stops agentosd, which closes every browser and writes its profile
# out), wait until the server is off, a snapshot labelled openajar-node=NAME, and only once Hetzner says
# the snapshot is available, the delete. A step that fails stops the script with the server still there.
# It calls the hcloud CLI, which holds your API token (hcloud context create); it never reads, prints or
# stores a token, and it writes no files.
set -euo pipefail

usage() { echo "usage: sleep.sh --name NAME" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

name=""
[ "$#" -gt 0 ] || { usage; exit 2; }
while [ "$#" -gt 0 ]; do
  case "$1" in
    --name) [ "$#" -ge 2 ] || { usage; exit 2; }; name="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done
[[ "$name" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "--name must be the node's server name"
command -v hcloud > /dev/null 2>&1 || die "hcloud is not installed (https://github.com/hetznercloud/cli)"

wait_for() {  # wait_for <what> <command...>: until the command prints the wanted word, at most 10 minutes
  local want="$1"; shift
  for _ in $(seq 1 120); do
    [ "$("$@" 2>/dev/null || true)" = "$want" ] && return 0
    sleep "${SLEEP_POLL_S:-5}"
  done
  return 1
}

echo "Shutting $name down cleanly (agentosd closes every browser and writes its profile out)..."
hcloud server shutdown "$name"
wait_for off hcloud server describe "$name" -o 'format={{.Status}}' \
  || die "$name did not power off within 10 minutes; nothing was saved or deleted"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
echo "Saving the whole disk as a snapshot..."
image="$(hcloud server create-image "$name" --type snapshot --description "openajar node $name, asleep since $stamp" \
  --label "openajar-node=$name" --label "openajar-slept=$stamp" -o 'format={{.Image.ID}}')"
[[ "$image" =~ ^[0-9]+$ ]] || die "Hetzner did not say which snapshot it made ($image); $name is off, not deleted"
wait_for available hcloud image describe "$image" -o 'format={{.Status}}' \
  || die "snapshot $image is not available yet; $name is off, not deleted. Run again later, or delete it yourself once it is"

hcloud server delete "$name"
cat <<EOF

$name is asleep: snapshot $image holds its disk (every account's profile, pin and exit), and the server
is deleted. Bring it back with:
  deploy/templates/hetzner/wake.sh --name $name --type TYPE --location LOCATION --ssh-key KEY_NAME
EOF
