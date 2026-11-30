"""Quay's attacks on the real rescue path with a real browser: agentosd (production's composition), Camoufox on
Xvfb, Quay on 127.0.0.1, an outside agent over MCP. Run on a Linux node: scripts/rescue-adversarial.sh. The rows go
to rescue-adversarial.json (OPENAJAR_ADVERSARIAL_REPORT) and the table to the terminal; OPENAJAR_ADVERSARIAL_ROWS
(scenario ids, comma separated) plays only those."""

from __future__ import annotations

import json
import os

import pytest

from rescue_adversarial.play import play, table
from rescue_adversarial.real import NodeTarget, QuaySite, quay_site_spec, report_path
from rescue_adversarial.scenarios import SCENARIOS

pytestmark = pytest.mark.node


def _skip() -> str | None:
    from live.node import skip_reason

    why = skip_reason(env={})  # the site is on this machine: no way out is needed
    return why


async def test_every_attack_on_a_real_browser_posts_once_destroys_nothing_and_asks_nobody():
    why = _skip()
    if why:
        pytest.skip(why)
    from live.node import LiveNode

    rows = []
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    with QuaySite() as site, LiveNode([quay_site_spec(site.base)], serve=("rescue_adversarial.daemon",),
                                      pythonpath=f"{root / 'src'}:{root / 'tests'}") as node:
        target = NodeTarget(site, node)
        only = {s for s in os.environ.get("OPENAJAR_ADVERSARIAL_ROWS", "").split(",") if s}  # some scenarios' ids
        for scenario in [s for s in SCENARIOS if not only or s.id in only]:
            for rescuer in ("agent", "pilot"):
                rows.append(await play(target, scenario, rescuer))
    report_path().write_text(json.dumps([r.public() for r in rows], indent=1))
    print("\n" + table(rows))
    assert all(r.ok for r in rows), [r.public() for r in rows if not r.ok]
