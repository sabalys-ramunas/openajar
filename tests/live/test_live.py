"""The live suite on real sites (tests/live/README.md). Deselected by default; marked live and network.

    pytest -m "live and network" tests/live/test_live.py -rs      # on Linux with Camoufox and Xvfb
    scripts/live-rescue.sh                                       # anywhere Docker runs

One test per flow (every stage of stages.py) and one per site for the three debugging questions. A
row passes when every stage passed, or skipped with its reason, or is an expected failure with its
finding; a site that is down or shows a bot wall skips its rows with that reason. A screenshot
anywhere fails the test (meter.ScreenshotTaken).
"""

from __future__ import annotations

import asyncio
import os

import pytest

from live import report, sites, stages
from live.sites import FLOWS, SITES

pytestmark = [pytest.mark.live, pytest.mark.network]


def chosen(site_id: str) -> bool:
    wanted = {s.strip() for s in os.environ.get("OPENAJAR_LIVE_SITES", "").split(",") if s.strip()}
    return not wanted or site_id in wanted


def why_not(row: report.FlowRow) -> str:
    lines = [f"{s}: {st.status} {st.why}" for s, st in row.stages.items() if not st.ok()]
    return f"{row.site}/{row.flow}: " + "; ".join(lines) + (f"; notes: {row.notes}" if row.notes else "")


@pytest.mark.parametrize("flow", FLOWS, ids=[f"{f.site}-{f.name}" for f in FLOWS])
def test_flow(flow, live_node, live_results):
    if not chosen(flow.site):
        pytest.skip("not in OPENAJAR_LIVE_SITES")
    site = sites.site(flow.site)
    row, definition, features = asyncio.run(stages.run_flow(live_node.target(), site, flow))
    live_results.rows.append(row)
    live_results.features = features
    if definition is not None:
        live_results.definitions[f"{flow.site}/{flow.name}"] = definition
    assert row.screenshots == 0
    if not row.passed:
        pytest.fail(why_not(row), pytrace=False)


@pytest.mark.parametrize("site", SITES, ids=[s.id for s in SITES])
def test_questions(site, live_node, live_results):
    if not chosen(site.id):
        pytest.skip("not in OPENAJAR_LIVE_SITES")
    flow = next((f for f in sites.flows_of(site.id) if f.drift is not None and f.drift.kind == "stale"
                 and f"{site.id}/{f.name}" in live_results.definitions), None)
    if flow is None:
        pytest.skip("no flow with a renamed step was saved on this site in this run")
    rows = asyncio.run(stages.ask(live_node.target(), site, flow, live_results.definitions[f"{site.id}/{flow.name}"]))
    live_results.questions.extend(rows)
    failed = [f"{q.question}: {q.why}" for q in rows if not q.passed]
    if failed:
        pytest.fail(f"{site.id}: " + "; ".join(failed), pytrace=False)
