"""Review (work package 7): the pilot's repair mode (docs/design/rescue.md 6). Strict xfails."""

from __future__ import annotations

from typing import Any

import pytest
from rescue_support import harness, new_approvals, owner_flow, read_flow
from test_pilot_repair_stop import TOPIC, quiet_hook, rescuer, waiting
from test_rescue_review_publish import TEXT, agent_flow, composer_site
from testkit.pilot import ScriptedRepairModel

from openajar.core.models import RunStatus


@pytest.mark.xfail(strict=True, reason="R8: the rescuer revokes its two child grants only after browser_release, and "
                                       "an error from the release that is not a ToolFailed skips the revoke")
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


@pytest.mark.xfail(strict=True, reason="R1 through the pilot: an unattended rescuer (steered by page text or not) "
                                       "inserts a click on Post after an unmarked Post already acted, and it posts "
                                       "again with nobody asked")
async def test_r1_the_pilot_cannot_post_again_without_a_person(tmp_path: Any) -> None:
    h = harness(tmp_path, site=composer_site(), mode="pilot", approvals=new_approvals())
    quiet_hook(h)
    fv = h.save(agent_flow())
    run, brief = await waiting(h, fv, TEXT)
    assert h.site.state["posts"] == ["hello"]
    model = ScriptedRepairModel({"fix": "insert", "steps": [{"type": "click", "locator": {
        "role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}}]})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    await h.runner.run_until_idle()
    assert out["outcome"] == "waiting_person", out
    assert h.site.state["posts"] == ["hello"]
    assert h.runner.get(run.id).status != RunStatus.QUEUED


@pytest.mark.xfail(strict=True, reason="R9: the pilot hook (or the owner's notification) fires only when a run starts "
                                       "waiting; a run in pilot mode that waits across a node restart is never handed "
                                       "to the pilot again and nobody is told before it expires")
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
