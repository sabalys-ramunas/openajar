"""Second adversarial review of round 4 (6bdfe15), A4 and A5: automatic reuse and acceptance. Each test is a finding
(S...) as the harm it shows, xfail(strict=True) so a fix flips it. Offline."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals
from test_rescue_withdraw_and_pay import rescued_and_accepted, settle

from openajar.core.models import RunStatus
from openajar.runner.fakes import El
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


@pytest.mark.xfail(strict=True, reason="S5: once the node accepted a repair (the default), runs use the new version "
                                       "and are no reuse, so a repair that stops proving itself on them is never "
                                       "withdrawn and its version never rolled back")
async def test_s5_an_accepted_repair_that_stops_proving_itself_on_the_head_is_withdrawn(tmp_path):
    h, _notifier, fv, repair = await rescued_and_accepted(tmp_path)
    assert h.flows.get(fv.id).version == repair["patched"]

    def broken(s, d):  # Publish is still there, but pressing it posts nothing: the repair's proof fails
        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", "Publish")))

    h.site.route(f"{SITE}/compose", broken)
    h.site.state["posts"] = []
    for _ in range(2):  # the flow as every caller runs it: its head, the version the node saved
        run = await h.run(fv.id, TEXT)
        assert run.status == RunStatus.PARTIAL and run.error["code"] == "readback_failed", (run.status, run.error)
        await settle()
    doc = h.runtime.require("repairs").get(repair["id"])
    assert doc["state"] == "failed", doc["state"]
    assert h.flows.get(fv.id).version == fv.version


def archive_site(h):
    """The composer's Share is gone. Beside where it was: Archive (no destructive word: it hides the draft and its
    thread from everyone), and the page already says "Shared" from an earlier post, so the flow's readback (a
    status "Shared" exists) holds whatever is pressed."""
    def compose(s, d):
        def archive(s, el, d):
            s.state["archived"] = s.state.get("archived", 0) + 1

        def publish(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))

        return El("document", "Compose").add(
            El("dialog", "Create post").add(El("textbox", "Text", key="text"),
                                            El("button", "Archive", on_click=archive),
                                            El("button", "Publish", on_click=publish)),
            El("status", "Shared"))

    h.site.route(f"{SITE}/compose", compose)


def share_flow():
    return {
        "id": "biz-a.site.share", "lane": "biz-a/site", "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text"},
            {"type": "click", "locator": {"role": "button", "name": "Share",
                                          "within": {"role": "dialog", "name": "Create post"}}, "writes": True,
             "readback": {"locator": {"role": "status", "name": "Shared"}, "condition": {"kind": "exists"}}},
        ],
    }


@pytest.mark.xfail(strict=True, reason="S6: a readback that already held before the fixed step acted proves the fix, "
                                       "so a wrong element (Archive) is proven, saved as the flow's version on its "
                                       "own and pressed on every later run")
async def test_s6_a_proof_that_held_before_the_fixed_step_acted_proves_nothing(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    archive_site(h)
    h.site.state["posts"] = []
    fv = h.save(share_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    archive = next(c["ref"] for c in brief["candidates"] if "Archive" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=archive, keep_old=False, wait_seconds=0)
    assert "refused" not in out, out  # Archive passes every element check (same role, same anchor, no word)
    await h.runner.run_until_idle()
    await settle()
    later = await h.run(fv.id, TEXT)  # the next run, nobody asked
    assert h.site.state.get("archived", 0) <= 1 and later.status != RunStatus.SUCCEEDED_VERIFIED, (
        h.site.state.get("archived"), later.status, h.flows.get(fv.id).version != fv.version)


@pytest.mark.xfail(strict=True, reason="S17: a withdrawn repair whose version is not rolled back (something was saved "
                                       "on top of it) stays in the flow's head, yet the owner's one notice says no "
                                       "run uses it again")
async def test_s17_the_withdraw_notice_never_says_no_run_uses_a_repair_the_head_still_holds(tmp_path):
    h, notifier, fv, repair = await rescued_and_accepted(tmp_path)
    head = h.flows.get(fv.id)
    on_top = head.definition.canonical()
    on_top["title"] = "a newer version an agent saved on top of the repair"
    h.save(on_top)
    h.runtime.require("repairs").withdraw(repair["id"], "a run that reused it failed its readback", run="run_x")
    still = h.flows.get(fv.id).definition.canonical()
    holds = any(s.get("alternates") for s in still["steps"])  # the repair's relocate, an alternate of the commit
    await settle()
    (notice,) = [m for m in notifier.sent if m["data"].get("kind") == "repair_withdrawn"]
    assert not (holds and "no run uses it again" in notice["body"]), notice["body"]
