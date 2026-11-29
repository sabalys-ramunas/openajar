"""Flow execution against a FlowDriver, with every step journaled before and after it runs.

Resume rules (after a crash, a restart, a retry or an approval):
- a step journaled `done` or `skipped` is never run again; its saved values, branch choice
  and readback result are restored from the journal;
- a step journaled `started` (in flight when the process died) runs again only if it is
  idempotent; otherwise the run stops as partial and asks a human to decide;
- `failed` and `pending` steps run.

A human holding the lane (HumanInControl, AgentPaused: take over or stop agent) stops the run
before the step's input; the step goes back to pending (like approval_pending) and the run
defers until they hand it back, without counting toward giving up.

What is shown (the step journal, proof, errors) never holds the value of a param the flow
does not mark `show`: it reads `${name}`. Resume state that needs the values verbatim (the
page URL, saved values, a resolved readback for a later re-check) goes to the store's
private step_state.

Connector flows (docs/design/connectors.md 4.5):
- assert_identity (and a preflight's acting_as check) compares who the run acts as with the
  binding; another id fails the run as wrong_account / wrong_surface and holds the lane
  (Outcome.hold_reason, applied by the runner through the lane manager's hold);
- the preflight runs right before the commit step; a mismatch fails the run with nothing
  posted and runs the connector's discard steps (best effort) to close the composer;
- once the commit step (connector.commit.step) has acted, a failure is partial, never failed;
- extract reads typed, capped records; for_each runs read-only steps per item;
- read_json reads the same records from a JSON response the page itself made. Its watch starts
  before the navigate it follows and lives in memory only, so a read that did not finish loads that
  page again on resume. The body stays in the driver and in `_read_json`: only declared fields leave;
- what a connector run read from a site is in no problem text: an error, a readback's `found` and the
  step journal say what kind of value came and the field, never the value, and a saved value that a
  template carried into a URL, a locator or a check reads `${name}` there. Saved values stay in the
  private step state;
- on success the connector's outputs are mapped from the saved values and checked against
  the output schema into Run.output; any problem fails the run as output_contract_violation;
- a locator that no longer resolves (element_not_found, ambiguous_locator), or a read_json answer of
  the wrong shape, while nothing has published fails the run as connector_contract_broken (`cause`
  keeps the code), which marks the operation broken on its surface (connectors.health);
- a read_json that met a bad moment (a 5xx, nothing in time, a slow body) says nothing of the contract
  on its own: it retries as any transient failure does, and fails under its own code. A retry its
  pace does not allow ends the run instead (runner._connector_gate).
"""

from __future__ import annotations

import contextlib
import logging
import random
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openajar.core.driver import DriverFactory, FlowDriver
from openajar.core.errors import (
    AgentPaused,
    ApprovalPending,
    HumanInControl,
    InvalidRequest,
    LaneBusy,
    LaneQuarantined,
    PolicyDenied,
)
from openajar.core.locator import Locator
from openajar.core.models import Effect, RunStatus, Signal
from openajar.core.template import TemplateError, render
from openajar.runner import signed_out
from openajar.runner.alternates import AlternatesMixin
from openajar.runner.connector_steps import ConnectorStepsMixin
from openajar.runner.execution import (
    CONTRACT_CAUSES,
    HOLDS,
    NEEDS_YOU,
    SIGNAL_CODES,
    ExecState,
    Journal,
    Outcome,
    RunControl,
    StepFailure,
    StopRun,
    check_pattern,
    check_patterns,
    classify,
    connector_found,
    guarded,
    learned_flow,
    match_for,
    public_readback,
    submits,
)
from openajar.runner.extracting import ExtractingMixin
from openajar.runner.flows import FlowService
from openajar.runner.inputs import InputsMixin, held_digest
from openajar.runner.interruptions import INT_PATH, InterruptionsMixin, journal_step
from openajar.runner.owner import TRY_SOURCE
from openajar.runner.proof import ResolvedCheck, run_check
from openajar.runner.records import Run, StepRecord, StepStatus
from openajar.runner.rescue import stop as rescue_stop
from openajar.runner.rescue.form_guard import FormGuardMixin
from openajar.runner.rescue.goes_on import (
    RescueGoesOnMixin,
    added_steps,
    is_added,
    proves_nothing,
    relocated_from,
)
from openajar.runner.rescue.own_proof import OwnProofMixin, names_entered
from openajar.runner.rescue.provenance import marks_of
from openajar.runner.rescue.window import RescueWindowMixin
from openajar.runner.steps import (
    AssertIdentityStep,
    BranchStep,
    ExtractStep,
    ForEachStep,
    NavigateStep,
    PreflightStep,
    ReadbackStep,
    ReadJsonStep,
    is_idempotent,
    iter_steps,
    locators_of,
    static_path,
    step_at,
    watchers,
)
from openajar.runner.trail import TrailMixin
from openajar.runner.util import Clock, clip, url_problem

log = logging.getLogger("openajar.runner")


class FlowExecutor(InterruptionsMixin, AlternatesMixin, ExtractingMixin, ConnectorStepsMixin, TrailMixin, InputsMixin,
                   RescueGoesOnMixin, RescueWindowMixin, OwnProofMixin, FormGuardMixin):
    def __init__(self, flows: FlowService, driver_factory: Callable[[], DriverFactory | None], *,
                 clock: Clock, rng: random.Random | None = None, shots_dir: Path | None = None,
                 ref_base: Path | None = None, poll_s: float = 0.5):
        self.flows = flows
        self._factory = driver_factory
        self.clock = clock
        self.rng = rng or random.Random()
        self.shots_dir = shots_dir
        self.ref_base = ref_base or (shots_dir.parent if shots_dir else None)
        self.poll_s = poll_s
        # set by the runner (openajar.runner.rescue.stop): may this run wait at a broken step for a fix? None: never
        self.rescue_gate: Callable[[Run], bool] | None = None

    # ------------------------------------------------------------ entry

    async def execute(self, run: Run, journal: Journal, control: RunControl) -> Outcome:
        fv = self.flows.get(run.flow_id or "", run.flow_version)  # runs pin their version
        try:
            flow = rescue_stop.patched(fv.definition, run)  # a rescued run's fixes, on every load
        except InvalidRequest as e:
            return Outcome("finish", RunStatus.FAILED, error={
                "code": "invalid", "message": f"this run's rescue patch no longer applies: {e.message}"})
        records = journal.load()
        for rec in records.values():
            if rec.status == StepStatus.STARTED:
                try:
                    step = journal_step(flow, rec.path)  # an interruption's step too ('7.int0.1')
                except (KeyError, IndexError, ValueError):
                    return self.in_flight_outcome(rec.path, rec.type or "step")
                if is_idempotent(step):
                    journal.reset(rec.path)
                else:
                    return self.in_flight_outcome(rec.path, step.type)
        records = journal.load()
        state = ExecState(run=run, flow=flow, records=records,
                       scope={**run.params, "vars": {}, "trigger": run.trigger or {}},
                       owner_saved=fv.owner_saved, scrub=self.flows.scrubber(fv, run.params), journal=journal,
                       strict_scope=learned_flow(fv))
        # what this run's patch added or moved, and what the version holds from a repair the node saved (its marks,
        # D7.3), is a rescue's: checked on the page before it presses, in the write-proof window when it acts, and a
        # relocated step's proof is read before it acts (rescue.goes_on, rescue.window)
        marks = marks_of(flow)
        state.base_publishes = (fv.effect.rank or 0) >= (Effect.COMMIT.rank or 0)
        with contextlib.suppress(Exception):  # the commit requests recorded for this flow (rescue.window, R7.1)
            state.commit_shapes = self.flows.store.commit_shapes(fv.id)
        if (run.patch or {}).get("ops") or marks:
            added, ints = added_steps(fv.definition, flow)
            state.added_before, state.added_ints = added | marks.added, ints | marks.ints
            state.marked_added = marks.added - added
            state.relocated = {**marks.relocated, **relocated_from(fv.definition, flow)}
            state.was = marks.was
            state.origin = fv.definition
            state.base_publishes = (fv.effect.rank or 0) >= (Effect.COMMIT.rank or 0)
        factory = self._factory()
        if factory is None:
            return Outcome("finish", RunStatus.FAILED, error={
                "code": "unavailable", "message": "no flow driver is configured on this node"})
        outcome: Outcome | None = None
        try:
            async with factory(run.lane or "") as driver:
                state.driver = driver
                await self._scope_commit(state)
                try:
                    outcome = await self._run_all(state, journal, control)
                finally:  # the run's own window, after a rescue's step (rescue.window, R7.3)
                    await self._close_run_window(state, outcome)
        except Exception as e:  # noqa: BLE001 - every session failure becomes an outcome
            if outcome is None:
                outcome = self._session_error(e, state)
            # else: the lane failed to close cleanly after the work was done
        outcome = self._left_outcome(state, outcome)  # a message the run's window saw leave (rescue.window, R7.3)
        self._store_shapes(state, outcome.status)  # a verified run's commit request (rescue.window, R7.1)
        return self._shown(outcome, state)

    @staticmethod
    async def _scope_commit(state: ExecState) -> None:
        """A connector run tells its driver which commit request it declared (connector.commit.request,
        None for a read), so the lane's egress guard refuses any other commit or write the run's page
        sends (openajar.node.egress.FlowCommit). A driver that cannot scope (the fakes) is left as is;
        one that cannot bind its route raises, and the run does not start. A learned operation's run
        is scoped strictly (`strict` in the request: FlowCommit.strict), a read's included."""
        fn = getattr(state.driver, "scope_commit", None)
        if fn is None or state.flow.connector is None:
            return
        request = (state.meta.get("commit") or {}).get("request")
        if state.strict_scope:
            request = {**(request or {}), "strict": True}
            if request.get("match"):  # a learned save pins its field to this run's own value
                request["match"] = match_for(request["match"], getattr(state, "scope", None) or {})
        await fn(state.flow.id, request)

    @staticmethod
    def _shown(outcome: Outcome, state: ExecState) -> Outcome:
        """Hidden param values out of everything the run record shows."""
        if state.scrub:
            outcome.error = state.scrub(outcome.error)
            outcome.proof = state.scrub(outcome.proof)
            outcome.reason = state.scrub(outcome.reason)
        return outcome

    @staticmethod
    def in_flight_outcome(path: str, type_: str) -> Outcome:
        return Outcome("decide", RunStatus.PARTIAL, path=path, error={
            "code": "in_flight_unknown", "step": path, "type": type_,
            "message": (f"step {path} ({type_}) was running when the node stopped. It may or may not "
                        "have happened, and it is not safe to repeat. Check the lane, then decide: "
                        "retry the step, skip it (it happened), or fail the run.")})

    def _session_error(self, e: Exception, state: ExecState) -> Outcome:
        if isinstance(e, HumanInControl | AgentPaused):
            return Outcome("defer", reason=e.message, hold=HOLDS[e.code])
        if isinstance(e, LaneBusy):
            return Outcome("defer", reason=f"lane busy: {e.message}")
        if isinstance(e, LaneQuarantined):
            return Outcome("defer", reason=f"lane quarantined: {e.message}")
        if isinstance(e, PolicyDenied):
            return Outcome("finish", self._final_status(state), error={"code": "denied", "message": e.message})
        if isinstance(e, ApprovalPending):
            return Outcome("park", approval_id=e.approval_id, reason=e.message)
        f = classify(e, "find")
        err = f.to_dict()
        err["message"] = f"could not open the lane: {err['message']}"
        if f.transient:
            return Outcome("retry", self._final_status(state), error=err, proof=self._proof(state))
        return Outcome("finish", self._final_status(state), error=err, proof=self._proof(state))

    # ------------------------------------------------------------ traversal

    async def _run_all(self, state: ExecState, journal: Journal, control: RunControl) -> Outcome:
        try:
            await self._reposition(state)
            self._replay_after_fix(state, journal)  # the rescuer acted: back to the last navigate (rescue.goes_on)
            await self._inputs_hold(state, journal)  # after any wait: what the flow entered is still there (inputs)
            await self._run_list(state.flow.steps, "", state, journal, control)
        except StopRun as s:
            if s.why == "drain":
                return Outcome("requeue", reason="the node is stopping; the run resumes after restart")
            return Outcome("cancel", RunStatus.CANCELLED, proof=self._proof(state), error={
                "code": "cancelled", "message": "cancelled", "writes_done": state.writes_done})
        except StepFailure as f:
            return await self._failure_outcome(f, state)
        finally:
            for watch in state.watches.values():  # a run that stopped early: no listener or body outlives it
                watch.close()
            state.watches.clear()
        return await self._completion_outcome(state)

    async def _reposition(self, state: ExecState) -> None:
        """On resume, put the page back where the last completed step left it. Not after a rescue: the
        fix was made on the page as it is, and the failed step runs next on that page."""
        if rescue_stop.fixed(state.run):
            return
        done = [r for r in state.records.values()
                if r.status in (StepStatus.DONE, StepStatus.SKIPPED) and r.result and r.result.get("url")]
        if not done or state.flow.steps[0].type == "navigate" and "0" not in state.records:
            return
        pending_top = [i for i, _ in enumerate(state.flow.steps)
                       if str(i) not in state.records
                       or state.records[str(i)].status not in (StepStatus.DONE, StepStatus.SKIPPED)]
        if pending_top and (state.flow.steps[pending_top[0]].type in ("navigate", "read_json")
                            or watchers(state.flow.steps, pending_top[0])):
            return  # that step loads the page anyway (a read_json's navigate runs again, see _recheck)
        order = {path: i for i, (path, _) in enumerate(iter_steps(state.flow.steps))}

        def when(r: StepRecord) -> tuple[int, list[int]]:  # execution order, not wall time
            return order.get(static_path(r.path), -1), [int(k) for k in re.findall(r"\.each(\d+)\.", r.path)]

        last = max(done, key=when)
        url = last.result["url"]
        try:
            if await state.driver.current_url() != url:
                await state.driver.navigate(url)
        except Exception:  # the next step reports its own failure
            log.debug("reposition to %s failed", state.scrub(url), exc_info=True)

    async def _run_list(self, steps: list[Any], prefix: str, state: ExecState, journal: Journal,
                        control: RunControl) -> None:
        for i, step in enumerate(steps):
            path = f"{prefix}{i}"
            rec = state.records.get(path)
            self._apply_interruptions(path, state)
            if rec and rec.status in (StepStatus.DONE, StepStatus.SKIPPED) and not self._recheck(steps, i, prefix, state):
                self._apply_inserted(step, path, state)
                self._apply(step, path, rec.result or {}, state)
            else:
                if step.before:  # steps a fix inserted run right before it ('7.before.0')
                    await self._run_list(step.before, f"{path}.before.", state, journal, control)
                await self._inputs_before(step, path, state, journal, control)  # a step a fix added acted (inputs)
                rec = await self._run_journaled(steps, i, prefix, state, journal, control)
            await self._descend(step, path, rec, state, journal, control)

    def _apply_interruptions(self, path: str, state: ExecState) -> None:
        """The interruptions' steps the journal holds as done for this step ('7.int0.0'), counted as they ran
        (what they acted: a click an interruption made may have published, so on a flow that declares no commit
        it blocks a rescue after a resume as before it), whether the step itself is done or runs now."""
        for rec_path, rec in list(state.records.items()):
            m = INT_PATH.match(rec_path)
            if m is None or m["step"] != path or rec.status != StepStatus.DONE:
                continue
            try:
                inner = journal_step(state.flow, rec_path)
            except (KeyError, IndexError, ValueError):
                continue
            self._apply(inner, rec_path, rec.result or {}, state)

    def _apply_inserted(self, step: Any, path: str, state: ExecState) -> None:
        """A step that is done already: the steps a fix inserted before it are not run again (in a for_each,
        an earlier iteration never met them), and those that ran count as they did (what they acted)."""
        for j, inserted in enumerate(step.before or []):
            rec = state.records.get(f"{path}.before.{j}")
            if rec and rec.status in (StepStatus.DONE, StepStatus.SKIPPED):
                self._apply(inserted, f"{path}.before.{j}", rec.result or {}, state)

    async def _run_journaled(self, steps: list[Any], i: int, prefix: str, state: ExecState, journal: Journal,
                             control: RunControl) -> StepRecord:
        """Run one step, journaled as started before it acts and as done or failed after."""
        step, path = steps[i], f"{prefix}{i}"
        control.check()
        trail = await self._trail_start(state)  # None unless the run keeps its trail (runner.trail)
        journal.start(path, i, step.type)
        try:
            try:
                self._watch(steps, i, prefix, state)
                result = await self._run_step(step, path, state, control)
            except (StepFailure, StopRun):
                raise
            except Exception as e:
                raise classify(e, "act") from e
        except StepFailure as f:
            passed = self._skip_on_replay(state, step, path, f, journal)
            if passed is not None:
                await self._trail_end(state, path, trail)
                return passed
            await self._step_failed(f, step, path, state, journal)
            await self._trail_end(state, path, trail)
            raise
        check = result.pop("_check", None)
        shown = state.scrub(result)
        private = None
        if state.scrub or state.flow.connector is not None:
            private = {k: result[k] for k in ("url", "vars") if k in result}
            if check is not None:
                private["check"] = check
        if state.flow.connector is not None:  # what the site said stays out of what is shown
            shown = {k: v for k, v in shown.items() if k != "vars"}
        journal.done(path, shown, private=private)
        await self._trail_end(state, path, trail)
        await self._rescued_page(state, step, path, result)
        result = {**shown, **{k: result[k] for k in ("url", "vars") if k in result}}
        self._apply(step, path, result, state)
        return StepRecord(run_id=state.run.id, path=path, status=StepStatus.DONE, result=result)

    async def _step_failed(self, f: StepFailure, step: Any, path: str, state: ExecState, journal: Journal) -> None:
        """Count what a failed step may have done and journal it: a step that waits for an approval or
        for a person holding the lane did not happen, so it goes back to pending and runs on resume."""
        f.path, f.index, f.step_type = path, int(path.split(".")[0]), step.type
        paused = f.code == "approval_pending" or (f.code in HOLDS and f.acted is not True)
        if f.acted is not False and not paused and state.commit_side(step, path):
            state.committed = True  # it may have published: no rescue from here on (rescue.stop)
        if f.acted and getattr(step, "writes", False):
            state.writes_done += 1
        if f.acted and state.publishes(step):
            state.acted += 1
            state.acted_submits += 1 if self._submits(step, state) else 0
        if f.acted:
            state.note_acted(step, path)
        if f.readback:
            state.readbacks.append(state.unread(state.scrub(f.readback)))
        if not paused:
            f.screenshot = await self._screenshot(state, path)
        if paused:
            journal.reset(path)  # it did not happen: it runs on resume
        else:
            journal.failed(path, state.unread(state.scrub(f.to_dict())), result={"acted": f.acted})

    async def _descend(self, step: Any, path: str, rec: StepRecord, state: ExecState, journal: Journal,
                       control: RunControl) -> None:
        """A branch runs the arm it took; a for_each runs its steps once per item."""
        if isinstance(step, BranchStep):
            taken = (rec.result or {}).get("taken", "else")
            branch = step.then if taken == "then" else step.else_
            await self._run_list(branch, f"{path}.{taken}.", state, journal, control)
        elif isinstance(step, ForEachStep):
            items = self._loop_items(step, state)
            n = min(int((rec.result or {}).get("iterations", len(items))), len(items))
            try:
                for k in range(n):
                    state.scope["vars"][step.as_] = items[k]
                    await self._run_list(step.steps, f"{path}.each{k}.", state, journal, control)
            finally:
                state.scope["vars"].pop(step.as_, None)

    @staticmethod
    def _recheck(steps: list[Any], i: int, prefix: str, state: ExecState) -> bool:
        """A preflight done before a restart or a retry runs again unless the step after it (the
        commit) may have acted: what it checked may have changed, and the commit never trusts it.
        So does the load a read_json still waits on, with the identity check after it: a watch lives
        in memory, so the page is visited again. That is a new visit of the run, never a replay."""
        step = steps[i]
        if isinstance(step, NavigateStep | AssertIdentityStep):
            ends = [state.records.get(f"{prefix}{j}") for j in watchers(steps, i)]
            return any(r is None or r.status not in (StepStatus.DONE, StepStatus.SKIPPED) for r in ends)
        if not isinstance(step, PreflightStep):
            return False
        nxt = state.records.get(f"{prefix}{i + 1}")
        if nxt is None or nxt.status == StepStatus.PENDING:
            return True
        return nxt.status == StepStatus.FAILED and (nxt.result or {}).get("acted") is False

    @staticmethod
    def _submits(step: Any, state: ExecState, result: dict[str, Any] | None = None) -> bool:
        """Could this input step, once it acted, have published on its own (execution.submits)?"""
        return submits(step, state.scope, result)

    def _apply(self, step: Any, path: str, result: dict[str, Any], state: ExecState) -> None:
        if result.get("url"):
            state.last_url = result["url"]
        if result.get("vars"):
            self._save_vars(step, path, result["vars"], state)
        for name, labels in (result.get("labels") or {}).items():
            state.labels[name] = labels
        for name in result.get("truncated_vars") or []:
            state.truncated.add(name)
        if result.get("readback"):
            state.readbacks.append(result["readback"])
        if result.get("acted") and state.commit_side(step, path):
            state.committed = True
        if result.get("acted") and getattr(step, "writes", False):
            state.writes_done += 1
        if result.get("acted") and state.publishes(step):
            state.acted += 1
            state.acted_submits += 1 if self._submits(step, state, result) else 0
        if result.get("acted"):
            state.note_acted(step, path)
            state.inputs_dirty = state.inputs_dirty or is_added(state, path)

    @staticmethod
    def _save_vars(step: Any, path: str, saved: dict[str, Any], state: ExecState) -> None:
        """Saved values; inside a for_each they collect over the iterations (an extract's
        items are appended, anything else becomes a list per iteration)."""
        scope = state.scope["vars"]
        if ".each" not in path:
            scope.update(saved)
            return
        for name, value in saved.items():
            if isinstance(step, ExtractStep | ReadJsonStep) and isinstance(value, dict):
                have = scope.get(name) if isinstance(scope.get(name), dict) else {
                    "items": [], "count": 0, "total": 0, "truncated": False}
                scope[name] = {"items": [*have["items"], *value.get("items", [])],
                               "count": have["count"] + value.get("count", 0),
                               "total": have["total"] + value.get("total", 0),
                               "truncated": bool(have["truncated"] or value.get("truncated"))}
            else:
                have = scope.get(name)
                scope[name] = [*(have if isinstance(have, list) else []), value]

    # ------------------------------------------------------------ steps

    def _value(self, step: Any, state: ExecState, literal: str) -> str:
        if step.param is not None:
            value = state.scope.get(step.param)
            if value is None:
                raise StepFailure("missing_param", f"param {step.param!r} has no value", acted=False)
            return str(value)
        try:
            return render(getattr(step, literal), state.scope)
        except TemplateError as e:
            raise StepFailure("missing_param", e.message, acted=False) from e

    def _loc(self, locator: Locator, state: ExecState) -> Locator:
        try:
            loc = locator.render(state.scope)
        except TemplateError as e:
            raise StepFailure("missing_param", e.message, acted=False, locator=locator) from e
        check_patterns(loc)
        return loc

    def _url(self, template: str, state: ExecState) -> str:
        try:
            url = render(template, state.scope, url=True)
        except TemplateError as e:
            raise StepFailure("missing_param", e.message, acted=False) from e
        problem = url_problem(template, url, state.flow.domain)
        if problem:
            raise StepFailure("url_outside_domain", f"refused to load it: {problem}", acted=False,
                              expected=f"a URL inside {state.flow.domain or 'the flow domain'}", found=url)
        return url

    async def _run_step(self, step: Any, path: str, state: ExecState, control: RunControl, *,
                        plain: bool = False) -> dict[str, Any]:
        """One step. In a flow with interruptions, a step about to fail because something stands in the
        way gets past it first (runner.interruptions); `plain` is that one attempt."""
        if getattr(state.flow, "interruptions", None) and not plain:
            return await self._interruptible(step, path, state, control)
        await self._baseline(state, step, path)  # before the first step a rescue added or moved (rescue.own_proof)
        d = state.driver
        t = step.type
        if t == "navigate":
            url = self._url(step.url, state)
            async with self._window(self._write_scope(state, step, path), state):  # a replay's (rescue.window)
                nav = await guarded(d.navigate(url), "act")
            self._check_signal(nav.signal, expected=f"the page at {url}")
            return {"url": nav.url, "status": nav.status, "signal": str(nav.signal)}
        if t == "pause":
            return await self._pause(step, control)
        if t == "wait_for":
            return await self._wait_for(step, state)
        if t == "readback":
            return await self._readback_step(step, path, state)
        if t == "branch":
            return {"taken": await self._branch(step, path, state)}
        if t == "assert_identity":
            return {"url": await d.current_url(), "identity": await self._identity(step, state)}
        if t == "preflight":
            return {"url": await d.current_url(), "preflight": await self._preflight(step, state)}
        if t == "extract":
            return await self._extract(step, state, path)
        if t == "read_json":
            return await self._read_json(step, path, state, control)
        if t == "for_each":
            items = self._loop_items(step, state)
            return {"iterations": len(items)}
        if t == "scroll_to":
            locs = self._locs(step, state)
            el, matched = await self._find(locs, step.timeout_ms, state)
            async with self._window(self._write_scope(state, step, path, matched), state):  # rescue.window
                await guarded(d.scroll_to(el), "act", locs[matched])
            return {"url": await d.current_url(), **self._matched(locs, matched)}
        return await self._action(step, path, state)

    async def _pause(self, step: Any, control: RunControl) -> dict[str, Any]:
        """A random pause between min_ms and max_ms, in pieces of a second so a stop lands soon."""
        ms = self.rng.randint(step.min_ms, step.max_ms)
        remaining = ms / 1000
        while remaining > 0:
            control.check()
            chunk = min(remaining, 1.0)
            await self.clock.sleep(chunk)
            remaining -= chunk
        return {"slept_ms": ms}

    async def _wait_for(self, step: Any, state: ExecState) -> dict[str, Any]:
        d = state.driver
        locs = self._locs(step, state)
        matched = 0
        if step.state == "visible":
            _, matched = await self._find(locs, step.timeout_ms, state)
        elif step.state == "gone" and len(locs) > 1:
            await self._wait_all_gone(locs, step.timeout_ms, state)
        elif step.state == "gone":
            await self._wait_gone(d, locs[0], step.timeout_ms)
        elif len(locs) > 1:  # any: read the one that is there
            matched = await self._present(locs, state)
        loc = locs[matched]
        out: dict[str, Any] = {"url": await d.current_url(), **self._matched(locs, matched, step.state != "gone")}
        if step.save_as:
            st = await guarded(d.read_state(loc), "find", loc)
            out["vars"] = {step.save_as: clip(st.model_dump(), max_str=300)}
        return out

    async def _readback_step(self, step: Any, path: str, state: ExecState) -> dict[str, Any]:
        """A readback step on its own: it fails when what it reads is not so."""
        d = state.driver
        locs = self._locs(step, state) if getattr(step, "alternates", None) else []
        matched = await self._present(locs, state) if locs else 0
        if matched:  # the readback reads the element that is there
            step = step.model_copy(update={"locator": locators_of(step)[matched]})
        rb = await self._readback(step, None, path, state)
        if rb["passed"] is False:
            f = StepFailure("readback_failed", f"readback failed: {rb['check_text']}", acted=False,
                            locator=rb["_locator"], expected=rb["expected"], found=rb["found"],
                            readback=public_readback(rb))
            f.page_missing = rb.get("http_status") is not None  # its page did not load (rescue.own_proof, T13)
            raise f
        if static_path(path) in getattr(state, "held_before", ()):  # it held already before a step a rescue moved
            rb = proves_nothing(rb)
        out = {"url": await d.current_url(), "readback": public_readback(rb), "_check": rb["_check"],
               **self._matched(locs, matched)}
        if rb["passed"] is True and await self._own_after(step, path, state):
            out["readback"]["own"] = True  # this run's own proof (rescue.own_proof)
        if step.save_as and step.locator is not None:
            st = await guarded(d.read_state(self._loc(step.locator, state)), "find", step.locator)
            out["vars"] = {step.save_as: clip(st.model_dump(), max_str=300)}
        elif step.save_as:  # a url readback saves the page it proved (a permalink: `post.url`)
            # found only when it proved it: one that could not be checked (passed None) saves the
            # page as not found, so missing proof never reads as a proved permalink
            proved = rb["passed"] is True
            out["vars"] = {step.save_as: {"url": out["url"], "found": proved, "count": int(proved)}}
        return out

    async def _action(self, step: Any, path: str, state: ExecState) -> dict[str, Any]:
        """An input step. Its inline readback is resolved (params filled in, patterns checked) before it
        acts, and run after: the action ran either way, so a failed readback fails with acted=True."""
        d = state.driver
        t = step.type
        locs = self._locs(step, state) if step.locator is not None else []
        loc = locs[0] if locs else None
        check = self._resolve(step.readback, loc, path, state) if step.readback is not None else None
        el, matched = await self._find(locs, step.timeout_ms, state) if locs else (None, 0)
        await self._added_gate(state, step, path)  # a step a fix added: the element checks first (rescue.goes_on)
        await self._rescued_before_act(state, path)  # a rescued run's recording: the page this acts on (runner.trail)
        if matched:
            loc = locs[matched]
            if check is not None and step.readback.locator is None:  # it reads the element that matched
                check = self._resolve(step.readback, loc, path, state)
        held = await self._relocated_gate(state, step, path, matched, loc, check)  # rescue.goes_on
        state.last_found = loc  # a rescue brief ranks what sits beside it first (rescue.brief)
        if check is not None and check.url is None and matched >= state.relocated.get(static_path(path), len(locs) + 1):
            # its own readback, read before it acted: when it reads the element it acts on (no locator), any element
            # of that kind may meet it (a toggle turns pressed), so it is the run's own proof only when it also names
            # what the run entered; else it proves nothing (review R5, now held by D7.2: rescue.own_proof)
            itself = step.readback.locator is None
            if itself and not names_entered(step.readback, state):
                held = True
            elif held is False:
                state.own_paths.add(static_path(path))  # it did not hold before it acted (rescue.own_proof)
        held = held or static_path(path) in state.held_before
        scope = self._write_scope(state, step, path, matched)
        if scope is not None and scope.why == "commit":
            await self._commit_sends_once(state, path, loc)  # R7.1: no recorded shape, one control sends the form
        if scope is not None and scope.why in ("commit", "flow_commit"):
            await self._form_holds(state, path)  # R7.2: the form as it was before the first rescue step
        await self._form_before(state, scope.why if scope is not None else None)
        async with self._window(scope, state):  # rescue.window, D7.1
            sent = await self._act(step, state, el, loc, path)
        out = {"acted": True, "url": await guarded(d.current_url(), "act", loc), **self._matched(locs, matched)}
        if t in ("type", "fill") and sent:
            out["sent"] = True  # the page acted on what was entered by itself: it may have published (execution.submits)
        if t in ("type", "fill") and state.last_held is not None:  # what the field held right after (runner.inputs)
            out["held"] = held_digest(state.last_held)
            if not state.last_held:
                out["emptied"] = True
        if check is not None:
            try:
                rb = await self._run_resolved(check, state)
            except Exception as e:
                raise StepFailure("readback_error", f"the action ran, but its readback could not run: "
                                  f"{type(e).__name__}: {e}", acted=True) from e
            if rb["passed"] is False:
                raise StepFailure("readback_failed", f"the action ran, but its readback failed: {rb['check_text']}",
                                  acted=True, locator=rb["_locator"], expected=rb["expected"],
                                  found=rb["found"], readback=public_readback(rb))
            rb = proves_nothing(rb) if held else rb
            out["readback"] = public_readback(rb)
            if rb["passed"] is True and await self._own_after(step.readback, path, state):
                out["readback"]["own"] = True  # this run's own proof (rescue.own_proof)
            out["_check"] = rb["_check"]
        return out

    async def _act(self, step: Any, state: ExecState, el: Any, loc: Locator | None, path: str) -> bool:
        """The input itself. True when a fill or a type was acted on by the page on its own (runner.inputs)."""
        d, t = state.driver, step.type
        state.last_held = None
        if t == "click":
            await guarded(d.click(el), "act", loc)
        elif t in ("type", "fill"):
            before = await guarded(d.current_url(), "find", loc)
            text = self._value(step, state, "text")
            typed = t == "type" and path not in state.refill  # a password typed again is cleared first (T17)
            await guarded(d.type(el, text) if typed else d.fill(el, text), "act", loc)
            return await self._entered_alone(state, step, loc, before, text)  # runner.inputs
        elif t == "select":
            await guarded(d.select(el, self._value(step, state, "option")), "act", loc)
        elif t == "upload":
            await guarded(d.upload(el, self._value(step, state, "param")), "act", loc)
        elif t == "press":
            await guarded(d.press(step.key, el), "act", loc)
        else:  # pragma: no cover - the model validates step types
            raise StepFailure("invalid", f"unknown step type {t}")
        return False

    @staticmethod
    def _matched(locs: list[Locator], matched: int, found: bool = True) -> dict[str, int]:
        """`matched` for the journal: only a step with alternates has it (runner.alternates)."""
        return {"matched": matched} if len(locs) > 1 and found else {}

    def _check_signal(self, signal: Signal, *, expected: str) -> None:
        if signal == Signal.RATE_LIMITED:
            raise StepFailure("rate_limited", "the site is rate limiting this lane; retrying later",
                              acted=False, transient=True, expected=expected, found=str(signal))
        if signal in NEEDS_YOU:
            raise StepFailure(SIGNAL_CODES[signal], f"needs you: {NEEDS_YOU[signal]}", acted=False,
                              expected=expected, found=str(signal))

    async def _wait_gone(self, d: FlowDriver, loc: Locator, timeout_ms: int) -> None:
        deadline = self.clock.monotonic() + timeout_ms / 1000
        while True:
            st = await guarded(d.read_state(loc), "find", loc)
            if st.count == 0:
                return
            if self.clock.monotonic() >= deadline:
                raise StepFailure("timeout", f"{loc.describe()} did not go away", acted=False, transient=True,
                                  locator=loc, expected="no match", found=f"{st.count} matches")
            await self.clock.sleep(self.poll_s)

    def _resolve(self, spec: Any, default_locator: Locator | None, path: str, state: ExecState) -> ResolvedCheck:
        try:
            loc = spec.locator.render(state.scope) if spec.locator is not None else default_locator
            cond = spec.condition.render(state.scope)
        except (TemplateError, ValueError) as e:
            raise StepFailure("missing_param", str(e), acted=False) from e
        url = self._url(spec.url, state) if spec.url else None
        if loc is None and cond.kind != "url":
            raise StepFailure("invalid", "the readback has no target", acted=False)
        if loc is not None:
            check_patterns(loc)
        if cond.matches is not None:
            check_pattern(cond.matches, "the readback's pattern")
        return ResolvedCheck(path=path, locator=loc if cond.kind != "url" else None, condition=cond,
                             url=url, timeout_ms=spec.timeout_ms)

    async def _readback(self, spec: Any, default_locator: Locator | None, path: str, state: ExecState) -> dict:
        return await self._run_resolved(self._resolve(spec, default_locator, path, state), state)

    async def _run_resolved(self, check: ResolvedCheck, state: ExecState) -> dict:
        """Run a check. The result is what is shown (hidden params read `${name}`); `_check`
        keeps the resolved check verbatim for a later re-check (private step state)."""
        result = await run_check(state.driver, check, self.clock, poll_s=self.poll_s)
        data = clip(result.model_dump(mode="json", exclude={"check"}), max_str=500)
        if state.flow.connector is not None:
            data["found"] = connector_found(check, result.found, result.passed)
        raw = check.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        data["check"] = raw
        data["check_text"] = check.describe()
        data = state.scrub(data)
        data["_locator"] = check.locator
        data["_check"] = raw
        return data

    async def _branch(self, step: BranchStep, path: str, state: ExecState) -> str:
        c = step.if_
        if c.param is not None:
            value = state.scope.get(c.param)
            if c.is_set is not None:
                ok = (value not in (None, "", [], {})) == c.is_set
            elif c.equals is not None:
                ok = value == c.equals
            else:
                ok = bool(value)
            return "then" if ok else "else"
        spec = ReadbackStep(locator=c.locator, condition=c.condition, timeout_ms=0) if c.locator \
            else ReadbackStep(condition=c.condition, timeout_ms=0)
        rb = await self._readback(spec, None, path, state)
        if rb["passed"] is None:
            raise StepFailure("check_unknown", f"the branch condition could not be checked: {rb.get('note')}",
                              acted=False, transient=True, locator=rb["_locator"], expected=rb["expected"])
        return "then" if rb["passed"] else "else"

    # ------------------------------------------------------------ connector steps


    # ------------------------------------------------------------ outcomes

    @staticmethod
    def _final_status(state: ExecState) -> RunStatus:
        """partial once anything may have been published (a flagged write, or any acted input
        step the owner did not mark `publishes: false`), so a re-run is never a blind repeat."""
        return RunStatus.PARTIAL if state.writes_done or state.acted else RunStatus.FAILED

    def _proof(self, state: ExecState, screenshot: str | None = None) -> dict[str, Any]:
        proof = {"readbacks": state.readbacks, "url": state.scrub(state.last_url), "writes": state.writes_done,
                 "acted": state.acted, "screenshot": screenshot}
        if state.baseline_taken:  # a rescue's step acted: is one passed readback this run's own (rescue.own_proof)?
            proof["own"] = any(rb.get("own") and rb.get("passed") is True for rb in state.readbacks)
        elif state.lessons:  # only list fixes, no rescue step acted: the list failed its checks in this run and passed
            proof["own"] = True  # them once the lesson was kept (rescue/lists.py), a check that did not hold, then held (D7.2)
        if state.window_blocked:  # what a write-proof window held back (rescue.window): method, host and path only
            proof["window"] = [{"method": b["method"], "url": state.scrub(b["url"].split("?")[0][:200]),
                                "fails": b["fails"]} for b in state.window_blocked[:10]]
        return proof

    async def _completion_outcome(self, state: ExecState) -> Outcome:
        shot = await self._screenshot(state, "final")
        proof = self._proof(state, shot)
        output = None
        if state.flow.connector is not None:
            output, problems = self._output(state)
            if problems:
                return Outcome("finish", self._final_status(state), proof=proof, error={
                    "code": "output_contract_violation", "problems": state.scrub(problems[:10]),
                    "message": ("the run's result does not match the connector's output contract (the site may "
                                f"have changed shape): {state.scrub('; '.join(problems[:5]))}")})
        elif state.flow.outputs:
            from openajar.runner.flowoutput import plain_output

            output, problems = plain_output(state, self.clock.now().isoformat())
            if problems:
                return Outcome("finish", self._final_status(state), proof=proof, lessons=state.lessons or None,
                               error={"code": "output_contract_violation", "message": problems[0]})
        outcome = self._verdict(state, proof)
        outcome.lessons = state.lessons or None
        plain_proof = output is not None and state.flow.connector is None and bool(output.get("checked"))
        if output is not None and not state.readbacks and not state.acted and not state.writes_done and (
                state.flow.connector is not None or plain_proof):
            # a read operation: the typed output, read from the page and checked against the
            # contract (a plain flow: every list it returns passed its checks), is the proof
            outcome.status, outcome.reason = RunStatus.SUCCEEDED_VERIFIED, None
        if state.meta.get("signed_out") and outcome.status == RunStatus.SUCCEEDED_VERIFIED:
            proof["public"] = await self._signed_out(state)
            if not signed_out.passed(proof["public"]):
                outcome.status, outcome.recheck = RunStatus.SUCCEEDED_UNVERIFIED, True
                outcome.reason = signed_out.reason(proof["public"])
        outcome.output = output
        return outcome

    async def _signed_out(self, state: ExecState) -> dict[str, Any]:
        """The AUD-22 check of a published object, after its live readback passed (see
        openajar.runner.signed_out). The url and text go to the private step state for re-checks."""
        check, problem = signed_out.resolve(state.meta["signed_out"], state.scope, state.flow.domain)
        if check is None:
            return state.scrub(signed_out.record(None, note=problem, clock=self.clock))
        if state.journal is not None:
            state.journal.store.put_step_state(state.run.id, signed_out.CHECK_PATH, check)
        return state.scrub(await signed_out.run(state.driver, check, self.clock))

    @staticmethod
    def _verdict(state: ExecState, proof: dict[str, Any]) -> Outcome:
        rbs = state.readbacks
        if not rbs:
            return Outcome("finish", RunStatus.SUCCEEDED_UNVERIFIED, proof=proof,
                           reason="the flow declares no readback, so nothing confirms the effect")
        unknown = [rb for rb in rbs if rb.get("passed") is None]
        if unknown:
            # a later re-check can only run readbacks that know which page to load
            recheck = all(rb.get("check", {}).get("url") for rb in unknown)
            notes = "; ".join(rb.get("note") or "could not be checked" for rb in unknown)
            return Outcome("finish", RunStatus.SUCCEEDED_UNVERIFIED, proof=proof, recheck=recheck,
                           reason=f"actions reported ok, but {len(unknown)} readback(s) could not be checked: {notes}")
        return Outcome("finish", RunStatus.SUCCEEDED_VERIFIED, proof=proof)

    async def _failure_outcome(self, f: StepFailure, state: ExecState) -> Outcome:
        """What a failed step ends in; a failure a rescue can answer (rescue.stop.rescuable) also offers to
        wait at the step, with what it would have ended in as the fallback."""
        outcome = await self._settled_outcome(f, state)
        outcome.lessons = state.lessons or None  # what the run learned before it failed: kept as a repair
        if self.rescue_gate is None or not rescue_stop.rescuable(f, state, outcome) or not self.rescue_gate(state.run):
            return outcome
        return await rescue_stop.offer(f, state, outcome)

    async def _settled_outcome(self, f: StepFailure, state: ExecState) -> Outcome:
        err = state.unread(f.to_dict())
        if f.code in ("preflight_mismatch", "already_current") and state.acted == 0:
            discarded = await self._discard(state)
            if discarded:
                err["discard"] = discarded
        proof = state.unread(self._proof(state, f.screenshot))
        if f.hold:
            return Outcome("finish", self._final_status(state), error=err, proof=proof, hold_reason=f.hold)
        if f.signal is not None:  # never a retry: the lane is resting or waits for a person
            return Outcome("finish", self._final_status(state), error=err, proof=proof, signal=f.signal)
        if f.code == "approval_pending":
            return Outcome("park", approval_id=f.approval_id, reason=f.message, proof=proof)
        if f.code in HOLDS and f.acted is not True:
            return Outcome("defer", reason=f.message, hold=HOLDS[f.code])
        status = self._final_status(state)
        if f.code == "denied":
            return Outcome("finish", status, error=err, proof=proof)
        if state.flow.connector is not None and f.code in CONTRACT_CAUSES and not f.transient and status == RunStatus.FAILED:
            # the site changed shape before anything could publish: the operation is broken,
            # not the run; health holds its schedules and tells the owner once
            err = {**err, "code": "connector_contract_broken", "cause": f.code,
                   "message": f"the site no longer matches the connector at step {f.path} ({f.step_type}), so "
                              f"nothing was posted: {err.get('message')}"}
            return Outcome("finish", status, error=err, proof=proof)
        if state.run.source == TRY_SOURCE and f.code == "rate_limited":  # a try must not go back to a site that said stop
            return Outcome("finish", status, error=err, proof=proof)
        step = step_at(state.flow.steps, f.path)
        if f.transient and (f.acted is False or is_idempotent(step)):
            return Outcome("retry", status, error=err, proof=proof)
        if f.acted is None and not is_idempotent(step):
            err["message"] = (f"step {f.path} ({f.step_type}) failed while acting, so it may or may not have "
                              f"happened: {f.message}. Check the lane, then retry the step, skip it, or fail the run.")
            return Outcome("decide", RunStatus.PARTIAL, error=err, proof=proof, path=f.path)
        return Outcome("finish", status, error=err, proof=proof)


