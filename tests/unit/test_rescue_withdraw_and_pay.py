"""A5 and A7 (docs/design/rescue.md 13): a proven repair is reused and saved as a new version with nobody asked,
and one that stops proving itself is withdrawn on its own: never reused again, its version rolled back when nothing
was saved since, and the owner told once (a notice, not a question). A flow that declares it pays is not rescued
unless the node's rescue_pay is on. Offline."""

from __future__ import annotations

import asyncio

from rescue_support import ctx_for, harness, new_approvals, owner_flow, post_flow, read_flow

from openajar.core.config import NodeConfig
from openajar.core.models import RunStatus
from openajar.runner.fakes import FakeNotifier
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


async def settle() -> None:
    for _ in range(4):
        await asyncio.sleep(0)


async def rescued_and_accepted(tmp_path):
    notifier = FakeNotifier()
    h = harness(tmp_path, approvals=new_approvals(),
                services={"config": NodeConfig(home=tmp_path / "home"), "notifier": notifier})
    fv = h.save(post_flow())  # an agent's flow: the repair saved on its own lowers nothing
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    (repair,) = h.runtime.require("repairs").list(flow=fv.id)
    return h, notifier, fv, repair


async def test_a_proven_repair_of_the_commit_is_saved_as_the_rescuers_version_on_its_own(tmp_path):
    h, notifier, fv, repair = await rescued_and_accepted(tmp_path)
    assert repair["state"] == "accepted" and repair["decided"]["person"] is False
    head = h.flows.get(fv.id)
    assert head.version == repair["patched"] and head.saved_by["id"] == "openajar-repairs"  # an agent's version
    assert not head.owner_saved and not notifier.sent


async def test_a_repair_that_stops_proving_itself_is_withdrawn_rolled_back_and_told_once(tmp_path):
    h, notifier, fv, repair = await rescued_and_accepted(tmp_path)
    from rescue_support import SITE

    from openajar.runner.fakes import El

    def broken(s, d):  # Publish is still there, but pressing it no longer posts: the repair's proof fails
        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", "Publish")))

    h.site.route(f"{SITE}/compose", broken)
    h.site.state["posts"] = []
    first = await h.run(fv.id, TEXT, version=fv.version)  # a run of the version the repair was made for
    assert first.rescue["history"][0]["fix"]["kind"] == "reuse"  # applied with no wait, as a proven repair is
    assert first.status == RunStatus.PARTIAL and first.error["code"] == "readback_failed", first.error
    await settle()
    second = await h.run(fv.id, TEXT, version=fv.version)  # withdrawn: the next run is not handed it again
    assert second.status == RunStatus.WAITING_RESCUE and not second.patch, (second.status, second.patch)
    await run_rescue(ctx_for(h), id=second.id, kind="give_up", reason="nothing fits", wait_seconds=0)
    await h.runner.run_until_idle()
    await settle()
    doc = h.runtime.require("repairs").get(repair["id"])
    assert doc["state"] == "failed" and doc["decided"]["state"] == "withdrawn", doc
    assert doc["decided"]["rolled_back_to"] == fv.version and h.flows.get(fv.id).version == fv.version
    assert h.runtime.require("repairs").reuse_for(fv.id, fv.version, "2", "element_not_found") is None
    sent = [m for m in notifier.sent if m["data"].get("kind") == "repair_withdrawn"]
    assert len(sent) == 1 and "withdrew it" in sent[0]["body"] and "?" not in sent[0]["title"]
    assert h.site.state["posts"] == []


async def test_a_withdrawn_repair_is_not_rolled_back_over_a_newer_save(tmp_path):
    h, _, fv, repair = await rescued_and_accepted(tmp_path)
    newer = post_flow(title="a newer version someone saved")
    h.save(newer)
    svc = h.runtime.require("repairs")
    out = svc.withdraw(repair["id"], "a test", run="run_x")
    assert out["state"] == "failed" and svc.get(repair["id"])["decided"]["rolled_back_to"] is None
    assert h.flows.get(fv.id).definition.title == "a newer version someone saved"


async def test_a_run_that_reused_a_repair_and_failed_elsewhere_keeps_it(tmp_path):
    """Withdrawn only for what the repair changed: a run that reused it and then failed at another step (the site
    went away later) leaves it as it was."""
    from openajar.runner.records import Run

    h, _, fv, repair = await rescued_and_accepted(tmp_path)
    svc = h.runtime.require("repairs")
    run = Run(id="run_y", flow_id=fv.id, flow_version=fv.version, params=TEXT, lane="biz-a/site",
              error={"code": "timeout", "step": "0"},
              rescue={"history": [{"n": 1, "path": "2", "fix": {"kind": "reuse", "repair": repair["id"]}}]})
    svc.on_rescued(run, {"flow": fv.id, "base": fv.version, "ops": repair["ops"]}, RunStatus.FAILED,
                   {"step": {"path": "2"}, "error": {"code": "element_not_found"}}, [], by={"kind": "reuse",
                                                                                          "reused": [repair["id"]]})
    assert svc.get(repair["id"])["state"] == "accepted"


# ---------------------------------------------------------------- A7: money


def pay_flow():
    return read_flow(effect="pay", id="biz-a.site.pay")


async def test_a_flow_that_declares_it_pays_is_not_rescued_by_default(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, pay_flow())
    h.site.state["button"] = "Show more"
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.FAILED and not (run.rescue or {}).get("count"), (run.status, run.rescue)
    assert run.error["code"] == "element_not_found"  # as before rescue existed


async def test_with_rescue_pay_on_it_is_rescued_like_any_flow(tmp_path):
    h = harness(tmp_path, approvals=new_approvals(), rescue_pay=True)
    fv = owner_flow(h, pay_flow())
    h.site.state["button"] = "Show more"
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Show more" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED


async def test_a_click_that_raises_a_flow_to_commit_is_not_a_payment(tmp_path):
    """A7 reads the declared effect: a draft flow raised to commit by a dismiss is rescued as usual."""
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, read_flow())
    h.site.state["popup"] = True
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.WAITING_RESCUE
