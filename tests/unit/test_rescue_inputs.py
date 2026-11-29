"""What the flow entered is still on the page when a run goes on after a wait (review R4; runner/inputs.py).
Offline, on the fake driver and rescue_support's composer."""

from __future__ import annotations

import json

from rescue_support import ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


async def _stopped_then_changed(h, flow, change, params=None):
    """The commit button is renamed, the run waits, a relocate is taken (nobody is asked: D6) and the run is due,
    `change(driver)` happens to the page before it takes the lane again, then the run goes on."""
    approvals = h.runtime.require("approvals")
    fv = owner_flow(h, flow)
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, params or TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    assert out["status"] == "queued" and not approvals.items, out
    change(h.driver)
    await h.runner.run_until_idle()
    return h.runner.get(run.id)


async def test_a_fill_the_page_lost_is_entered_again_and_the_commit_posts_the_flows_text(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    done = await _stopped_then_changed(h, post_flow(), lambda d: d.values.clear())  # a reload emptied it
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, done.error
    assert h.site.state["posts"] == ["hello"]
    fills = [op for op, _ in h.driver.log if op == "fill"]
    assert len(fills) == 2  # entered, then entered again after the wait


async def test_text_typed_into_a_field_that_changed_stops_the_run_and_posts_nothing(tmp_path):
    """A type adds to what the field holds, so entering it again is not safe: the run stops honestly."""
    h = harness(tmp_path, approvals=new_approvals())
    flow = post_flow()
    flow["steps"][1] = {**flow["steps"][1], "type": "type"}
    done = await _stopped_then_changed(h, flow, lambda d: d.values.update(text="the agent's own words"))
    assert done.status == RunStatus.FAILED and done.error["code"] == "inputs_changed", done.error
    assert h.site.state["posts"] == []


async def test_a_field_that_is_gone_stops_the_run(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())

    def gone(d):
        d.url = "https://site.example/feed"
        d._render()

    done = await _stopped_then_changed(h, post_flow(), gone)
    assert done.status == RunStatus.FAILED and done.error["code"] in ("inputs_changed", "element_not_found"), \
        done.error
    assert h.site.state["posts"] == []


async def test_a_hidden_value_is_compared_and_never_shown(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    flow = post_flow()
    flow["params"]["properties"]["text"] = {"type": "string"}  # hidden: not `show`
    flow["steps"][1] = {**flow["steps"][1], "type": "type"}
    secret = {"text": "a hidden draft 4711"}
    done = await _stopped_then_changed(h, flow, lambda d: d.values.update(text="other"), params=secret)
    assert done.error["code"] == "inputs_changed"
    shown = json.dumps(h.runner.describe(done, steps=True))
    assert "4711" not in shown


async def test_a_run_that_waited_for_an_approval_at_its_commit_enters_the_text_again(tmp_path):
    """Any wait, not only a rescue: a run parked on a person's yes before its commit, while the composer was
    emptied, enters the flow's text again before it posts."""
    from openajar.core.errors import ApprovalPending

    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    asked = []

    def gate(op, target, d):
        if op == "click" and getattr(target, "name", "") == "Post" and not asked:
            asked.append(1)
            d.values.clear()  # what the page holds while the run waits: the agent's act reloaded it
            raise ApprovalPending("a person says yes first", approval_id="ap_post")

    h.driver.hooks.append(gate)
    h.runtime.require("approvals").create("ap_post", content={})
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_APPROVAL, (run.status, run.error)
    h.runtime.require("approvals").set("ap_post", "approved")
    await h.runner.poll_approvals()
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, done.error
    assert h.site.state["posts"] == ["hello"]


async def test_a_password_field_is_compared_by_its_length_since_its_value_is_never_read(tmp_path):
    """Live (quotes.toscrape.com, sauce, the-internet, round 4): the driver never reads a password box's value, only
    its length, so the check read every typed password as changed and stopped each rescued login with
    inputs_changed. The length the box reports is compared instead."""
    from openajar.core.driver import ElementState
    from openajar.runner.fakes import FakeDriver

    class Masked(FakeDriver):
        async def read_state(self, loc):
            st = await super().read_state(loc)
            if st.found and loc.name == "Text":
                return ElementState(**{**st.model_dump(), "value": None,
                                       "attributes": {"value_length": str(len(st.value or ""))}})
            return st

    from rescue_support import rescue_site

    site = rescue_site()
    h = harness(tmp_path, site=site, approvals=new_approvals(), driver=Masked(site))
    flow = post_flow()
    flow["steps"][1] = {**flow["steps"][1], "type": "type"}
    done = await _stopped_then_changed(h, flow, lambda d: None)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, done.error
    assert h.site.state["posts"] == ["hello"]
    site2 = rescue_site()
    h2 = harness(tmp_path / "second", site=site2, approvals=new_approvals(), driver=Masked(site2))
    changed = await _stopped_then_changed(h2, flow, lambda d: d.values.update(text="other words"))
    assert changed.error["code"] == "inputs_changed" and h2.site.state["posts"] == []
