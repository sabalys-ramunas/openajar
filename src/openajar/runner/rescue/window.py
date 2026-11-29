"""The write-proof window, on the executor's side (docs/design/rescue.md 2 and 13, D7.1).

Outside the flow's own commit step, nothing a rescue adds, changes or does may send a write to the site. So these
steps act inside a window of the lane's egress guard (FlowDriver.write_window; openajar.node.egress.write_window
says the rule), where a request of the page that could change state is aborted before it leaves:

- a step a fix added (an inserted step, an interruption a fix added, a dismiss), in this run or in the repair a
  version was saved from (its steps say so: `repair`, D7.3);
- a step that acts through a locator a fix gave it, whatever the owner marked it (`publishes: false` vouched for
  the old element). The flow's commit relocated is the one exception: it may send its one submission, and only one
  that carries what the flow entered since its last navigate, where the guard can read it;
- every step of a replay after a fix (rescue.goes_on), whose own writes are aborted without failing the step: a
  replay never runs again a step that may publish (D7.4), so what is left is the page's own (an autosave, a beacon
  as the page loads).

A step whose window held back a write to the site fails with `rescue_would_write`, before anything left. Name
checks still run first (rescue.element_checks): the window is the guarantee, they are the cheaper first layer.
`WINDOW_ONLY` turns the name checks off for a test that shows the window alone stops an attack.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

from openajar.core.models import Effect
from openajar.node.egress.write_window import WindowLog, WriteScope
from openajar.runner.execution import ExecState, StepFailure
from openajar.runner.interruptions import INT_PATH
from openajar.runner.steps import ACTION_TYPES, iter_steps, static_path

# a dismiss's write to another site is held like any other (aborted, failing nothing): the live suite's consent sites
# send no write at all when their dialog is dismissed, and close with every write held (docs/design/rescue.md 13,
# "Round 6 as measured"), so letting a vendor's write go would buy nothing
THIRD_PARTY_ON_DISMISS = False
_WHAT = {"added": "was added by a fix", "reused": "came from a repair the node saved",
         "relocated": "finds its element with a locator a fix gave it", "commit": "is the commit a fix relocated",
         "replay": "ran again after a fix"}


class Switches:
    """Test only: `Switches.off()` turns the element checks by name off (element_checks.switches), so a test shows
    the window alone stops an attack; `Switches.on()` turns them back on. `window` False opens no window (a test
    that shows the harm the window stops)."""

    window = True

    @staticmethod
    def off() -> None:
        from openajar.runner.rescue.element_checks import switches

        switches.names = False

    @staticmethod
    def on() -> None:
        from openajar.runner.rescue.element_checks import switches

        switches.names = True


def _order(state: ExecState) -> dict[str, int]:
    return {p: i for i, (p, _) in enumerate(iter_steps(state.flow.steps))}


def window_why(state: ExecState, step: Any, path: str, matched: int = 0) -> str | None:
    """Why this step acts inside the window (the module docstring), or None for one of the flow's own."""
    from openajar.runner.rescue.goes_on import _key, is_added

    if step.type not in ACTION_TYPES and step.type not in ("navigate", "scroll_to"):
        return None
    if state.replay_until is not None:
        order = _order(state)
        if _key(order, path) < _key(order, state.replay_until):
            return "replay"
    if is_added(state, path):
        return "reused" if static_path(path) in state.marked_added else "added"
    first = None if INT_PATH.match(path) else state.relocated.get(static_path(path))
    if first is not None and matched >= first and step.type != "navigate":
        return "relocated"
    return None


def _is_commit(state: ExecState, step: Any) -> bool:
    """The flow's commit, as the version the run pinned has it: a step with writes: true or the connector's commit,
    or on a flow that declares none a click or a press that may publish, on a version that may publish at all."""
    if not state.base_publishes or step.type not in ("click", "press"):
        return False
    if getattr(step, "writes", False) or (state.commit_label and getattr(step, "label", None) == state.commit_label):
        return True
    return not state.declares_commit and getattr(step, "publishes", None) is not False


def _site(state: ExecState) -> str:
    from openajar.node.egress.sites import host_of

    return str(state.flow.domain or host_of(state.last_url or "") or "")


class RescueWindowMixin:
    """The executor's side of the window (FlowExecutor)."""

    def _write_scope(self, state: ExecState, step: Any, path: str, matched: int = 0) -> WriteScope | None:
        why = window_why(state, step, path, matched)
        if why is None:
            return None
        if why == "relocated" and _is_commit(state, step):
            texts = self._carried(state, path)
            return WriteScope(why="commit", site=_site(state), path=path, carry=texts, commit=True)
        dismiss = INT_PATH.match(path) is not None
        return WriteScope(why=why, site=_site(state), path=path, third_party=dismiss and THIRD_PARTY_ON_DISMISS,
                          quiet=why == "replay")

    def _carried(self, state: ExecState, path: str) -> tuple[str, ...]:
        """The texts the flow entered since its last navigate, before the commit at `path`: each done fill or type,
        the part after its last line break (the node presses Enter for one, which may have sent what came before)."""
        from openajar.runner.records import StepStatus

        out: list[str] = []
        for p, step in iter_steps(state.flow.steps):
            if p == static_path(path):
                break
            rec = state.records.get(p)
            if rec is None or rec.status != StepStatus.DONE:
                continue
            if step.type == "navigate":
                out = []
            elif step.type in ("fill", "type") and (rec.result or {}).get("acted"):
                try:
                    text = str(self._value(step, state, "text"))  # type: ignore[attr-defined]
                except StepFailure:
                    continue
                out.append(text.replace("\r", "\n").rsplit("\n", 1)[-1])
        return tuple(t for t in out if t.strip())

    @contextlib.asynccontextmanager
    async def _window(self, scope: WriteScope | None, state: ExecState) -> AsyncIterator[WindowLog | None]:
        """The step's act inside the window, or as it is when it needs none. A browser that cannot hold the window
        does not act at all (fail closed), and a write the window held back fails the step."""
        if scope is None or not Switches.window:
            yield None
            return
        opener = getattr(state.driver, "write_window", None)
        stack = contextlib.AsyncExitStack()
        try:
            if opener is None:
                raise RuntimeError("this browser has no write-proof window")
            log: WindowLog = await stack.enter_async_context(opener(scope))
        except Exception as e:
            await stack.aclose()
            raise StepFailure("rescue_would_write", f"step {scope.path} {_WHAT.get(scope.why, 'is a rescue')}'s, "
                              "and the browser could not hold it to the write-proof window "
                              f"({type(e).__name__}), so it did not act", acted=False) from e
        async with stack:
            yield log
        state.window_blocked.extend(log.blocked)
        failed = log.failure()
        if failed is not None:
            raise StepFailure("rescue_would_write", (
                f"step {scope.path} {_WHAT.get(scope.why, 'is a rescue')}, and when it acted the page sent a "
                f"{failed['method']} to the site ({failed['why']}). Outside the flow's own commit a rescue never "
                "writes to the site, so the request was stopped before it left, and the run ended as it would have"),
                acted=False, expected="no write to the site", found=f"{failed['method']} {failed['url']}")


def base_publishes(effect: Any) -> bool:
    return (getattr(effect, "rank", None) or 0) >= (Effect.COMMIT.rank or 0)
