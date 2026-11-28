"""What the real pages found: each case where a real page defeats the recorder, a locator, the brief's
ranking or a tool, as the smallest reproduction over the node's MCP tools. One still open is marked xfail
with the reason (not strict: a site that changes can make one pass, and that is news, not a failure);
one that is fixed stays as a plain test of the right answer.

Live tests (`live`, `network`), deselected by default: `OPENAJAR_LIVE_TESTS=tests/live/test_findings.py
scripts/live-rescue.sh` runs them. Each test says
the site, the page and what a good answer would be; tests/live/README.md and docs/BENCH.md list them.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from live import rescuer, stages
from live.node import FRESH_LANE

pytestmark = [pytest.mark.live, pytest.mark.network]


def on_node(live_node: Any, body: Any) -> Any:
    async def go() -> Any:
        async with stages.session(live_node.target()) as (meter, features):
            return await body(meter, features)

    return asyncio.run(go())


# uitestingplayground.com serves only http, and its https host gives a certificate for another name
# (*.azurewebsites.net): the browser tries https first (HTTPS-First) and Playwright reported that failed try, so
# the first load in a fresh profile failed with SSL_ERROR_BAD_CERT_DOMAIN. navigate loads it once more over http
# (tests/unit/test_interaction.py).
def test_the_first_load_of_an_http_only_site_works(live_node):
    async def body(meter, features):
        return await meter.call("browser_navigate", {"on": FRESH_LANE, "url": "http://uitestingplayground.com/home"})

    res = on_node(live_node, body)
    assert not res.error, res.text[:300]


def test_the_recorder_does_not_anchor_a_unique_link_by_position(live_node):
    async def body(meter, features):
        lane = "live/books"
        await meter.call("browser_navigate", {"on": lane, "url": "https://books.toscrape.com/"})
        await meter.call("flow_record_start", {"on": lane})
        found = await meter.call("browser_find", {"on": lane, "role": "link", "name": "Poetry"})
        ref = rescuer.matches_of(found.data)[0].ref
        await meter.call("browser_act", {"on": lane, "ref": ref, "action": "click"})
        stop = await meter.call("flow_record_stop", {"on": lane, "name": "live.books.finding-anchor", "save": False})
        return stop.get("definition")["steps"][-1]["locator"]

    locator = on_node(live_node, body)
    assert "nth" not in json.dumps(locator.get("within") or {}), locator


def _ambiguous_heading_anchor(live_node):
    async def body(meter, features):
        lane = "live/books"
        await meter.call("browser_navigate", {"on": lane, "url": "https://books.toscrape.com/"})
        stale = await meter.call("browser_find", {"on": lane, "locator": {
            "role": "link", "name": "A Light in the Attic", "within": {"role": "heading"}}})
        offer = ((stale.data or {}).get("explain") or {}).get("offer")
        again = await meter.call("browser_find", {"on": lane, "locator": offer}) if offer else None
        return stale, again

    return on_node(live_node, body)


def test_an_anchor_many_match_is_said_to_be_ambiguous(live_node):
    """books.toscrape.com: `link "A Light in the Attic" within heading` has 21 headings for its anchor. The scope is
    the single element `within` resolves to (core/locator.py), in a run as in browser_find, so it stays ambiguous,
    and the answer says so plainly."""
    stale, _ = _ambiguous_heading_anchor(live_node)
    explain = (stale.data or {}).get("explain") or {}
    assert stale.get("count") == 0 and explain.get("status") == "anchor_ambiguous", stale.text[:400]
    assert "ambiguous: a run needs exactly one anchor" in explain.get("text", ""), stale.text[:400]


@pytest.mark.xfail(reason="books.toscrape.com, rescue/round2 at 36bef05: browser_find offers no unique locator for "
                   "`link \"A Light in the Attic\" within heading`. explain's offer works from the outline, and the "
                   "outline holds no link of exactly that name (the heading's link reads \"A Light in the ...\"), "
                   "so neither a holding anchor nor the target alone is found there; the driver's own matches are "
                   "not used for the offer.", strict=False)
def test_an_ambiguous_anchor_comes_with_a_locator_that_finds_one_element(live_node):
    stale, again = _ambiguous_heading_anchor(live_node)
    assert ((stale.data or {}).get("explain") or {}).get("offer"), stale.text[:400]
    assert again is not None and again.get("found") is True, (again.text[:400] if again else None)


def test_the_brief_names_the_entry_ad_that_covers_the_page(live_node):
    async def body(meter, features):
        if features.missing("rescue"):
            pytest.skip(features.missing("rescue"))
        lane = "live/internet"
        flow = {"id": "live.internet.finding-ad", "title": "Click under the entry ad", "lane": lane, "effect": "read",
                "params": {"type": "object", "properties": {}},
                "steps": [{"type": "navigate", "url": "https://the-internet.herokuapp.com/entry_ad"},
                          {"type": "pause", "min_ms": 1500, "max_ms": 2000},
                          {"type": "click", "locator": {"role": "link", "name": "click here"}, "timeout_ms": 4000},
                          {"type": "readback", "locator": {"role": "heading", "name": "Entry Ad"},
                           "condition": {"kind": "exists"}}]}
        await meter.call("flow_save", {"definition": flow})
        # a fresh session shows the ad again: its own page says "click here" re-enables it, so a first run is enough
        res = await meter.call("flow_run", {"name": flow["id"], "wait_seconds": 30, "rescue": "caller"})
        run = res.data or {}
        for _ in range(60):
            if run.get("status") == "waiting_approval" and run.get("approval_id"):
                await live_node.approve(run["approval_id"])
            if run.get("status") not in ("queued", "running", "waiting_approval"):
                break
            await asyncio.sleep(2)
            run = (await meter.call("run_status", {"id": run["id"]})).data or run
        brief = stages.brief_of(run) or {}
        if run.get("status") == stages.WAITING_RESCUE:
            await meter.call("run_rescue", {"id": run["id"], "kind": "give_up", "reason": "finding test"})
        return run.get("status"), brief

    status, brief = on_node(live_node, body)
    if status != stages.WAITING_RESCUE:
        pytest.skip(f"the ad did not stand in the way this time (the run ended {status})")
    assert brief.get("blocking"), brief



def test_a_rescue_works_after_the_agent_opened_the_page_itself(live_node):
    from live import sites

    site = sites.site("books")
    flow = next(f for f in sites.flows_of("books") if f.name == "next-page")

    async def body(meter, features):
        if features.missing("rescue"):
            pytest.skip(features.missing("rescue"))
        fr = stages.FlowRun(live_node.target(), meter, features, site, flow)
        await meter.call("browser_navigate", {"on": fr.lane, "url": flow.start})
        await fr.author()
        fr.base_run = {"status": "succeeded_verified"}
        await fr.break_it()
        if stages.run_status(fr.drift_run) != stages.WAITING_RESCUE:
            pytest.skip(f"the broken copy ended {stages.run_status(fr.drift_run)}")
        await fr.rescue()
        return fr.row

    row = on_node(live_node, body)
    assert row.rescued, row.notes
