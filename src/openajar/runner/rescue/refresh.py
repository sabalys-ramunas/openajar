"""A waiting run's brief after a node restart (the real-agent matrix, f07_restart_while_waiting).

The brief is built once, at the stop, from the outline of the browser the run had then: its candidates and what
stands in the way are refs of that browser. A restart ends that browser, so every ref in the brief names nothing,
or, once the new browser numbers its own elements, something else. So:

- on recover every run still waiting is marked `stale`: its brief shows no ref (no candidate, no blocking) and says
  why, so no rescuer names an element of the dead browser;
- in the background, and again before any fix (run_rescue), the brief is rebuilt from the live page: the lane is
  opened, the page the run's last done step was on loaded again (a GET), and the candidates and what stands in the
  way read from its outline, as at the stop (rescue.stop.offer), ranked again (what earlier fixes tried last). The
  rest (the step, its error, what acted) is the stop's;
- a fix sent while the brief was stale that names something from it (a ref, a candidate's index, the close of a
  dismiss) which on the live page is another element, or none, is refused with no try spent, the fresh brief with
  it; a ref the rescuer read from the live page itself, one that still names the same element, a locator, a remove
  or a give up goes on as always;
- the pilot is handed a run only once its brief is fresh;
- the new browser holds nothing the run entered, so when the run goes on after the fix it goes back to its last
  navigate and does those steps again itself (rescue.goes_on, under D7.4: what may have published is never done
  again).
"""

from __future__ import annotations

import logging
from typing import Any

from openajar.core.models import RunStatus
from openajar.runner.records import Run

log = logging.getLogger("openajar.runner")

STALE = ("the node restarted after this brief was built, so the browser its refs named is gone; the node reads the "
         "page again: call run_status for the new brief, or send a locator")


def stale_view(brief: dict[str, Any]) -> dict[str, Any]:
    """The brief as shown while it is stale: no ref of the dead browser."""
    return {**brief, "candidates": [], "blocking": None, "stale": STALE}


def mark_stale(runner: Any) -> int:
    """On recover: every run still waiting for a fix has a brief of the browser that is gone."""
    n = 0
    for run in runner.store.list_runs(status=RunStatus.WAITING_RESCUE, limit=500, oldest_first=True):
        state = dict(run.rescue or {})
        if not state.get("needed") or state.get("stale"):
            continue
        run.rescue = {**state, "stale": True}
        if runner.store.save_run(run, expect={RunStatus.WAITING_RESCUE}):
            n += 1
    return n


def _last_url(runner: Any, run: Run) -> str | None:
    """The page the run's last done step was on (its private state keeps a URL the shown one masks)."""
    from openajar.runner.records import StepStatus

    private = runner.store.step_states(run.id)
    url = None
    for rec in runner.store.steps(run.id):
        if rec.status == StepStatus.DONE:
            url = (private.get(rec.path) or {}).get("url") or (rec.result or {}).get("url") or url
    return url


async def refresh(runner: Any, run: Run) -> Run:
    """The brief of a stale waiting run rebuilt from the live page (the module docstring). The run, saved; as it was
    when the lane or the page could not be read (it stays stale, and the next call tries again)."""
    from openajar.runner.execution import ExecState, StepFailure
    from openajar.runner.rescue import brief as briefs
    from openajar.runner.rescue import fix_checks
    from openajar.runner.rescue.stop import patched
    from openajar.runner.rescue.waiting import page_key
    from openajar.runner.steps import step_at

    state = dict(run.rescue or {})
    if not state.get("stale"):
        return run
    needed = dict(state.get("needed") or {})
    try:
        fv = runner.flows.get(run.flow_id or "", run.flow_version)
        flow = patched(fv.definition, run)
        path = str(state.get("path"))
        step = step_at(flow.steps, path)
        url = _last_url(runner, run)
        async with runner.lane_session(run.lane or "") as driver:
            if url and await driver.current_url() != url:
                await driver.navigate(url)
            outline = await driver.outline()
            now_url = await driver.current_url()
            read_cover = getattr(driver, "cover", None)
            cover = await read_cover(None, outline) if callable(read_cover) else None
    except Exception:  # a lane that cannot be read now leaves the brief stale, shown without refs
        log.info("run %s: its brief could not be read again after the restart", run.id, exc_info=True)
        return run
    ex = ExecState(run=run, flow=flow, records={}, scope=fix_checks.run_scope(runner.store, run),
                   scrub=runner.flows.scrubber(fv, dict(run.params or {})))
    f = StepFailure(str((needed.get("error") or {}).get("code") or "element_not_found"), "", acted=False)
    f.path = path
    new = briefs.build(ex, f, step, outline=outline, url=now_url, cover=cover)
    needed.update(candidates=new["candidates"], blocking=new["blocking"], url=new["url"])
    needed = runner._tried_last(run, {"needed": needed, "pages": {"failure": outline}, "path": path})
    runner.store.put_step_state(run.id, page_key(int(state.get("count") or 0), "failure"), {"outline": outline})
    fresh = runner.get(run.id)
    if fresh is None or fresh.status != RunStatus.WAITING_RESCUE:
        return fresh or run
    rest = {k: v for k, v in dict(fresh.rescue or {}).items() if k != "stale"}
    fresh.rescue = {**rest, "needed": needed, "restarted": True}
    if not runner.store.save_run(fresh, expect={RunStatus.WAITING_RESCUE}):
        return runner.get(run.id) or fresh
    runner._emit(fresh)
    return fresh


def moved(before: dict[str, Any], after: dict[str, Any], *, ref: str | None, candidate: int | None,
          steps: list[dict] | None, dismiss: bool) -> bool:
    """Does what a fix names from the stale brief (`before`) name another element, or none, in the rebuilt one?"""
    def texts(needed: dict[str, Any]) -> dict[str, tuple[str, str]]:  # its role and name, and where it is (P4)
        return {str(c.get("ref")): (str(c.get("text")), str(c.get("within") or "")) for c in needed.get("candidates")
                or []}

    old, new = texts(before), texts(after)
    refs = [ref] if ref else []
    refs += [str(s["ref"]) for s in steps or [] if isinstance(s, dict) and s.get("ref")]
    if any(r in old and new.get(r) != old[r] for r in refs):
        return True
    if candidate is not None:
        was, now = list(before.get("candidates") or []), list(after.get("candidates") or [])
        if not (0 <= candidate < len(was)) or candidate >= len(now) or any(
                was[candidate].get(k) != now[candidate].get(k) for k in ("text", "within")):
            return True
    close = any(isinstance(s, dict) and s.get("close") for s in steps or [])
    if dismiss or close:
        def shut(needed: dict[str, Any]) -> Any:
            return ((needed.get("blocking") or {}).get("close") or {}).get("text")

        return shut(before) != shut(after)
    return False
