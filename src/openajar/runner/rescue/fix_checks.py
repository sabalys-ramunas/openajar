"""A fix's operations held to the element checks (rescue/element_checks.py) on the page as it is now: what each
operation's element is, which checks apply to it, and the run's facts they read (the flow's site, its own
dialogs, what its steps from the failed one on find, what a step a fix added already pressed). Called by
run_rescue with the outline and the attributes it read on the lane, and by the reuse of a proven repair with
the outline of the page at the stop. Pure."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from openajar.core.locator import Locator
from openajar.core.template import TemplateError
from openajar.node.locate import BLOCKING_ROLES
from openajar.runner.interruptions import INT_PATH, journal_step
from openajar.runner.records import StepStatus
from openajar.runner.rescue.element_checks import (
    CheckFailed,
    Page,
    check_added_click,
    check_page,
    check_relocate,
    css_only,
    key,
    locators_hit,
    quiet_hits,
)
from openajar.runner.rescue.patch import parse_ops
from openajar.runner.steps import ACTION_TYPES, iter_steps, locators_of, may_publish, step_at

ENTER_KEYS = frozenset({"Enter"})  # a press that submits whatever has focus: only on an element the checks read


def publishing(definition: Any, step: Any, *, owner_saved: bool) -> bool:
    """A step that may publish, a connector's commit step always (ExecState.publishes)."""
    label = ((definition.connector or {}).get("commit") or {}).get("step")
    if step.type in ACTION_TYPES and label and getattr(step, "label", None) == label:
        return True
    return may_publish(step, owner_saved=owner_saved)


def _rendered(loc: Locator | None, scope: dict[str, Any]) -> Locator | None:
    if loc is None:
        return None
    try:
        return loc.render(scope)
    except (TemplateError, ValueError):
        return None  # a locator that needs a value the run saved later finds nothing now


def own_dialogs(definition: Any, scope: dict[str, Any]) -> list[str]:
    """Names of the dialogs the flow's own steps anchor on (rescue.brief._own_dialogs, from the definition)."""
    names: list[str] = []
    for _, step in iter_steps(definition.steps):
        for loc in locators_of(step):
            cur = _rendered(loc, scope)
            while cur is not None:
                if cur.role in BLOCKING_ROLES and cur.name:
                    names.append(cur.name)
                cur = cur.within
    return names


def flow_locators(definition: Any, path: str, scope: dict[str, Any]) -> list[Locator]:
    """The locators of the flow's action steps from step `path` (static) on, in the run's order: its commit, and
    each later step a fix must never do early or out of order."""
    out: list[Locator] = []
    seen = False
    for p, step in iter_steps(definition.steps):
        seen = seen or p == path
        if not seen or step.type not in ACTION_TYPES:
            continue
        out += [r for loc in locators_of(step) if (r := _rendered(loc, scope)) is not None]
    return out


def acted_added(definition: Any, records: list[Any], scope: dict[str, Any]) -> list[Locator]:
    """The locators of steps a fix added (inserted '7.before.0', an interruption's '7.int0.0') that acted in this
    run, as the journal has them."""
    out: list[Locator] = []
    for rec in records:
        added = ".before." in rec.path or INT_PATH.match(rec.path) is not None
        if not added or rec.status != StepStatus.DONE or not (rec.result or {}).get("acted"):
            continue
        try:
            step = journal_step(definition, rec.path)
        except (KeyError, IndexError, ValueError):
            continue
        out += [r for loc in locators_of(step) if (r := _rendered(loc, scope)) is not None]
    return out


async def placed_refs(driver: Any, outline: str, locs: list[Locator]) -> dict[str, str]:
    """{element_checks.key(locator): ref}: where the browser places the one element each locator resolves to on
    `outline` (FlowDriver.locator_lines). Empty when the driver cannot say."""
    lines_of = getattr(driver, "locator_lines", None)
    if not locs or not callable(lines_of):
        return {}
    try:
        lines = await lines_of(outline, locs)
    except Exception:  # noqa: BLE001 - a browser that cannot place them places nothing
        return {}
    text = outline.splitlines()
    out: dict[str, str] = {}
    for loc, at in zip(locs, lines or [], strict=False):
        line = text[at] if at is not None and 0 <= at < len(text) else ""
        if "[ref=" in line:
            out[key(loc)] = line.split("[ref=", 1)[1].split("]", 1)[0]
    return out


def page_for(outline: str, definition: Any, path: str, *, scope: dict[str, Any], records: list[Any],
             publishes: bool = True) -> Page:
    """`publishes`: the flow, as the run was authorized for it (its version's effect), may publish; a fix added to
    one that does not may only add a click that closes something (the `raise` check)."""
    page = Page.of(outline, domain=definition.domain, own_dialogs=own_dialogs(definition, scope), publishes=publishes)
    page.flow_elements = locators_hit(page, flow_locators(definition, path, scope))
    page.acted_added = locators_hit(page, acted_added(definition, records, scope))
    return page


def check_ops(page: Page, definition: Any, path: str, ops: list[dict[str, Any]], *, owner_saved: bool,
              scope: dict[str, Any], attributes: Callable[[Locator], dict[str, str] | None] = lambda _loc: None,
              close_ref: str | None = None) -> None:
    """Every operation's element held to its checks; CheckFailed names the first that fails. `definition` is the
    run's flow as patched before these operations, `path` the failed step's static path. A page that asks whether
    a person is there refuses every operation, whatever it is (`verification`)."""
    check_page(page)
    try:
        step = step_at(definition.steps, path)
    except (KeyError, IndexError, ValueError):
        step = None
    for op in parse_ops(ops):
        if op.op in ("set_locator", "add_alternate") and step is not None and \
                publishing(definition, step, owner_saved=owner_saved):
            new = _rendered(op.locator, scope)
            if new is None:
                raise CheckFailed("one_element", f"{op.locator.describe()} cannot be placed on the page now")
            if css_only(new) and page.placed is None:
                continue  # no browser to place a CSS locator: the fix's own check placed it (a reuse at the stop)
            check_relocate(page, _rendered(step.locator, scope), new, step_type=step.type, attributes=attributes(new))
        elif op.op == "add_interruption":
            when = _rendered(op.interruption.when, scope)
            for added in op.interruption.steps:
                _added(page, added, scope, attributes, when=when, close_ref=close_ref, dismiss=True)
        elif op.op == "insert_steps":
            for added in op.steps:
                _added(page, added, scope, attributes, later_ok=True)


def _added(page: Page, step: Any, scope: dict[str, Any], attributes: Callable[[Locator], dict[str, str] | None],
           *, when: Locator | None = None, close_ref: str | None = None, dismiss: bool = False,
           later_ok: bool = False) -> None:
    """One added click or press held to its checks. `later_ok`: an inserted step whose element is not on the page
    now (a later screen of a new screen's steps) is left to the same checks right before it acts
    (rescue.goes_on), when its page is there."""
    if step.type not in ("click", "press"):
        return  # a wait or a pause acts on nothing
    loc = _rendered(getattr(step, "locator", None), scope)
    if loc is None:
        if step.type == "press" and getattr(step, "key", None) in ENTER_KEYS:
            raise CheckFailed("flow_element", "an Enter with no element acts on whatever has focus, which may be "
                                              "the flow's own form: name the element it presses")
        return  # Escape, Tab, an arrow: a key that submits nothing
    if css_only(loc) and page.placed is None:
        return  # no browser to place a CSS locator here: the check right before it presses does (rescue.goes_on)
    if later_ok and not css_only(loc) and not quiet_hits(page, loc):
        return
    check_added_click(page, loc, attributes=attributes(loc), when=when, close_ref=close_ref, dismiss=dismiss)
