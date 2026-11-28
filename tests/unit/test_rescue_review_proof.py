"""Review (work package 7): fixes that change what proves a run (docs/design/rescue.md 2: "only readbacks say
verified"; 5.1: a step whose finding decides whether the run is proven is never relocated). Strict xfails."""

from __future__ import annotations

import pytest
from rescue_support import LANE, SITE, ctx_for, harness

from openajar.core.models import RunStatus
from openajar.runner.fakes import OWNER, El, FakeDriver, FakeSite
from openajar.runner.rescue import fixes
from openajar.runner.rescue.fixes import FixRefused
from openajar.runner.rescue.tools import run_rescue


def toggles_site() -> FakeSite:
    """/item: two toggle buttons, Save (renamed "Bookmark" when state['renamed']) and Mute, each aria-pressed."""
    site = FakeSite()
    site.refs = True
    site.state = {"saved": False, "muted": False, "renamed": False}

    def toggle(key: str):
        def go(s: FakeSite, el: El, d: FakeDriver) -> None:
            s.state[key] = not s.state[key]
        return go

    def item(s: FakeSite, d: FakeDriver) -> El:
        name = "Bookmark" if s.state["renamed"] else "Save"
        return El("document", "Item").add(El("main", "Item").add(
            El("button", name, attrs={"aria-pressed": str(s.state["saved"]).lower()}, on_click=toggle("saved")),
            El("button", "Mute", attrs={"aria-pressed": str(s.state["muted"]).lower()}, on_click=toggle("muted"))))

    site.route(f"{SITE}/item", item)
    return site


def save_flow():
    """The owner's flow: press Save (vouched as publishing nothing) and prove it by the button's own state."""
    return {
        "id": "biz-a.site.save", "lane": LANE, "effect": "draft", "domain": "site.example",
        "steps": [
            {"type": "navigate", "url": f"{SITE}/item"},
            {"type": "click", "locator": {"role": "button", "name": "Save", "within": {"role": "main"}},
             "publishes": False,
             "readback": {"condition": {"kind": "attribute", "name": "aria-pressed", "equals": "true"}}},
        ],
    }


@pytest.mark.xfail(strict=True, reason="R5: a click whose inline readback reads its own target can be relocated, "
                                       "and the readback then reads the new element: a wrong element verifies")
async def test_r5_a_step_whose_own_readback_proves_the_run_is_never_relocated(tmp_path):
    h = harness(tmp_path, site=toggles_site())
    fv = h.save(save_flow(), by=OWNER)
    h.site.state["renamed"] = True
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", wait_seconds=0,
                           locator={"role": "button", "name": "Mute", "within": {"role": "main"}})
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    # what the rule asks: the fix is refused (relocate is not offered for a step that proves the run)
    assert "refused" in out, (out, done.status, h.site.state)
    assert done.status != RunStatus.SUCCEEDED_VERIFIED or h.site.state["saved"]


def test_r5_the_brief_offers_relocate_on_that_step():
    """The brief's own list of fixes says the same thing the patch layer does (pure)."""
    from openajar.runner.flows import parse_definition
    from openajar.runner.rescue.brief import fixes_for

    step = parse_definition(save_flow()).steps[1]
    assert "relocate" in fixes_for(step, "1")  # holds today: pins what R5 is about


@pytest.mark.xfail(strict=True, reason="R6: a recorded act that failed (record_act keeps ok: false) still becomes an "
                                       "inserted step, and accept_fix journals it skipped as done by the rescuer")
def test_r6_a_recorded_act_that_failed_is_not_taken_as_done():
    events = [{"action": "click", "ok": False, "url": f"{SITE}/feed",
               "locator": {"role": "button", "name": "Continue", "within": {"role": "main", "name": "What's new"}}}]
    try:
        steps = fixes.recorded_steps(events)
    except FixRefused:
        return  # refused: what the rule asks
    assert steps == [], steps  # or left out


@pytest.mark.xfail(strict=True, reason="R12: the runner keeps one asyncio.Lock per rescued run for ever "
                                       "(RescueMixin._rescue_locks is never pruned)")
async def test_r12_a_finished_runs_rescue_lock_is_let_go(tmp_path):
    from rescue_support import read_flow

    h = harness(tmp_path)
    fv = h.save(read_flow(), by=OWNER)
    h.site.state["button"] = "Show more"
    run = await h.run(fv.id, {"topic": "autumn"})
    assert run.status == RunStatus.WAITING_RESCUE
    await run_rescue(ctx_for(h), id=run.id, kind="give_up", reason="no", wait_seconds=0)
    assert h.runner.get(run.id).terminal
    assert run.id not in h.runner._rescue_locks
