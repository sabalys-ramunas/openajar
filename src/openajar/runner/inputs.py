"""What the flow entered, proved to be on the page again before a run goes on after a wait (review R4).

A run that waited (for a rescue's fix, for an approval of its own, for a retry, across a restart) left the lane to
others for as long as it waited, up to the approval timeout (a week by default). An agent may have typed
into the composer meanwhile, or acted on the page so that the next flow session reloaded it (the egress
guard's rule: a page the agent acted on is reloaded before a flow's requests go ungated), and the text the
flow filled is then gone. Without a check the commit posts whatever the page holds at that moment, and the
run still reads succeeded_verified.

So when a run starts again with steps done, and the next step it runs is at or before the flow's commit,
every value the flow itself entered on the page the run is on (each done fill, type or select since the
last navigate, on the page the last done step left) is read back and compared with what the step entered
(params rendered, hidden ones compared but never shown: a failure names the step and never the value; a
password field, whose value the driver never reads, by its length):

- it holds: nothing to do;
- it does not, and the step is safe to repeat (a fill or a select replaces the field's whole value): the
  step goes back to pending and runs again in its place, before anything after it, so the run enters what
  the flow entered and then goes on;
- it does not, and the step is not safe to repeat (a type adds to what is there), or the field is gone (the
  page lost the composer): the run stops with `inputs_changed`, as partial or failed exactly as a failure
  there would be, and never posts what the page holds.

The preflight of a connector's commit runs again after any wait already (executor._recheck): it is done
before a commit step that has not acted, so it checks the page again right before the commit.
"""

from __future__ import annotations

from typing import Any

from openajar.runner.execution import ExecState, Journal, StepFailure, guarded
from openajar.runner.records import StepRecord, StepStatus
from openajar.runner.steps import ACTION_TYPES, is_idempotent, iter_steps

ENTRY_TYPES = frozenset({"fill", "type", "select"})
ENDED = (StepStatus.DONE, StepStatus.SKIPPED)
FIELD = {"fill": "text", "type": "text", "select": "option"}


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split())


def entered(state: ExecState) -> list[tuple[str, Any, StepRecord]]:
    """The done entries a resumed run must still find on its page (the module's docstring), oldest first;
    empty when the next step to run is past the commit or nothing is done yet."""
    order = [(p, s) for p, s in iter_steps(state.flow.steps) if ".steps." not in p]  # not a for_each body
    nxt = next((i for i, (p, _) in enumerate(order)
                if (r := state.records.get(p)) is None or r.status not in ENDED), None)
    if nxt is None or nxt == 0 or order[nxt][1].type == "navigate":
        return []  # nothing done yet, or the next step loads the page again (a replay: rescue.goes_on)
    commit = next((i for i, (_, s) in enumerate(order) if _is_commit(s, state)), None)
    if commit is not None and nxt > commit:
        return []  # the commit is behind the run: what it entered before is history
    out: list[tuple[str, Any, StepRecord]] = []
    last_url = None
    for path, step in order[:nxt]:
        rec = state.records.get(path)
        if rec is None or rec.status not in ENDED:
            continue
        result = rec.result or {}
        if step.type == "navigate":
            out = []
        elif step.type in ENTRY_TYPES and result.get("acted") and rec.status == StepStatus.DONE:
            out.append((path, step, rec))
        last_url = result.get("url") or last_url
    return [e for e in out if (e[2].result or {}).get("url") in (None, last_url)]  # on the page the run is on


def _same_secret(st: Any, want: str) -> bool:
    """A password field's value is never read (the driver gives its length alone, `value_length`): it holds what
    the flow entered when that length is the entered text's. The best evidence the node allows itself."""
    length = (st.attributes or {}).get("value_length")
    return st.value is None and length is not None and str(length).isdigit() and int(length) == len(want)


def _is_commit(step: Any, state: ExecState) -> bool:
    return step.type in ACTION_TYPES and (bool(getattr(step, "writes", False)) or bool(
        state.commit_label and getattr(step, "label", None) == state.commit_label))


class InputsMixin:
    """The check for FlowExecutor (openajar.runner.executor)."""

    async def _inputs_hold(self, state: ExecState, journal: Journal) -> list[str]:
        """Prove what the flow entered is still on the page (the module's docstring). The paths that go back
        to pending to be entered again; StepFailure(inputs_changed) when that is not safe."""
        again: list[str] = []
        for path, step, rec in entered(state):
            locs = self._locs(step, state)  # type: ignore[attr-defined]
            matched = int((rec.result or {}).get("matched") or 0)
            loc = locs[matched] if matched < len(locs) else locs[0]
            want = _norm(self._value(step, state, FIELD[step.type]))  # type: ignore[attr-defined]
            st = await guarded(state.driver.read_state(loc), "find", loc)
            have = _norm(st.value)
            if st.found and (have == want or (step.type == "type" and want in have) or _same_secret(st, want)):
                continue
            if st.found and is_idempotent(step):
                journal.reset(path)
                state.records.pop(path, None)
                again.append(path)
                continue
            f = StepFailure("inputs_changed", (
                f"what step {path} ({step.type}) entered is no longer on the page "
                + ("(the field is gone)" if not st.found else "(the field holds something else now)")
                + " after the run waited, and entering it again is not safe, so nothing more was done. Check the "
                  "page, then run the flow again."), acted=False, locator=loc)
            f.path, f.index, f.step_type = path, int(path.split(".")[0]), step.type
            for done_path, done_step in iter_steps(state.flow.steps):  # what the run did counts as it did
                done = state.records.get(done_path)
                if done is not None and done.status in ENDED:
                    self._apply(done_step, done_path, done.result or {}, state)  # type: ignore[attr-defined]
            raise f
        return again
