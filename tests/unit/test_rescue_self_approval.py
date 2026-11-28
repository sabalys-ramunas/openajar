"""A fix's card is never decided by the grant family that sent the fix (the approvals service's self-approval
rule, as it applies to run_rescue cards; the review's list of what it did not get to)."""

from __future__ import annotations

import pytest
from rescue_support import TaintCtx, harness, owner_flow, post_flow
from test_policy_support import make_service

from openajar.core.errors import PolicyDenied
from openajar.core.models import Effect, Principal, RunStatus
from openajar.runner.rescue.tools import run_rescue


async def test_the_family_that_sent_a_fix_cannot_approve_it_and_the_owner_can(tmp_path):
    policy, _ = make_service(tmp_path / "policy")
    h = harness(tmp_path, services={"policy": policy, "approvals": policy.approvals})
    _, token = policy.issue(subject={"id": "claude-code"}, workspaces=["biz-a"], ceiling=Effect.COMMIT)
    principal, grant = policy.resolve(token)
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, {"text": "hello"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    ctx = TaintCtx(h.runtime, principal=principal)
    ctx.grant = grant  # the agent's own live grant, as a PolicyContext carries it
    out = await run_rescue(ctx, id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    assert out["status"] == "waiting_approval", out
    card = policy.approvals.get(out["approval_id"])
    root = grant.path.strip("/").split("/")[0]
    assert card.grant_path == grant.path
    with pytest.raises(PolicyDenied, match="self_approval"):
        policy.approvals.decide(out["approval_id"], "approve", by="claude-code", refuse_family=root)
    assert policy.approvals.get(out["approval_id"]).state == "pending"
    policy.approvals.decide(out["approval_id"], "approve", by="owner")  # the owner, in person
    await h.runner.poll_approvals()
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == ["hello"]
    policy.close()


def test_a_grant_the_policy_cannot_place_is_its_own_family_on_the_card():
    """A fix sent under a grant the policy does not know still carries a family on its card, never none."""
    from types import SimpleNamespace

    from openajar.runner.rescue import tools

    seen = {}

    class Approvals:
        def count_pending(self, family):
            return 0

        def ask_for_action(self, binding, requester, reason, *, grant_id, grant_path):
            seen["path"] = grant_path
            return SimpleNamespace(id="ap_1")

    runner = SimpleNamespace(_service=lambda name: Approvals(), check_pending=lambda a, g: None,
                             _grant_path=lambda gid: None)
    ctx = SimpleNamespace(principal=Principal(kind="agent", id="a", grant_id="gr_gone"), grant=None)
    run = SimpleNamespace(target="biz-a/site")
    import asyncio

    asyncio.run(tools._ask_person(ctx, runner, run, "s", {}, [], "why"))
    assert seen["path"] == "/gr_gone/"