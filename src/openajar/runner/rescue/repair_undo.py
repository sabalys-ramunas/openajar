"""A withdrawn repair taken back out of a flow's newest version (docs/design/rescue.md 13, A5; review 2's S17).

When a repair stops proving itself it is withdrawn, and the version its accept produced is rolled back to the one
before when nothing was saved since. When something was saved on top (an agent's newer version that kept the
repair's alternate), rolling back would lose that save, so instead the repair's own changes are taken out of the
newest version, step by step, and that is saved as a new version: an alternate it added goes, a locator it set goes
back to the one before, steps it inserted go, an interruption it added goes, a step it removed comes back. What
someone changed since on the same step is kept as it is. Pure: `undone` returns the definition, or None when the
newest version holds nothing of the repair.
"""

from __future__ import annotations

from typing import Any

from openajar.core.errors import InvalidRequest
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flows import parse_definition
from openajar.runner.rescue.patch import (
    AddAlternate,
    AddInterruption,
    InsertSteps,
    PatchRefused,
    RemoveStep,
    SetLocator,
    _dump,
    _find,
    is_removed,
    parse_ops,
)


def undone(head: FlowDefinition, origin: FlowDefinition, ops: list[Any]) -> FlowDefinition | None:
    """`head` with what `ops` (applied to `origin`) changed taken out again, or None when it holds none of it."""
    doc = head.canonical()
    before = origin.canonical()
    changed = False
    for op in parse_ops(ops):
        if isinstance(op, AddInterruption):
            have = list(doc.get("interruptions") or [])
            keep = [i for i in have if _unmarked(i) != _dump(op.interruption)]
            if len(keep) != len(have):
                doc["interruptions"], changed = keep, True
            if not doc["interruptions"]:
                doc.pop("interruptions")
            continue
        try:
            container, i = _find(doc["steps"], op.path, "undo")
        except PatchRefused:
            continue  # the step is gone from the newest version: nothing of the repair is left there
        changed = _undo_step(container, i, op, before) or changed
    if not changed:
        return None
    try:
        return parse_definition(doc)
    except InvalidRequest:
        return None


def _undo_step(container: list[Any], i: int, op: Any, before: dict[str, Any]) -> bool:
    step = container[i]
    if isinstance(op, AddAlternate | SetLocator):
        new = _dump(op.locator)
        alts = list(step.get("alternates") or [])
        if isinstance(op, SetLocator) and step.get("locator") == new:
            old = _origin_step(before, op.path)
            if old is None or "locator" not in old:
                return False
            step["locator"] = old["locator"]
            return True
        if new in alts:
            alts.remove(new)
            if alts:
                step["alternates"] = alts
            else:
                step.pop("alternates", None)
            return True
        return False
    if isinstance(op, InsertSteps):
        have = list(step.get("before") or [])
        changed = False
        for added in (_dump(s) for s in op.steps):
            hit = next((h for h in have if _unmarked(h) == added), None)
            if hit is not None:
                have.remove(hit)
                changed = True
        if have:
            step["before"] = have
        else:
            step.pop("before", None)
        return changed
    if isinstance(op, RemoveStep) and is_removed(step):
        old = _origin_step(before, op.path)
        if old is None:
            return False
        container[i] = {**old, **({"before": step["before"]} if step.get("before") else {})}
        return True
    return False


def _unmarked(item: dict[str, Any]) -> dict[str, Any]:
    """A step or an interruption as the repair's patch wrote it: without the mark its accept gave it (D7.3)."""
    return {k: v for k, v in item.items() if k != "repair"}


def _origin_step(doc: dict[str, Any], path: str) -> dict[str, Any] | None:
    try:
        container, i = _find(doc["steps"], path, "undo")
    except PatchRefused:
        return None
    return dict(container[i])
