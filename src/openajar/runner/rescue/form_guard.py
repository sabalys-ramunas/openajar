"""The commit's form is the flow's (docs/design/rescue.md 13, round 7's R7.1 and R7.2).

Four rounds of review showed that a rescue free to change which control commits, or what the commit's form holds,
cannot be made safe by judging elements or requests one by one against a page that behaves unusually: a click that
only changes the form in the browser (an audience menu, a "Posting as" switch, a box ticked by its label) sends
nothing a window can hold, and the flow's own commit then posts what the form holds. So:

- R7.2: right before the first step a rescue added or moved acts, every control of the commit's form or anchor is
  read (FlowDriver.form_state: each field's value, checked, selected and pressed state, a menu button's label, the
  form's hidden fields), leaving out what the flow itself enters. Right before the commit acts it is read again,
  and any control that differs (or a hidden field that came or went) stops the run with `inputs_changed`: nothing
  was posted, and the reason says which control. A control that came or went is no change of what the form holds;
  what the flow entered is checked by runner.inputs.
- R7.1, with no commit request recorded: a relocate of the commit is refused before it acts when its form or
  anchor holds more than one control that sends it (a form's submitters, or where the page has no form, buttons
  named to post, schedule or pay: core.action_words.sends), since nothing says which of them is the flow's.

A browser that cannot read the form (no form_state) holds neither, and a rescue of the commit is then refused
(fail closed); the R7.2 read of a form that is not on the page yet is taken before the next rescue step instead.
"""

from __future__ import annotations

import logging
from typing import Any

from openajar.runner.execution import ExecState, StepFailure
from openajar.runner.steps import ACTION_TYPES, iter_steps, locators_of, static_path

log = logging.getLogger("openajar.runner")


def _anchors(locs: list[Any]) -> list[Any]:
    """Where to read the commit's form: each locator's anchor (`within`) first, then the element itself (its form)."""
    out: list[Any] = []
    for loc in locs:
        if getattr(loc, "within", None) is not None:
            out.append(loc.within)
        out.append(loc)
    return out


class FormGuardMixin:
    """The executor's side of R7.1's count and R7.2's form (FlowExecutor)."""

    def _flow_inputs(self, state: ExecState) -> list[Any]:
        """The locators of what the flow itself enters or presses (its own action steps, none a rescue added)."""
        from openajar.runner.rescue.goes_on import is_added

        out: list[Any] = []
        for p, step in iter_steps(state.flow.steps):
            if step.type not in ACTION_TYPES or is_added(state, p):
                continue
            for loc in locators_of(step):
                try:
                    out.append(self._loc(loc, state))  # type: ignore[attr-defined]
                except StepFailure:
                    continue
        return out

    async def _read_form(self, state: ExecState, anchors: list[Any]) -> tuple[Any, dict[str, Any]] | None:
        read = getattr(state.driver, "form_state", None)
        if read is None:
            return None
        exclude = self._flow_inputs(state)
        for anchor in anchors:
            try:
                got = await read(anchor, exclude)
            except Exception:  # an anchor that cannot be read: the next one
                log.debug("the form at %s could not be read", anchor, exc_info=True)
                continue
            if got is not None:
                return anchor, got
        return None

    async def _form_before(self, state: ExecState, why: str | None) -> None:
        """R7.2: the commit's form, read right before the first rescue step that finds it on the page acts."""
        from openajar.runner.rescue.window import commit_path

        if why not in ("added", "reused", "relocated", "commit") or state.committed:
            return
        found = commit_path(state)
        if found is None:
            return
        path, step = found
        if state.form_snap is not None and state.form_path == path:
            return  # read already for this commit; one read for a commit that acted since gives way to the next's
        try:
            locs = self._locs(step, state)  # type: ignore[attr-defined]
        except StepFailure:
            return
        got = await self._read_form(state, _anchors(locs))
        if got is not None:
            state.form_anchor, state.form_snap, state.form_path = got[0], got[1], path

    async def _form_holds(self, state: ExecState, path: str) -> None:
        """R7.2: right before the commit acts, its form holds what it held before the first rescue step acted. Only
        the commit it was read for is held to it: on a flow that declares no commit every click that may publish is
        one, and the form of a commit that acted (the login button a rescue moved) is not on the next one's page."""
        if state.form_snap is None or state.form_path != static_path(path):
            return
        before = state.form_snap["controls"]
        got = await self._read_form(state, [state.form_anchor])
        if got is None:
            raise StepFailure("inputs_changed", (
                f"step {path} is the flow's commit, and after a rescue's step acted its form could not be read "
                "again to see that it holds what it held before. Nothing was posted"), acted=False)
        now = got[1]["controls"]
        changed = sorted(k for k in set(before) | set(now)
                         if (k in before and k in now and before[k] != now[k]) or
                         (k.startswith("hidden:") and (k in before) != (k in now)))
        if changed:
            what = ", ".join(k.removeprefix("hidden:") for k in changed[:3])
            raise StepFailure("inputs_changed", (
                f"step {path} is the flow's commit, and after a rescue's step acted its form no longer holds what it "
                f"held before ({what} changed, and the flow did not enter that). The commit would post to another "
                "audience, as another identity or with other settings, so it did not act. Nothing was posted"),
                acted=False, expected="the commit's form as before the rescue", found=f"{len(changed)} changed")

    async def _commit_sends_once(self, state: ExecState, path: str, loc: Any) -> None:
        """R7.1 with no recorded shape: a relocated commit acts only when its form or anchor holds one control that
        sends it (the module's docstring)."""
        if static_path(path) in state.commit_shapes:
            return
        got = await self._read_form(state, _anchors([loc]))
        if got is None:
            raise StepFailure("fix_check_failed", (
                f"step {path} is the flow's commit moved onto another control, and its form could not be read to "
                "count the controls that send it; with no request of the commit recorded, nothing was pressed"),
                acted=False)
        n, names = got[1].get("submits", 0), got[1].get("sending") or []
        if n > 1:
            shown = ", ".join(repr(x) for x in names[:4])
            raise StepFailure("fix_check_failed", (
                f"step {path} is the flow's commit moved onto another control, and its form holds {n} controls that "
                f"send it ({shown}). No request of the flow's commit was recorded to tell which one is the flow's, "
                "so a rescue does not choose: nothing was pressed"), acted=False)
