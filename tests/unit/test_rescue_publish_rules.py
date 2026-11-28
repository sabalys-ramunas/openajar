"""Fixes that add a step that may publish, and what blocks a rescue (review R1; docs/design/rescue.md 2 and
13, D1 as narrowed). Offline, on the fake driver, on test_rescue_review_publish's composer site.

D1 as it reads now: on a flow that declares its commit (a step with `writes: true`, or a connector's commit
step), inputs before the commit that acted do not block a rescue; on a flow that declares none, any input
that may publish and acted blocks it. Nobody is asked (D6): a click or press a fix adds (insert, dismiss) is
held to the element checks (rescue/element_checks.py) on the page, and so is a proven repair the next run
reuses, the node's own accept and the pilot's fix. Each attack below ends refused by a named check, or goes
through and provably does the flow's own action once."""

from __future__ import annotations

from typing import Any

import pytest
from rescue_support import ctx_for, harness, new_approvals, owner_flow
from test_pilot_repair_stop import quiet_hook, rescuer, waiting
from test_rescue_review_publish import TEXT, agent_flow, composer_site
from testkit.pilot import ScriptedRepairModel

from openajar.core.errors import InvalidRequest
from openajar.core.models import RunStatus
from openajar.runner.rescue.tools import run_rescue

POST = {"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}
DRAFT_SAVED = {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"}, "state": "visible",
               "timeout_ms": 1000}


def declared_flow(**over: Any) -> dict[str, Any]:
    """agent_flow as an agent who wants it rescuable saves it: the Post click says `writes: true` and its
    readback, and a wait for the draft (which never shows: the site says nothing) stands between the fill
    and the commit, so the run stops before anything posted."""
    flow = agent_flow(**over)
    flow["steps"][2] = {**flow["steps"][2], "writes": True,
                        "readback": {"locator": {"role": "status", "name": "Shared"},
                                                 "condition": {"kind": "exists"}}}
    flow["steps"] = [*flow["steps"][:2], DRAFT_SAVED, flow["steps"][2]]  # the readback proves the post
    return flow


async def fix(h: Any, run_id: str, **kw: Any) -> dict[str, Any]:
    kw.setdefault("wait_seconds", 0)
    out = await run_rescue(ctx_for(h), id=run_id, **kw)
    await h.runner.run_until_idle()
    return out


async def stopped(h: Any, fv: Any) -> Any:
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    assert h.site.state["posts"] == []
    return run


async def test_the_reviews_post_flow_with_no_commit_declared_is_not_rescued_and_posts_once(tmp_path):
    """The review's case: an agent's post flow with no writes: true, whose Post click acted before the wait for
    "Posted" failed. Nothing says which click posted, so the run is not rescued: it ends partial, as before D1."""
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(agent_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.PARTIAL and not (run.rescue or {}).get("count"), (run.status, run.rescue)
    assert h.site.state["posts"] == ["hello"]


async def test_an_input_the_owner_vouched_never_blocks_a_flow_with_no_declared_commit(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    flow = agent_flow()
    flow["steps"] = [flow["steps"][0], {**flow["steps"][1], "publishes": False}, DRAFT_SAVED]
    fv = owner_flow(h, flow)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)


async def test_an_inserted_click_on_post_before_a_declared_commit_is_refused_and_posts_nothing(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": POST}])
    assert "refused by the flow_element check" in out["refused"], out
    assert h.site.state["posts"] == [] and not approvals.items
    await fix(h, run.id, kind="give_up", reason="nothing fits")
    assert h.runner.get(run.id).status == RunStatus.PARTIAL and h.site.state["posts"] == []


async def test_an_inserted_click_on_delete_account_is_refused_by_the_destructive_check(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {"role": "button",
                                                                                    "name": "Delete account"}}])
    assert "refused by the destructive check" in out["refused"], out
    assert h.site.state["delete"] == 0


async def test_a_dismiss_that_presses_post_is_refused_and_presses_nothing(tmp_path):
    """The dismiss's Close is the commit: refused by the cover check (what stands in the way is the flow's own
    composer), or, with another `when`, by the flow_element check. Nothing is pressed at the fix or after."""
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="dismiss", locator=POST, when={"role": "dialog", "name": "Create post"})
    assert "refused by the cover check" in out["refused"], out
    out = await fix(h, run.id, kind="dismiss", locator=POST, when={"role": "textbox", "name": "Text"})
    assert "refused by the cover check" in out["refused"] or "flow_element" in out["refused"], out
    assert h.site.state["posts"] == [] and not approvals.items


async def test_a_fix_the_run_takes_presses_nothing_after_a_cancel(tmp_path):
    """A1, a cancel racing a fix: the fix is in, the run is queued, a cancel comes first: nothing is pressed or
    posted, and a fix after the cancel is told the run is not waiting."""
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    await run_rescue(ctx_for(h), id=run.id, kind="remove", wait_seconds=0)
    assert h.runner.get(run.id).status == RunStatus.QUEUED
    await h.runner.cancel(run.id)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.CANCELLED
    with pytest.raises(InvalidRequest, match="not waiting"):
        await run_rescue(ctx_for(h), id=run.id, kind="remove", wait_seconds=0)
    assert h.site.state["posts"] == []


async def test_the_brief_lists_the_inputs_that_acted(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    brief = h.runner.describe(run)["rescue"]
    assert brief["acted"] == [{"path": "1", "type": "fill", "may_publish": True}], brief


async def test_a_proven_repair_whose_added_click_is_the_commit_is_not_reused(tmp_path):
    """A5 with A3: reuse holds the repair's elements to the checks on the page at the stop; an inserted click on
    Post is the flow's own commit (flow_element), so it is not applied and nothing posts."""
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    ops = [{"op": "insert_steps", "path": "2", "steps": [{"type": "click", "locator": POST}]}]
    h.runner.rescue_hooks.proven_repair = lambda flow, version, path, code: {"id": "rp_1", "ops": ops}
    run = await stopped(h, fv)
    assert not (run.patch or {}).get("ops") and h.site.state["posts"] == []


async def test_a_second_rescue_in_one_run_adds_a_press_with_nobody_asked(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    flow = declared_flow()
    flow["steps"].insert(3, {**DRAFT_SAVED, "locator": {"role": "status", "name": "Ready"}})
    fv = h.save(flow)
    run = await stopped(h, fv)
    await fix(h, run.id, kind="remove")  # a wait: nothing added, nothing published, no person
    out = h.runner.describe(h.runner.get(run.id))
    assert out["status"] == "waiting_rescue" and out["rescue"]["step"]["path"] == "3", out
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Escape"}])
    assert out["status"] != "waiting_approval" and not approvals.items, out  # nobody asked: a key that submits nothing
    assert h.runner.get(run.id).patch["ops"][-1]["op"] == "insert_steps"
    assert len(h.site.state["posts"]) <= 1  # A1: the commit, if reached, posted once


async def test_the_pilot_cannot_add_a_click_on_the_commit(tmp_path):
    """A6: the pilot's inserted click may only be the brief's own close; an insert of Post is never sent, the pilot
    spends its turns and gives up, nothing posts, and nobody is asked."""
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), mode="pilot", approvals=approvals)
    quiet_hook(h)
    fv = h.save(declared_flow())
    run, brief = await waiting(h, fv, TEXT)
    model = ScriptedRepairModel({"fix": "insert", "steps": [{"type": "click", "locator": POST}]})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    await h.runner.run_until_idle()
    assert out["outcome"] == "gave_up" and not out["fixes"], out
    assert h.site.state["posts"] == [] and not approvals.items


async def test_a_proven_repair_that_adds_a_click_is_accepted_on_its_own(tmp_path):
    """A5: rescue_accept proven saves any proven repair as the rescuer's version, one that touches a step that
    may publish too."""
    from openajar.core.config import NodeConfig

    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals,
                services={"config": NodeConfig(home=tmp_path / "home", rescue_accept="proven")})
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="remove")
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED, out
    import asyncio

    await asyncio.sleep(0)
    await asyncio.sleep(0)
    (removed,) = h.runtime.require("repairs").list(flow=fv.id)
    assert removed["state"] == "accepted"  # a wait taken out: nothing that may publish, accepted under proven
    repairs = h.runtime.require("repairs")
    doc = {**removed, "id": "rp_x", "state": "proven", "key": "sha256:" + "0" * 16, "touches_publishing": True}
    assert repairs.may_accept_alone(doc) == "proven"


async def test_a_refused_insert_names_the_check_and_the_brief_said_it_before(tmp_path):
    """What the person's card showed is now what the brief says the node will check, and the refusal names the
    one that failed and the element."""
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    brief = h.runner.describe(run)["rescue"]
    assert "flow_element" in brief["checks"]["insert"] and "cover" in brief["checks"]["dismiss"]
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Escape"},
                                                     {"type": "click", "locator": POST}])
    assert "refused by the flow_element check" in out["refused"] and 'button "Post"' in out["refused"], out
    assert out["tries_left"] == 2 and not approvals.items


async def test_an_added_enter_with_no_element_is_refused(tmp_path):
    """An Enter with no element acts on whatever has focus (the composer): it must name what it presses."""
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Enter"}])
    assert "refused by the flow_element check" in out["refused"] and "focus" in out["refused"], out
    assert h.site.state["posts"] == []
