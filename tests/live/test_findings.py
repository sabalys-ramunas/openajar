"""What the real pages found: each case where a real page defeats the recorder, a locator, the brief's
ranking or a tool, as the smallest reproduction over the node's MCP tools, marked xfail with the reason.

Live tests (`live`, `network`), deselected by default, run before test_live.py in the same session.
Not strict: a site that changes can make one pass, and that is news, not a failure. Each test says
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


@pytest.mark.xfail(reason="uitestingplayground.com serves only http, and its https host gives a certificate for "
                   "another name: the first load of an http URL in a fresh profile fails with "
                   "SSL_ERROR_BAD_CERT_DOMAIN (the browser tries https first), the second works. A flow's first "
                   "navigate on a new lane fails the same way.", strict=False)
def test_the_first_load_of_an_http_only_site_works(live_node):
    async def body(meter, features):
        return await meter.call("browser_navigate", {"on": FRESH_LANE, "url": "http://uitestingplayground.com/home"})

    res = on_node(live_node, body)
    assert not res.error, res.text[:300]


@pytest.mark.xfail(reason="books.toscrape.com: the recorder anchors link \"Poetry\" to its list item by position "
                   "(within listitem nth 24, own), although the name alone is unique on the page; the flow breaks "
                   "the day a category is added above it.", strict=False)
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


@pytest.mark.xfail(reason="books.toscrape.com: a locator `link \"A Light in the Attic\" within heading` is refused "
                   "as ambiguous (21 headings match the anchor) although exactly one heading holds that link; "
                   "`within` needs a unique anchor even when the target inside it is unique.", strict=False)
def test_within_an_anchor_that_many_match_finds_the_one_that_holds_the_target(live_node):
    async def body(meter, features):
        lane = "live/books"
        await meter.call("browser_navigate", {"on": lane, "url": "https://books.toscrape.com/"})
        return await meter.call("browser_find", {"on": lane, "locator": {
            "role": "link", "name": "A Light in the Attic", "within": {"role": "heading"}}})

    res = on_node(live_node, body)
    assert res.get("count") == 1, res.text[:400]


@pytest.mark.xfail(reason="quotes.toscrape.com/login: the password box has no accessible name and the username "
                   "box is named \"Username Password\" (its label wraps both), so asking for the textbox named "
                   "Password finds the username box: an agent that trusts the name types the password there.",
                   strict=False)
def test_finding_the_password_box_by_name_does_not_find_the_username_box(live_node):
    async def body(meter, features):
        lane = "live/quotes"
        await meter.call("browser_navigate", {"on": lane, "url": "https://quotes.toscrape.com/login"})
        return await meter.call("browser_find", {"on": lane, "role": "textbox", "name": "Password"})

    res = on_node(live_node, body)
    names = [el.name for el in rescuer.matches_of(res.data)]
    assert "Username Password" not in names, names


@pytest.mark.xfail(reason="the-internet.herokuapp.com/entry_ad: the entry ad is a plain div, not a dialog, and its "
                   "Close is a paragraph, so the brief's `blocking` (dialog, alertdialog, modal region) is empty "
                   "and browser_inspect is the only way to see it covers the page.", strict=False)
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


@pytest.mark.xfail(reason="books.toscrape.com: the refs in the rescue brief are refused on the real browser. "
                   "browser_inspect and run_rescue on the brief's top candidate (f7e63, link \"Poetry\") failed with "
                   "\"Locator.count: Invalid frame in aria-ref selector\", while the same element found again with "
                   "browser_find resolved. The brief's refs come from the run's own outline read, and the lane's "
                   "ref map they belong to is not the one the agent's next call resolves against.", strict=False)
def test_the_briefs_refs_resolve_for_the_rescuer(live_node):
    async def body(meter, features):
        if features.missing("rescue"):
            pytest.skip(features.missing("rescue"))
        lane = "live/books"
        flow = {"id": "live.books.finding-refs", "title": "A renamed category link", "lane": lane, "effect": "read",
                "params": {"type": "object", "properties": {}},
                "steps": [{"type": "navigate", "url": "https://books.toscrape.com/"},
                          {"type": "click", "locator": {"role": "link", "name": "Poems"}, "timeout_ms": 4000},
                          {"type": "readback", "locator": {"role": "heading", "name": "Poetry"},
                           "condition": {"kind": "exists"}}]}
        await meter.call("flow_save", {"definition": flow})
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
        cands = rescuer.candidates_of(brief)
        inspected = await meter.call("browser_inspect", {"on": lane, "ref": cands[0]["ref"]}) if cands else None
        if run.get("status") == stages.WAITING_RESCUE:
            await meter.call("run_rescue", {"id": run["id"], "kind": "give_up", "reason": "finding test"})
        return run.get("status"), cands, inspected

    status, cands, inspected = on_node(live_node, body)
    assert status == stages.WAITING_RESCUE and cands, (status, cands)
    assert inspected is not None and not inspected.error, inspected.text[:300]


@pytest.mark.xfail(reason="books.toscrape.com, renamed link \"next\": run_rescue relocate with the brief's top "
                   "candidate is taken, yet the run fails again at the same step with the old locator, and the "
                   "element's ref prefix moves (f5e515, f6e515, f7e515) as if the page loaded again; on the third "
                   "try the node's own locator for that ref, `link \"next\" within listitem #74`, is refused as "
                   "matching 0 elements, while browser_find and flow_probe resolve it on the page.", strict=False)
def test_a_relocate_from_the_briefs_top_candidate_rescues_the_run(live_node):
    from live import sites

    site = sites.site("books")
    flow = next(f for f in sites.flows_of("books") if f.name == "next-page")

    async def body(meter, features):
        if features.missing("rescue"):
            pytest.skip(features.missing("rescue"))
        fr = stages.FlowRun(live_node.target(), meter, features, site, flow)
        await fr.author()
        fr.base_run = {"status": "succeeded_verified"}
        await fr.break_it()
        if stages.run_status(fr.drift_run) != stages.WAITING_RESCUE:
            pytest.skip(f"the broken copy ended {stages.run_status(fr.drift_run)}")
        await fr.rescue()
        return fr.row

    row = on_node(live_node, body)
    assert row.rescued, row.notes
