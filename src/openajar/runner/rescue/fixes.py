"""A fix, from the short closed list, as patch operations (docs/design/rescue.md 4.4), and the rules of
section 2 it is held to. Pure: the tool (rescue/tools.py) resolves refs to locators on the lane first.

    relocate  ref or locator; keep_old (default true)   add_alternate, or set_locator without keep_old
    dismiss   ref or locator of what to press; when (default: the brief's blocking); name
                                                         add_interruption (run once at the fix too)
    insert    steps (click, press, wait_for, pause) or recorded: true
                                                         insert_steps before the failed step
    remove    none                                       remove_step (a wait_for, scroll_to or pause)
    give_up   reason                                     no operation: the run ends with its error

`check` applies the new operations to the run's flow as patched so far and, all of them, to the pinned
version (patch.apply: parsed as any save is, then check_fix_scope: a fix changes where a step finds its
element and what stands in the way, nothing else), lints the result as flow_save does, refuses a locator
that holds a vault value, and says whether a person must say yes before the run goes on: a fix on a step
that may publish (or the connector's commit step), or one that raises the flow's effective effect above
what the run was authorized for.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openajar.core.locator import Locator
from openajar.core.models import Effect
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flows import lint
from openajar.runner.rescue.brief import fixes_for
from openajar.runner.rescue.patch import (
    PatchRefused,
    added_publishing_step,
    apply,
    parse_ops,
    raises_effect,
    touches_publishing_step,
)
from openajar.runner.steps import FIX_STEP_TYPES, step_at

KINDS = ("relocate", "dismiss", "insert", "remove", "give_up")
RECORDED_TYPES = {"click": "click", "press": "press"}  # what a recorded act becomes; a scroll is left out
NAME_CHARS = 60
# the fields a rescuer may give on a step it adds: where it acts and how long it waits, nothing that says
# what the step means. `publishes`, `writes`, `readback`, `save_as`, `idempotent`, `label` (a connector's
# commit step is known by its label) and `alternates` never come from the rescuer: they are dropped, so an
# added click is rated as any click (docs/design/rescue.md 2: an agent never lowers a flow below its steps)
ADDED_FIELDS = frozenset({"type", "locator", "key", "state", "timeout_ms", "min_ms", "max_ms"})


class FixRefused(Exception):
    """A fix that cannot be applied: `message` says why in plain words, and it spends a try."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class Fixing:
    """What a fix is checked against: the pinned version, the run's patch so far, the failed step."""

    base: FlowDefinition
    ops_so_far: list[dict[str, Any]]
    path: str  # the failed step's path as the journal names it ('6.each2.1')
    static: str  # the definition's path ('6.steps.1')
    owner_saved: bool = False
    commit_label: str | None = None
    connector: bool = False  # a compiled connector flow: only its commit step publishes (connectors.lint)
    current: FlowDefinition = field(init=False)

    def __post_init__(self) -> None:
        self.current = apply(self.base, self.ops_so_far) if self.ops_so_far else self.base

    @property
    def step(self) -> Any:
        return step_at(self.current.steps, self.static)


@dataclass
class Checked:
    ops: list[dict[str, Any]]
    definition: FlowDefinition  # the run's flow once this fix is applied
    effect: Effect  # its effective effect
    asks_person: bool
    why_person: str | None
    warnings: list[str]


def name_for(when: Locator) -> str:
    text = " ".join(f"dismiss {when.describe()}".split())
    return text if len(text) <= NAME_CHARS else text[:NAME_CHARS - 3].rstrip() + "..."


def ops_for(kind: str, fx: Fixing, *, locator: Locator | None = None, keep_old: bool = True,
            when: Locator | None = None, name: str | None = None,
            steps: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """The patch operations a fix becomes. FixRefused when this kind does not fit the failed step."""
    if kind not in KINDS or kind == "give_up":
        raise FixRefused(f"kind is one of {', '.join(KINDS[:-1])} (give_up ends the run)")
    allowed = fixes_for(fx.step, fx.path)
    if kind not in allowed:
        raise FixRefused(f"{kind} does not fit step {fx.path} ({fx.step.type}): this step takes "
                         f"{', '.join(k for k in allowed if k != 'give_up')}")
    if kind == "relocate":
        if locator is None:
            raise FixRefused("relocate needs the element: a ref from the brief or a snapshot, or a locator")
        return [{"op": "add_alternate" if keep_old else "set_locator", "path": fx.static,
                 "locator": _dump(locator)}]
    if kind == "dismiss":
        if locator is None:
            raise FixRefused("dismiss needs what to press: a ref (the brief's blocking.close) or a locator")
        if when is None:
            raise FixRefused("dismiss needs `when`, the dialog that stands in the way: the brief shows none, so "
                             "pass its ref or a locator")
        interruption = {"name": (name or name_for(when)).strip()[:NAME_CHARS], "when": _dump(when),
                        "steps": [_marked(fx, {"type": "click", "locator": _dump(locator)})]}
        return [{"op": "add_interruption", "interruption": interruption}]
    if kind == "insert":
        if not steps:
            raise FixRefused("insert needs steps (click, press, wait_for, pause), or recorded: true after you acted "
                             "on the browser with browser_act")
        for i, step in enumerate(steps):
            if step.get("type") not in FIX_STEP_TYPES:
                raise FixRefused(f"inserted step {i} is a {step.get('type')}: only click, press, wait_for and pause "
                                 "can be added, so a fix never enters text, uploads, leaves the page or reads")
        return [{"op": "insert_steps", "path": _insert_path(fx), "steps": [_marked(fx, added(s)) for s in steps]}]
    return [{"op": "remove_step", "path": fx.static}]


def added(step: dict[str, Any]) -> dict[str, Any]:
    """A step a rescuer gives, with only the fields it may give (ADDED_FIELDS)."""
    return {k: v for k, v in step.items() if k in ADDED_FIELDS}


def dropped(steps: list[dict[str, Any]] | None) -> list[str]:
    """The fields of a rescuer's steps that `added` leaves out, to tell it so."""
    return sorted({k for s in steps or [] if isinstance(s, dict) for k in s if k not in ADDED_FIELDS | {"ref"}})


def _marked(fx: Fixing, step: dict[str, Any]) -> dict[str, Any]:
    """A click or press a fix adds to a connector flow publishes nothing: only the connector's commit step
    publishes (its lint's rule), and the lane's egress guard holds the run's page to the one commit request
    it declared (node.egress.FlowCommit), so an added click cannot publish anything else."""
    if fx.connector and step.get("type") in ("click", "press"):
        return {**step, "publishes": False}
    return step


def _insert_path(fx: Fixing) -> str:
    if ".before." in fx.static:
        raise FixRefused(f"step {fx.path} was inserted by a fix, and nothing is inserted before an inserted step: "
                         "relocate it instead")
    return fx.static


def recorded_steps(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the rescuer did on the lane since the stop, as steps to insert (clicks and presses only)."""
    out: list[dict[str, Any]] = []
    for ev in events:
        action = ev.get("action")
        if action == "scroll":
            continue
        if ev.get("ok") is False:
            raise FixRefused(f"one of your acts on the browser since the stop (a {action}) did not work, so it is not "
                             "a step the page took: act again until it works, then insert, or pass the steps by hand")
        if action not in RECORDED_TYPES:
            raise FixRefused(f"you did a {action} on the browser since the stop: an inserted step only clicks, "
                             "presses, waits or pauses, so a fix never types, uploads or leaves the page")
        if not ev.get("locator") and action == "click":
            raise FixRefused("one of your clicks has no durable locator (its element had no role and name): "
                             "insert the steps by hand")
        step: dict[str, Any] = {"type": RECORDED_TYPES[action]}
        if ev.get("locator"):
            step["locator"] = ev["locator"]
        if action == "press":
            step["key"] = ev.get("key") or "Enter"
        out.append(step)
    if not out:
        raise FixRefused("nothing was recorded on the browser since the stop: act with browser_act first, or pass "
                         "the steps")
    return out


def check(fx: Fixing, ops: list[dict[str, Any]], *, secret: Any = None) -> Checked:
    """The fix held to section 2 (the module's docstring). FixRefused says why it cannot be applied."""
    try:
        parse_ops(ops)
        after = apply(fx.current, ops)
        apply(fx.base, [*fx.ops_so_far, *ops])  # the whole patch, from the version the run pinned
    except PatchRefused as e:
        raise FixRefused(e.message) from e
    if secret is not None:
        for text in _strings(ops):
            if secret(text) != text:
                raise FixRefused("the fix holds a value from the vault, and a flow never holds a secret")
    effect = after.effective_effect(owner_saved=fx.owner_saved)[0]
    why = None
    adds = any(added_publishing_step(fx.current, op) for op in parse_ops(ops))
    if not adds and (touches_publishing_step(fx.current, ops, fx.owner_saved) or _touches_commit(fx, ops)):
        why = f"it changes step {fx.path}, which may publish"
    elif (raised := raises_effect(fx.current, after, owner_saved=fx.owner_saved)) is not None:
        why = f"it raises what the run may do to {raised}"
    elif adds:
        why = "it adds a click or a key press, and a step a fix adds may publish"
    return Checked(ops=ops, definition=after, effect=effect, asks_person=why is not None, why_person=why,
                   warnings=lint(after, effect=effect))


def _touches_commit(fx: Fixing, ops: list[dict[str, Any]]) -> bool:
    """A connector's commit step always counts as publishing, whatever its marks say."""
    if not fx.commit_label:
        return False
    for op in ops:
        path = op.get("path")
        if path is None:
            continue
        try:
            if getattr(step_at(fx.current.steps, path), "label", None) == fx.commit_label:
                return True
        except (KeyError, IndexError, ValueError):
            continue
    return False


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    return [s for v in value for s in _strings(v)] if isinstance(value, list) else []


def _dump(loc: Locator) -> dict[str, Any]:
    return loc.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
