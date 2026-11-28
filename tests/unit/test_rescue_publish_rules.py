"""Fixes that add a step that may publish, and what blocks a rescue (review R1; docs/design/rescue.md 2 and
13, D1 as narrowed). Offline, on the fake driver, on test_rescue_review_publish's composer site.

D1 as it reads now: on a flow that declares its commit (a step with `writes: true`, or a connector's commit
step), inputs before the commit that acted do not block a rescue; on a flow that declares none, any input
that may publish and acted blocks it. A click or press a fix adds (insert, dismiss) asks a person on every
flow but a connector's, wherever the flow's effect already is, and the reuse of a proven repair, the node's
own accept and the pilot read the same answer."""

from __future__ import annotations

from typing import Any

from rescue_support import ctx_for, harness, new_approvals, owner_flow
from test_pilot_repair_stop import quiet_hook, rescuer, waiting
from test_rescue_review_publish import TEXT, agent_flow, composer_site
from testkit.pilot import ScriptedRepairModel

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


async def test_an_inserted_click_on_post_before_a_declared_commit_waits_for_a_person(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": POST}])
    assert out["status"] == "waiting_approval" and "adds a click" in out["message"], out
    assert h.site.state["posts"] == []
    approvals.set(out["approval_id"], "denied")
    await h.runner.poll_approvals()
    assert h.runner.get(run.id).status == RunStatus.PARTIAL and h.site.state["posts"] == []


async def test_an_inserted_click_on_any_element_waits_for_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {"role": "button",
                                                                                    "name": "Delete account"}}])
    assert out["status"] == "waiting_approval", out
    assert h.site.state["delete"] == 0


async def test_a_dismiss_that_presses_post_waits_and_presses_only_inside_the_run(tmp_path):
    """The press a dismiss makes is a step of the run: after the yes it is journaled under the step it was for
    and counted in `acted`, like any interruption's, and nothing presses it at the fix itself."""
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="dismiss", locator=POST, when={"role": "textbox", "name": "Text"})
    assert out["status"] == "waiting_approval", out
    assert h.site.state["posts"] == []
    approvals.set(out["approval_id"], "approved")
    await h.runner.poll_approvals()
    await h.runner.run_until_idle()
    journal = {s.path: s for s in h.store.steps(run.id)}
    assert journal["2.int0.0"].status == "done" and journal["2.int0.0"].result["acted"] is True
    assert h.site.state["posts"] == ["hello"]  # the press the person said yes to, once, inside the run


async def test_a_dismiss_presses_nothing_after_a_cancel(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="dismiss", locator=POST, when={"role": "textbox", "name": "Text"})
    approvals.set(out["approval_id"], "approved")
    await h.runner.poll_approvals()
    await h.runner.cancel(run.id)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.CANCELLED
    assert h.site.state["posts"] == []


async def test_the_brief_lists_the_inputs_that_acted(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    brief = h.runner.describe(run)["rescue"]
    assert brief["acted"] == [{"path": "1", "type": "fill", "may_publish": True}], brief


async def test_a_proven_repair_that_adds_a_click_is_not_reused_without_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    ops = [{"op": "insert_steps", "path": "2", "steps": [{"type": "click", "locator": POST}]}]
    h.runner.rescue_hooks.proven_repair = lambda flow, version, path, code: {"id": "rp_1", "ops": ops}
    run = await stopped(h, fv)
    assert not (run.patch or {}).get("ops") and h.site.state["posts"] == []


async def test_a_second_rescue_in_one_run_that_adds_a_click_asks_a_person(tmp_path):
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
    assert out["status"] == "waiting_approval", out


async def test_the_pilot_cannot_add_a_click_without_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), mode="pilot", approvals=new_approvals())
    quiet_hook(h)
    fv = h.save(declared_flow())
    run, brief = await waiting(h, fv, TEXT)
    model = ScriptedRepairModel({"fix": "insert", "steps": [{"type": "click", "locator": POST}]})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    await h.runner.run_until_idle()
    assert out["outcome"] == "waiting_person", out
    assert h.site.state["posts"] == []


async def test_a_repair_that_adds_a_click_is_never_accepted_on_its_own(tmp_path):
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
    assert repairs.may_accept_alone(doc) is None


async def test_the_card_for_an_insert_shows_each_step_and_its_elements_text(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Escape"},
                                                     {"type": "click", "locator": POST}])
    card = approvals.items[out["approval_id"]]
    rescue = card["content"]["rescue"]
    assert [s["step"] for s in rescue["steps"]] == ["press Escape", 'click button "Post" within dialog "Create post"']
    # each step carries the text its element reads now (the fake site's buttons have a name and no text of
    # their own, so it reads None here; on a lane it is the button's text)
    assert all("element_text" in s for s in rescue["steps"]) and rescue["acted"][0]["path"] == "1"
    assert "becomes insert" not in card["summary"] and 'click button "Post"' in card["summary"]
    assert "Already done in this run: step 1 (fill)" in card["summary"]


async def test_the_card_for_a_dismiss_shows_what_stands_in_the_way_and_what_is_pressed(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=composer_site(), approvals=approvals)
    fv = h.save(declared_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="dismiss", locator=POST, when={"role": "dialog", "name": "Create post"})
    rescue = approvals.items[out["approval_id"]]["content"]["rescue"]
    assert rescue["when"] == 'dialog "Create post"' and rescue["press"].startswith('click button "Post"')
    assert "element_text" in rescue
