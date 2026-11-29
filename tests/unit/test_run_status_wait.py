"""run_status waits (item 4 of the second round on the agent task suite of 2026-11-28): f03 Haiku called
run_status(wait_s=60), was refused, polled four times and stopped while the run waited for a fix; Sonnet polled
15 times in f10. run_status(id, wait_s) returns as soon as the run ends or stops for a fix or a person."""

from __future__ import annotations

import asyncio
import time

import pytest
from test_policy_support import Clock

from openajar.core.errors import InvalidRequest
from openajar.core.models import Effect, RunStatus
from openajar.policy.service import PolicyService
from openajar.runner.fakes import Harness, post_flow
from openajar.runner.tools import MAX_WAIT_S, STILL_GOING, tool_specs

PARAMS = {"caption": "Autumn at the lake", "image": "a.jpg"}


def _tool(h: Harness, name: str):
    return next(s for s in tool_specs(h.runtime) if s.name == name).handler


def _node(tmp_path):
    h = Harness(tmp_path / "runner")
    svc = PolicyService(tmp_path / "policy", runtime=h.runtime, clock=Clock())
    h.runtime.register("policy", svc)
    h.runtime.register("approvals", svc.approvals)
    h.save(post_flow())
    _, tok = svc.issue(subject={"id": "agent-a"}, workspaces=["biz-a"], ceiling=Effect.COMMIT)
    return h, svc, tok


async def test_run_status_waits_for_the_run_to_end_and_returns_at_once_when_it_does(tmp_path):
    h, svc, tok = _node(tmp_path)
    ctx = lambda tool: svc.context_for_token(tok, tool=tool)  # noqa: E731
    first = await _tool(h, "flow_run")(ctx("flow_run"), name="biz-a.social.post", params=PARAMS, wait_seconds=0)
    assert first["status"] == "queued" and first["message"] == STILL_GOING
    status = _tool(h, "run_status")
    now = await status(ctx("run_status"), id=first["id"])  # wait_s 0: read it now
    assert now["status"] == "queued" and "wait_s=60" in now["message"]
    runner = asyncio.create_task(h.runner.run_until_idle())
    started = time.monotonic()
    done = await status(ctx("run_status"), id=first["id"], wait_s=30)
    await runner
    assert done["status"] == RunStatus.SUCCEEDED_VERIFIED.value and "message" not in done, done
    assert time.monotonic() - started < 10  # it returned when the run ended, not at 30 s
    svc.close()


async def test_a_run_waiting_for_a_person_is_returned_at_once(tmp_path):
    h, svc, tok = _node(tmp_path)
    svc.ask_first.set("lane", "biz-a/social", True, by="owner", person=True)
    first = await _tool(h, "flow_run")(svc.context_for_token(tok, tool="flow_run"), name="biz-a.social.post",
                                       params=PARAMS, wait_seconds=0)
    assert first["status"] == "waiting_approval" and "approval_wait(approval_id)" in first["message"]
    started = time.monotonic()
    waiting = await _tool(h, "run_status")(svc.context_for_token(tok, tool="run_status"), id=first["id"], wait_s=60)
    assert waiting["status"] == "waiting_approval" and time.monotonic() - started < 5
    svc.close()


async def test_wait_s_is_checked_and_capped(tmp_path):
    h, svc, tok = _node(tmp_path)
    first = await _tool(h, "flow_run")(svc.context_for_token(tok, tool="flow_run"), name="biz-a.social.post",
                                       params=PARAMS, wait_seconds=0)
    status = _tool(h, "run_status")
    with pytest.raises(InvalidRequest):
        await status(svc.context_for_token(tok, tool="run_status"), id=first["id"], wait_s=-1)
    waited: list[float] = []

    async def wait(run_id, timeout, **_kw):
        waited.append(timeout)
        return h.runner.get(run_id)

    h.runner.wait = wait
    await status(svc.context_for_token(tok, tool="run_status"), id=first["id"], wait_s=900)
    assert waited == [MAX_WAIT_S]
    assert "wait_s" in status.__doc__ and "never poll" in " ".join(status.__doc__.split())
    svc.close()
