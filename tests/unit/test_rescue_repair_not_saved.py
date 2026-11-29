"""A proven repair whose save the node's accept is refused: nothing is saved (right), and the owner hears of it, once
per reason, as a withdrawn repair is told (field report 2026-11-29: the refusal was one info line in the log, the
repair stayed open, and every later run of the old version needed a rescue again, with nobody told). Offline, on
the fake browser of the rescue tests."""

from __future__ import annotations

import asyncio

from rescue_support import ctx_for, harness, new_approvals, post_flow

from openajar.core.config import NodeConfig
from openajar.core.errors import InvalidRequest
from openajar.core.models import RunStatus
from openajar.runner.fakes import FakeNotifier
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}
WHY = "a click's readback looks for the typed text on the button it clicks (flowdoc.check_own_target_readbacks)"


async def settle() -> None:
    for _ in range(4):
        await asyncio.sleep(0)


def refusing(h, monkeypatch, why: list[str]):
    """The flow service refuses the node's own saves (a repair's accept) with why[0]; anyone else's go through."""
    flows = h.runtime.require("repairs").flows
    real = flows.save

    def save(defn, *, by, **kw):
        if (by or {}).get("id") == "openajar-repairs":
            raise InvalidRequest(why[0])
        return real(defn, by=by, **kw)

    monkeypatch.setattr(flows, "save", save)


async def rescued(h):
    fv = h.save(post_flow())
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    return fv


async def test_a_repair_whose_save_is_refused_tells_the_owner_the_flow_why_and_what_to_do(tmp_path, monkeypatch):
    notifier = FakeNotifier()
    h = harness(tmp_path, approvals=new_approvals(),
                services={"config": NodeConfig(home=tmp_path / "home"), "notifier": notifier})
    why = [WHY]
    refusing(h, monkeypatch, why)
    fv = await rescued(h)
    (repair,) = h.runtime.require("repairs").list(flow=fv.id)
    assert repair["state"] == "proven" and h.flows.get(fv.id).version == fv.version  # nothing was saved
    assert repair["not_saved"]["reason"] == WHY
    (notice,) = [m for m in notifier.sent if m["data"].get("kind") == "repair_not_saved"]
    assert notice["title"] == "A repair could not be saved" and notice["level"] == "warning"
    assert notice["data"] == {"kind": "repair_not_saved", "repair_id": repair["id"], "flow": fv.id}
    body = notice["body"]
    assert f"Repair {repair['id']} of {fv.id}" in body and WHY in body, body
    assert f"every run of version {fv.version} stops at that step for a rescue again" in body
    assert f"openajar flows repair reject {repair['id']}" in body and "flow_save" in body
    assert "—" not in body

    # the next rescue of the old version proves it again and the save is refused again for the same reason: no news
    svc = h.runtime.require("repairs")
    svc._auto_accept(svc.get(repair["id"]))
    await settle()
    assert len([m for m in notifier.sent if m["data"].get("kind") == "repair_not_saved"]) == 1

    # another reason is news
    why[0] = "the flow's lane was removed"
    h.runtime.require("repairs")._auto_accept(h.runtime.require("repairs").get(repair["id"]))
    await settle()
    sent = [m for m in notifier.sent if m["data"].get("kind") == "repair_not_saved"]
    assert len(sent) == 2 and "the flow's lane was removed" in sent[-1]["body"]


async def test_a_repair_the_node_saves_tells_nobody(tmp_path):
    notifier = FakeNotifier()
    h = harness(tmp_path, approvals=new_approvals(),
                services={"config": NodeConfig(home=tmp_path / "home"), "notifier": notifier})
    fv = await rescued(h)
    (repair,) = h.runtime.require("repairs").list(flow=fv.id)
    assert repair["state"] == "accepted" and "not_saved" not in repair and not notifier.sent
