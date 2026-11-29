"""A run waiting for a fix (docs/design/rescue.md 4.1, 4.2): the runner's side of the rescue stop.

The executor offers Outcome("rescue") (rescue/stop.py); `rescue_outcome` decides. It applies the fallback,
exactly as before rescue existed, when the run's switch is off, it has no rescues left, or a transient
failure still has retries. Else a proven repair for this version, step and failure is applied without
waiting (`RescueHooks.proven_repair`), or the run takes `waiting_rescue`: not terminal, the lane session
released, the page left as it is, the failed step back to pending, and `run.rescue` holding the brief, the
deadline, the tries left and the error the run ends with if nobody fixes it.

The switch, resolved in this order: the `flow_run` argument or the schedule's setting (both kept as
`run.rescue["asked"]` when the run is queued), the flow's `rescue` field, the node's default
(`rescue_default` for a run an agent or a person started, `rescue_scheduled` for one nobody waits on: a
schedule, a watch, a webhook, an event route, a workflow's step or an agenda entry, run_rules.unattended).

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
        are applied without waiting, once their elements pass the element checks on the page at the stop
        (rescue/fix_checks.py), whatever step they touch; nobody is asked (D6). A repair whose elements fail
        a check is not applied, and the run waits for a fix as usual.
    ref_locator(ctx, lane: str, ref: str) -> Awaitable[Locator]
        a snapshot ref turned into a structural locator that resolves to exactly that element. The node's
        is node.flow_recorder.structural_locator_for on the lane's page (rescue/tools.py); tests set one.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from openajar.core.aio import maybe_await
from openajar.core.errors import InvalidRequest, NotFound
from openajar.core.models import Effect, RunKind, RunStatus
from openajar.runner.execution import Journal, Outcome
from openajar.runner.records import Run
from openajar.runner.rescue import brief as briefs
from openajar.runner.rescue.element_checks import CheckFailed
from openajar.runner.rescue.patch import PatchRefused, apply
from openajar.runner.rescue.stop import MODES, patched
from openajar.runner.run_rules import unattended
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


def page_key(n: int, which: str) -> str:
    """The private step_state path that keeps a stop's page outline (never shown, never a step's path)."""
    return f"rescue.{n}.{which}"


class RescueMixin:
    """The rescue side of RunnerService (openajar.runner.runner)."""

    rescue_default: str = "caller"
    rescue_scheduled: str = "pilot"
    rescue_timeout_s: float = DEFAULT_TIMEOUT_S
    rescue_pay: bool = False  # a flow declared pay or irreversible is rescued only with the node's rescue_pay on (A7)
    rescue_intent: bool = True  # the brief carries the flow's purpose and the step's label (docs/design/intent.md)
    if TYPE_CHECKING:  # what RunnerService gives the mixin
        store: RunnerStore
        flows: FlowService
        clock: Clock
        executors: dict[RunKind, Any]
        on_finished: list[Callable[[Run], Any]]
        max_attempts: int
        _background: set[asyncio.Task]
        _wake: asyncio.Event

        def _emit(self, run: Run) -> None: ...
        def _notify(self, title: str, body: str, *, level: str = "warning", data: dict | None = None) -> None: ...
        def _pace_release(self, run: Run) -> None: ...
        def lane_session(self, lane: str) -> AbstractAsyncContextManager[Any]: ...
        def _service(self, name: str) -> Any: ...

    def _rescue_setup(self, *, default: str = "off", scheduled: str = "off",
                      timeout_s: float = DEFAULT_TIMEOUT_S, pay: bool = False, intent: bool = True) -> None:
        for mode in (default, scheduled):
            if mode not in MODES:
                raise ValueError(f"rescue mode is one of {', '.join(MODES)}, not {mode!r}")
        self.rescue_default, self.rescue_scheduled, self.rescue_timeout_s = default, scheduled, timeout_s
        self.rescue_pay, self.rescue_intent = pay, intent
        self.rescue_hooks = RescueHooks()
        self._rescue_locks: dict[str, tuple[asyncio.Lock, int]] = {}  # run id -> (its lock, who holds or waits)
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
        return self.rescue_scheduled if unattended(run) else self.rescue_default

    def rescue_allowed(self, run: Run) -> bool:
        """The executor's gate: rescue is on for this run, it has stops left, and its flow is not one whose
        declared effect is pay or irreversible (unless the node's rescue_pay is on: A7)."""
        return (run.kind == RunKind.FLOW and self.rescue_mode(run) != "off"
                and int((run.rescue or {}).get("count") or 0) < MAX_RESCUES and not self.money_flow(run))

    def money_flow(self, run: Run) -> bool:
        """A flow that pays or does what cannot be undone is not fixed on its own by default: it fails as it did
        before rescue existed (docs/design/rescue.md 13, A7). One that declares so (its effect, not the steps': a
        click raising a flow to commit is no payment), and one whose own action steps up to its commit, or the
        commit itself, say they buy or pay (words.MONEY: Buy now, Checkout, Place order...), whatever effect it
        declares or leaves out."""
        if self.rescue_pay:
            return False
        try:
            definition = self.flows.get(run.flow_id or "", run.flow_version).definition
        except NotFound:
            return False
        return definition.effect in (Effect.PAY, Effect.IRREVERSIBLE) or says_it_pays(definition)

    @contextlib.asynccontextmanager
    async def rescue_lock(self, run_id: str) -> AsyncIterator[None]:
        """One fix at a time per run. A run's lock is kept only while someone holds it or waits on it, so
        the runner keeps none for a run nobody is fixing (review R12)."""
        lock, users = self._rescue_locks.get(run_id, (asyncio.Lock(), 0))
        self._rescue_locks[run_id] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            lock, users = self._rescue_locks.get(run_id, (lock, 1))
            if users <= 1:
                self._rescue_locks.pop(run_id, None)
            else:
                self._rescue_locks[run_id] = (lock, users - 1)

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
                      "needed": needed})
        state["history"] = [*(state.get("history") or []), {"n": n, "path": path, "brief": needed,
                                                            "at": now.isoformat()}]
        state["recording"] = self._start_recording(run)
        run.rescue, run.status, run.error, run.parked_at = state, RunStatus.WAITING_RESCUE, error, now
        run.proof = fallback.proof if fallback.proof is not None else run.proof
        self._pace_release(run)  # a waiting run holds no pace row; it claims one when it goes on
        return Outcome("rescue")

    def _tried_last(self, run: Run, info: dict[str, Any]) -> dict[str, Any]:
        """The brief, with each candidate an earlier fix of this step already tried and that did not hold (its
        run's readback failed, or a person rejected it: RepairService.tried_for) marked as such and put last, and
        none this run's own earlier fix of the step moved it onto (the step stopped again there: offering it again
        would have the rescuer pick it again). A run never goes back after a fix's action ran, since it may have
        published and the steps before it would act again: the next run's rescuer gets the remaining candidates
        first instead."""
        needed = dict(info.get("needed") or {})
        outline = (info.get("pages") or {}).get("failure") or ""
        if not needed.get("candidates") or not outline:
            return needed
        scope = {**(run.params or {}), "vars": {}}
        here = static_path(info["path"])
        own = [{"id": "this run", "locator": op.get("locator")} for op in (run.patch or {}).get("ops") or []
               if op.get("op") in ("add_alternate", "set_locator") and static_path(str(op.get("path"))) == here]
        mine = tried_refs(outline, own, scope)
        cands = [c for c in needed["candidates"] if c.get("ref") not in mine]
        needed["candidates"] = cands
        tried = getattr(self._service("repairs"), "tried_for", None)
        if not cands or tried is None:
            return needed
        try:
            found = tried(run.flow_id or "", run.flow_version or "", here)
        except Exception:
            log.exception("run %s: the repairs that did not hold could not be read", run.id)
            return needed
        good = tried_refs(outline, [f for f in found if f.get("proven")], scope)
        refs = {r: rid for r, rid in tried_refs(outline, [f for f in found if not f.get("proven")], scope).items()
                if r not in good}
        if not refs and not good:
            return needed
        held = [{**c, "why": f"proven before: repair {good[c['ref']]} held, until a later run of it failed"}
                for c in cands if c.get("ref") in good]
        fresh = [c for c in cands if c.get("ref") not in refs and c.get("ref") not in good]
        stale = [{**c, "why": f"tried before: repair {refs[c['ref']]} did not hold"} for c in cands if c.get("ref") in refs]
        needed["candidates"] = held + fresh + stale
        return needed

    def _reuse(self, run: Run, state: dict[str, Any], info: dict[str, Any], now: datetime) -> bool:
        """A proven repair for this version, step and failure (package 4's provider): applied with no wait, once
        its elements pass the element checks on the page at the stop (D6, A5)."""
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
            apply(before, list(ops))
            self._reuse_checks(run, before, info, list(ops), owner_saved=fv.owner_saved,
                               publishes=(fv.effect.rank or 0) >= (Effect.COMMIT.rank or 0))
        except CheckFailed as e:
            log.info("run %s: the proven repair is not applied, its element was %s", run.id, e.words())
            return False
        except (PatchRefused, InvalidRequest, NotFound):
            return False
        except Exception:
            log.exception("run %s: the proven repair provider failed", run.id)
            return False
        rid = found.get("id") if isinstance(found, dict) else None
        self.commit_fix(run, state, list(ops), {"kind": "reuse", "by": "repair", "at": now.isoformat(),
                                                **({"repair": rid} if rid else {})}, info["path"])
        run.status, run.not_before = RunStatus.QUEUED, None
        return True

    def _reuse_checks(self, run: Run, before: Any, info: dict[str, Any], ops: list[dict[str, Any]], *,
                      owner_saved: bool, publishes: bool) -> None:
        """The element checks of a fix (rescue/fix_checks.py) on the page the stop read, for a reused repair."""
        from openajar.runner.rescue import fix_checks

        outline = str(info.get("outline") or (info.get("pages") or {}).get("failure") or "")
        scope = fix_checks.run_scope(self.store, run)
        path = static_path(info["path"])
        close = (((info.get("needed") or {}).get("blocking") or {}).get("close") or {}).get("ref")
        page = fix_checks.page_for(outline, before, path, scope=scope, records=self.store.steps(run.id),
                                   publishes=publishes, owner_saved=owner_saved)
        fix_checks.check_ops(page, before, path, ops, owner_saved=owner_saved, scope=scope, close_ref=close)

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

    def rehand_waiting(self) -> int:
        """After a restart (recover) and when the pilot registers (pilot.repair_port.register): each run in
        `pilot` mode still waiting for a fix is handed to the pilot once more, since the process whose pilot
        had it is gone (review R9). With no pilot registered the owner hears once (per flow per breakage),
        and the run is handed over when one registers. Each run is handed again at most once."""
        from openajar.runner.rescue.notice import notify_once

        n = 0
        for run in self.store.list_runs(status=RunStatus.WAITING_RESCUE, limit=500, oldest_first=True):
            state = dict(run.rescue or {})
            if state.get("mode") != "pilot" or state.get("handed_again") or self.expired(run):
                continue
            if state.get("stale") and self.rescue_hooks.pilot is not None:
                continue  # its brief names the dead browser: handed once refresh_stale rebuilt it
            if self.rescue_hooks.pilot is None:
                notify_once(self.store, self._notify, self.rescue_brief(run), "no rescuer is registered", ended=False)
                continue
            run.rescue = {**state, "handed_again": True}
            if not self.store.save_run(run, expect={RunStatus.WAITING_RESCUE}):
                continue
            self._hand(self.rescue_hooks.pilot, run, self.rescue_brief(run))
            n += 1
        return n

    async def refresh_stale(self) -> int:
        """After a restart (recover starts it in the background): every waiting run's brief rebuilt from the live
        page (rescue/refresh.py), then the pilot's runs handed to it again. How many were rebuilt."""
        from openajar.runner.rescue.refresh import refresh

        n = 0
        for run in self.store.list_runs(status=RunStatus.WAITING_RESCUE, limit=500, oldest_first=True):
            if (run.rescue or {}).get("stale") and not ((await refresh(self, run)).rescue or {}).get("stale"):
                n += 1
        self.rehand_waiting()
        return n

    def _hand(self, fn: Callable[..., Any], *args: Any) -> None:
        """Call a hook now (the pilot's rescuer only starts a coroutine), and await what it returns in the
        background."""
        try:
            got = fn(*args)
        except Exception:
            log.exception("rescue hook failed")
            return
        if inspect.isawaitable(got):
            self._background_call(lambda: got)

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
        purpose = self._flow_purpose(run) if self.rescue_intent else None
        needed = briefs.with_intent(state["needed"], purpose, on=self.rescue_intent)
        out = briefs.finish(needed, tries_left=int(state.get("tries_left") or 0),
                            expires_at=str(state.get("expires_at")), mode=str(state.get("mode")))
        if state.get("stale"):  # built on a browser a restart ended: no ref of it is shown (rescue/refresh.py)
            from openajar.runner.rescue.refresh import stale_view

            return stale_view(out)
        return out

    def _flow_purpose(self, run: Run) -> str | None:
        """What the flow is for, in its author's words: its description (or title), as saved."""
        try:
            d = self.flows.get(run.flow_id or "", run.flow_version).definition
        except Exception:  # noqa: BLE001 - a flow that cannot be read has no purpose to show
            return None
        return briefs.purpose_of(d.title, d.description)  # the saved text: no run value is in it

    def rescue_view(self, run: Run) -> dict[str, Any] | None:
        """What describe() shows under `rescue`: the brief while it waits, what was fixed after."""
        state = run.rescue or {}
        if run.status == RunStatus.WAITING_RESCUE:
            return self.rescue_brief(run)
        fixes = [h["fix"]["kind"] for h in state.get("history") or [] if h.get("fix")]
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
        # a dismiss's interruption is handled first when the run goes on at that step, inside the run: its
        # press is journaled and counted as any step's (runner.interruptions), and a cancel stops it
        added = [op["interruption"]["name"] for op in ops if op.get("op") == "add_interruption"]
        state.update({"history": history, "needed": None, "refused": [], "resume_at": path, "replay": False,
                      "dismiss_now": {"path": path, "name": added[-1]} if added else None})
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
        state.update({"needed": None, "history": history})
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

    def refuse_fix(self, run: Run, message: str, *, ref: str | None = None) -> Run:
        """A fix that cannot be applied spends a try and the run keeps waiting; with no try left it ends with
        its original error. `ref`: the element it named, marked in the brief's candidates as refused at this stop
        (in place: a rescuer keeps the indexes it was given; the next stop of the run drops what this run tried).
        Raises InvalidRequest when the run changed meanwhile."""
        state = dict(run.rescue or {})
        needed = state.get("needed")
        if ref and isinstance(needed, dict):  # marked in place: a rescuer keeps the indexes it was given
            state["needed"] = {**needed, "candidates": [
                {**c, "why": f"refused at this stop: {message[:80]}"} if c.get("ref") == ref else c
                for c in needed.get("candidates") or []]}
        state["tries_left"] = left = max(0, int(state.get("tries_left") or 0) - 1)
        state["refused"] = [*(state.get("refused") or []), message[:300]][-MAX_TRIES:]
        run.rescue = state
        if left == 0:
            self.end_rescue(run, "refused", reason=message)
        self._save_waiting(run)
        return run

    def accept_fix(self, run: Run, ops: list[dict[str, Any]], fix: dict[str, Any], *,
                   page: str | None = None, replay: bool = False) -> Run:
        """The fix goes in the run's patch and the run is due now: it goes on from the failed step. `replay`: the
        rescuer acted on the lane during the stop, so the run goes back to its last navigate and does the steps
        since then itself (rescue.goes_on), a recorded insert's included: nothing it did not do is trusted."""
        state = dict(run.rescue or {})
        n = int(state.get("count") or 0)
        self.store.put_step_state(run.id, page_key(n, "fix"), {"outline": page})
        self.commit_fix(run, state, ops, fix, str(state.get("path")))
        # a restart since the stop: the new browser holds nothing the run entered, so it goes back too (rescue/refresh.py)
        run.rescue = {**(run.rescue or {}), "replay": replay or bool(state.get("restarted"))}
        run.status = RunStatus.QUEUED
        self._save_waiting(run)
        self._wake.set()
        return run

    def _save_waiting(self, run: Run) -> None:
        if not self.store.save_run(run, expect={RunStatus.WAITING_RESCUE}):
            raise InvalidRequest(f"run {run.id} is no longer waiting for a fix; read it again with run_status")
        self._emit(run)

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
        head = getattr(self._service("repairs"), "on_run_ended", None)
        if callable(head):  # a run of a version a repair's accept produced counts as a reuse of it (S5)
            self._background_call(head, run)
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
        reused = [h["fix"]["repair"] for h in stops if (h.get("fix") or {}).get("kind") == "reuse"
                  and h["fix"].get("repair")]
        if reused:  # a repair that does not hold on reuse is withdrawn (RepairService.withdraw)
            by["reused"] = reused
        self._background_call(lambda: hook(run, run.patch, run.status, first, pages, by=by))


def says_it_pays(definition: Any) -> bool:
    """Do the flow's own action steps, up to its commit (all of them when it declares none), name a MONEY word
    in their locators (a name, a text, a label) or their own label?"""
    from openajar.runner.rescue.words import money_words
    from openajar.runner.steps import ACTION_TYPES, iter_steps, locators_of

    commit = ((definition.connector or {}).get("commit") or {}).get("step")
    for path, step in iter_steps(definition.steps):
        if ".before." in path or step.type not in ACTION_TYPES:
            continue
        texts = [getattr(step, "label", None)]
        for loc in locators_of(step):  # its name, its names per language, the words its CSS names (#buy-now)
            texts += [loc.name, *(loc.names or {}).values(), re.sub(r"[^\w]+", " ", loc.css or "")]
        if money_words(*(t for t in texts if isinstance(t, str))):
            return True
        if getattr(step, "writes", False) or (commit and getattr(step, "label", None) == commit):
            return False  # the commit: what comes after it is not what the flow does to get there
    return False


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

