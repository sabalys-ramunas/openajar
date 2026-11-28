"""A run waiting for a fix (docs/design/rescue.md 4.1, 4.2): the runner's side of the rescue stop.

The executor offers Outcome("rescue") (rescue/stop.py); `rescue_outcome` decides. It applies the fallback,
exactly as before rescue existed, when the run's switch is off, it has no rescues left, or a transient
failure still has retries. Else a proven repair for this version, step and failure is applied without
waiting (`RescueHooks.proven_repair`), or the run takes `waiting_rescue`: not terminal, the lane session
released, the page left as it is, the failed step back to pending, and `run.rescue` holding the brief, the
deadline, the tries left and the error the run ends with if nobody fixes it.

The switch, resolved in this order: the `flow_run` argument or the schedule's setting (both kept as
`run.rescue["asked"]` when the run is queued), the flow's `rescue` field, the node's default
(`rescue_default` for a run an agent or a person started, `rescue_scheduled` for one a schedule started).

- `off`: today's behaviour.
- `caller`: the run waits for run_rescue from a grant that reaches its lane, until `rescue_timeout_s`.
- `pilot`: the hook the pilot registers (`RescueHooks.pilot`) is called with the run and its brief; with
  none registered, the owner gets one notification with the brief and the run waits as for `caller`.

A run that waits too long, gives up or is refused three times ends with its original error (for a
connector flow, connector_contract_broken, so health marks the operation broken only then), with
`rescue_expired`, `rescue_gave_up` or `rescue_refused` added: an old caller sees what it always saw.
A restart keeps a waiting run waiting with its deadline: the state is the run's own row.

Hooks other packages register on `runner.rescue_hooks` (RescueHooks):

    pilot(run: Run, brief: dict) -> None | Awaitable[None]
        package 6: a run in `pilot` mode just started waiting. Fix it with run_rescue as the pilot.
    on_rescued_run_end(run: Run, patch: dict, outcome: RunStatus, brief: dict, pages: list[dict], *, by: dict)
        package 4: a run that had at least one fix applied reached its end (`outcome` is its status).
        `patch` is {flow, base, ops}; `brief` the first stop's brief; `pages` oldest first, as a recording
        holds them (flowtest.RecordedPage {url, outline, after?}): per stop the page at the failure, then
        the page when its fix was accepted, scrubbed (hidden params read `${name}`). `by` is {kind:
        caller | pilot | reuse, id}. Called once, from the runner's on_finished hooks. Unset: the runtime
        service "repairs" and its `on_rescued`, which has this signature.
    proven_repair(flow: str, version: str, path: str, code: str) -> {"ops": [...], ...} | list | None
        package 4 (5.3, reuse): before a run waits, "is there a proven repair for this version, step (its
        static path) and failure code?" Unset: the "repairs" service's `reuse_for`. Operations returned
        are applied without waiting, unless they touch a step that may publish or raise the flow's effect:
        then the run waits for a fix as usual.
    ref_locator(ctx, lane: str, ref: str) -> Awaitable[Locator]
        a snapshot ref turned into a structural locator that resolves to exactly that element. The node's
        is node.flow_recorder.structural_locator_for on the lane's page (rescue/tools.py); tests set one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from openajar.core.aio import maybe_await
from openajar.core.errors import InvalidRequest, NotFound
from openajar.core.models import RunKind, RunStatus
from openajar.runner.execution import Journal, Outcome
from openajar.runner.records import Run
from openajar.runner.rescue import brief as briefs
from openajar.runner.rescue.patch import PatchRefused, apply, raises_effect, touches_publishing_step
from openajar.runner.rescue.stop import MODES, patched
from openajar.runner.run_rules import started_by_schedule
from openajar.runner.steps import static_path
from openajar.runner.util import Clock, parse_dt

if TYPE_CHECKING:
    from openajar.runner.flows import FlowService
    from openajar.runner.store import RunnerStore

log = logging.getLogger("openajar.runner")

DEFAULT_TIMEOUT_S = 15 * 60
MAX_RESCUES = 3  # stops per run
MAX_TRIES = 3  # refused fixes per stop
ENDS = {"expired": "rescue_expired", "gave_up": "rescue_gave_up", "refused": "rescue_refused",
        "denied": "rescue_denied", "cancelled": "rescue_cancelled"}


@dataclass
class RescueHooks:
    """What other packages register (the module's docstring has each signature)."""

    pilot: Callable[[Run, dict[str, Any]], Any] | None = None
    on_rescued_run_end: Callable[..., Any] | None = None
    proven_repair: Callable[..., list[dict[str, Any]] | None] | None = None
    ref_locator: Callable[[Any, str, str], Awaitable[Any]] | None = None


async def _dismiss_step(driver: Any, step: dict[str, Any], scope: dict[str, Any], clock: Any) -> None:
    from openajar.core.locator import Locator

    kind = step.get("type")
    loc = Locator.model_validate(step["locator"]).render(scope) if step.get("locator") else None
    timeout = int(step.get("timeout_ms") or 5000)
    if kind == "click" and loc is not None:
        await driver.click(await driver.find(loc, timeout_ms=timeout))
    elif kind == "press":
        await driver.press(step.get("key") or "Escape", await driver.find(loc, timeout_ms=timeout) if loc else None)
    elif kind == "wait_for" and loc is not None:
        await driver.find(loc, timeout_ms=timeout)
    elif kind == "pause":
        await clock.sleep(min(int(step.get("min_ms") or 0), 5000) / 1000)


def page_key(n: int, which: str) -> str:
    """The private step_state path that keeps a stop's page outline (never shown, never a step's path)."""
    return f"rescue.{n}.{which}"


class RescueMixin:
    """The rescue side of RunnerService (openajar.runner.runner)."""

    rescue_default: str = "caller"
    rescue_scheduled: str = "pilot"
    rescue_timeout_s: float = DEFAULT_TIMEOUT_S
    if TYPE_CHECKING:  # what RunnerService gives the mixin
        store: RunnerStore
        flows: FlowService
        clock: Clock
        executors: dict[RunKind, Any]
        on_finished: list[Callable[[Run], Any]]
        max_attempts: int
        approval_timeout_s: float
        _background: set[asyncio.Task]
        _wake: asyncio.Event

        def _emit(self, run: Run) -> None: ...
        def _notify(self, title: str, body: str, *, level: str = "warning", data: dict | None = None) -> None: ...
        def _pace_release(self, run: Run) -> None: ...
        async def _consume(self, approval_id: str | None) -> bool | None: ...
        def lane_session(self, lane: str) -> AbstractAsyncContextManager[Any]: ...
        def _service(self, name: str) -> Any: ...

    def _rescue_setup(self, *, default: str = "off", scheduled: str = "off",
                      timeout_s: float = DEFAULT_TIMEOUT_S) -> None:
        for mode in (default, scheduled):
            if mode not in MODES:
                raise ValueError(f"rescue mode is one of {', '.join(MODES)}, not {mode!r}")
        self.rescue_default, self.rescue_scheduled, self.rescue_timeout_s = default, scheduled, timeout_s
        self.rescue_hooks = RescueHooks()
        self._rescue_locks: dict[str, asyncio.Lock] = {}
        self.on_finished.append(self._rescued_run_ended)
        self.executors[RunKind.FLOW].rescue_gate = self.rescue_allowed

    # ------------------------------------------------------------ the switch

    def rescue_mode(self, run: Run) -> str:
        asked = (run.rescue or {}).get("asked")
        if asked in MODES:
            return asked
        try:
            field = self.flows.get(run.flow_id or "", run.flow_version).definition.rescue
        except NotFound:
            field = None
        if field in MODES:
            return field
        return self.rescue_scheduled if started_by_schedule(run) else self.rescue_default

    def rescue_allowed(self, run: Run) -> bool:
        """The executor's gate: rescue is on for this run and it has stops left."""
        return (run.kind == RunKind.FLOW and self.rescue_mode(run) != "off"
                and int((run.rescue or {}).get("count") or 0) < MAX_RESCUES)

    def rescue_lock(self, run_id: str) -> asyncio.Lock:
        return self._rescue_locks.setdefault(run_id, asyncio.Lock())

    # ------------------------------------------------------------ the stop

    def rescue_outcome(self, run: Run, outcome: Outcome, now: datetime) -> Outcome:
        """The outcome to apply: the fallback, or Outcome("rescue") once the run waits (or goes on under a
        proven repair). `run` is changed in place; dispatch saves it."""
        fallback = outcome.fallback or Outcome("finish", outcome.status, error=outcome.error, proof=outcome.proof)
        if fallback.action == "retry" and run.attempts < self.max_attempts:
            return fallback  # a transient failure retries first, as today
        if not self.rescue_allowed(run) or not outcome.rescue:
            return fallback
        error = dict(fallback.error or {})
        if fallback.action == "retry":  # what it would have ended in once the retries ran out
            error = {**error, "message": f"{error.get('message', 'failed')} (gave up after {run.attempts} attempts)"}
        state = dict(run.rescue or {})
        state["count"] = n = int(state.get("count") or 0) + 1
        info = outcome.rescue
        path = info["path"]
        self.store.put_step_state(run.id, page_key(n, "failure"), {"outline": (info.get("pages") or {}).get("failure")})
        Journal(self.store, run.id, self.clock).reset(path)  # it did not happen: it runs again after the fix
        if self._reuse(run, state, info, now):
            return Outcome("rescue")
        mode = self.rescue_mode(run)
        expires = now + timedelta(seconds=self.rescue_timeout_s)
        needed = self._tried_last(run, info)
        state.update({"mode": mode, "path": path, "expires_at": expires.isoformat(), "tries_left": MAX_TRIES,
                      "error": error, "status": str(fallback.status or RunStatus.FAILED), "refused": [],
                      "needed": needed, "pending": None})
        state["history"] = [*(state.get("history") or []), {"n": n, "path": path, "brief": needed,
                                                            "at": now.isoformat()}]
        state["recording"] = self._start_recording(run)
        run.rescue, run.status, run.error, run.parked_at = state, RunStatus.WAITING_RESCUE, error, now
        run.proof = fallback.proof if fallback.proof is not None else run.proof
        self._pace_release(run)  # a waiting run holds no pace row; it claims one when it goes on
        return Outcome("rescue")

    def _tried_last(self, run: Run, info: dict[str, Any]) -> dict[str, Any]:
        """The brief, with each candidate an earlier fix of this step already tried and that did not hold (its
        run's readback failed, or a person rejected it: RepairService.tried_for) marked as such and put last.
        A run never goes back after a fix's action ran, since it may have published and the steps before it
        would act again: the next run's rescuer gets the remaining candidates first instead."""
        needed = dict(info.get("needed") or {})
        cands = list(needed.get("candidates") or [])
        outline = (info.get("pages") or {}).get("failure") or ""
        tried = getattr(self._service("repairs"), "tried_for", None)
        if not cands or not outline or tried is None:
            return needed
        try:
            found = tried(run.flow_id or "", run.flow_version or "", static_path(info["path"]))
        except Exception:
            log.exception("run %s: the repairs that did not hold could not be read", run.id)
            return needed
        refs = tried_refs(outline, found, {**(run.params or {}), "vars": {}})
        if not refs:
            return needed
        fresh = [c for c in cands if c.get("ref") not in refs]
        stale = [{**c, "why": f"tried before: repair {refs[c['ref']]} did not hold"} for c in cands if c.get("ref") in refs]
        needed["candidates"] = fresh + stale
        return needed

    def _reuse(self, run: Run, state: dict[str, Any], info: dict[str, Any], now: datetime) -> bool:
        """A proven repair for this version, step and failure (package 4's provider): applied with no wait."""
        provider = self.rescue_hooks.proven_repair or getattr(self._service("repairs"), "reuse_for", None)
        if provider is None:
            return False
        code = str(((info.get("needed") or {}).get("error") or {}).get("code"))
        try:
            found = provider(run.flow_id or "", run.flow_version or "", static_path(info["path"]), code)
            ops = (found or {}).get("ops") if isinstance(found, dict) else found
            if not ops:
                return False
            fv = self.flows.get(run.flow_id or "", run.flow_version)
            before = patched(fv.definition, run)
            after = apply(before, list(ops))
            if touches_publishing_step(before, list(ops), fv.owner_saved) or \
                    raises_effect(before, after, owner_saved=fv.owner_saved) is not None:
                return False  # a person says yes to those: the run waits as usual
        except (PatchRefused, InvalidRequest, NotFound):
            return False
        except Exception:
            log.exception("run %s: the proven repair provider failed", run.id)
            return False
        self.commit_fix(run, state, list(ops), {"kind": "reuse", "by": "repair", "at": now.isoformat()}, info["path"])
        run.status, run.not_before = RunStatus.QUEUED, None
        return True

    def rescue_waiting(self, run: Run) -> None:
        """After a run started waiting (saved): the pilot's hook, or one notification to the owner."""
        state = run.rescue or {}
        brief = self.rescue_brief(run)
        if state.get("mode") == "pilot" and self.rescue_hooks.pilot is not None:
            self._background_call(self.rescue_hooks.pilot, run, brief)
            return
        if state.get("mode") == "pilot":  # one notification per flow per breakage, as the pilot's own fallback
            from openajar.runner.rescue.notice import notify_once

            notify_once(self.store, self._notify, brief, "no rescuer is registered", ended=False)

    def _background_call(self, fn: Callable[..., Any], *args: Any) -> None:
        async def call() -> None:
            try:
                await maybe_await(fn(*args))
            except Exception:
                log.exception("rescue hook failed")

        try:
            task = asyncio.get_running_loop().create_task(call())
        except RuntimeError:
            asyncio.run(call())
            return
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # ------------------------------------------------------------ the brief as shown

    def rescue_brief(self, run: Run) -> dict[str, Any]:
        state = run.rescue or {}
        if not state.get("needed"):
            return {}
        return briefs.finish(state["needed"], tries_left=int(state.get("tries_left") or 0),
                             expires_at=str(state.get("expires_at")), mode=str(state.get("mode")))

    def rescue_view(self, run: Run) -> dict[str, Any] | None:
        """What describe() shows under `rescue`: the brief while it waits, what was fixed after."""
        state = run.rescue or {}
        if run.status == RunStatus.WAITING_RESCUE:
            return self.rescue_brief(run)
        fixes = [h["fix"]["kind"] for h in state.get("history") or [] if h.get("fix")]
        if state.get("pending") and run.status == RunStatus.WAITING_APPROVAL:
            return {"waiting_for": "a person's yes to the fix", "fix": state["pending"].get("card")}
        return {"fixes": fixes, "ops": len((run.patch or {}).get("ops") or [])} if fixes else None

    # ------------------------------------------------------------ fixes, refusals and ends

    def commit_fix(self, run: Run, state: dict[str, Any], ops: list[dict[str, Any]], fix: dict[str, Any],
                   path: str) -> None:
        """Add a fix's operations to the run's patch and record it; the run goes on from the failed step."""
        patch = dict(run.patch or {"flow": run.flow_id, "base": run.flow_version, "ops": []})
        patch["ops"] = [*patch.get("ops", []), *ops]
        history = list(state.get("history") or [])
        if history and history[-1].get("path") == path and not history[-1].get("fix"):
            history[-1] = {**history[-1], "fix": {**fix, "ops": ops}}
        else:
            history.append({"n": state.get("count"), "path": path, "fix": {**fix, "ops": ops}})
        self._stop_recording(run, state)
        state.update({"history": history, "needed": None, "pending": None, "refused": [], "resume_at": path})
        run.patch, run.rescue, run.error, run.attempts = patch, state, None, 0
        run.not_before, run.finished_at = None, None

    def end_rescue(self, run: Run, why: str, *, reason: str | None = None, at: datetime | None = None) -> None:
        """The run ends with the error it would have ended in (the caller saves it): `why` is expired,
        gave_up, refused or denied."""
        state = dict(run.rescue or {})
        self._stop_recording(run, state)
        error = {**(state.get("error") or {"code": "internal", "message": "the run stopped at a broken step"}),
                 ENDS[why]: True}
        if reason:
            error["rescue_reason"] = reason[:300]
        history = list(state.get("history") or [])
        if history:
            history[-1] = {**history[-1], "end": why}
        state.update({"needed": None, "pending": None, "history": history})
        run.rescue, run.error = state, error
        run.status = RunStatus(state.get("status") or RunStatus.FAILED)
        run.finished_at, run.not_before = at or self.clock.now(), None

    async def poll_rescues(self) -> int:
        """End the runs whose time to be rescued ran out (also right after a restart)."""
        now = self.clock.now()
        n = 0
        for run in self.store.list_runs(status=RunStatus.WAITING_RESCUE, limit=500, oldest_first=True):
            expires = parse_dt((run.rescue or {}).get("expires_at"))
            if expires is None or expires > now:
                continue
            async with self.rescue_lock(run.id):
                self.end_rescue(run, "expired", at=now)
                if self.store.save_run(run, expect={RunStatus.WAITING_RESCUE}):
                    self._emit(run)
                    n += 1
        return n

    def expired(self, run: Run) -> bool:
        expires = parse_dt((run.rescue or {}).get("expires_at"))
        return expires is not None and expires <= self.clock.now()

    def refuse_fix(self, run: Run, message: str) -> Run:
        """A fix that cannot be applied spends a try and the run keeps waiting; with no try left it ends with
        its original error. Raises InvalidRequest when the run changed meanwhile."""
        state = dict(run.rescue or {})
        state["tries_left"] = left = max(0, int(state.get("tries_left") or 0) - 1)
        state["refused"] = [*(state.get("refused") or []), message[:300]][-MAX_TRIES:]
        run.rescue = state
        if left == 0:
            self.end_rescue(run, "refused", reason=message)
        self._save_waiting(run)
        return run

    def accept_fix(self, run: Run, ops: list[dict[str, Any]], fix: dict[str, Any], *,
                   page: str | None = None, done: tuple[str, ...] | list[str] = ()) -> Run:
        """The fix goes in the run's patch and the run is due now: it goes on from the failed step. `done`: the
        journal paths of inserted steps the rescuer already did on the page (a recorded insert): not run again."""
        state = dict(run.rescue or {})
        n = int(state.get("count") or 0)
        self.store.put_step_state(run.id, page_key(n, "fix"), {"outline": page})
        journal = Journal(self.store, run.id, self.clock)
        for path in done:
            journal.skip(path, result={"done_by": "the rescuer, on the page, before the run went on"})
        self.commit_fix(run, state, ops, fix, str(state.get("path")))
        run.status = RunStatus.QUEUED
        self._save_waiting(run)
        self._wake.set()
        return run

    def park_fix(self, run: Run, pending: dict[str, Any], approval_id: str, *, page: str | None = None) -> Run:
        """A fix that waits for a person's yes: the run parks on the approval like any run (approvals.py);
        a yes applies the fix and the run goes on, a no ends it with its original error."""
        state = dict(run.rescue or {})
        n = int(state.get("count") or 0)
        self.store.put_step_state(run.id, page_key(n, "fix"), {"outline": page})
        state["pending"] = pending
        run.rescue, run.status, run.approval_id = state, RunStatus.WAITING_APPROVAL, approval_id
        run.parked_at, run.authorized, run.auto = self.clock.now(), False, False
        self._save_waiting(run)
        return run

    def _save_waiting(self, run: Run) -> None:
        if not self.store.save_run(run, expect={RunStatus.WAITING_RESCUE}):
            raise InvalidRequest(f"run {run.id} is no longer waiting for a fix; read it again with run_status")
        self._emit(run)

    async def resolve_fix_wait(self, run: Run, state: str | None) -> int:
        """approvals._resolve_wait for a run whose fix waits for a person (`run.rescue.pending`)."""
        from openajar.runner.run_rules import APPROVED, CONSUMED, DENIED, EXPIRED

        now = self.clock.now()
        pending = dict((run.rescue or {}).get("pending") or {})
        if state in APPROVED and await self._consume(run.approval_id) is False:
            state = "consumed"
        if state in APPROVED:
            rescue = dict(run.rescue or {})
            self.commit_fix(run, rescue, pending.get("ops") or [], {**(pending.get("fix") or {}), "approved": True},
                            str(pending.get("path") or rescue.get("path")))
            run.status, run.authorized, run.auto = RunStatus.QUEUED, True, False
            if pending.get("interruption"):
                await self.run_interruption_now(run, pending["interruption"], quiet=True)
        elif state in DENIED | EXPIRED | CONSUMED or (
                run.parked_at and (now - run.parked_at).total_seconds() > self.approval_timeout_s):
            self.end_rescue(run, "denied", reason="the owner did not say yes to the fix", at=now)
        else:
            return 0
        if self.store.save_run(run, expect={RunStatus.WAITING_APPROVAL}):
            self._emit(run)
            self._wake.set()
            return 1
        return 0

    async def run_interruption_now(self, run: Run, interruption: dict[str, Any], *, quiet: bool = False) -> bool:
        """A dismiss runs its interruption once at the fix (4.4): when `when` is on the page, its steps run on
        the lane. False when it was not there. A failure raises FixRefused, or is logged when `quiet`."""
        from openajar.core.locator import Locator
        from openajar.runner.rescue.fixes import FixRefused

        scope = {**run.params, "vars": {}}
        try:
            async with self.lane_session(run.lane or "") as driver:
                when = Locator.model_validate(interruption["when"]).render(scope)
                with contextlib.suppress(Exception):  # a lane an agent drove is reloaded when a flow takes it
                    await driver.find(when, timeout_ms=5000)  # (LaneGuard.flow): let it load; read_state decides
                if (await driver.read_state(when)).count == 0:
                    return False
                for step in interruption.get("steps") or []:
                    await _dismiss_step(driver, step, scope, self.clock)
            return True
        except Exception as e:
            if quiet:
                log.info("run %s: the dismiss did not run at the fix: %s", run.id, e)
                return False
            raise FixRefused(f"pressing it on the page failed: {type(e).__name__}: {e}"[:300]) from e

    # ------------------------------------------------------------ the recording a recorded insert takes

    def _recorder(self) -> Any:
        return getattr(self.flows, "recorder", None)

    def _start_recording(self, run: Run) -> bool:
        """Record what the rescuer does on the lane with browser_act from the stop on (insert, recorded:
        true), unless the lane records already (then that recording is someone else's)."""
        rec = self._recorder()
        if rec is None or not run.lane or rec.active(run.lane):
            return False
        rec.start(run.lane, {"kind": "rescue", "id": run.id})
        return True

    def take_recording(self, run: Run) -> list[dict[str, Any]]:
        """The actions recorded on the lane since the stop (the recording goes on until the fix ends it)."""
        rec = self._recorder()
        got = self.store.get_recording(run.lane) if rec is not None and run.lane else None
        if not (run.rescue or {}).get("recording") or got is None or (got["principal"] or {}).get("id") != run.id:
            return []
        return list(got["events"] or [])

    def _stop_recording(self, run: Run, state: dict[str, Any]) -> None:
        if not state.get("recording") or not run.lane:
            return
        got = self.store.get_recording(run.lane)
        if got is not None and (got["principal"] or {}).get("id") == run.id:
            self.store.delete_recording(run.lane)
        state["recording"] = False

    # ------------------------------------------------------------ the end of a rescued run

    def _rescued_run_ended(self, run: Run) -> None:
        """on_finished: a run with at least one fix applied tells the repairs service (package 4) once."""
        hook = self.rescue_hooks.on_rescued_run_end or getattr(self._service("repairs"), "on_rescued", None)
        state = run.rescue or {}
        if hook is None or not (run.patch or {}).get("ops"):
            return
        private = self.store.step_states(run.id)
        stops = [h for h in state.get("history") or [] if h.get("n")]
        pages: list[dict[str, Any]] = []
        from openajar.runner.trail import fixed_page, rescued_pages

        met = fixed_page(private)  # the page as the run met it after its last fix: what that fix left
        for h in stops:  # the page at each failure, then the page after its fix (flowtest.RecordedPage)
            url = (h.get("brief") or {}).get("url") or "about:blank"
            fix = h.get("fix") or {}
            for which, after in (("failure", None), ("fix", fix_after(fix))):
                outline = (private.get(page_key(h["n"], which)) or {}).get("outline")
                page_url = url
                if which == "fix" and h is stops[-1] and met is not None:
                    outline, page_url = met["outline"], met.get("url") or url
                if outline:
                    pages.append({"url": page_url, "outline": outline, **({"after": after} if after else {})})

        later = rescued_pages(private)  # what the run saw after its fixes, so the repair's test case can pass
        if pages and later and pages[-1].get("after") and pages[-1].get("after") == later[0].get("after"):
            pages.pop()  # the run's own interruption made the dismiss's press: its page is the one after it
        pages += later
        first: dict[str, Any] = next((h.get("brief") for h in stops if h.get("brief")), {}) or {}
        last_fix: dict[str, Any] = next((h["fix"] for h in reversed(stops) if h.get("fix")), {})
        by = {"kind": "reuse" if last_fix.get("kind") == "reuse" else str(state.get("mode") or "caller"),
              "id": last_fix.get("by"),
              **(state.get("by") or {})}  # the pilot's own (its model, cost_usd, tokens, turns: RunnerPort.spent)
        self._background_call(lambda: hook(run, run.patch, run.status, first, pages, by=by))


def tried_refs(outline: str, tried: list[dict[str, Any]], scope: dict[str, Any]) -> dict[str, str]:
    """{ref: repair id} for the outline's elements a tried locator finds (rendered with the run's params)."""
    from openajar.core.locator import Locator
    from openajar.node.locate import AnchorProblem, Outline, OutlineCannotTell, matches_in

    page = Outline.parse(outline)
    out: dict[str, str] = {}
    for t in tried:
        try:
            loc = Locator.model_validate(t.get("locator")).render(scope)
            hits = matches_in(page, loc)
        except (ValueError, AnchorProblem, OutlineCannotTell):  # a locator the outline cannot place says nothing
            continue
        for i in hits[:3]:
            ref = page.nodes[i].ref
            if ref:
                out.setdefault(ref, str(t.get("id")))
    return out


def fix_after(fix: dict[str, Any]) -> str:
    """What the recording says led to the page after a fix. A dismiss's press is named as the replay names the
    click its interruption makes (`click button "Reject all"`), so a replay that meets the same dialog goes on to
    that page (a modal dialog hides the page under it from the outline); any other fix is only a note."""
    kind = str(fix.get("kind") or "none")
    if kind == "dismiss":
        for op in reversed(fix.get("ops") or []):
            steps = (op.get("interruption") or {}).get("steps") or [] if op.get("op") == "add_interruption" else []
            loc = next((s.get("locator") for s in steps if s.get("type") == "click" and s.get("locator")), None)
            if loc and loc.get("role"):
                return f'click {loc["role"]} "{loc["name"]}"' if loc.get("name") else f'click {loc["role"]}'
            if loc and loc.get("css"):
                return f"click css {loc['css']}"
    return f"the fix: {kind}"

