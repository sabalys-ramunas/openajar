#!/usr/bin/env bash
# The universal playbook benchmark's node (tests/universal/README.md), on a cloud computer with the environment's
# browser (Xvfb, Camoufox), with no Docker: agentosd, the Daybreak fixture site and the lanes, bound to loopback.
#
#   scripts/universal-bench.sh up      # start it; prints the info file's path ($BENCH_HOME/info.json)
#   scripts/universal-bench.sh down    # stop it
#
# The models run on the computer where `claude` is signed in, and reach the node's MCP and the checker through an
# ssh tunnel (-L 7821 -L 7822). No model credential is ever on the node's machine.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
HOME_DIR="${BENCH_HOME:-/work/bench-home}"
case "${1:-}" in
  down)
    pkill -f universal.node_main 2>/dev/null || true
    pkill -f intent.daemon 2>/dev/null || true
    exit 0 ;;
  up) ;;
  *) echo "usage: $0 up|down" >&2; exit 2 ;;
esac
pkill -f universal.node_main 2>/dev/null || true
pkill -f intent.daemon 2>/dev/null || true
sleep 2
rm -rf "$HOME_DIR" && mkdir -p "$HOME_DIR" && chmod 700 "$HOME_DIR"
uv sync --frozen --extra node --quiet
.venv/bin/python -c "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()"
OPENAJAR_HOME="$HOME_DIR" PYTHONPATH=src:tests BENCH_MCP_PORT="${BENCH_MCP_PORT:-7821}" \
  BENCH_CHECKER_PORT="${BENCH_CHECKER_PORT:-7822}" BENCH_SITE_PORT="${BENCH_SITE_PORT:-7823}" \
  nohup .venv/bin/python -m universal.node_main > "$HOME_DIR/../bench_node.out" 2>&1 < /dev/null &
for _ in $(seq 1 180); do
  if [ -f "$HOME_DIR/info.json" ]; then echo "$HOME_DIR/info.json"; exit 0; fi
  if ! pgrep -f universal.node_main >/dev/null; then tail -c 3000 "$HOME_DIR/../bench_node.out" >&2; exit 1; fi
  sleep 1
done
echo "error: the node did not start in 180 s" >&2
tail -c 3000 "$HOME_DIR/../bench_node.out" >&2
exit 1
