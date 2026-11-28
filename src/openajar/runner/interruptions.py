"""Interruptions at run time (docs/design/rescue.md 3.2): what stands in the way at any step (a cookie
banner, a "rate us" dialog, a tour), and how the run gets past it with no model.

They cost nothing on a good run: a flow with none runs exactly as before, and a flow with some looks
at them only when a step is about to fail because its element is not there or cannot be reached
(element_not_found, which is also what a lane reports for an element a banner covers), or because a
wait_for (visible), a scroll_to or an input step timed out before it acted (`acted` false). Then:

1. Signals win. A captcha, a checkpoint, a logged-out or blocked page fails the step as a page load
   that showed it does (`FlowExecutor._check_signal`); nothing is clicked. The same check runs again
   after the interruptions' steps, so a click that led to a sign-in page stops the run there.
2. Each interruption in the flow's order whose `when` resolves to exactly one element now (one read,
   no wait) runs its steps, then the step runs once more, with its own timeout again.
3. At most MAX_PER_STEP handled per step and MAX_PER_RUN per run (counted from the journal, so a
   resume keeps the count), and each at most once per step: one that did not clear the way is never
   handled again for that step, so it never handles itself twice in a row. When nothing more can be
   handled the step fails with its original error, and `tried.interruptions` names those handled.
4. A connector's commit step handles none: its preflight checked the page right before it, and a
   click in between would void that check. Such a step fails as before (and may be rescued).

The journal (each record its own transaction, as every step's):

    7                 the step that met it
    7.int<k>.<i>      step i of the flow's interruption k (FlowDefinition.interruptions[k]), as it ran
                      for step 7; inside a for_each iteration '6.each2.1.int0.0'

Each interruption runs at most once per step, so `<path>.int<k>.<i>` names one step of one handling,
and a step's result holds `interruption` (its name). The step that met it holds `interruptions` (the
names handled, in order) when it succeeds. While an interruption's steps run, the step that met it is
journaled pending, not started: it has not acted, and only the interruption's own step is in flight.

Resume (the executor's rules, applied to these records):

- a crash before the interruption: as today (the step is `started`);
- a crash inside one: its step is `started` at its `.int` path, and `journal_step` finds it there, so
  the normal rule applies (the runner's restart, `RunnerService.recover`, and the executor's load): a
  pause or a wait_for is safe to repeat and runs again on its own; a click or a press asks a person
  (in_flight_unknown, its path). Retry runs that step again, skip counts it done; the run then goes on
  with the interruption's next step, without reading `when` again, and then the step that met it;
- a crash between two of its steps, or after its last one: the step that met it is pending, and the
  run goes on from the first step of the interruption not journaled, so a click runs once and none is
  skipped;
- an interruption that ended (done, or failed) counts as handled for that step: it is never run again
  for it, also on a later attempt of the run.

An interruption's step is an input step as any: its click counts toward the run's effect, its egress
and `acted` (so a later failure is partial unless the owner marked it `publishes: false`), and it is
never the connector's commit step, whatever its label. One that fails before acting ends that
interruption (the step goes on with the others, or fails with its original error). One that failed
while acting may or may not have happened: the step fails with acted unknown, so the run asks a person
and never repeats it on its own. A person taking over the lane, or an approval, while one runs puts
both back to pending, and the run picks the interruption up where it stopped.

`run_counts(records)` is what stats read per run: steps an alternate matched and interruptions handled.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from openajar.runner.alternates import tried_note
from openajar.runner.execution import HOLDS, ExecState, RunControl, StepFailure, guarded
from openajar.runner.records import StepRecord, StepStatus
from openajar.runner.steps import ACTION_TYPES, Interruption, may_publish, step_at

MAX_PER_STEP = 3
MAX_PER_RUN = 10
INT_PATH = re.compile(r"^(?P<step>.+)\.int(?P<k>\d+)\.(?P<i>\d+)$")
ENDED = (StepStatus.DONE, StepStatus.SKIPPED)
FIND_TYPES = ACTION_TYPES | {"scroll_to"}


def journal_step(flow: Any, path: str) -> Any:
    """The step a journal path names: a flow step ('7', '6.each2.1', '7.before.0', steps_at handles each),
    or step i of the flow's interruption k for '<path>.int<k>.<i>'. KeyError when the flow has no such step."""
    m = INT_PATH.match(path)
    if m is None:
        return step_at(flow.steps, path)
    interruptions = flow.interruptions or []
    k, i = int(m["k"]), int(m["i"])
    if k >= len(interruptions) or i >= len(interruptions[k].steps):
        raise KeyError(path)
    return interruptions[k].steps[i]


def in_the_way(step: Any, f: StepFailure) -> bool:
    """Could something standing in the way be why this step is about to fail?"""
    if f.acted is not False:
        return False
    if f.code == "element_not_found":
        return True
    return f.code == "timeout" and (step.type in FIND_TYPES or (step.type == "wait_for" and step.state == "visible"))


def run_counts(records: Iterable[StepRecord]) -> dict[str, int]:
    """Per run, from its journal (RunnerStore.steps): `alternates_matched`, the steps done through an
    alternate (result `matched` > 0), and `interruptions_handled`, the handlings with a step done."""
    matched, handled = 0, set()
    for r in records:
        if r.status not in ENDED:
            continue
        m = INT_PATH.match(r.path)
        if m:
            handled.add((m["step"], m["k"]))
        elif int((r.result or {}).get("matched") or 0) > 0:
            matched += 1
    return {"alternates_matched": matched, "interruptions_handled": len(handled)}


class _Seen:
    """What the journal holds of one step's interruptions: those that ended, and one in progress."""

    def __init__(self, path: str, records: dict[str, StepRecord], interruptions: list[Interruption]):
        self.ended: list[int] = []
        self.handled: list[int] = []  # those of `ended` whose steps all ran
        self.resume: tuple[int, int] | None = None  # (k, first step to run)
        prefix = f"{path}.int"
        by_k: dict[int, dict[int, StepRecord]] = {}
        for p, rec in records.items():
            m = INT_PATH.match(p)
            if p.startswith(prefix) and m and m["step"] == path:
                by_k.setdefault(int(m["k"]), {})[int(m["i"])] = rec
        for k, recs in sorted(by_k.items()):
            n = len(interruptions[k].steps) if k < len(interruptions) else 0
            nxt = next((i for i in range(n) if i not in recs or recs[i].status not in ENDED), n)
            failed = any(r.status == StepStatus.FAILED for r in recs.values())
            if nxt < n and not failed and self.resume is None:
                self.resume = (k, nxt)
                continue
            self.ended.append(k)
            if not failed:
                self.handled.append(k)


class InterruptionsMixin:
    """Interruptions for FlowExecutor (openajar.runner.executor)."""

    async def _interruptible(self, step: Any, path: str, state: ExecState, control: RunControl) -> dict[str, Any]:
        if state.interrupting is not None:  # a step of an interruption: no interruption of its own
            result = await self._run_step(step, path, state, control, plain=True)
            return {**result, "interruption": state.interrupting}
        flow_ints = state.flow.interruptions or []
        if state.interruptions_run is None:
            state.interruptions_run = run_counts(state.records.values())["interruptions_handled"]
        seen = _Seen(path, state.records, flow_ints)
        done: list[int] = list(seen.ended)  # spent for this step
        handled: list[str] = [flow_ints[k].name for k in seen.handled]
        if seen.resume is not None:  # one stopped half way: its next step first, `when` is not read again
            k, first = seen.resume
            done.append(k)
            if await self._handle(k, first, path, state, control):
                handled.append(flow_ints[k].name)
                await self._signals(state, "the page after the interruption")
        elif (k := self._dismissed(path, state)) is not None and k not in done and not self._is_commit(step, state):
            # a rescue's dismiss, right after its fix: handled before the step tries again, when it shows
            await self._round(path, done, handled, state, control, only=k)
        original: StepFailure | None = None
        while True:
            try:
                result = await self._run_step(step, path, state, control, plain=True)
                return {**result, "interruptions": handled} if handled else result
            except StepFailure as f:
                if not in_the_way(step, f) or self._is_commit(step, state):
                    raise
                original = original or f
            if not await self._round(path, done, handled, state, control):
                tried_note(original, "interruptions", handled,
                           f"interruptions handled: {', '.join(handled)}, and the step still failed" if handled
                           else "no interruption cleared the way")
                raise original

    @staticmethod
    def _dismissed(path: str, state: ExecState) -> int | None:
        """The interruption a rescue's dismiss added for this step (run.rescue.dismiss_now), on the run's first
        start after that fix only (rescue.stop.fixed): its index in the flow's interruptions, else None."""
        from openajar.runner.rescue.stop import fixed

        now = (state.run.rescue or {}).get("dismiss_now") or {}
        if now.get("path") != path or not fixed(state.run):
            return None
        names = [i.name for i in state.flow.interruptions or []]
        return names.index(now["name"]) if now.get("name") in names else None

    async def _round(self, path: str, done: list[int], handled: list[str], state: ExecState,
                     control: RunControl, *, only: int | None = None) -> int:
        """Handle each interruption that shows now (or only interruption `only`), within the limits. How many
        ran to their end."""
        flow_ints = state.flow.interruptions or []
        await self._signals(state, "the page the step expected")
        ran = 0
        for k, interruption in enumerate(flow_ints):
            if only is not None and k != only:
                continue
            if k in done or len(done) >= MAX_PER_STEP or (state.interruptions_run or 0) >= MAX_PER_RUN:
                continue
            when = self._loc(interruption.when, state)
            st = await guarded(state.driver.read_state(when), "find", when)
            if not st.found:
                continue
            done.append(k)
            if await self._handle(k, 0, path, state, control):
                handled.append(interruption.name)
                ran += 1
        if ran:
            await self._signals(state, "the page after the interruption")
        return ran

    async def _handle(self, k: int, first: int, path: str, state: ExecState, control: RunControl) -> int:
        """Run interruption k's steps from `first`, journaled under the step: 1 when all ran, 0 when one
        failed before acting (that interruption is spent). The step that met it is pending meanwhile."""
        interruption = (state.flow.interruptions or [])[k]
        journal = state.journal
        assert journal is not None
        if first == 0:  # a resumed one was counted from the journal
            state.interruptions_run = (state.interruptions_run or 0) + 1
        journal.reset(path)
        steps = [s.model_copy(update={"label": None}) if s.label and s.label == state.commit_label else s
                 for s in interruption.steps]  # never the connector's commit step
        state.interrupting = interruption.name
        ok = 1
        try:
            for i in range(first, len(steps)):
                try:
                    await self._run_journaled(steps, i, f"{path}.int{k}.", state, journal, control)
                except StepFailure as f:
                    if f.acted is None or f.acted is True:
                        raise self._unknown(f, steps[i], interruption, state) from f
                    if f.code in HOLDS or f.code == "approval_pending":
                        raise  # a person holds the lane or an approval waits: both go back to pending
                    ok = 0  # it did not get past: spent for this step
                    break
        finally:
            state.interrupting = None
        journal.start(path, int(path.rsplit(".", 1)[-1]), "")  # the step that met it runs again
        return ok

    @staticmethod
    def _unknown(f: StepFailure, step: Any, interruption: Interruption, state: ExecState) -> StepFailure:
        """An interruption's step that failed while acting: it may have happened, so a person decides."""
        if f.acted is None and may_publish(step, owner_saved=state.owner_saved):
            state.acted += 1  # the run may have done something: a failure is partial (acted is counted already)
            state.acted_submits += 1
        return StepFailure(f.code, f"the interruption {interruption.name!r} failed at its step {f.path} "
                           f"({f.step_type}) while acting, so that step may or may not have happened: {f.message}",
                           acted=None, locator=f.locator)

    async def _signals(self, state: ExecState, expected: str) -> None:
        self._check_signal(await guarded(state.driver.signal(), "find"), expected=expected)

    @staticmethod
    def _is_commit(step: Any, state: ExecState) -> bool:
        return state.flow.connector is not None and bool(state.commit_label) \
            and getattr(step, "label", None) == state.commit_label
