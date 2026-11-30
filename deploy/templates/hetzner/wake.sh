#!/usr/bin/env bash
# Wakes a node sleep.sh put to sleep: a new server from its newest snapshot (label openajar-node=NAME),
# with the same disk, so every account comes back with its own profile, pinned device and proxy exit, and
# agentosd starts on boot and dials its controller again. No user data: the first boot already ran, and the
# disk has everything it made.
#
#   deploy/templates/hetzner/wake.sh --name NAME --type TYPE --location LOCATION --ssh-key KEY_NAME
#
# The server gets a new public IP. The accounts do not notice: each leaves through its own proxy, never the
# server's address. The snapshot is kept (delete it with hcloud image delete once the node works again).
set -euo pipefail

usage() { echo "usage: wake.sh --name NAME --type TYPE --location LOCATION --ssh-key KEY_NAME" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

name="" type="" location="" ssh_key=""
[ "$#" -gt 0 ] || { usage; exit 2; }
while [ "$#" -gt 0 ]; do
  case "$1" in
    --name|--type|--location|--ssh-key)
      [ "$#" -ge 2 ] || { usage; exit 2; }
      case "$1" in
        --name) name="$2" ;;
        --type) type="$2" ;;
        --location) location="$2" ;;
        --ssh-key) ssh_key="$2" ;;
      esac
      shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "error: unknown option $1" >&2; usage; exit 2 ;;
  esac
done
missing=""
for opt in name type location ssh_key; do
  [ -n "${!opt}" ] || missing="$missing --${opt//_/-}"
done
[ -z "$missing" ] || { echo "error: missing:$missing" >&2; usage; exit 2; }
[[ "$name" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "--name must be the node's server name"
command -v hcloud > /dev/null 2>&1 || die "hcloud is not installed (https://github.com/hetznercloud/cli)"

image="$(hcloud image list --type snapshot --selector "openajar-node=$name" --sort created:desc \
  -o noheader -o columns=id | head -n 1 | tr -d '[:space:]')"
[[ "$image" =~ ^[0-9]+$ ]] || die "no snapshot of $name (label openajar-node=$name); was it put to sleep with sleep.sh?"

hcloud server create --name "$name" --type "$type" --location "$location" --image "$image" --ssh-key "$ssh_key"
cat <<EOF

$name is waking from snapshot $image. agentosd starts on boot; every account opens from its own profile,
behind its own proxy, the first time something uses it. Check it with:
  ssh ADMIN_USER@\$(hcloud server ip $name) sudo -u agentos OPENAJAR_HOME=/var/lib/agentos /opt/agentos/.venv/bin/openajar doctor
EOF
