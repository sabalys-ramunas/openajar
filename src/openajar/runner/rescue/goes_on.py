"""A rescued run going on, on the executor's side (docs/design/rescue.md 2 and 13, A2 and A3).

Two things, both with no model and no person:

- **The element checks, again, right before an added click acts.** A step this run's patch added (an
  inserted click or press, an interruption's) reads the page's outline before it presses anything, and is held
  to the same checks as at the fix (rescue/fix_checks.py): visible, enabled, not in another site's frame, not
  the element the flow's commit or a later step finds, inside what stands in the way for a dismiss, no
  destructive word, and not what an added step already pressed. So a proven repair reused on a later run, a
  step of an insert that was on a later screen at the fix, and a replay are checked on the page they press,
  not only on the page the rescuer saw. A failed check fails the step with `fix_check_failed` before it acts,
  and nothing is pressed.

- **The replay after the rescuer acted.** When the rescuer acted on the lane during the stop (its acts are
  recorded: `run.rescue.replay`), or the lane reloaded the page when the run took it again (the egress guard
  reloads a page an agent acted on: the driver says `reloaded`), what the run did since the last navigate is
  no longer on the page, and what the rescuer did is not the flow's. So the run goes back to that navigate
  and does those steps again, under the patched flow, a recorded insert's steps included: nothing is
  trusted that the flow itself did not do. Every step there is before the commit (a run past its commit is
  never rescued). A step a fix added that finds no element in that pass is passed over (a one-time screen the
  rescuer already clicked through does not show again), and a step a fix added that acted and may publish
  keeps the run from replaying at all (it would press it twice): the check of what the flow entered
  (runner/inputs.py) then decides, as after any wait.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from openajar.runner.execution import ExecState, Journal, StepFailure
from openajar.runner.interruptions import INT_PATH, journal_step
from openajar.runner.records import StepRecord, StepStatus
from openajar.runner.rescue.element_checks import CheckFailed
from openajar.runner.rescue.stop import fixed
from openajar.runner.steps import ACTION_TYPES, iter_steps, locators_of, may_publish, static_path, step_at

log = logging.getLogger("openajar.runner")

SKIPPABLE = frozenset({"element_not_found", "timeout"})


def added_steps(base: Any, patched: Any) -> tuple[frozenset[str], frozenset[int]]:
    """(static paths of the steps a patch inserted, indexes of the interruptions it added)."""
    had = {p for p, _ in iter_steps(base.steps) if ".before." in p}
    now = {p for p, _ in iter_steps(patched.steps) if ".before." in p}
    ints = range(len(base.interruptions or []), len(patched.interruptions or []))
    return frozenset(now - had), frozenset(ints)


def relocated_from(base: Any, patched: Any) -> dict[str, int]:
    """{static path: the index (in locators_of order) of the first locator a fix gave that step}: 0 for a step a
    fix set a new locator on, the count of its own for one a fix gave an alternate."""
    had = {p: [loc.model_dump(exclude_none=True) for loc in locators_of(s)] for p, s in iter_steps(base.steps)}
    out: dict[str, int] = {}
    for p, step in iter_steps(patched.steps):
        if p not in had:
            continue
        now = [loc.model_dump(exclude_none=True) for loc in locators_of(step)]
        first = next((i for i, (a, b) in enumerate(zip(had[p], now, strict=False)) if a != b), None)
        if first is None and len(now) > len(had[p]):
            first = len(had[p])
        if first is not None:
            out[p] = first
    return out


def proves_nothing(rb: dict[str, Any]) -> dict[str, Any]:
    """A readback that held before the relocated step acted: it cannot tell the right element from a wrong one,
    so it proves nothing (the run ends unverified, and its repair stays unproven: never reused or accepted)."""
    if rb.get("passed") is not True:
        return rb
    return {**rb, "passed": None, "note": "it held already before the step a fix relocated acted, so it cannot "
                                          "tell whether that step did what the flow does"}


def is_added(state: ExecState, path: str) -> bool:
    m = INT_PATH.match(path)
    if m is not None:
        return int(m["k"]) in state.added_ints
    return static_path(path) in state.added_before


def _key(order: dict[str, int], path: str) -> tuple[int, list[int]]:
    met = re.sub(r"\.int\d+\.\d+$", "", path)
    return order.get(static_path(met), -1), [int(k) for k in re.findall(r"\.each(\d+)\.", met)]


class RescueGoesOnMixin:
    """The executor's side of a run going on after a fix (FlowExecutor)."""

    async def _added_gate(self, state: ExecState, step: Any, path: str) -> None:
        """Before an added click or press acts: the element checks on the page now (the module's docstring)."""
        if step.type not in ("click", "press") or not is_added(state, path):
            return
        from openajar.runner.rescue.fix_checks import _added

        m = INT_PATH.match(path)
        met = static_path(m["step"] if m else path.split(".before.")[0])
        own = getattr(step, "locator", None)
        mine = [own.render(state.scope)] if own is not None else []
        page, attrs = await self._live_page(state, path, met, mine)
        when = None
        if m is not None:
            when = (state.flow.interruptions or [])[int(m["k"])].when
            try:
                when = when.render(state.scope)
            except Exception:  # noqa: BLE001 - a when that cannot render was not found either
                when = None
        try:
            _added(page, step, state.scope, lambda loc: attrs.get(_loc_key(loc)), when=when, dismiss=m is not None,
                   close_ref=_closer_ref(page, when), final=True)
        except CheckFailed as e:
            raise StepFailure("fix_check_failed", f"step {path} was added by a fix, and before it acted it was "
                              f"{e.words()}; nothing was pressed", acted=False) from e

    async def _live_page(self, state: ExecState, path: str, met: str, mine: list[Any]
                         ) -> tuple[Any, dict[str, dict[str, str]]]:
        """The page now as the element checks read it: its outline, where the browser places the step's own
        element and the flow's (fix_checks.own_locators), and the attributes the driver reads of the step's
        element (a destructive word in its title or data-action is read as in its name)."""
        from openajar.runner.rescue.fix_checks import (
            own_locators,
            page_for,
            placed_refs,
            submit_refs,
            unseen_refs,
        )

        try:
            outline = await state.driver.outline()  # type: ignore[union-attr]
        except Exception as e:
            raise StepFailure("fix_check_failed", f"step {path} was changed or added by a fix, and the page could "
                              f"not be read to check its element before it acts: {type(e).__name__}",
                              acted=False) from e
        records = list((state.journal.load() if state.journal is not None else state.records).values())
        placed = await placed_refs(state.driver, outline, [*mine, *own_locators(state.flow, state.scope, records)])
        page = page_for(outline, state.flow, met, scope=state.scope, records=records, publishes=state.base_publishes,
                        owner_saved=state.owner_saved, placed=placed)
        page.unseen_refs = await unseen_refs(state.driver, placed, mine)
        page.submit_refs = await submit_refs(state.driver, placed, mine)
        attrs: dict[str, dict[str, str]] = {}
        for loc in mine:
            try:
                st = await state.driver.read_state(loc)  # type: ignore[union-attr]
            except Exception:  # noqa: BLE001, S112 - attributes it cannot read say nothing; its name is still checked
                continue
            if st.found:
                attrs[_loc_key(loc)] = dict(st.attributes or {})
        return page, attrs

    async def _relocated_gate(self, state: ExecState, step: Any, path: str, matched: int, loc: Any,
                              check: Any) -> bool:
        """Before a step acts through a locator a fix gave it (this run's patch, a reused repair, or the repair
        this version is): its element held to the relocate checks on the page now, its attributes read (a reused
        repair was checked on the outline alone), and its proof read before it acts. True when the step's own
        readback held already (it proves nothing); later readback steps that hold already go in
        state.held_before."""
        first = state.relocated.get(static_path(path))
        if first is None or matched < first or loc is None:
            return False
        from openajar.runner.rescue.element_checks import check_relocate
        from openajar.runner.rescue.fix_checks import others_hit

        met = static_path(path)
        page, attrs = await self._live_page(state, path, met, [loc])
        old = _origin_locator(state, met)
        try:
            check_relocate(page, old, loc, step_type=step.type, attributes=attrs.get(_loc_key(loc)),
                           others=others_hit(page, state.flow, met, state.scope, owner_saved=state.owner_saved))
        except CheckFailed as e:
            raise StepFailure("fix_check_failed", f"step {path} finds its element with a locator a fix gave it, and "
                              f"before it acted it was {e.words()}; nothing was pressed", acted=False) from e
        held = check is not None and await self._held_before(check, state, False) is True  # type: ignore[attr-defined]
        after = False
        for p, later in iter_steps(state.flow.steps):  # the readback steps right after it, up to the next action
            if after and later.type in ACTION_TYPES and ".before." not in p:
                break
            after = after or p == met
            if p == met or later.type != "readback" or ".steps." in p or ".before." in p:
                continue
            try:
                resolved = self._resolve(later, None, p, state)  # type: ignore[attr-defined]
            except StepFailure:
                continue
            # one that loads another page is read in a page of its own (rescue.own_proof, review 3's T14)
            if await self._held_before(resolved, state, False) is True:  # type: ignore[attr-defined]
                state.held_before.add(p)
        return held

    async def _holds_now(self, check: Any, state: ExecState) -> bool:
        """Does this check (on the page the run is on) hold now, read once?"""
        from openajar.runner.proof import run_check

        try:
            got = await run_check(state.driver, check.model_copy(update={"timeout_ms": 0}),  # type: ignore[arg-type]
                                  self.clock)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - a check that cannot run now proved nothing either way
            return False
        return got.passed is True

    async def _inputs_before(self, step: Any, path: str, state: ExecState, journal: Journal, control: Any) -> None:
        """Right before the commit, when a step a fix added acted since what the flow entered was last read: read it
        again, and enter again in its place what is safe to (runner.inputs), so a click that rewrote the composer
        never changes what posts."""
        if not state.inputs_dirty or not self._commit_like(step, path, state):
            return
        state.inputs_dirty = False
        again = await self._inputs_hold(state, journal, records=journal.load(), upto=static_path(path))  # type: ignore[attr-defined]
        for p in again:
            steps, i, prefix = _container(state.flow, p)
            await self._run_journaled(steps, i, prefix, state, journal, control)  # type: ignore[attr-defined]

    @staticmethod
    def _commit_like(step: Any, path: str, state: ExecState) -> bool:
        """The flow's commit, or on a flow that declares none any click or press of its own that may publish."""
        if step.type not in ACTION_TYPES or is_added(state, path) or ".each" in path:
            return False
        if getattr(step, "writes", False) or (state.commit_label and getattr(step, "label", None) == state.commit_label):
            return True
        return not state.declares_commit and step.type in ("click", "press") and state.publishes(step)

    def _replay_after_fix(self, state: ExecState, journal: Journal) -> list[str]:
        """Back to the last navigate before the failed step when the page cannot be trusted any more (the
        module's docstring). The journal paths that run again."""
        run = state.run
        rescue = run.rescue or {}
        if not fixed(run) or not (rescue.get("replay") or getattr(state.driver, "reloaded", False)):
            return []
        resume = str(rescue.get("resume_at") or "")
        order = {p: i for i, (p, _) in enumerate(iter_steps(state.flow.steps))}
        until = _key(order, resume)
        done = [r for r in state.records.values() if r.status in (StepStatus.DONE, StepStatus.SKIPPED)
                and _key(order, r.path) < until]
        navs = [r for r in done if _type(state, r.path) == "navigate"]
        if not navs:
            log.info("run %s: no navigate before step %s, so nothing is replayed", run.id, resume)
            return []
        start = _key(order, max(navs, key=lambda r: _key(order, r.path)).path)
        again = [r for r in done if _key(order, r.path) >= start]
        for r in again:  # D7.4: what acted and may have published is never done again
            step = _step(state, r.path)
            if _load_acts(step, state, r) or ((r.result or {}).get("acted") and not _enters_again(step, state, r)):
                raise self._replay_unsafe(state, r.path, step)
        for r in again:
            journal.reset(r.path)
            state.records.pop(r.path, None)
        state.replay_until = resume
        return [r.path for r in again]

    def _replay_unsafe(self, state: ExecState, path: str, step: Any) -> StepFailure:
        """rescue_replay_unsafe: the page cannot be trusted, and going back to the last navigate would do again a step
        that acted and may have published. The run stops there, counted as what it did (partial when that may have
        published)."""
        what = getattr(step, "type", "step")
        f = StepFailure("rescue_replay_unsafe", (
            f"after the fix the page could not be trusted (the rescuer acted on it, or it was loaded again), and going "
            f"back to the last page load would do step {path} ({what}) again, which acted and may have published. "
            "Nothing was done again, and the run stopped as it would have"), acted=False)
        f.path, f.index, f.step_type = path, int(path.split(".")[0]), what
        for done_path, done_step in iter_steps(state.flow.steps):
            done = state.records.get(done_path)
            if done is not None and done.status in (StepStatus.DONE, StepStatus.SKIPPED):
                self._apply(done_step, done_path, done.result or {}, state)  # type: ignore[attr-defined]
        return f

    def _skip_on_replay(self, state: ExecState, step: Any, path: str, f: StepFailure, journal: Journal
                        ) -> StepRecord | None:
        """A step a fix added that finds nothing while the run replays: passed over (the module's docstring)."""
        if state.replay_until is None or f.code not in SKIPPABLE or f.acted is not False or not is_added(state, path):
            return None
        order = {p: i for i, (p, _) in enumerate(iter_steps(state.flow.steps))}
        if _key(order, path) >= _key(order, state.replay_until):
            return None
        result = {"skipped": "a step a fix added, not on the page when the run replayed: the page it was for is gone"}
        journal.skip(path, result=result)
        return StepRecord(run_id=state.run.id, path=path, status=StepStatus.SKIPPED, result=result)


def _load_acts(step: Any, state: ExecState, rec: StepRecord) -> bool:
    """A navigate whose URL carries a query may have acted when it loaded (a vote, a join, an accept link: round 7's
    R7.6, review 4's P5), unless the owner marked it safe to repeat (`idempotent: true`)."""
    from urllib.parse import urlsplit

    if getattr(step, "type", None) != "navigate":
        return False
    if state.owner_saved and getattr(step, "idempotent", None) is True:
        return False
    urls = [str(getattr(step, "url", "") or ""), str((rec.result or {}).get("url") or "")]
    return any(urlsplit(u).query for u in urls if u)


def _enters_again(step: Any, state: ExecState, rec: StepRecord) -> bool:
    """May a replay do this done step, which acted, again (D7.4)? One the owner marked as publishing nothing, or a
    fill with no line break that the page did not act on by itself (it replaces the whole value: entered again,
    and read back before the commit). Never one that may have published: a click, a press, a choice, an upload, a
    type, a line break, a step a fix added."""
    from openajar.runner.execution import submits
    from openajar.runner.steps import is_idempotent

    if step is None:
        return False
    if not may_publish(step, owner_saved=state.owner_saved):
        return True
    return step.type == "fill" and is_idempotent(step) and not submits(step, state.scope, rec.result)


def _origin_locator(state: ExecState, met: str) -> Any:
    """The step's own locator before any fix (rendered), the relocate checks' old locator: as the repair's mark keeps
    it (D7.3), else as the version the run pinned has it."""
    try:
        loc = state.was.get(met) or step_at((state.origin or state.flow).steps, met).locator
        return loc.render(state.scope) if loc is not None else None
    except Exception:  # noqa: BLE001 - a step the origin lacks, or a locator that cannot render: role by kind
        return None


def _container(flow: Any, path: str) -> tuple[list[Any], int, str]:
    """(the list that holds the step at `path`, its index there, the journal prefix of that list)."""
    parts = path.split(".")
    if len(parts) == 1:
        return flow.steps, int(parts[0]), ""
    parent = step_at(flow.steps, ".".join(parts[:-2]))
    key = parts[-2]
    found = {"then": getattr(parent, "then", None), "else": getattr(parent, "else_", None),
             "before": getattr(parent, "before", None), "steps": getattr(parent, "steps", None)}.get(key)
    return list(found or []), int(parts[-1]), ".".join(parts[:-1]) + "."


def _step(state: ExecState, path: str) -> Any:
    try:
        return journal_step(state.flow, path)
    except (KeyError, IndexError, ValueError):
        return None


def _type(state: ExecState, path: str) -> str | None:
    step = _step(state, path)
    return getattr(step, "type", None)


def _loc_key(loc: Any) -> str:
    from openajar.runner.rescue.element_checks import key

    return key(loc)


def _closer_ref(page: Any, when: Any) -> str | None:
    from openajar.node.locate import closer

    if when is None:
        return None
    from openajar.runner.rescue.element_checks import quiet_hits

    hits = quiet_hits(page, when)
    found = closer(page.outline, page.outline.nodes[hits[0]]) if len(hits) == 1 else None
    return found.ref if found is not None else None
