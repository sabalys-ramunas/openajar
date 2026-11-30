#!/usr/bin/env bash
# The intent study's node (tests/intent/README.md): agentosd with real Camoufox and the Harbor fixture
# site, in one container from the environment image (agentos-env:latest, as scripts/live-rescue.sh uses).
# Its MCP and the site's checker are published on this computer's loopback only.
#
#   scripts/intent-study.sh up      # start it; prints the info file's path
#   scripts/intent-study.sh down    # stop and remove it
#   STUDY_RESCUE_INTENT=1 scripts/intent-study.sh up   # the node with rescue_intent on (0: off)
#   scripts/intent-study.sh up --here   # no Docker: on this machine, a cloud computer with the environment's
#                                       # browser (Xvfb, Camoufox); the home is $STUDY_HOME (/work/home)
#   scripts/intent-study.sh down --here
#
# The study itself (tests/intent/run.py) runs on the computer where `claude` is signed in. With --here, that
# computer reaches the node's MCP and the checker through an ssh tunnel (-L 7811 -L 7812), and STUDY_SSH names
# the ssh host, so run.py reads the owner's approvals there. No model credential is ever on the node's machine.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [ "${2:-}" = "--here" ]; then
  HOME_DIR="${STUDY_HOME:-/work/home}"
  case "${1:-}" in
    down)
      pkill -f intent.node_main 2>/dev/null || true
      pkill -f intent.daemon 2>/dev/null || true
      exit 0 ;;
    up) ;;
    *) echo "usage: $0 up|down [--here]" >&2; exit 2 ;;
  esac
  pkill -f intent.node_main 2>/dev/null || true
  pkill -f intent.daemon 2>/dev/null || true
  sleep 2
  rm -rf "$HOME_DIR" && mkdir -p "$HOME_DIR" && chmod 700 "$HOME_DIR"
  uv sync --frozen --extra node --quiet
  .venv/bin/python -c "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()"
  OPENAJAR_HOME="$HOME_DIR" PYTHONPATH=src:tests STUDY_BIND=127.0.0.1 STUDY_RESCUE_INTENT="${STUDY_RESCUE_INTENT:-0}" \
    STUDY_MCP_PORT="${STUDY_MCP_PORT:-7811}" STUDY_SITE_PORT="${STUDY_SITE_PORT:-7813}" \
    STUDY_CHECKER_PORT="${STUDY_CHECKER_PORT:-7812}" \
    nohup .venv/bin/python -m intent.node_main > "$HOME_DIR/../node_main.out" 2>&1 < /dev/null &
  for _ in $(seq 1 180); do
    if [ -f "$HOME_DIR/info.json" ]; then echo "$HOME_DIR/info.json"; exit 0; fi
    if ! pgrep -f intent.node_main >/dev/null; then tail -c 3000 "$HOME_DIR/../node_main.out" >&2; exit 1; fi
    sleep 1
  done
  echo "error: the node did not start in 180 s" >&2
  tail -c 3000 "$HOME_DIR/../node_main.out" >&2
  exit 1
fi
NAME="${OPENAJAR_STUDY_CONTAINER:-openajar-intent}"
IMAGE="${OPENAJAR_LIVE_IMAGE:-agentos-env:latest}"
MCP_PORT="${STUDY_MCP_PORT:-7811}"
CHECKER_PORT="${STUDY_CHECKER_PORT:-7812}"
SITE_PORT="${STUDY_SITE_PORT:-7813}"
OUT="${OPENAJAR_STUDY_INFO:-$PWD/.node-home/intent/info.json}"
CACHE=/opt/agentos-browser/cache

case "${1:-}" in
  down)
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    exit 0 ;;
  up) ;;
  *) echo "usage: $0 up|down" >&2; exit 2 ;;
esac

docker image inspect "$IMAGE" >/dev/null 2>&1 \
  || { echo "error: no $IMAGE image. Build it once: uv run openajar environments setup --build" >&2; exit 2; }
docker rm -f "$NAME" >/dev/null 2>&1 || true
docker run -d --name "$NAME" --shm-size=1g -v openajar-live-uv:/root/.cache/uv -v openajar-intent-venv:/work/openajar/.venv \
  -p "127.0.0.1:$MCP_PORT:$MCP_PORT" -p "127.0.0.1:$CHECKER_PORT:$CHECKER_PORT" \
  --entrypoint sleep "$IMAGE" infinity >/dev/null
git ls-files -co --exclude-standard -z | COPYFILE_DISABLE=1 tar --null -T - -cf - \
  | docker exec -i "$NAME" sh -c 'mkdir -p /work/openajar && tar -xf - -C /work/openajar 2>/dev/null'
docker exec -w /work/openajar -e XDG_CACHE_HOME="$CACHE" -e UV_LINK_MODE=copy "$NAME" uv sync --frozen --extra node --quiet
docker exec -w /work/openajar -e XDG_CACHE_HOME="$CACHE" "$NAME" \
  .venv/bin/python -c "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()"
docker exec -d -w /work/openajar -e XDG_CACHE_HOME="$CACHE" -e PYTHONPATH=src:tests -e OPENAJAR_HOME=/work/home \
  -e STUDY_RESCUE_INTENT="${STUDY_RESCUE_INTENT:-0}" -e STUDY_MCP_PORT="$MCP_PORT" -e STUDY_SITE_PORT="$SITE_PORT" -e STUDY_CHECKER_PORT="$CHECKER_PORT" "$NAME" \
  sh -c 'mkdir -p /work/home && chmod 700 /work/home && exec .venv/bin/python -m intent.node_main > /work/node_main.out 2>&1'
for _ in $(seq 1 180); do
  if docker exec "$NAME" test -f /work/home/info.json; then
    mkdir -p "$(dirname "$OUT")"
    docker exec "$NAME" cat /work/home/info.json > "$OUT"
    chmod 600 "$OUT"
    echo "$OUT"
    exit 0
  fi
  if ! docker exec "$NAME" pgrep -f intent.node_main >/dev/null; then
    docker exec "$NAME" tail -c 3000 /work/node_main.out >&2 || true
    exit 1
  fi
  sleep 1
done
echo "error: the node did not start in 180 s" >&2
docker exec "$NAME" tail -c 3000 /work/node_main.out >&2 || true
exit 1
