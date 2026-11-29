#!/usr/bin/env bash
# The live suite (tests/live/README.md): flows, rescue and the text debugging tools on real public
# sites with a real browser. Not in CI: run it by hand, or nightly from a node.
#
#   scripts/live-rescue.sh                  # every site
#   scripts/live-rescue.sh books,quotes     # only these sites (tests/live/sites.py ids)
#   OPENAJAR_LIVE_TESTS=tests/live/test_findings.py scripts/live-rescue.sh   # the findings, one test each
#
# On Linux with Camoufox and Xvfb (a node: uv sync --extra node) it runs pytest here. Anywhere else
# (a Mac) it runs the same pytest inside the repo's environment image on Docker (agentos-env:latest,
# built once by `uv run openajar environments setup --build`), which carries the node's pinned
# Camoufox, Xvfb and fonts. The checkout is copied in (tracked and new files, not .git or .venv),
# the venv and uv's cache live in two Docker volumes, and the container is removed at the end.
#
# Writes live-<date>.json (or $OPENAJAR_LIVE_REPORT) and prints the table. Exits 0 when every row
# passed or skipped with a reason, 1 otherwise, 2 when it could not run at all.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."
SITES="${1:-}"
[[ "$SITES" =~ ^[a-z0-9,-]*$ ]] || { echo "error: sites are ids like books,quotes" >&2; exit 2; }
OUT="${OPENAJAR_LIVE_REPORT:-$PWD/live-$(date -u +%F).json}"
COMMIT="$(git rev-parse --short HEAD)"
DIRTY=0
[ -z "$(git status --porcelain)" ] || DIRTY=1
# OPENAJAR_LIVE_TESTS: which live tests (default the suite; tests/live/test_findings.py holds the findings)
read -r -a TESTS <<< "${OPENAJAR_LIVE_TESTS:-tests/live/test_live.py}"
for t in "${TESTS[@]}"; do [[ "$t" =~ ^tests/live/[a-z_]+\.py(::[A-Za-z0-9_]+)?$ ]] || { echo "error: $t is not a live test" >&2; exit 2; }; done
PYTEST=(pytest -m "live and network" "${TESTS[@]}" -q -rs -p no:cacheprovider)
rm -f "$OUT"

if [ "$(uname -s)" = Linux ] && command -v Xvfb >/dev/null && uv run --no-sync python -c "import camoufox" 2>/dev/null; then
  OPENAJAR_LIVE_SITES="$SITES" OPENAJAR_LIVE_REPORT="$OUT" uv run --no-sync "${PYTEST[@]}" || true
else
  IMAGE="${OPENAJAR_LIVE_IMAGE:-agentos-env:latest}"
  command -v docker >/dev/null || { echo "error: no real browser here and no docker to run one" >&2; exit 2; }
  docker image inspect "$IMAGE" >/dev/null 2>&1 \
    || { echo "error: no $IMAGE image. Build it once: uv run openajar environments setup --build" >&2; exit 2; }
  NAME="openajar-live-$$"
  CACHE=/opt/agentos-browser/cache  # where the image's browser.sh fetched Camoufox's browser
  docker run -d --name "$NAME" --shm-size=1g -v openajar-live-uv:/root/.cache/uv \
    -v openajar-live-venv:/work/openajar/.venv --entrypoint sleep "$IMAGE" infinity >/dev/null
  trap 'docker rm -f "$NAME" >/dev/null 2>&1 || true' EXIT
  git ls-files -co --exclude-standard -z | COPYFILE_DISABLE=1 tar --null -T - -cf - \
    | docker exec -i "$NAME" sh -c 'mkdir -p /work/openajar && tar -xf - -C /work/openajar 2>/dev/null'
  docker exec -w /work/openajar -e XDG_CACHE_HOME="$CACHE" -e UV_LINK_MODE=copy "$NAME" \
    uv sync --frozen --extra node --quiet
  docker exec -w /work/openajar -e XDG_CACHE_HOME="$CACHE" "$NAME" \
    .venv/bin/python -c "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()"
  docker exec -w /work/openajar -e XDG_CACHE_HOME="$CACHE" -e OPENAJAR_LIVE_SITES="$SITES" \
    -e OPENAJAR_LIVE_REPORT=/work/live.json -e OPENAJAR_LIVE_COMMIT="$COMMIT" -e OPENAJAR_LIVE_DIRTY="$DIRTY" \
    "$NAME" .venv/bin/python -m "${PYTEST[@]}" || true
  docker cp "$NAME:/work/live.json" "$OUT" >/dev/null 2>&1 || true
fi

[ -f "$OUT" ] || { echo "error: the suite wrote no report (see the pytest output above)" >&2; exit 1; }
echo
echo "report: $OUT"
python3 tests/live/report.py "$OUT"
