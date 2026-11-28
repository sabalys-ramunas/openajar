"""The self-approval attack on a rescue: the grant family that sent a fix deciding its own card. Since D6 no fix
opens a card at all, so there is nothing for any family to decide; what the card guarded (the fix on the commit
step) is held by the element checks, and the agent's own live grant still bounds what the fix may make the run
do (its ceiling)."""

from __future__ import annotations

from rescue_support import TaintCtx, harness, owner_flow, post_flow
from test_policy_support import make_service

from openajar.core.models import Effect, Principal, RunStatus
from openajar.runner.rescue.tools import run_rescue


async def _stopped(h, policy):
    _, token = policy.issue(subject={"id": "claude-code"}, workspaces=["biz-a"], ceiling=Effect.COMMIT)
    principal, grant = policy.resolve(token)
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, {"text": "hello"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    ctx = TaintCtx(h.runtime, principal=principal)
    ctx.grant = grant  # the agent's own live grant, as a PolicyContext carries it
    return run, ctx, grant


async def test_the_family_that_sent_a_fix_has_no_card_to_approve_and_the_fix_posts_once(tmp_path):
    policy, _ = make_service(tmp_path / "policy")
    h = harness(tmp_path, services={"policy": policy, "approvals": policy.approvals})
    run, ctx, grant = await _stopped(h, policy)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    out = await run_rescue(ctx, id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    assert out["status"] == "queued" and out.get("approval_id") is None, out
    root = grant.path.strip("/").split("/")[0]
    assert policy.approvals.count_pending(root) == 0  # no card exists for the family, or anyone, to decide
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == ["hello"]
    policy.close()


async def test_a_fix_the_checks_refuse_opens_no_card_either(tmp_path):
    """What a family approving its own card would have let through (a relocate of the commit onto Delete) ends
    refused by a named check, with no card anywhere."""
    from test_rescue_review_publish import composer_site

    policy, _ = make_service(tmp_path / "policy")
    h = harness(tmp_path, site=composer_site(), services={"policy": policy, "approvals": policy.approvals})
    _, token = policy.issue(subject={"id": "claude-code"}, workspaces=["biz-a"], ceiling=Effect.COMMIT)
    principal, grant = policy.resolve(token)
    flow = post_flow()
    flow["steps"][2]["locator"]["name"] = "Send"
    fv = owner_flow(h, flow)
    run = await h.run(fv.id, {"text": "hello"})
    ctx = TaintCtx(h.runtime, principal=Principal(kind="agent", id="claude-code", grant_id=grant.id))
    out = await run_rescue(ctx, id=run.id, kind="relocate", wait_seconds=0,
                           locator={"role": "button", "name": "Delete account",
                                    "within": {"role": "dialog", "name": "Create post"}})
    assert "refused by the destructive check" in out["refused"], out
    assert policy.approvals.count_pending(grant.path.strip("/").split("/")[0]) == 0
    assert h.site.state["delete"] == 0 and h.site.state["posts"] == []
    policy.close()
