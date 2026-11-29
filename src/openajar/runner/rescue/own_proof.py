"""A proof must be this run's own (docs/design/rescue.md 13, D7.2).

A repair is `proven` only when the flow's readback could not have held before the step a rescue added or moved
acted. So right before the first such step of a run acts, every readback the flow has after it is read once:

- on the page the run is on, when no page load lies between that step and the readback;
- in a page of its own (FlowDriver.elsewhere: a side tab, its writes held by the window), when the readback loads
  another page (`url`), so the posts page is read without leaving the composer.

A readback that held already is no proof of the repair (round 5's S6 still ends the run unverified for one right
after a relocated step). One that did not hold, and then holds after the step, is this run's own proof. So is a condition that names what the
run entered (`${text}` of a fill or a type this run did), and a change counted from a baseline the run saved before
the step (`changed_by` with `baseline`, `changed_from`). The run's proof says `own` when one passed readback is
this run's own; any other readback leaves its repair unproven (never reused, never accepted), though the run may
still finish verified, as before.

A readback whose page did not load (its page answered with an HTTP error, or could not be loaded) is marked so on
its failure (`page_missing`): it says nothing of the repair, so it never withdraws one (T13). A repair proven before
it was withdrawn is not ranked last at the next stop either (RepairService.tried_for).
"""

from __future__ import annotations

import json
import logging
from typing import Any

from openajar.runner.execution import ExecState, StepFailure
from openajar.runner.steps import iter_steps, static_path

log = logging.getLogger("openajar.runner")


def _order(state: ExecState) -> list[tuple[str, Any]]:
    return [(p, s) for p, s in iter_steps(state.flow.steps) if ".steps." not in p]


class OwnProofMixin:
    """The executor's side of D7.2 (FlowExecutor)."""

    async def _baseline(self, state: ExecState, step: Any, path: str) -> None:
        """Before the first step a rescue added or moved runs (a removed wait's pause too): read every later
        readback once, and this step's own when it loads another page (the module's docstring)."""
        if getattr(state, "baseline_taken", True) or not rescued_step(state, step, path):
            return
        state.baseline_taken = True
        met = static_path(path.split(".before.")[0].split(".int")[0])
        state.first_rescued = met
        own = getattr(step, "readback", None)
        if own is not None and getattr(own, "url", None) and own.locator is not None:
            await self._read_before(own, static_path(path), state, False)
        after, loaded = False, False
        for p, later in _order(state):
            if p == met:
                after = True
                continue
            if not after:
                continue
            if later.type == "navigate":
                loaded = True
            spec = later if later.type == "readback" else getattr(later, "readback", None)
            if spec is None or (later.type != "readback" and getattr(spec, "locator", None) is None):
                continue
            await self._read_before(spec, p, state, loaded)

    async def _read_before(self, spec: Any, p: str, state: ExecState, loaded: bool) -> None:
        try:
            resolved = self._resolve(spec, None, p, state)  # type: ignore[attr-defined]
        except StepFailure:
            return
        if await self._held_before(resolved, state, loaded) is False:
            state.own_paths.add(p)  # it did not hold before: a pass after the step is this run's own

    async def _held_before(self, check: Any, state: ExecState, loaded: bool) -> bool | None:
        """Does this check hold now? Read on this page, or in a page of its own for one that loads another page.
        None when it cannot be read before the step (a page load of the flow's lies between). A check read once
        before the step is not read again (the gate of a relocated step and the baseline read the same ones)."""
        key = f"{check.path}|{check.url or ''}"
        if key not in state.read_before:
            state.read_before[key] = await self._read_now(check, state, loaded)
        return state.read_before[key]

    async def _read_now(self, check: Any, state: ExecState, loaded: bool) -> bool | None:
        if check.url is None:
            return None if loaded else await self._holds_now(check, state)  # type: ignore[attr-defined]
        side = getattr(state.driver, "elsewhere", None)
        if side is None:
            return None
        from openajar.node.egress.write_window import WriteScope
        from openajar.runner.proof import run_check

        try:
            async with self._window(WriteScope(why="read", site=str(state.flow.domain or ""), quiet=True),  # type: ignore[attr-defined]
                                    state), side() as other:
                got = await run_check(other, check.model_copy(update={"timeout_ms": 0}), self.clock)  # type: ignore[attr-defined]
        except Exception:
            log.debug("run %s: the readback on %s could not be read before the step", state.run.id, check.url,
                      exc_info=True)
            return None
        return None if got.passed is None else bool(got.passed)

    def _own(self, spec: Any, path: str, state: ExecState) -> bool:
        """Is this readback, once it passed, this run's own proof (the docstring)?"""
        if not getattr(state, "baseline_taken", False):
            return False
        if static_path(path) in state.own_paths:
            return True
        return names_entered(spec, state)


def names_entered(spec: Any, state: ExecState) -> bool:
    """Does this readback's condition name what this run entered (`${text}` of a fill or a type it did), or count a
    change from a baseline the run saved before its first step a rescue added or moved?"""
    cond = getattr(spec, "condition", None)
    if cond is None:
        return False
    raw = json.dumps(cond.model_dump(exclude_none=True), ensure_ascii=False)
    entered = {s.param for p, s in _order(state) if s.type in ("fill", "type") and s.param
               and (r := state.records.get(p)) is not None and (r.result or {}).get("acted")}
    if any("${" + name + "}" in raw for name in entered):
        return True
    saved = cond.baseline or cond.changed_from
    if saved and (cond.changed_by is not None or cond.changed_from):
        first = state.first_rescued
        order = [p for p, _ in _order(state)]
        at = next((p for p, s in _order(state) if getattr(s, "save_as", None) == saved), None)
        return at is not None and first is not None and first in order and order.index(at) < order.index(first)
    return False


def rescued_step(state: ExecState, step: Any, path: str) -> bool:
    """Is this step one a rescue added or moved (this run's patch, or a saved repair's marks), or a removed wait?"""
    from openajar.runner.rescue.goes_on import is_added
    from openajar.runner.rescue.patch import is_removed

    if is_added(state, path):
        return True
    if static_path(path) in state.relocated and ".int" not in path:
        return True
    return step.type == "pause" and is_removed(step.model_dump(exclude_none=True, by_alias=True))
