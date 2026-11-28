"""The rules of the rescue stop that need no page (docs/design/rescue.md 2, 4.1, 4.2): what is never rescued,
the switch's order, the connector's breakage only at the end, and the node's settings."""

from __future__ import annotations

import pytest
from rescue_support import harness, owner_flow, post_flow, read_flow

from openajar.core.config import NodeConfig
from openajar.core.models import RunStatus, Signal
from openajar.runner.execution import ExecState, Journal, Outcome, StepFailure
from openajar.runner.owner import TRY_SOURCE
from openajar.runner.rescue.stop import rescuable
from openajar.runner.util import Scrubber


def _state(h, fv, **kw):
    run = h.submit(fv.id, {"topic": "autumn"})
    state = ExecState(run=run, flow=fv.definition, records={}, scope={"topic": "autumn", "vars": {}},
                      journal=Journal(h.store, run.id, h.clock), scrub=Scrubber({"topic": "autumn"}))
    state.driver = object()
    for k, v in kw.items():
        setattr(state, k, v)
    return state


def _failure(code="element_not_found", path="1", **kw):
    f = StepFailure(code, "it failed", **{"acted": False, **kw})
    f.path = path
    return f


FAILED = Outcome("finish", RunStatus.FAILED, error={"code": "x"})


@pytest.mark.parametrize("failure, outcome, why", [
    (_failure(), FAILED, None),
    (_failure("ambiguous_locator"), FAILED, None),
    (_failure("timeout", transient=True), Outcome("retry", RunStatus.FAILED), None),
    (_failure(signal=Signal.CAPTCHA), FAILED, "a signal"),
    (_failure(hold="needs_human:wrong_account"), FAILED, "a hold"),
    (_failure("wrong_account"), FAILED, "wrong account"),
    (_failure("preflight_mismatch"), FAILED, "preflight"),
    (_failure("commit_mismatch"), FAILED, "commit mismatch"),
    (_failure("human_in_control"), FAILED, "a person holds the lane"),
    (_failure("readback_failed"), FAILED, "a readback said no"),
    (_failure(acted=None), FAILED, "it may have acted"),
    # partial because an input before the commit acted (the text was filled): still rescued (rescue.md 4.1, D1)
    (_failure(), Outcome("finish", RunStatus.PARTIAL), None),
    (_failure(), Outcome("decide", RunStatus.PARTIAL), "a decision"),
    (_failure(), Outcome("park"), "an approval"),
    (_failure(path="interruptions.0.steps.0"), FAILED, "inside an interruption"),
])
def test_what_a_rescue_may_answer(tmp_path, failure, outcome, why):
    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())
    assert rescuable(failure, _state(h, fv), outcome) is (why is None), why


def test_never_after_the_commit_acted_but_inputs_before_a_declared_commit_do_not_block(tmp_path):
    """D1 as narrowed by the review (R1): inputs before the commit do not block a rescue only on a flow that
    declares its commit (writes: true, or a connector's commit step). On a flow that declares none, an input
    that may have published on its own and acted (a click, a press, a choice, an upload, a type with a newline)
    blocks it, as before D1: nothing says which click posted. Text entered into a field does not (round 4)."""
    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())  # declares no commit
    post = owner_flow(h, post_flow(params={"type": "object", "properties": {
        "topic": {"type": "string"}, "text": {"type": "string"}}}))
    # post_flow's Post click has writes: true
    partial = Outcome("finish", RunStatus.PARTIAL)
    assert not rescuable(_failure(), _state(h, post, acted=1, writes_done=1, committed=True), partial)
    assert not rescuable(_failure(), _state(h, fv, committed=True), FAILED)
    assert rescuable(_failure(), _state(h, post, acted=1), partial)  # a fill before the declared commit acted
    assert not rescuable(_failure(), _state(h, fv, acted=1, acted_submits=1), partial)  # a click acted, no commit
    assert rescuable(_failure(), _state(h, fv, acted=1, acted_submits=0), partial)  # only text was typed
    assert rescuable(_failure(), _state(h, fv, acted=0), FAILED)  # inputs the owner vouched never count


def test_alternates_and_interruptions_must_have_been_tried(tmp_path):
    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())
    f = _failure()
    f.tried = False  # package 2 marks a failure it raised without trying them
    assert not rescuable(f, _state(h, fv), FAILED)


def test_a_try_run_is_never_rescued(tmp_path):
    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())
    state = _state(h, fv)
    state.run.source = TRY_SOURCE
    assert not rescuable(_failure(), state, FAILED)


def test_the_switch_argument_then_schedule_then_flow_then_node(tmp_path):
    h = harness(tmp_path, mode="off")
    h.runner.rescue_scheduled = "pilot"
    fv = owner_flow(h, read_flow())
    plain = h.submit(fv.id, {})
    assert h.runner.rescue_mode(plain) == "off"
    assert h.runner.rescue_mode(h.submit(fv.id, {}, rescue="caller")) == "caller"
    scheduled = h.submit(fv.id, {}, trigger={"kind": "cron"})
    assert h.runner.rescue_mode(scheduled) == "pilot"
    field = owner_flow(h, read_flow(rescue="caller"))
    assert h.runner.rescue_mode(h.submit(field.id, {})) == "caller"
    assert h.runner.rescue_mode(h.submit(field.id, {}, rescue="off")) == "off"


async def test_a_schedule_s_setting_reaches_its_runs(tmp_path):
    h = harness(tmp_path, mode="off")
    fv = owner_flow(h, read_flow())
    s, _ = h.scheduler.add(flow=fv.id, every={"every_s": 3600}, rescue="caller")
    assert s.rescue == "caller"
    run, _ = h.scheduler._fire(s, "k1", {"kind": "every"})
    assert run.rescue == {"asked": "caller"} and h.runner.rescue_mode(run) == "caller"


async def test_a_connector_run_is_broken_only_when_the_rescue_ends(tmp_path):
    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())
    run = h.submit(fv.id, {})
    run.status, run.attempts = RunStatus.RUNNING, 1
    h.store.save_run(run)
    broken = {"code": "connector_contract_broken", "cause": "element_not_found", "message": "the site changed"}
    fallback = Outcome("finish", RunStatus.FAILED, error=broken)
    offer = Outcome("rescue", RunStatus.FAILED, error=broken, fallback=fallback,
                    rescue={"path": "1", "needed": {"step": {"path": "1"}}, "pages": {"failure": ""}})
    h.runner._apply_outcome(run.id, offer, h.clock.monotonic())
    waiting = h.runner.get(run.id)
    assert waiting.status == RunStatus.WAITING_RESCUE and waiting.finished_at is None  # health sees no end yet
    h.clock.advance(16 * 60)
    await h.runner.poll_rescues()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.FAILED and done.error["code"] == "connector_contract_broken"
    assert done.error["cause"] == "element_not_found" and done.error["rescue_expired"] is True


def test_rescue_off_gives_the_fallback_unchanged(tmp_path):
    h = harness(tmp_path, mode="off")
    fv = owner_flow(h, read_flow())
    run = h.submit(fv.id, {})
    fallback = Outcome("finish", RunStatus.FAILED, error={"code": "element_not_found"})
    assert h.runner.rescue_outcome(run, Outcome("rescue", fallback=fallback, rescue={"path": "1"}), h.clock.now()) \
        is fallback


def test_a_transient_failure_retries_first(tmp_path):
    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())
    run = h.submit(fv.id, {})
    run.attempts = 1
    retry = Outcome("retry", RunStatus.FAILED, error={"code": "timeout", "message": "timed out"})
    offer = Outcome("rescue", fallback=retry, rescue={"path": "1", "needed": {}})
    assert h.runner.rescue_outcome(run, offer, h.clock.now()) is retry
    run.attempts = h.runner.max_attempts
    assert h.runner.rescue_outcome(run, offer, h.clock.now()).action == "rescue"
    assert run.error["message"] == f"timed out (gave up after {run.attempts} attempts)"  # what it would have said


def test_the_node_settings_are_checked():
    assert NodeConfig().rescue_default == "caller" and NodeConfig().rescue_scheduled == "pilot"
    with pytest.raises(ValueError, match="off, caller or pilot"):
        NodeConfig(rescue_default="always")
    with pytest.raises(ValueError, match="rescue_minutes"):
        NodeConfig(rescue_minutes=0)


def test_the_brief_holds_no_vault_value(tmp_path):
    from openajar.runner.rescue.brief import capped

    harness(tmp_path)
    scrub = Scrubber({"topic": "autumn"}, extra=lambda t: t.replace("s3cret", "(vault)"))
    out = capped(scrub({"candidates": [{"ref": "e1", "text": 'button "s3cret autumn"', "why": "x"}], "error": {}}))
    assert out["candidates"][0]["text"] == 'button "(vault) ${topic}"'


@pytest.mark.parametrize("trigger", [{"kind": "event", "route": "rt_1"}, {"kind": "webhook", "delivery": "d"},
                                     {"kind": "workflow", "workflow": "wf", "run": "r", "step": "0"},
                                     {"kind": "watch", "value": 1}, {"kind": "agenda", "entry": "e"},
                                     {"kind": "cron", "slot": "x"}])
def test_a_run_nobody_waits_on_takes_the_scheduled_mode(tmp_path, trigger):
    """Review R7: an event route, a webhook, a workflow's step, a watch or an agenda entry starts a run no caller
    answers, so it takes rescue_scheduled (the pilot, or one notification), never caller's silent wait."""
    from openajar.runner.records import Run

    h = harness(tmp_path, mode="caller")
    h.runner.rescue_scheduled = "pilot"
    fv = owner_flow(h, read_flow())
    run = Run(id="run_1", kind="flow", flow_id=fv.id, flow_version=fv.version, trigger=trigger)
    assert h.runner.rescue_mode(run) == "pilot"
    assert h.runner.rescue_mode(Run(id="run_2", kind="flow", flow_id=fv.id, flow_version=fv.version)) == "caller"
