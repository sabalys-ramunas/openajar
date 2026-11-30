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

Round 7 (docs/design/rescue.md 13, R7.1 and R7.3) narrows what a rescue may do around the commit:

- quiet until the commit: once any rescue step acted (or a replay), the run's own window stays open until the run
  ends, so nothing a rescue's step armed can leave later (an undo-send countdown, a timer, a popup's write). Each
  step of the flow's own before the commit acts in a window that holds every write and fails the step for one
  (`after`); the commit acts in one that lets out its one submission only (`flow_commit`, held to the text the
  flow entered and to the recorded shape when there is one); every step after it in a quiet one (`quiet`);
- the commit bound to its recorded request: the flow's own commit on a run no rescue touched acts in a record
  window, which holds nothing and keeps the shape of its one submission (node.egress.commit_shape); the run stores
  it once it is verified. A relocated commit then may send only a request of that shape. With none recorded, it
  is refused before it acts when its form or anchor holds more than one control that sends it (Post, Schedule and
  Boost post side by side), since nothing says which one is the flow's.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

from openajar.core.errors import EngineError
from openajar.core.models import Effect
from openajar.core.text import first_line
from openajar.node.egress.write_window import RESCUE_ACTS, WindowLog, WriteScope
from openajar.runner.execution import ExecState, StepFailure
from openajar.runner.interruptions import INT_PATH
from openajar.runner.steps import ACTION_TYPES, iter_steps, static_path

# a dismiss's write to another site is held like any other (aborted, failing nothing): the live suite's consent sites
# send no write at all when their dialog is dismissed, and close with every write held (docs/design/rescue.md 13,
# "Round 6 as measured"), so letting a vendor's write go would buy nothing
THIRD_PARTY_ON_DISMISS = False
_WHAT = {"added": "was added by a fix", "reused": "came from a repair the node saved",
         "relocated": "finds its element with a locator a fix gave it", "commit": "is the commit a fix relocated",
         "replay": "ran again after a fix", "after": "acted after a rescue's step and before the commit",
         "flow_commit": "is the flow's commit, after a rescue's step acted", "quiet": "acted after a rescue's step"}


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


def _left_between(state: ExecState) -> dict[str, Any] | None:
    """The first message the run's own window saw leave (`left`: a socket the browser does not hold) that no step was
    failed for yet; it is added to what the run's proof says the window held."""
    log = state.run_log
    for b in getattr(log, "blocked", None) or []:
        if b.get("left") and not b.get("told"):
            b["told"] = True
            state.window_blocked.append(b)
            return b
    return None


# a step's window that makes the run's own window open: a rescue acted (or replays) from here on (R7.3)
RESCUE_WHYS = RESCUE_ACTS


def commit_path(state: ExecState) -> tuple[str, Any] | None:
    """The flow's commit step the run has not done yet (its static path and the step), or None."""
    from openajar.runner.records import StepStatus

    for p, step in iter_steps(state.flow.steps):
        rec = state.records.get(p)
        if _is_commit(state, step) and (rec is None or rec.status not in (StepStatus.DONE, StepStatus.SKIPPED)):
            return p, step
    return None


class RescueWindowMixin:
    """The executor's side of the window (FlowExecutor)."""

    def _write_scope(self, state: ExecState, step: Any, path: str, matched: int = 0) -> WriteScope | None:
        why = window_why(state, step, path, matched)
        if why is None:
            return self._run_scope(state, step, path)
        if why == "relocated" and _is_commit(state, step):
            texts = self._carried(state, path)
            return WriteScope(why="commit", site=_site(state), path=path, carry=texts, commit=True,
                              shape=state.commit_shapes.get(static_path(path)))
        dismiss = INT_PATH.match(path) is not None
        return WriteScope(why=why, site=_site(state), path=path, third_party=dismiss and THIRD_PARTY_ON_DISMISS,
                          quiet=why == "replay")

    def _run_scope(self, state: ExecState, step: Any, path: str) -> WriteScope | None:
        """A step of the flow's own: after a rescue's step acted, in the run's window (the module's docstring); on a
        run no rescue touched, the commit in a record window (it keeps the shape of the commit's request the first time,
        and lets the submission leave before the next step loads another page); else none."""
        if step.type not in ACTION_TYPES and step.type not in ("navigate", "scroll_to"):
            return None
        commit = _is_commit(state, step) and ".before." not in path and not INT_PATH.match(path)
        if not state.rescue_acted:  # the commit's own record window, recorded once and settled every time
            if commit and not state.committed:
                return WriteScope(why="record", site=_site(state), path=path, carry=self._carried(state, path))
            return None
        if commit and not state.committed:
            return WriteScope(why="flow_commit", site=_site(state), path=path, carry=self._carried(state, path),
                              commit=True, shape=state.commit_shapes.get(static_path(path)))
        if state.committed or step.type == "navigate":
            return WriteScope(why="quiet", site=_site(state), path=path, quiet=True)
        return WriteScope(why="after", site=_site(state), path=path)

    def _carried(self, state: ExecState, path: str) -> tuple[str, ...]:
        """The texts the flow entered since its last navigate, before the commit at `path`: each done fill or type,
        the part after its last line break (the node presses Enter for one, which may have sent what came before)."""
        from openajar.runner.records import StepStatus

        out: list[str] = []
        records = state.journal.load() if state.journal is not None else state.records  # this session's steps too
        for p, step in iter_steps(state.flow.steps):
            if p == static_path(path):
                break
            rec = records.get(p)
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
        does not act at all (fail closed), and a write the window held back fails the step. A record window that
        cannot open lets the commit act as it would (it only keeps a shape)."""
        if scope is None or not Switches.window:
            yield None
            return
        opener = getattr(state.driver, "write_window", None)
        stack = contextlib.AsyncExitStack()
        try:
            if opener is None:
                raise RuntimeError("this browser has no write-proof window")
            if scope.why in RESCUE_WHYS:
                await self._open_run_window(state, opener)
            log: WindowLog = await stack.enter_async_context(opener(scope))
        except Exception as e:
            await stack.aclose()
            if scope.record:
                yield None
                return
            why = f": {first_line(e)}" if isinstance(e, EngineError) and str(e) else ""
            raise StepFailure("rescue_would_write", f"step {scope.path} {_WHAT.get(scope.why, 'is a rescue')}'s, "
                              "and the browser could not hold it to the write-proof window "
                              f"({type(e).__name__}{why}), so it did not act", acted=False) from e
        async with stack:
            yield log
        if log.shape is not None and static_path(scope.path) not in state.commit_shapes:
            state.seen_shapes[static_path(scope.path)] = log.shape  # stored once the run is verified (R7.1)
        if scope.record:
            return
        state.window_blocked.extend(log.blocked)
        between = _left_between(state)
        if between is not None:  # it reached the server between two steps: the run goes no further
            raise StepFailure("rescue_would_write", (
                f"after a rescue's step acted, the page sent a {between['method']} between two steps that the run's "
                f"write-proof window would have held ({between['why']}). The run ended at step {scope.path} and no "
                "rescue goes on from it"), acted=True, expected="no write to the site",
                found=f"{between['method']} {between['url']}")
        failed = log.failure()
        if failed is not None and failed.get("left"):  # it reached the server: the step acted, nothing retries it
            raise StepFailure("rescue_would_write", (
                f"step {scope.path} {_WHAT.get(scope.why, 'is a rescue')}, and when it acted the page sent a "
                f"{failed['method']} the write-proof window would have held ({failed['why']}). The run ended there and "
                "no rescue goes on from it"), acted=True, expected="no write to the site",
                found=f"{failed['method']} {failed['url']}")
        if failed is not None:
            raise StepFailure("rescue_would_write", (
                f"step {scope.path} {_WHAT.get(scope.why, 'is a rescue')}, and when it acted the page sent a "
                f"{failed['method']} to the site ({failed['why']}). Outside the flow's own commit a rescue never "
                "writes to the site, so the request was stopped before it left, and the run ended as it would have"),
                acted=False, expected="no write to the site", found=f"{failed['method']} {failed['url']}")

    async def _open_run_window(self, state: ExecState, opener: Any) -> None:
        """The run's own window, opened once before the first rescue step acts and held until the run ends (R7.3):
        between steps every write is held and noted, failing nothing."""
        state.rescue_acted = True
        if state.run_window is not None:
            return
        stack = contextlib.AsyncExitStack()
        state.run_log = await stack.enter_async_context(opener(WriteScope(why="quiet", site=_site(state), path="run",
                                                                          quiet=True)))
        state.run_window = stack

    @staticmethod
    async def _close_run_window(state: ExecState, outcome: Any) -> None:
        """Close the run's window once its outcome is known. A run that ends (not one that waits: its page is the
        brief's) first leaves the page for about:blank while the window still holds, so what a rescue's step armed
        there (a countdown, a timer) dies with the page and its unload's beacons are held (R7.3)."""
        stack, state.run_window = state.run_window, None
        if stack is None:
            return
        if getattr(outcome, "action", None) in ("finish", "cancel", "retry"):
            with contextlib.suppress(Exception):
                await state.driver.navigate("about:blank")  # type: ignore[union-attr]
        with contextlib.suppress(Exception):
            await stack.aclose()
        state.left_after = _left_between(state)

    @staticmethod
    def _left_outcome(state: ExecState, outcome: Any) -> Any:
        """A run whose own window saw a message leave that it would have held (sent on a socket the browser does not
        hold, after the run's last step) did not succeed: it ends partial, saying what left (R7.3)."""
        from dataclasses import replace

        from openajar.core.models import RunStatus

        left = state.left_after
        if left is None or outcome is None or outcome.status not in (RunStatus.SUCCEEDED_VERIFIED,
                                                                     RunStatus.SUCCEEDED_UNVERIFIED):
            return outcome
        return replace(outcome, status=RunStatus.PARTIAL, error={
            "code": "rescue_would_write", "message": (
                f"after a rescue's step acted, the page sent a {left['method']} that the run's write-proof window "
                f"would have held ({left['why']}), so the run is not counted as done")})

    def _store_shapes(self, state: ExecState, status: Any) -> None:
        """A verified run keeps what its commit sent (R7.1), once per commit step: one no rescue touched, or one a
        rescue touched whose proof is its own (D7.2: the readback could not have held without what the run did)."""
        from openajar.core.models import RunStatus

        if status != RunStatus.SUCCEEDED_VERIFIED or not state.seen_shapes:
            return
        if state.rescue_acted and not any(isinstance(rb, dict) and rb.get("own") for rb in state.readbacks):
            return
        store = getattr(getattr(self, "flows", None), "store", None)
        put = getattr(store, "put_commit_shape", None)
        if put is None:
            return
        for path, shape in state.seen_shapes.items():
            with contextlib.suppress(Exception):
                put(state.flow.id, path, state.run.flow_version or "", state.run.id, shape)


def base_publishes(effect: Any) -> bool:
    return (getattr(effect, "rank", None) or 0) >= (Effect.COMMIT.rank or 0)
