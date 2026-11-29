"""Which repair a saved version holds each step from (docs/design/rescue.md 13, D7.3).

When the node saves a repair as a new version (its accept), every step the repair added or gave a locator carries
the repair's mark (steps.RepairMark: its id, the index of the first locator it gave, the step's own locator before),
and every interruption it added carries its id. The marks are part of the saved document, so they are hashed with
it, and they travel with every later version saved on top of it (a second repair accepted on top keeps the first
one's marks). So what reads them never walks a history of accepts: a run of any version knows, from that version
alone, which of its steps are a rescue's (they act in the write-proof window, and an added click is checked on the
page before it presses), and a run that fails at such a step names the repair to withdraw.

A version a person saves from its source (a push from git that holds the change, without the marks) has none: the
steps are the flow's own from then on, as the source says.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openajar.core.locator import Locator
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flows import parse_definition
from openajar.runner.steps import RepairMark, iter_steps, locators_of


@dataclass
class Marks:
    """What a version's marks say: the static paths of steps a repair added, the indexes of interruptions one added,
    per relocated step the first locator a repair gave it and its locator before, and per path the repair."""
    added: frozenset[str] = frozenset()
    ints: frozenset[int] = frozenset()
    relocated: dict[str, int] = field(default_factory=dict)
    was: dict[str, Locator] = field(default_factory=dict)
    ids: dict[str, str] = field(default_factory=dict)

    def __bool__(self) -> bool:
        return bool(self.added or self.ints or self.relocated)

    def repairs(self) -> set[str]:
        return set(self.ids.values())


def marks_of(definition: Any) -> Marks:
    added: set[str] = set()
    relocated: dict[str, int] = {}
    was: dict[str, Locator] = {}
    ids: dict[str, str] = {}
    for path, step in iter_steps(definition.steps):
        mark = getattr(step, "repair", None)
        if mark is None:
            continue
        ids[path] = mark.id
        if mark.locator is None:
            added.add(path)
        else:
            relocated[path] = mark.locator
            if mark.was is not None:
                was[path] = mark.was
    ints = set()
    for k, interruption in enumerate(definition.interruptions or []):
        if interruption.repair:
            ints.add(k)
            ids[f"interruptions.{k}"] = interruption.repair
    return Marks(frozenset(added), frozenset(ints), relocated, was, ids)


def mark(patched: FlowDefinition, origin: FlowDefinition, repair_id: str) -> FlowDefinition:
    """`patched` (a repair's patch applied to `origin`) with every step the repair added or gave a locator marked as
    the repair's, and every interruption it added. A step marked already keeps its mark (the repair it came from)."""
    had = {p: (s, [loc.model_dump(exclude_none=True) for loc in locators_of(s)]) for p, s in iter_steps(origin.steps)}
    doc = patched.canonical()
    for path, step in iter_steps(patched.steps):
        if getattr(step, "repair", None) is not None:
            continue
        new: dict[str, Any] | None = None
        if path not in had:
            new = {"id": repair_id}
        else:
            old_step, old = had[path]
            now = [loc.model_dump(exclude_none=True) for loc in locators_of(step)]
            first = next((i for i, (a, b) in enumerate(zip(old, now, strict=False)) if a != b), None)
            if first is None and len(now) > len(old):
                first = len(old)
            if first is not None:
                new = {"id": repair_id, "locator": first}
                own = getattr(old_step, "locator", None)
                if own is not None:
                    new["was"] = own.model_dump(exclude_none=True, by_alias=True)
            elif (old_step.type, step.type) == ("wait_for", "pause"):  # a removed wait (D7.5): the pause is the repair's
                new = {"id": repair_id}
        if new is not None:
            _at(doc["steps"], path)["repair"] = RepairMark.model_validate(new).model_dump(exclude_none=True)
    ints = doc.get("interruptions") or []
    for k in range(len(origin.interruptions or []), len(ints)):
        ints[k].setdefault("repair", repair_id)
    return parse_definition(doc)


def unmark(definition: FlowDefinition, repair_id: str) -> FlowDefinition:
    """`definition` with the marks of `repair_id` taken off (what is left of it is no longer the repair's)."""
    doc = definition.canonical()
    for path, step in iter_steps(definition.steps):
        mark_ = getattr(step, "repair", None)
        if mark_ is not None and mark_.id == repair_id:
            _at(doc["steps"], path).pop("repair", None)
    for interruption in doc.get("interruptions") or []:
        if interruption.get("repair") == repair_id:
            interruption.pop("repair", None)
    return parse_definition(doc)


def _at(steps: list[dict[str, Any]], path: str) -> dict[str, Any]:
    """The step dict at a static path ('7', '6.then.0', '7.before.1', '6.steps.2')."""
    parts = path.split(".")
    node = steps[int(parts[0])]
    for key, idx in zip(parts[1::2], parts[2::2], strict=False):
        node = node[key][int(idx)]
    return node
