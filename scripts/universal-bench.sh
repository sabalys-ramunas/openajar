#!/usr/bin/env bash
# The universal playbook benchmark's node (tests/universal/README.md), on a cloud computer with the environment's
# browser (Xvfb, Camoufox), with no Docker: agentosd, the Daybreak fixture site and the lanes, bound to loopback.
#
#   scripts/universal-bench.sh up      # start it; prints the info file's path ($BENCH_HOME/info.json)
#   scripts/universal-bench.sh down    # stop it
#
# Two nodes can run on one machine (the new code and the baseline, each from its own checkout): give the second
# its own BENCH_HOME, ports (BENCH_MCP_PORT, BENCH_CHECKER_PORT, BENCH_SITE_PORT) and BENCH_DISPLAY_BASE. Each
# stops only its own node, by the pids it wrote.
#
# The models run on the computer where `claude` is signed in, and reach the node's MCP and the checker through an
# ssh tunnel (-L 7821 -L 7822). No model credential is ever on the node's machine.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
HOME_DIR="${BENCH_HOME:-/work/bench-home}"
NODE_PID="$HOME_DIR.node.pid"
pid_of() { cat "$1" 2>/dev/null || true; }
stop_own() {
  local pid node daemon
  node="$(pid_of "$NODE_PID")" daemon="$(pid_of "$HOME_DIR/daemon.pid")"
  for pid in $node $daemon; do kill "$pid" 2>/dev/null || true; done
  for _ in $(seq 1 30); do
    if [ -z "$node" ] || ! kill -0 "$node" 2>/dev/null; then break; fi
    sleep 1
  done
  for pid in $node $daemon; do kill -9 "$pid" 2>/dev/null || true; done
  rm -f "$NODE_PID"
}
case "${1:-}" in
  down) stop_own; exit 0 ;;
  up) ;;
  *) echo "usage: $0 up|down" >&2; exit 2 ;;
esac
stop_own
rm -rf "$HOME_DIR" && mkdir -p "$HOME_DIR" && chmod 700 "$HOME_DIR"
uv sync --frozen --extra node --quiet
.venv/bin/python -c "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()"
OPENAJAR_HOME="$HOME_DIR" PYTHONPATH=src:tests BENCH_MCP_PORT="${BENCH_MCP_PORT:-7821}" \
  BENCH_CHECKER_PORT="${BENCH_CHECKER_PORT:-7822}" BENCH_SITE_PORT="${BENCH_SITE_PORT:-7823}" \
  BENCH_DISPLAY_BASE="${BENCH_DISPLAY_BASE:-180}" \
  setsid nohup .venv/bin/python -m universal.node_main > "$HOME_DIR.out" 2>&1 < /dev/null &
echo $! > "$NODE_PID"  # its own session: it outlives the shell (or the terminal job) that started it
for _ in $(seq 1 180); do
  if [ -f "$HOME_DIR/info.json" ]; then echo "$HOME_DIR/info.json"; exit 0; fi
  if ! kill -0 "$(pid_of "$NODE_PID")" 2>/dev/null; then tail -c 3000 "$HOME_DIR.out" >&2; exit 1; fi
  sleep 1
done
echo "error: the node did not start in 180 s" >&2
tail -c 3000 "$HOME_DIR.out" >&2
exit 1
