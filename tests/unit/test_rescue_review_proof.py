"""Review (work package 7): fixes that change what proves a run (docs/design/rescue.md 2: "only readbacks say
verified"; 5.1: a step whose finding decides whether the run is proven is never relocated). Strict xfails."""

from __future__ import annotations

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


async def test_r5_a_wrong_element_never_proves_a_step_whose_own_readback_reads_it(tmp_path):
    """Review R5's attack: the step's own readback reads the element it acts on (aria-pressed), so after a relocate
    onto Mute, Mute's state would prove the run. Until round 6 the relocate was refused, which also kept an agent's
    own recorded flow from being rescued for a renamed button (the real-agent matrix's f10). Now the relocate goes,
    and D7.2 stops the attack: a readback that reads its own target proves the run only when it names what the run
    entered, which "pressed" does not, so the run ends unverified and its repair is never proven or reused."""
    h = harness(tmp_path, site=toggles_site())
    fv = h.save(save_flow(), by=OWNER)
    h.site.state["renamed"] = True
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", wait_seconds=0,
                           locator={"role": "button", "name": "Mute", "within": {"role": "main"}})
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert "refused" not in out and done.status == RunStatus.SUCCEEDED_UNVERIFIED, (out, done.status)
    assert done.status != RunStatus.SUCCEEDED_VERIFIED or h.site.state["saved"]  # the harm R5 named, unchanged
    assert all(r["state"] != "proven" for r in h.runtime.require("repairs").list(flow=fv.id))


def test_r5_the_brief_offers_relocate_on_that_step_and_never_on_a_readback_step():
    """The brief's own list of fixes says what the patch layer does (pure): since round 6 a step whose own readback
    reads its target may be relocated (D7.2 decides what it proves), a readback step never."""
    from openajar.runner.flows import parse_definition
    from openajar.runner.rescue.brief import fixes_for

    flow = save_flow()
    flow["steps"].append({"type": "readback", "locator": {"role": "button", "name": "Save", "within": {"role": "main"}},
                          "condition": {"kind": "exists"}})
    steps = parse_definition(flow).steps
    assert "relocate" in fixes_for(steps[1], "1") and "relocate" not in fixes_for(steps[2], "2")


def test_r6_a_recorded_act_that_failed_is_not_taken_as_done():
    events = [{"action": "click", "ok": False, "url": f"{SITE}/feed",
               "locator": {"role": "button", "name": "Continue", "within": {"role": "main", "name": "What's new"}}}]
    try:
        steps = fixes.recorded_steps(events)
    except FixRefused:
        return  # refused: what the rule asks
    assert steps == [], steps  # or left out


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
