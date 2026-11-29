"""Repairs (docs/design/rescue.md 5.2 to 5.4): the record, its states and refusals, dedupe, masking,
reuse, accept on its own under each rescue_accept, rebase, merged, the event and the numbers.

The rescue stop (work package 3) calls RepairService.on_rescued when a rescued run ends; here it is
called directly with a run built in the test."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from openajar.core.config import NodeConfig
from openajar.core.errors import InvalidRequest, NotFound
from openajar.core.models import Principal, RunStatus
from openajar.events.models import Event
from openajar.runner.fakes import Harness
from openajar.runner.flowfiles import load_flow
from openajar.runner.records import Run, StepStatus
from openajar.runner.rescue.patch import PatchRefused, apply
from openajar.runner.rescue.provenance import mark
from openajar.runner.rescue.repairs import RepairService, describe_ops, reusable

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "flows" / "acme" / "acme.linkedin.post.yaml"
OWNER = Principal(kind="human", id="owner", owner="owner")
DIALOG = {"role": "dialog", "name": "Create post modal"}
PUBLISH = {"role": "button", "name": "Publish", "within": DIALOG}
BRIEF_7 = {"step": {"path": "7", "type": "click", "locator_text": 'button "Post" within dialog "Create post modal"'},
           "error": {"code": "element_not_found", "found": "0 matches"},
           "url": "https://www.linkedin.example/company/104857/admin/page-posts/published/"}
READ_FLOW = {"id": "acme.shop.orders", "lane": "acme/shop", "effect": "read",
             "params": {"type": "object", "properties": {"company": {"type": "string"}}},
             "steps": [{"type": "navigate", "url": "https://shop.example/orders"},
                       {"type": "wait_for", "locator": {"role": "heading", "name": "Orders"}},
                       {"type": "readback", "locator": {"role": "main"}, "condition": {"kind": "exists"}}]}
BRIEF_1 = {"step": {"path": "1", "type": "wait_for", "locator_text": 'heading "Orders"'},
           "error": {"code": "timeout"}}
PAGE = {"url": "https://shop.example/orders", "outline": '- main\n  - heading "Your orders"\n'}


class Events:
    def __init__(self) -> None:
        self.emitted: list[dict[str, Any]] = []

    def emit(self, event: dict[str, Any], *, route_id: str | None = None) -> tuple[Any, bool]:
        self.emitted.append(event)
        return event, True


def harness(tmp_path: Path, accept: str = "never", **services: Any) -> Harness:
    config = NodeConfig(home=tmp_path, rescue_accept=accept)
    return Harness(tmp_path, services={"config": config, **services})


def repairs(h: Harness) -> RepairService:
    return h.runtime.require("repairs")


def example(h: Harness) -> Any:
    return h.flows.save(load_flow(EXAMPLE).definition, by=OWNER)[0]


def run_of(fv: Any, params: dict[str, Any] | None = None, n: int = 1, lane: str | None = None) -> Run:
    """A rescued run as the executor ends one: its proof is its own (a readback read before the fix's step acted
    did not hold then, D7.2), so a verified run proves its repair."""
    return Run(id=f"run_{n}", flow_id=fv.id, flow_version=fv.version, params=params or {"text": "Fresh rye"},
               lane=lane or fv.definition.lane, proof={"own": True})


def patch(fv: Any, *ops: dict[str, Any]) -> dict[str, Any]:
    return {"flow": fv.id, "base": fv.version, "ops": list(ops)}


ALT_7 = {"op": "add_alternate", "path": "7", "locator": PUBLISH}
WAIT_5 = {"op": "set_locator", "path": "5", "locator": {"role": "button", "name": "Post as the page", "within": DIALOG}}
READ_FIX = {"op": "set_locator", "path": "1", "locator": {"role": "heading", "name": "Your orders"}}


# ---------------------------------------------------------------- the record and its states


def test_a_rescued_run_becomes_a_repair_with_its_evidence(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    out = repairs(h).on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [PAGE],
                                by={"kind": "caller", "id": "claude-code"})
    assert out is not None and out["id"].startswith("rp_")
    assert out["state"] == "proven" and out["count"] == 1 and out["rescues"] == 1
    plain = apply(fv.definition, [ALT_7])  # the version the node saves holds the repair's marks too (D7.3)
    assert out["base"] == fv.version and out["patched"] == mark(plain, fv.definition, out["id"]).content_hash()
    assert out["failure"] == {"path": "7", "type": "click", "code": "element_not_found", "found": "0 matches",
                              "locator_text": 'button "Post" within dialog "Create post modal"',
                              "url": BRIEF_7["url"]}
    assert out["touches_publishing"] is True  # step 7 is the commit click
    assert out["changes"] == ['step 7 also finds button "Publish" within dialog "Create post modal"']
    assert "definition" not in out and "recording" not in out  # small by default


@pytest.mark.parametrize(("outcome", "state"), [(RunStatus.SUCCEEDED_VERIFIED, "proven"),
                                                (RunStatus.SUCCEEDED_UNVERIFIED, "unproven"),
                                                (RunStatus.FAILED, "failed"), (RunStatus.PARTIAL, "failed")])
def test_the_state_says_how_the_run_ended(tmp_path, outcome, state):
    h = harness(tmp_path)
    fv = example(h)
    assert repairs(h).on_rescued(run_of(fv), patch(fv, ALT_7), outcome, BRIEF_7, [])["state"] == state


def test_two_identical_patches_are_one_repair_with_a_count_and_a_later_proof_upgrades_it(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    svc = repairs(h)
    first = svc.on_rescued(run_of(fv, n=1), patch(fv, ALT_7), RunStatus.FAILED, BRIEF_7, [])
    spelled = {**ALT_7, "locator": {**PUBLISH, "own": True}}  # a default spelled out is the same patch
    second = svc.on_rescued(run_of(fv, n=2), patch(fv, spelled), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    assert second["id"] == first["id"] and second["count"] == 2 and second["state"] == "proven"
    assert [r["run"] for r in second["evidence"]["runs"]] == ["run_1", "run_2"]
    other = svc.on_rescued(run_of(fv, n=3), patch(fv, WAIT_5), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    assert other["id"] != first["id"]
    assert len(svc.list(flow=fv.id)) == 2 and len(svc.list(state="proven")) == 2


def test_a_patch_that_does_not_apply_is_not_kept_and_the_hook_never_raises(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    bad = {"op": "set_locator", "path": "9", "locator": PUBLISH}  # a readback: a fix never moves it
    assert repairs(h).on_rescued(run_of(fv), patch(fv, bad), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, []) is None
    assert repairs(h).on_rescued(run_of(fv), {"flow": fv.id}, RunStatus.FAILED, BRIEF_7, []) is None
    assert repairs(h).list() == []


def test_reject_needs_a_reason_and_closes_an_open_repair_only(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    svc = repairs(h)
    rp = svc.on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.FAILED, BRIEF_7, [])
    with pytest.raises(InvalidRequest, match="say why"):
        svc.reject(rp["id"], "  ", by={"id": "owner"}, person=True)
    out = svc.reject(rp["id"], "the button is a different one", by={"id": "owner"}, person=True)
    assert out["state"] == "rejected" and out["decided"]["reason"] == "the button is a different one"
    with pytest.raises(InvalidRequest, match="rejected already"):
        svc.reject(rp["id"], "again", by={"id": "owner"}, person=True)
    with pytest.raises(InvalidRequest, match="it was rejected"):
        svc.plan_accept(rp["id"])
    with pytest.raises(NotFound):
        svc.get("rp_000000000000")


def test_a_failed_repair_is_never_accepted(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    rp = repairs(h).on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.FAILED, BRIEF_7, [])
    with pytest.raises(InvalidRequest, match="did not succeed"):
        repairs(h).plan_accept(rp["id"])


# ---------------------------------------------------------------- masking (scenario 11)


def test_nothing_kept_holds_a_hidden_param_or_a_vault_value(tmp_path):
    h = harness(tmp_path)
    h.flows.vault_scrub = lambda s: s.replace("hunter2-vault", "[redacted]")
    fv = h.save(READ_FLOW)
    run = run_of(fv, params={"company": "Acme Hidden Bakery"})
    fix = {"op": "set_locator", "path": "1", "locator": {"role": "heading", "name": "Orders of Acme Hidden Bakery"}}
    brief = {"step": {"path": "1", "type": "wait_for", "locator_text": 'heading "Orders" near "Acme Hidden Bakery"'},
             "error": {"code": "timeout"}}
    pages = [{"url": "https://shop.example/orders?c=Acme%20Hidden%20Bakery",
              "outline": '- main\n  - heading "Orders of Acme Hidden Bakery"\n  - text: hunter2-vault\n'}]
    svc = repairs(h)
    out = svc.on_rescued(run, patch(fv, fix), RunStatus.SUCCEEDED_VERIFIED, brief, pages)
    doc = svc.get(out["id"])
    blob = repr(doc) + repr(svc.view(doc, definition=True, recording=True))
    assert "Acme Hidden Bakery" not in blob and "hunter2-vault" not in blob
    assert doc["ops"][0]["locator"]["name"] == "Orders of ${company}"
    assert doc["failure"]["locator_text"] == 'heading "Orders" near "${company}"'
    page = doc["recording"]["pages"][0]
    assert page["url"] == "https://shop.example/orders?c=${company}" and "[redacted]" in page["outline"]
    assert doc["test_params"] == {"company": "example company"}  # a hidden value is made up for the test


# ---------------------------------------------------------------- reuse (5.3)


def test_only_a_proven_repair_is_reused_and_each_reuse_counts(tmp_path):
    h = harness(tmp_path)
    fv = h.save(READ_FLOW)
    svc = repairs(h)
    svc.on_rescued(run_of(fv), patch(fv, READ_FIX), RunStatus.SUCCEEDED_UNVERIFIED, BRIEF_1, [])
    assert svc.reuse_for(fv.id, fv.version, "1", "timeout") is None  # unproven
    svc.on_rescued(run_of(fv, n=2), patch(fv, READ_FIX), RunStatus.SUCCEEDED_VERIFIED, BRIEF_1, [])
    got = svc.reuse_for(fv.id, fv.version, "1", "timeout")
    assert got is not None and got["base"] == fv.version
    assert got["ops"] == [{"op": "set_locator", "path": "1",
                           "locator": {"role": "heading", "name": "Your orders", "match": "exact", "own": True}}]
    assert svc.reuse_for(fv.id, fv.version, "1", "element_not_found") is None  # another failure
    assert svc.reuse_for(fv.id, fv.version, "2", "timeout") is None  # another step
    assert svc.reuse_for(fv.id, "sha256:0000000000000000", "1", "timeout") is None  # another version
    svc.reuse_for(fv.id, fv.version, "1", "timeout")
    assert svc.get(got["id"])["reused"] == 2


def test_a_proven_repair_whose_last_run_failed_is_not_reused(tmp_path):
    h = harness(tmp_path)
    fv = h.save(READ_FLOW)
    svc = repairs(h)
    svc.on_rescued(run_of(fv), patch(fv, READ_FIX), RunStatus.SUCCEEDED_VERIFIED, BRIEF_1, [])
    svc.on_rescued(run_of(fv, n=2), patch(fv, READ_FIX), RunStatus.FAILED, BRIEF_1, [], by={"kind": "reuse"})
    assert svc.list()[0]["state"] == "proven"
    assert svc.reuse_for(fv.id, fv.version, "1", "timeout") is None


def test_a_proven_repair_of_a_step_that_may_publish_is_reused_with_nobody_asked(tmp_path):
    """D6, A5: no person's accept is needed: the next run of the version applies a proven repair of the commit step
    (the runner holds its element to the checks on the page first), and each reuse is counted."""
    h = harness(tmp_path, accept="never")
    fv = example(h)
    svc = repairs(h)
    rp = svc.on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    got = svc.reuse_for(fv.id, fv.version, "7", "element_not_found")
    assert got is not None and got["id"] == rp["id"] and "approved" not in got
    assert svc.get(rp["id"])["reused"] == 1 and reusable(svc.get(rp["id"]))


# ---------------------------------------------------------------- accepted on its own (rescue_accept)


@pytest.mark.parametrize(("accept", "read_fix", "commit_wait", "commit_click"), [
    ("never", "proven", "proven", "proven"),
    ("proven_reads", "accepted", "proven", "proven"),
    ("proven", "accepted", "accepted", "accepted"),  # A5: a proven repair of the commit step too
])
def test_rescue_accept_decides_what_the_node_saves_on_its_own(tmp_path, accept, read_fix, commit_wait,
                                                               commit_click):
    h = harness(tmp_path, accept=accept)
    svc = repairs(h)
    read = h.save(READ_FLOW)
    post = example(h)
    got_read = svc.on_rescued(run_of(read), patch(read, READ_FIX), RunStatus.SUCCEEDED_VERIFIED, BRIEF_1, [])
    got_wait = svc.on_rescued(run_of(post), patch(post, WAIT_5), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    got_click = svc.on_rescued(run_of(post, n=2), patch(post, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    assert [got_read["state"], got_wait["state"], got_click["state"]] == [read_fix, commit_wait, commit_click]
    if read_fix == "accepted":
        head = h.flows.get(read.id)
        assert head.version == got_read["patched"] and head.saved_by["id"] == "openajar-repairs"
        assert got_read["decided"]["person"] is False


def test_the_node_never_accepts_an_unproven_repair_or_one_that_raises_the_effect(tmp_path):
    h = harness(tmp_path, accept="proven")
    svc = repairs(h)
    read = h.save(READ_FLOW)
    assert svc.on_rescued(run_of(read), patch(read, READ_FIX), RunStatus.SUCCEEDED_UNVERIFIED, BRIEF_1,
                          [])["state"] == "unproven"
    banner = {"op": "add_interruption", "interruption": {
        "name": "cookie banner", "when": {"role": "dialog", "name": "Cookies"},
        "steps": [{"type": "click", "locator": {"role": "button", "name": "Reject all"}}]}}
    out = svc.on_rescued(run_of(read, n=2), patch(read, banner), RunStatus.SUCCEEDED_VERIFIED, BRIEF_1, [])
    assert out["state"] == "proven" and h.flows.get(read.id).version == read.version  # a click raises a read flow
    assert out["changes"] == ['interruption \'cookie banner\': when dialog "Cookies" shows, click button "Reject all"']


# ---------------------------------------------------------------- accept and rebase (scenario 13)


def test_accept_rebases_onto_a_newer_version_or_refuses_with_the_reason(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    svc = repairs(h)
    rp = svc.on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    newer = fv.definition.canonical()
    newer["steps"][6]["max_ms"] = 1500  # the pause: nothing the repair addresses
    head = h.flows.save(newer, by=OWNER)[0]
    plan, defn = svc.plan_accept(rp["id"])
    assert plan["rebased_onto"] == head.version and defn is not None
    assert defn.canonical()["steps"][6]["max_ms"] == 1500 and defn.steps[7].alternates[0].name == "Publish"
    moved = fv.definition.canonical()
    moved["steps"][7]["locator"]["name"] = "Share"  # the step the repair addresses changed
    h.flows.save(moved, by=OWNER)
    with pytest.raises(PatchRefused, match="cannot move onto it") as e:
        svc.plan_accept(rp["id"])
    assert e.value.reason == "rebase_conflict" and svc.get(rp["id"])["state"] == "proven"


def test_accept_when_the_flow_already_is_the_patched_version_saves_nothing(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    svc = repairs(h)
    rp = svc.on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    plan, defn = svc.plan_accept(rp["id"])
    with svc.deciding(plan["id"]):
        h.flows.save(defn, by=OWNER)
    assert svc.get(rp["id"])["state"] == "proven"  # its own save is not read as a merge


# ---------------------------------------------------------------- merged


def test_a_save_of_exactly_the_patched_hash_marks_the_repair_merged(tmp_path):
    h = harness(tmp_path)
    fv = example(h)
    svc = repairs(h)
    rp = svc.on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    other = svc.on_rescued(run_of(fv, n=2), patch(fv, WAIT_5), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    h.flows.save(apply(fv.definition, [ALT_7]), by={"kind": "agent", "id": "laptop", "via": "mcp"})
    assert svc.get(rp["id"])["state"] == "merged" and svc.get(rp["id"])["decided"]["by"]["id"] == "laptop"
    assert svc.get(other["id"])["state"] == "proven"


# ---------------------------------------------------------------- the event


def test_flow_repaired_goes_through_the_nodes_events(tmp_path):
    events = Events()
    h = harness(tmp_path, event_queue=events)
    fv = example(h)
    svc = repairs(h)
    rp = svc.on_rescued(run_of(fv), patch(fv, ALT_7), RunStatus.FAILED, BRIEF_7, [])
    svc.on_rescued(run_of(fv, n=2), patch(fv, ALT_7), RunStatus.FAILED, BRIEF_7, [])  # nothing changed
    svc.on_rescued(run_of(fv, n=3), patch(fv, ALT_7), RunStatus.SUCCEEDED_VERIFIED, BRIEF_7, [])
    svc.reject(rp["id"], "not this one", by={"id": "owner"}, person=True)
    assert [e["facts"]["state"] for e in events.emitted] == ["failed", "proven", "rejected"]
    ev = events.emitted[1]
    assert ev["source"] == "flow" and ev["kind"] == "flow.repaired" and ev["workspace"] == "acme"
    assert ev["facts"]["repair_id"] == rp["id"] and ev["facts"]["step"] == "7" and ev["facts"]["count"] == 3
    Event.model_validate({**ev, "id": "ev_0123456789ab"})  # the events layer takes it as it is


# ---------------------------------------------------------------- words and numbers


def test_describe_ops_says_each_change_in_words():
    ops = [{"op": "insert_steps", "path": "4", "steps": [{"type": "press", "key": "Escape"},
                                                          {"type": "wait_for", "locator": {"role": "main"}}]},
           {"op": "remove_step", "path": "6"}, READ_FIX]
    assert describe_ops(ops) == ["before step 4: press Escape, then wait_for main", "step 6 no longer runs",
                                 'step 1 finds heading "Your orders" instead']


def test_numbers_per_flow_and_for_the_node_from_a_store_with_known_runs(tmp_path):
    from openajar.runner.rescue.stats import flow_numbers, line, node_numbers

    h = harness(tmp_path)
    read = h.save(READ_FLOW)
    post = example(h)
    for n in range(10):
        run = run_of(read, n=n)
        h.store.insert_run(run)
        h.store.step_start(run.id, "1", 1, "wait_for", h.clock.now())
        h.store.step_end(run.id, "1", StepStatus.DONE, h.clock.now(), result={"matched": 1 if n < 3 else 0})
    for path in ("2.int0.0", "2.int0.1"):  # one handling of two steps
        h.store.step_start("run_0", path, 0, "click", h.clock.now())
        h.store.step_end("run_0", path, StepStatus.DONE, h.clock.now())
    h.store.insert_run(run_of(post, n=99))
    svc = repairs(h)
    svc.on_rescued(run_of(read, n=1), patch(read, READ_FIX), RunStatus.SUCCEEDED_VERIFIED, BRIEF_1, [],
                   by={"kind": "pilot", "cost_usd": 0.04})
    svc.on_rescued(run_of(read, n=2), patch(read, READ_FIX), RunStatus.SUCCEEDED_VERIFIED, BRIEF_1, [],
                   by={"kind": "reuse"})
    svc.on_rescued(run_of(post, n=99), patch(post, ALT_7), RunStatus.FAILED, BRIEF_7, [])
    numbers = flow_numbers(svc.store)
    assert numbers[read.id] == {"runs": 10, "runs_no_model": 9, "alternates_matched": 3, "interruptions_handled": 1,
                                "rescues": 1, "rescues_proven": 1, "repairs_waiting": 1, "rescue_cost_usd": 0.04}
    assert numbers[post.id]["rescues"] == 1 and numbers[post.id]["repairs_waiting"] == 0  # failed is not waiting
    node = node_numbers(numbers)
    assert node["flows"] == 2 and node["runs"] == 11 and node["rescues"] == 2
    assert line(node).startswith("2 flows, 11 runs, 82% with no model, 2 rescues at 2.0 cents each (1 proven)")
    listing = h.flows.catalog("acme")
    row = next(f for f in listing["flows"] if f["id"] == read.id)
    assert row["numbers"] == {"runs": 10, "no_model": "90%", "rescues": 1, "repairs_waiting": 1}
    assert listing["numbers"]["runs"] == 11
