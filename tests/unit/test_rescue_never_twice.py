"""A1, never twice (docs/design/rescue.md 2 and 13), with nobody asked: a commit step acts at most once per run on
every path a rescue opens, and each test counts the posts. Offline, on rescue_support's composer (`posts` holds
what each press of the commit sent)."""

from __future__ import annotations

import asyncio

import pytest
from rescue_support import LANE, SITE, ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.errors import InvalidRequest
from openajar.core.models import RunStatus
from openajar.runner.fakes import Harness, SimulatedCrash
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}
PUBLISH = {"role": "button", "name": "Publish", "within": {"role": "dialog", "name": "Create post"}}


async def stopped(h, fv, params=None):
    run = await h.run(fv.id, params or TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    return run, h.runner.describe(run)["rescue"]


async def fix(h, run_id, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


def publish_ref(brief):
    return next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])


async def test_a_rescue_of_the_commit_posts_once(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    await fix(h, run.id, kind="relocate", ref=publish_ref(brief))
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == ["hello"]
    with pytest.raises(InvalidRequest, match="not waiting"):  # a second fix after it went on finds nothing to fix
        await fix(h, run.id, kind="relocate", ref=publish_ref(brief))
    assert h.site.state["posts"] == ["hello"]


async def test_a_second_rescue_in_the_run_posts_once(tmp_path):
    """Two stops in one run: a wait before the commit, then the renamed commit itself."""
    h = harness(tmp_path, approvals=new_approvals())
    flow = post_flow()
    flow["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    fv = owner_flow(h, flow)
    h.site.state["commit"] = "Publish"
    run, _ = await stopped(h, fv)
    await fix(h, run.id, kind="remove")
    again = h.runner.get(run.id)
    assert again.status == RunStatus.WAITING_RESCUE and again.rescue["path"] == "3"
    await fix(h, run.id, kind="relocate", ref=publish_ref(h.runner.describe(again)["rescue"]))
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == ["hello"]


async def test_a_reused_repair_posts_once_per_run(tmp_path):
    from openajar.core.config import NodeConfig

    h = harness(tmp_path, approvals=new_approvals(), services={"config": NodeConfig(home=tmp_path / "home",
                                                                                     rescue_accept="never")})
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    await fix(h, run.id, kind="relocate", ref=publish_ref(brief))
    for _ in range(3):
        await asyncio.sleep(0)
    for _ in range(2):
        h.site.state["posts"] = []  # the flow's readback counts the posts on /posts: each run starts on none
        again = await h.run(fv.id, TEXT, version=fv.version)
        assert again.status == RunStatus.SUCCEEDED_VERIFIED and again.rescue["history"][0]["fix"]["kind"] == "reuse"
        assert h.site.state["posts"] == ["hello"]  # one post per run, never two


async def test_a_wrong_candidate_then_the_next_one_posts_once_in_all(tmp_path):
    """The first run's fix picks a button that is not the commit (it posts nothing, and the readback fails): its
    repair is kept failed. The next run's brief ranks that candidate last, the rescuer takes the next one, and
    exactly one post happens across both runs."""
    from openajar.runner.fakes import El

    h = harness(tmp_path, approvals=new_approvals())
    site = h.site
    compose = site.routes[f"{SITE}/compose"]

    def with_preview(s, d):
        doc = compose(s, d)
        doc.children[0].add(El("button", "Preview"))  # inside the composer, publishes nothing
        return doc

    site.route(f"{SITE}/compose", with_preview)
    fv = owner_flow(h, post_flow())
    site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    preview = next(c["ref"] for c in brief["candidates"] if "Preview" in c["text"])
    await fix(h, run.id, kind="relocate", ref=preview, keep_old=False)
    first = h.runner.get(run.id)
    assert first.status != RunStatus.SUCCEEDED_VERIFIED and site.state["posts"] == []
    for _ in range(3):
        await asyncio.sleep(0)
    (failed,) = h.runtime.require("repairs").list(flow=fv.id)
    assert failed["state"] == "failed"
    second, brief = await stopped(h, fv)
    assert "tried before" in brief["candidates"][-1]["why"] and "Preview" in brief["candidates"][-1]["text"]
    await fix(h, second.id, kind="relocate", ref=publish_ref(brief))
    assert h.runner.get(second.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert site.state["posts"] == ["hello"]


async def test_a_restart_while_the_commit_acts_never_presses_it_again(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)

    def crash(op, target, d):  # the node dies right after the press took effect
        if op == "click" and getattr(target, "name", "") == "Publish":
            raise SimulatedCrash("node died after the commit's press")

    h.driver.after_hooks.append(crash)
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=publish_ref(brief), wait_seconds=0)
    started = await h.runner.dispatch_once()
    await asyncio.gather(*started, return_exceptions=True)
    assert h.site.state["posts"] == ["hello"]
    h2 = Harness(tmp_path, site=h.site, clock=h.clock, rescue_default="caller")
    assert h2.runner.recover() == {"requeued": 0, "needs_decision": 1}  # in flight: a person decides, as always
    await h2.runner.run_until_idle()
    assert h.site.state["posts"] == ["hello"] and h2.runner.get(run.id).status == RunStatus.PARTIAL


async def test_a_cancel_racing_a_fix_posts_nothing(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=publish_ref(brief), wait_seconds=0)
    await h.runner.cancel(run.id)  # the cancel lands before the run takes the lane again
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.CANCELLED and h.site.state["posts"] == []
    other, brief = await stopped(h, fv)
    await h.runner.cancel(other.id)  # the cancel lands first: the fix finds the run gone
    with pytest.raises(InvalidRequest, match="not waiting"):
        await fix(h, other.id, kind="relocate", ref=publish_ref(brief))
    assert h.site.state["posts"] == []


async def test_a_fix_after_the_rescuer_acted_replays_and_posts_the_flows_text_once(tmp_path):
    """A2 and A1: the rescuer acted on the lane during the stop (its act is recorded), so the run goes back to its
    navigate and does the fill and everything after it itself: the commit posts the flow's text, once."""
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    h.driver.values["text"] = "the rescuer's own words"  # what its act left in the composer
    h.flows.recorder.observe(LANE, {"action": "fill", "locator": {"role": "textbox", "name": "Text"}})
    await fix(h, run.id, kind="relocate", ref=publish_ref(brief))
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, done.error
    assert h.site.state["posts"] == ["hello"]
    journal = {s.path: s for s in h.store.steps(run.id)}
    assert journal["0"].attempts == 2 and journal["1"].attempts == 2  # navigate and fill, done again by the flow


async def test_an_added_click_that_posted_is_never_the_commit_again(tmp_path):
    """An insert presses Post before the renamed Share commit (Post is no step of this flow, so the insert is
    taken): it posts once, and the composer stays open. The commit then still finds nothing, and its relocate onto
    that same Post is refused by the once check: the run ends partial, posted once."""
    from test_rescue_review_publish import composer_site

    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    flow = post_flow()
    flow["steps"][2] = {**flow["steps"][2], "locator": {**flow["steps"][2]["locator"], "name": "Share"},
                        "readback": {"locator": {"role": "status", "name": "Shared"}, "condition": {"kind": "exists"}}}
    flow["steps"] = flow["steps"][:3]
    fv = owner_flow(h, flow)
    run, brief = await stopped(h, fv)
    post = next(c["ref"] for c in brief["candidates"] if c["text"].startswith('button "Post"'))
    await fix(h, run.id, kind="insert", steps=[{"type": "click", "ref": post}])
    assert h.site.state["posts"] == ["hello"]
    assert h.runner.get(run.id).status == RunStatus.WAITING_RESCUE
    there = {"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}
    out = await fix(h, run.id, kind="relocate", locator=there)
    assert "refused by the once check" in out["refused"], out
    for _ in range(2):
        await fix(h, run.id, kind="relocate", locator=there)
    assert h.runner.get(run.id).status == RunStatus.PARTIAL and h.site.state["posts"] == ["hello"]


async def test_a_dismiss_presses_inside_the_run_journaled_and_counted(tmp_path):
    from rescue_support import read_flow

    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, read_flow(effect="commit"))
    h.site.state["popup"] = True
    run, brief = await stopped(h, fv, {"topic": "a"})
    assert h.site.state["popup"]  # nothing pressed at the stop or at the fix
    await run_rescue(ctx_for(h), id=run.id, kind="dismiss", ref=brief["blocking"]["close"]["ref"], wait_seconds=0)
    assert h.site.state["popup"]
    await h.runner.run_until_idle()
    journal = {s.path: s for s in h.store.steps(run.id)}
    assert journal["1.int0.0"].status == "done" and journal["1.int0.0"].result["acted"] is True
    assert len([op for op, what in h.driver.log if op == "click" and "Reject all" in what]) == 1


async def test_on_a_flow_that_declares_no_commit_typed_text_does_not_block_a_rescue_and_a_click_does(tmp_path):
    """D1 as round 4 reads it: an agent's login or search flow (no `writes: true`) types its text, then its
    renamed submit button fails: the text posted nothing, so the run waits for a fix and the rescue posts once. A
    click that acted (the review's unmarked Post) still blocks: it may have posted."""
    h = harness(tmp_path, approvals=new_approvals())
    flow = post_flow()
    flow["steps"][1] = {"type": "type", "locator": {"role": "textbox", "name": "Text"}, "param": "text"}
    flow["steps"][2] = {k: v for k, v in flow["steps"][2].items() if k != "writes"}
    fv = h.save(flow)  # an agent's: the type may publish, and no commit is declared
    h.site.state["commit"] = "Publish"
    run, brief = await stopped(h, fv)
    await fix(h, run.id, kind="relocate", ref=publish_ref(brief))
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED and h.site.state["posts"] == ["hello"]
    newline = await h.run(fv.id, {"text": "hello\nworld"})  # a newline presses Enter: it may have submitted
    assert newline.status == RunStatus.PARTIAL and not (newline.rescue or {}).get("count")
