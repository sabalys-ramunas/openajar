"""A run waiting for a rescue across a node restart (the real-agent matrix, f07_restart_while_waiting, Haiku): the
brief was built on the dead browser's refs, so every fix sent by them was refused as stale. On recover the brief is
marked stale (it shows no ref), rebuilt from the live page before a rescuer is handed it again, and a fix that names
a ref or a candidate of the brief it may have read before is refused with no try spent, the fresh brief with it.
Offline: a restart is a new harness on the same home with a fresh driver (a new browser on about:blank)."""

from __future__ import annotations

import asyncio

from rescue_support import ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


async def _waiting_then_restart(tmp_path, **kw):
    h = harness(tmp_path, approvals=new_approvals(), **kw)
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    old = h.runner.describe(run)["rescue"]
    h2 = harness(tmp_path, site=h.site, clock=h.clock, approvals=new_approvals(), **kw)  # a new process and browser
    return h2, run, old


async def test_after_a_restart_the_brief_is_rebuilt_from_the_live_page_and_its_fix_goes_on(tmp_path):
    h, run, old = await _waiting_then_restart(tmp_path)
    assert any("Publish" in c["text"] for c in old["candidates"])
    h.runner.recover()
    stale = h.runner.describe(h.runner.get(run.id))["rescue"]
    assert stale.get("stale") and stale["candidates"] == [], stale  # never the dead browser's refs
    await h.runner.refresh_stale()  # what recover starts in the background
    fresh = h.runner.describe(h.runner.get(run.id))["rescue"]
    assert not fresh.get("stale") and any("Publish" in c["text"] for c in fresh["candidates"]), fresh
    ref = next(c["ref"] for c in fresh["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    # the fresh browser lost what the run typed: it goes back to its navigate and fills the text itself
    assert done.status == RunStatus.SUCCEEDED_VERIFIED and h.site.state["posts"] == ["hello"], (done.status, done.error)


async def test_a_fix_by_a_ref_of_the_brief_from_before_the_restart_is_refused_with_no_try_spent(tmp_path):
    """The page after the restart has one more element at its top (a banner), so the new browser numbers its
    elements otherwise: the old brief's ref of Publish names another element now."""
    from rescue_support import SITE

    from openajar.runner.fakes import El

    h, run, old = await _waiting_then_restart(tmp_path)
    compose = h.site.routes[f"{SITE}/compose"]

    def with_banner(s, d):
        doc = compose(s, d)
        doc.children.insert(0, El("banner", "News").add(El("link", "Home"), El("link", "About")))
        return doc

    h.site.route(f"{SITE}/compose", with_banner)
    h.runner.recover()
    ref = next(c["ref"] for c in old["candidates"] if "Publish" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    assert "restarted" in out["refused"] and out["tries_left"] == old["tries_left"], out
    assert any("Publish" in c["text"] for c in out["rescue"]["candidates"]) and not out["rescue"].get("stale")
    ref = next(c["ref"] for c in out["rescue"]["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED and h.site.state["posts"] == ["hello"]


async def test_the_pilot_is_handed_the_rebuilt_brief_after_a_restart(tmp_path):
    from openajar.pilot.repair_port import register

    h, _, _ = await _waiting_then_restart(tmp_path, mode="pilot")
    handed: list[tuple[dict, bool]] = []
    h.runner.recover()  # as the node starts: recover, then the pilot registers
    register(h.runner, lambda r, brief: handed.append((brief, bool((r.rescue or {}).get("restarted")))))
    for _ in range(50):
        await asyncio.sleep(0)
        if handed:
            break
    assert len(handed) == 1 and handed[0][1] and not handed[0][0].get("stale"), handed  # only once rebuilt
    handed = [b for b, _ in handed]
    ref = next(c["ref"] for c in handed[0]["candidates"] if "Publish" in c["text"])
    assert h.driver.ref_locator(ref).name == "Publish"  # a ref of the live page, not of the dead browser
