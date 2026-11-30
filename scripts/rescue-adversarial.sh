#!/usr/bin/env bash
# The adversarial rescue fixture (tests/rescue_adversarial) on a real browser: agentosd with Camoufox on Xvfb and
# the Quay site on 127.0.0.1, on this machine (a Linux node or an environment's cloud computer, never Docker).
# Prints the table and writes rescue-adversarial.json (OPENAJAR_ADVERSARIAL_REPORT).
# OPENAJAR_ADVERSARIAL_ROWS=renamed-beside-delete-verified,quick-reply-over-a-socket plays only those scenarios.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
uv sync --frozen --extra node --quiet
.venv/bin/python -c "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()" >/dev/null 2>&1 || true
exec uv run pytest -m node tests/rescue_adversarial/test_real_browser.py -q -s -rs "$@"
