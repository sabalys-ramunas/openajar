"""Review (work package 7): the pilot's repair mode (docs/design/rescue.md 6). Fixed in round 3; since round 4
nobody is asked (D6), so each attack ends with the outcome the automatic checks give."""

from __future__ import annotations

from typing import Any

from rescue_support import harness, new_approvals, owner_flow, read_flow
from test_pilot_repair_stop import TOPIC, quiet_hook, rescuer, waiting
from test_rescue_review_publish import TEXT, composer_site
from testkit.pilot import ScriptedRepairModel

from openajar.core.models import RunStatus


async def test_r8_the_child_grants_are_revoked_when_the_release_raises(tmp_path: Any) -> None:
    h = harness(tmp_path, mode="pilot")
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, brief = await waiting(h, fv, TOPIC)
    pilot, tools = rescuer(h, ScriptedRepairModel({"fix": "give_up", "reason": "no"}))
    real = tools.call

    async def call(name: str, /, **arguments: Any) -> Any:
        if name == "browser_release":
            raise RuntimeError("the browser went away")
        return await real(name, **arguments)

    tools.call = call  # type: ignore[method-assign]
    try:
        await pilot(h.runner.get(run.id), brief)
    except RuntimeError:
        pass
    assert pilot.service.revoked == ["g_child"]


async def test_r1_the_pilot_cannot_post_again_after_the_commit_or_click_post_before_it(tmp_path: Any) -> None:
    """R1 through the pilot, on flows that declare their commit (round 3's narrowed D1 never rescues the review's
    flow, which declares none): after the commit acted the run is never handed to the pilot; before it, the
    pilot's inserted click on Post is never sent (A6: only the brief's close), and nothing posts again."""
    from test_rescue_review_publish import before_commit_flow, declared_flow

    h = harness(tmp_path, site=composer_site(), mode="pilot", approvals=new_approvals())
    quiet_hook(h)
    after = await h.run(h.save(declared_flow()).id, TEXT)
    assert after.status == RunStatus.PARTIAL and h.site.state["posts"] == ["hello"]  # past its commit: no rescue
    fv = h.save(before_commit_flow(id="biz-a.site.share2"))
    run, brief = await waiting(h, fv, TEXT)
    model = ScriptedRepairModel({"fix": "insert", "steps": [{"type": "click", "locator": {
        "role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}}]})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    await h.runner.run_until_idle()
    assert out["outcome"] == "gave_up" and not out["fixes"], out
    assert h.site.state["posts"] == ["hello"]  # still the one post of the first run


async def test_r9_a_pilot_runs_wait_survives_a_restart_with_its_rescuer(tmp_path: Any) -> None:
    from openajar.pilot.repair_port import register

    h = harness(tmp_path, mode="pilot")
    quiet_hook(h)  # the first process's pilot: it died with the process before it sent a fix
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, _ = await waiting(h, fv, TOPIC)
    h2 = harness(tmp_path, site=h.site, clock=h.clock, mode="pilot")
    called: list[str] = []
    assert register(h2.runner, lambda r, brief: called.append(r.id))
    h2.runner.recover()
    await h2.runner.run_until_idle()
    await h2.runner.poll_approvals()
    assert h2.runner.get(run.id).status == RunStatus.WAITING_RESCUE
    assert called == [run.id]
