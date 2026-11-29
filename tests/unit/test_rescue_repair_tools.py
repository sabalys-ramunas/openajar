"""The repair tools (flow_repairs, flow_repair_get, flow_repair_accept, flow_repair_reject, flow_stats):
grants as flow_get and flow_save have them, accept through flow_save itself, and the panel routes."""

from __future__ import annotations

from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from openajar.core.config import NodeConfig
from openajar.core.errors import ApprovalPending, InvalidRequest, NotFound
from openajar.core.models import Effect, Principal, RunStatus
from openajar.policy.grants import fake_grant
from openajar.runner.fakes import FakeApprovals, FakeCtx, FakePolicy, Harness
from openajar.runner.flowfiles import load_flow
from openajar.runner.records import Run
from openajar.runner.rescue import api as repair_api
from openajar.runner.rescue.patch import apply
from openajar.runner.rescue.provenance import mark
from openajar.runner.tools import tool_specs

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "flows" / "acme" / "acme.linkedin.post.yaml"
OWNER = Principal(kind="human", id="owner", owner="owner")
DIALOG = {"role": "dialog", "name": "Create post modal"}
ALT_7 = {"op": "add_alternate", "path": "7", "locator": {"role": "button", "name": "Publish", "within": DIALOG}}
BRIEF = {"step": {"path": "7", "type": "click"}, "error": {"code": "element_not_found"}}
PAGE = {"url": "https://www.linkedin.example/company/104857/admin/page-posts/published/",
        "outline": '- dialog "Create post modal"\n  - button "Publish"\n'}


def setup(tmp_path: Path, **services):
    h = Harness(tmp_path, services={"config": NodeConfig(home=tmp_path, rescue_accept="never"), **services})
    fv = h.flows.save(load_flow(EXAMPLE).definition, by=OWNER)[0]
    run = Run(id="run_1", flow_id=fv.id, flow_version=fv.version, params={"text": "Rye"}, lane="acme/linkedin",
              proof={"own": True})  # its readback did not hold before the fix's step acted (D7.2)
    rp = h.runtime.require("repairs").on_rescued(run, {"flow": fv.id, "base": fv.version, "ops": [ALT_7]},
                                                 RunStatus.SUCCEEDED_VERIFIED, BRIEF, [PAGE])
    return h, fv, rp


def tool(h, name):
    return next(s for s in tool_specs(h.runtime) if s.name == name)


def outsider(h) -> FakeCtx:
    ctx = FakeCtx(h.runtime, principal=Principal(kind="agent", id="other-agent"))
    ctx.grant = fake_grant("other-agent", workspaces=["biz-b"])
    return ctx


def test_the_tools_are_declared_with_flow_get_and_flow_saves_effects(tmp_path):
    h, _, _ = setup(tmp_path)
    effects = {name: tool(h, name).effect for name in ("flow_repairs", "flow_repair_get", "flow_repair_accept",
                                                        "flow_repair_reject", "flow_stats")}
    assert effects == {"flow_repairs": Effect.READ, "flow_repair_get": Effect.READ, "flow_repair_accept": Effect.DRAFT,
                       "flow_repair_reject": Effect.DRAFT, "flow_stats": Effect.READ}
    assert all(tool(h, n).hidden_without == "repairs" for n in effects)


async def test_list_and_get_show_a_repair_to_a_grant_that_sees_its_flow_only(tmp_path):
    h, fv, rp = setup(tmp_path)
    ctx = FakeCtx(h.runtime)
    listed = await tool(h, "flow_repairs").handler(ctx)
    assert [r["id"] for r in listed["repairs"]] == [rp["id"]]
    assert listed["repairs"][0]["changes"] == ['step 7 also finds button "Publish" within dialog "Create post modal"']
    assert (await tool(h, "flow_repairs").handler(ctx, state="rejected"))["repairs"] == []
    with pytest.raises(InvalidRequest, match="state is one of"):
        await tool(h, "flow_repairs").handler(ctx, state="maybe")
    got = await tool(h, "flow_repair_get").handler(ctx, id=rp["id"])
    assert "definition" not in got and "recording" not in got and got["evidence"]["pages"] == 1
    full = await tool(h, "flow_repair_get").handler(ctx, id=rp["id"], definition=True, recording=True)
    # the repaired flow as the node saves it: its changed step marked as the repair's (D7.3)
    assert full["definition"] == mark(apply(fv.definition, [ALT_7]), fv.definition, rp["id"]).canonical()
    assert full["recording"]["pages"][0]["outline"] == PAGE["outline"] and full["test_params"] == {"text": "Rye"}
    assert ctx.authorized[-1] == {"effect": Effect.READ, "lane_id": "acme/linkedin", "domain": None, "summary": None,
                                  "content": None}
    other = outsider(h)
    assert (await tool(h, "flow_repairs").handler(other))["repairs"] == []
    with pytest.raises(NotFound, match="not on this node"):
        await tool(h, "flow_repair_get").handler(other, id=rp["id"])
    with pytest.raises(NotFound):
        await tool(h, "flow_repair_accept").handler(other, id=rp["id"])
    with pytest.raises(NotFound):
        await tool(h, "flow_repair_reject").handler(other, id=rp["id"], reason="no")
    assert (await tool(h, "flow_stats").handler(other))["flows"] == {}


async def test_accept_saves_through_flow_save_as_an_agent(tmp_path):
    h, fv, rp = setup(tmp_path)
    ctx = FakeCtx(h.runtime)
    out = await tool(h, "flow_repair_accept").handler(ctx, id=rp["id"])
    patched = mark(apply(fv.definition, [ALT_7]), fv.definition, rp["id"])  # its step marked as the repair's (D7.3)
    assert out["state"] == "accepted" and out["saved"]["version"] == patched.content_hash()
    assert out["decided"]["person"] is False and out["decided"]["by"]["kind"] == "agent"
    save = ctx.authorized[-1]
    assert save["effect"] == Effect.DRAFT and save["content"] == patched.canonical()  # flow_save's own check
    head = h.flows.get(fv.id)
    assert head.version == patched.content_hash() and head.saved_by["id"] == "claude-code"
    assert head.saved_by["via"] == "mcp" and not head.owner_saved  # an agent's save lowers nothing
    assert ctx.traces[-1]["kind"] == "flow_repair_accept"


async def test_a_second_accept_answers_with_the_accepted_version_and_saves_nothing(tmp_path):
    """Live finding (quotes/delayed): the node accepted the repair on its own and the agent's accept was
    refused. An agent retrying after a timeout needs the same answer, not an error, and no second save."""
    h, fv, rp = setup(tmp_path)
    ctx = FakeCtx(h.runtime)
    first = await tool(h, "flow_repair_accept").handler(ctx, id=rp["id"])
    saves = len(h.flows.versions(fv.id))
    again = await tool(h, "flow_repair_accept").handler(ctx, id=rp["id"])
    assert again["state"] == "accepted" and again["version"] == first["decided"]["version"] == first["saved"]["version"]
    assert again["decided"] == first["decided"] and "saved" not in again and "accepted already" in again["message"]
    assert len(h.flows.versions(fv.id)) == saves and ctx.authorized[-1]["effect"] == Effect.READ
    other = outsider(h)
    with pytest.raises(NotFound):  # a grant that does not see the flow learns nothing from a second accept
        await tool(h, "flow_repair_accept").handler(other, id=rp["id"])


async def test_an_accept_of_a_repair_the_node_accepted_on_its_own_answers_its_version(tmp_path):
    h = Harness(tmp_path, services={"config": NodeConfig(home=tmp_path, rescue_accept="proven")})
    fv = h.flows.save(load_flow(EXAMPLE).definition, by=OWNER)[0]
    run = Run(id="run_1", flow_id=fv.id, flow_version=fv.version, params={"text": "Rye"}, lane="acme/linkedin",
              proof={"own": True})  # its readback did not hold before the fix's step acted (D7.2)
    svc = h.runtime.require("repairs")
    wait = {"op": "set_locator", "path": "5", "locator": {"role": "button", "name": "Post as the page", "within": DIALOG}}
    rp = svc.on_rescued(run, {"flow": fv.id, "base": fv.version, "ops": [wait]}, RunStatus.SUCCEEDED_VERIFIED,
                        BRIEF, [PAGE])
    assert rp["state"] == "accepted"  # the node saved it on its own (rescue_accept = proven)
    head = h.flows.get(fv.id).version
    out = await tool(h, "flow_repair_accept").handler(FakeCtx(h.runtime), id=rp["id"])
    assert out["state"] == "accepted" and out["version"] == head == h.flows.get(fv.id).version
    assert out["decided"]["person"] is False and out["decided"] == svc.get(rp["id"])["decided"]


async def test_an_accept_of_a_rejected_or_failed_repair_is_still_refused(tmp_path):
    h, fv, rp = setup(tmp_path)
    ctx = FakeCtx(h.runtime)
    await tool(h, "flow_repair_reject").handler(ctx, id=rp["id"], reason="wrong button")
    with pytest.raises(InvalidRequest, match="it was rejected"):
        await tool(h, "flow_repair_accept").handler(ctx, id=rp["id"])
    run = Run(id="run_2", flow_id=fv.id, flow_version=fv.version, params={"text": "Rye"}, lane="acme/linkedin")
    alt = {**ALT_7, "locator": {**ALT_7["locator"], "name": "Share"}}
    failed = h.runtime.require("repairs").on_rescued(run, {"flow": fv.id, "base": fv.version, "ops": [alt]},
                                                     RunStatus.FAILED, BRIEF, [PAGE])
    with pytest.raises(InvalidRequest, match="did not succeed"):
        await tool(h, "flow_repair_accept").handler(ctx, id=failed["id"])


async def test_accept_waits_for_the_approval_the_policy_asks_for(tmp_path):
    approvals = FakeApprovals()
    h, fv, rp = setup(tmp_path, approvals=approvals)
    ctx = FakeCtx(h.runtime, policy=FakePolicy(approvals, approve_above=Effect.READ))
    with pytest.raises(ApprovalPending):
        await tool(h, "flow_repair_accept").handler(ctx, id=rp["id"])
    assert h.flows.get(fv.id).version == fv.version and h.runtime.require("repairs").get(rp["id"])["state"] == "proven"
    approvals.set(next(iter(approvals.items)), "approved")
    out = await tool(h, "flow_repair_accept").handler(ctx, id=rp["id"])  # the same call again
    assert out["state"] == "accepted"


async def test_reject_is_a_draft_on_the_flows_browser(tmp_path):
    h, _, rp = setup(tmp_path)
    ctx = FakeCtx(h.runtime)
    out = await tool(h, "flow_repair_reject").handler(ctx, id=rp["id"], reason="wrong button")
    assert out["state"] == "rejected" and out["decided"]["reason"] == "wrong button"
    assert ctx.authorized[-1]["effect"] == Effect.DRAFT and ctx.authorized[-1]["lane_id"] == "acme/linkedin"


async def test_flow_stats_gives_the_node_line(tmp_path):
    h, fv, _ = setup(tmp_path)
    out = await tool(h, "flow_stats").handler(FakeCtx(h.runtime))
    assert out["flows"][fv.id]["rescues"] == 1 and out["node"]["repairs_waiting"] == 1
    assert out["line"].startswith("1 flows, 0 runs, 1 rescues")


# ---------------------------------------------------------------- the panel routes


def client(h) -> TestClient:
    return TestClient(Starlette(routes=repair_api.routes(h.runtime)))


def test_the_panel_lists_repairs_with_their_diff_in_words_and_its_optional_accept_and_reject(tmp_path):
    """Accept and Reject are the owner's optional controls (D6): accept saves the repair as the owner's version
    (nothing waits for it), and reject withdraws it and rolls its version back."""
    h, fv, rp = setup(tmp_path)
    c = client(h)
    listed = c.get("/api/repairs").json()
    assert listed[0]["id"] == rp["id"] and listed[0]["diff"] == [
        {"step": "7", "kind": "add_alternate", "old": 'button "Post" within dialog "Create post modal"',
         "new": 'button "Publish" within dialog "Create post modal"',
         "words": 'step 7 also finds button "Publish" within dialog "Create post modal"'}]
    assert c.get(f"/api/repairs/{rp['id']}").json()["recording"]["pages"][0]["url"] == PAGE["url"]
    out = c.post(f"/api/repairs/{rp['id']}/accept").json()
    assert out["state"] == "accepted" and out["decided"]["person"] is True
    assert h.flows.get(fv.id).owner_saved  # a person in the panel vouches for it
    assert h.runtime.require("repairs").reuse_for(fv.id, fv.version, "7", "element_not_found") is not None
    again = c.post(f"/api/repairs/{rp['id']}/accept").json()  # a second click: the same answer, nothing saved
    assert again["state"] == "accepted" and again["version"] == out["decided"]["version"] == h.flows.get(fv.id).version
    withdrawn = c.post(f"/api/repairs/{rp['id']}/reject", json={"reason": "x"}).json()
    assert withdrawn["state"] == "rejected" and h.flows.get(fv.id).version == fv.version  # rolled back
    assert h.runtime.require("repairs").reuse_for(fv.id, fv.version, "7", "element_not_found") is None
    assert c.post(f"/api/repairs/{rp['id']}/reject", json={"reason": "x"}).status_code == 400  # rejected already
    assert c.get("/api/repairs/rp_000000000000").status_code == 404


def test_the_panel_rejects_with_a_reason(tmp_path):
    h, _, rp = setup(tmp_path)
    c = client(h)
    assert c.post(f"/api/repairs/{rp['id']}/reject", json={}).status_code == 400
    out = c.post(f"/api/repairs/{rp['id']}/reject", json={"reason": "not the right button"}).json()
    assert out["state"] == "rejected" and out["decided"]["person"] is True
