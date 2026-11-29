"""The rescue stop, on the executor's side (docs/design/rescue.md 4.1): which failures a rescue may
answer, and the offer the executor makes for one.

A step failure is rescuable when all of these hold:

- the code is element_not_found, ambiguous_locator, or a timeout of a wait_for (state visible) or of
  an input step that did not act;
- the failed step did not act (`acted` is False: not True, not unknown), and the flow's commit has not
  acted: no step with `writes: true`, no connector's commit step, and no step after one of those
  (ExecState.committed, ExecState.commit_side). On a flow that declares its commit that way, inputs
  before the commit (opening the composer, filling the text) do not block a rescue, so the main case (the
  Post button was renamed after the text was filled) can wait for a fix. On a flow that declares no commit
  (no step with `writes: true`, no connector commit step), any input step that may publish and acted
  blocks it, as before section 13's D1 (ExecState.declares_commit): nothing says which of its clicks
  posted, so the Post click may be behind the run already. Text entered into a field is the exception (a
  fill, or a type whose text holds no newline: round 4): it posts nothing on its own, the form's submit does,
  so a login or a search whose button was renamed after its text was typed can still wait for a fix
  (ExecState.acted_submits). Inputs the owner marked `publishes: false`
  never block. This changes only whether the run may wait: its fallback is what it would have ended in
  without rescue, `partial` when an input step that may publish acted, and an expired, refused or given
  up rescue ends in exactly that;
- no signal, no hold, no person holding the lane, no approval: those outcomes are never offered;
- the alternates and interruptions were tried (`tried`: package 2 marks a failure it did not try them
  on with `StepFailure.tried = False`);
- the run is not a try (a site API's draft run), and the runner's gate says rescue is on for it and it
  has rescues left (rescue.waiting.RescueMixin.rescue_allowed).

Then the executor reads the page's outline once (the brief's candidates and blocking come from it) and
returns Outcome("rescue") with `fallback`: the outcome it would have returned. The runner applies the
fallback, byte for byte as before rescue existed, when it does not wait (rescue off for this run, a
transient failure with retries left, a proven repair applied instead). Everything else fails as today.
"""

from __future__ import annotations

import logging
from typing import Any

from openajar.core.models import RunStatus
from openajar.runner.execution import HOLDS, ExecState, Outcome, StepFailure, submits
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.interruptions import journal_step
from openajar.runner.owner import TRY_SOURCE
from openajar.runner.records import Run, StepStatus
from openajar.runner.rescue import brief as briefs
from openajar.runner.rescue.patch import apply as apply_ops
from openajar.runner.steps import ACTION_TYPES, step_at

log = logging.getLogger("openajar.runner")

LOCATOR_CODES = frozenset({"element_not_found", "ambiguous_locator"})
MODES = ("off", "caller", "pilot")


def patched(definition: FlowDefinition, run: Run) -> FlowDefinition:
    """The definition a run executes: its pinned version with the run's rescue patch applied (rescue/patch.py
    apply, pure). A run with no patch runs the version as it is."""
    ops = (run.patch or {}).get("ops")
    return apply_ops(definition, ops) if ops else definition


def fixed(run: Run) -> bool:
    """Does this run go on right after a fix, on the page as the fix left it? Its first start after the fix
    only (a fix sets attempts back to 0): after a restart or a retry the journal's own rules put the page
    back where the last done step left it."""
    return bool((run.patch or {}).get("ops")) and bool((run.rescue or {}).get("resume_at")) and run.attempts <= 1


def tried(f: StepFailure) -> bool:
    """Were the step's alternates and the flow's interruptions tried before this failure? Package 2 sets
    `tried = False` on a failure it raised without trying them; a failure says nothing otherwise."""
    return getattr(f, "tried", True) is not False


def _timeout_rescuable(f: StepFailure, step: Any) -> bool:
    if f.code != "timeout" or f.acted is not False:
        return False
    return (step.type == "wait_for" and getattr(step, "state", None) == "visible") or step.type in ACTION_TYPES


def submitted_before(state: ExecState) -> bool:
    """Did an input that may have published on its own act in this run, as the journal has it (never memory
    alone: a step of an interruption done before the run paused and resumed is in the journal only)? A done step
    that acted, or a failed one that may have, an interruption's and an inserted one's included."""
    if state.journal is None:
        return False
    for rec in state.journal.load().values():
        acted = (rec.result or {}).get("acted")
        if not (rec.status == StepStatus.DONE and acted) and not (rec.status == StepStatus.FAILED and acted is not False):
            continue
        try:
            step = journal_step(state.flow, rec.path)
        except (KeyError, IndexError, ValueError):
            return True  # a step the flow no longer has: counted as one that may have published
        if step.type in ACTION_TYPES and state.publishes(step) and submits(step, state.scope, rec.result):
            return True
    return False


def rescuable(f: StepFailure, state: ExecState, outcome: Outcome) -> bool:
    """The facts of 4.1 a failure carries (the module's docstring). The run's own switch is the runner's."""
    if state.journal is None or state.driver is None or state.run.source == TRY_SOURCE:
        return False
    if outcome.action not in ("finish", "retry") or outcome.status not in (RunStatus.FAILED, RunStatus.PARTIAL):
        return False  # a decision, a park or a defer: never rescued
    if f.signal is not None or f.hold or f.code in HOLDS or f.acted is not False or state.committed:
        return False
    if not state.declares_commit and (state.acted_submits or submitted_before(state)):
        return False  # a flow that does not say which step publishes: an input that may have published blocks
    if not f.path or f.path.startswith("interruptions") or not tried(f):
        return False
    try:
        step = step_at(state.flow.steps, f.path)
    except (KeyError, IndexError, ValueError):
        return False
    return f.code in LOCATOR_CODES or _timeout_rescuable(f, step)


async def _uncovered(driver: Any, outline: str, needed: dict[str, Any]) -> dict[str, Any]:
    """The brief less the candidates a person could not see or whose click something else takes now
    (FlowDriver.reach): a relocate onto one would fail as the step did, and a rescuer would pick it again."""
    read = getattr(driver, "reach", None)
    cands = list(needed.get("candidates") or [])
    if not callable(read) or not cands:
        return needed
    try:
        out = dict(await read(outline, [str(c.get("ref")) for c in cands]))
    except Exception:
        log.info("no reach read for the rescue brief", exc_info=True)
        return needed
    return {**needed, "candidates": [c for c in cands if c.get("ref") not in out]} if out else needed


async def _same_kind_first(driver: Any, outline: str, needed: dict[str, Any], step: Any) -> dict[str, Any]:
    """For a step that may publish, the candidates of the old element's kind first: a control that attaches a file
    (a file input, or a button wired to one, as the browser reads it: FlowDriver.kinds; or one whose name says it
    attaches: words.ATTACHES) never ranks above a button of the same anchor when the old element was not one, and
    the other way round for an upload. The pilot picks by index, so the first candidate must be the likeliest."""
    from openajar.runner.rescue.words import attaches, commits

    cands = list(needed.get("candidates") or [])
    if len(cands) < 2:
        return needed
    read = getattr(driver, "kinds", None)
    kinds: dict[str, str] = {}
    if callable(read):
        try:
            kinds = dict(await read(outline, [str(c.get("ref")) for c in cands]))
        except Exception:
            log.info("no kinds read for the rescue brief", exc_info=True)
    old = getattr(step, "locator", None)
    old_file = step.type == "upload" or attaches(getattr(old, "name", None))

    def is_file(c: dict[str, Any]) -> bool:  # a name that says it publishes is never a file control by its words
        name = str(c.get("text") or "").split(" within ")[0]
        return kinds.get(str(c.get("ref"))) == "file" or (attaches(name) and not commits(name))

    same = [c for c in cands if is_file(c) == old_file]
    other = [c for c in cands if is_file(c) != old_file]
    return {**needed, "candidates": same + other} if same and other else needed


async def offer(f: StepFailure, state: ExecState, fallback: Outcome) -> Outcome:
    """Outcome("rescue"): one outline read now, the brief built from it (scrubbed), and the fallback."""
    outline, url = "", state.last_url
    driver: Any = state.driver
    try:
        outline = await driver.outline()
    except Exception:
        log.info("run %s: no outline for the rescue brief", state.run.id, exc_info=True)
    try:
        url = await driver.current_url()
    except Exception:  # noqa: BLE001
        url = state.last_url
    step = step_at(state.flow.steps, f.path)
    cover = None
    read_cover = getattr(driver, "cover", None)
    if callable(read_cover):  # what is on top at the target, or at the page's centre (an overlay with no role)
        try:
            cover = await read_cover(f.locator, outline or "")
        except Exception:
            log.info("run %s: no cover for the rescue brief", state.run.id, exc_info=True)
    needed = briefs.build(state, f, step, outline=outline or "", url=url, cover=cover)
    needed = await _uncovered(driver, outline or "", needed)
    if step.type in ACTION_TYPES and state.publishes(step):
        needed = await _same_kind_first(driver, outline or "", needed, step)
    from openajar.runner.trail import mark_css

    kept = await mark_css(state, outline or "")  # the recording's first page: what the flow's CSS finds on it
    fallback.error, fallback.proof = state.scrub(fallback.error), state.scrub(fallback.proof)
    fallback.reason = state.scrub(fallback.reason)
    return Outcome("rescue", fallback.status, proof=fallback.proof, error=fallback.error, fallback=fallback,
                   rescue={"path": f.path, "needed": needed, "pages": {"failure": state.scrub(kept)},
                           "outline": outline or ""})  # as read, for a reused repair's checks: never stored
