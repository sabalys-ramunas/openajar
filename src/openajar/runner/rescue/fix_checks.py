"""A fix's operations held to the element checks (rescue/element_checks.py) on the page as it is now: what each
operation's element is, which checks apply to it, and the run's facts they read (the flow's site, its own
dialogs, what its steps from the failed one on find, what a step a fix added already pressed). Called by
run_rescue with the outline and the attributes it read on the lane, and by the reuse of a proven repair with
the outline of the page at the stop. Pure."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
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
    own_hits,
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
    """The locators of the flow's own action steps (every one, its commit and the steps before the failed one
    included, their alternates too, not a step a fix added), rendered with the run's scope: a fix never presses
    one of them out of the flow's order (an Enter on the field the flow filled submits its form as the commit
    does). `path` is kept for callers that pass the failed step."""
    del path
    out: list[Locator] = []
    for p, step in iter_steps(definition.steps):
        if ".before." in p or step.type not in ACTION_TYPES:
            continue
        out += [r for loc in locators_of(step) if (r := _rendered(loc, scope)) is not None]
    return out


def others_hit(page: Page, definition: Any, path: str, scope: dict[str, Any], *, owner_saved: bool = False
               ) -> frozenset[int]:
    """What the flow's own later steps that may publish (the commit above all) find on the page, rendered, where
    the browser placed it or the outline matches one to three: a relocate never moves a step before them onto one
    of them, or the run would press it before they do."""
    later = [s for s in publishing_ahead(definition, path, owner_saved=owner_saved)
             if s is not _step_or_none(definition, path)]
    return locators_hit(page, [r for s in later for loc in locators_of(s) if (r := _rendered(loc, scope)) is not None])


def _step_or_none(definition: Any, path: str) -> Any:
    try:
        return step_at(definition.steps, path)
    except (KeyError, IndexError, ValueError):
        return None


def publishing_ahead(definition: Any, path: str, *, owner_saved: bool) -> list[Any]:
    """The flow's own steps from `path` (static) on, the commit included, that may publish."""
    seen, out = False, []
    for p, step in iter_steps(definition.steps):
        seen = seen or p == path or p.startswith(f"{path}.before.")
        if seen and step.type in ACTION_TYPES and ".before." not in p and \
                publishing(definition, step, owner_saved=owner_saved):
            out.append(step)
    return out


def _names(steps: list[Any], scope: dict[str, Any]) -> frozenset[str]:
    """The exact names those steps find their elements by (rendered), as words.normal leaves them."""
    from openajar.runner.rescue.words import normal

    out: set[str] = set()
    for step in steps:
        for loc in locators_of(step):
            r = _rendered(loc, scope)
            if r is not None and r.name and r.match == "exact":
                out.add(normal(r.name))
    return frozenset(out)


def run_scope(store: Any, run: Any) -> dict[str, Any]:
    """The run's scope as its next step renders it: its params, its trigger, and the values its done steps
    saved (the journal's private state holds them verbatim), so a locator that names a saved value is checked
    as the run will find it, never rendered to nothing."""
    saved: dict[str, Any] = {}
    private = store.step_states(run.id)
    for rec in store.steps(run.id):
        if rec.status == StepStatus.DONE:
            saved.update((private.get(rec.path) or {}).get("vars") or (rec.result or {}).get("vars") or {})
    return {**(run.params or {}), "vars": saved, "trigger": getattr(run, "trigger", None) or {}}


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


PLACE_AT_ONCE = 12  # locators one locator_lines call places (node/flow_css.MAX_SELECTORS)


async def placed_refs(driver: Any, outline: str, locs: list[Locator]) -> dict[str, str] | None:
    """{element_checks.key(locator): ref}: where the browser places the one element each locator resolves to on
    `outline` (FlowDriver.locator_lines), a few at a time. None when the driver cannot say (no browser to ask):
    the checks then read the outline alone, and refuse what only a browser could place."""
    lines_of = getattr(driver, "locator_lines", None)
    if not callable(lines_of):
        return None
    lines: list[int | None] = []
    for start in range(0, len(locs), PLACE_AT_ONCE):
        part = locs[start:start + PLACE_AT_ONCE]
        try:
            got = list(await lines_of(outline, part) or [])
        except Exception:  # noqa: BLE001 - a browser that cannot place them places nothing
            return None
        lines += (got + [None] * len(part))[:len(part)]
    text = outline.splitlines()
    out: dict[str, str] = {}
    for loc, at in zip(locs, lines, strict=False):
        line = text[at] if at is not None and 0 <= at < len(text) else ""
        if "[ref=" in line:
            out[key(loc)] = line.split("[ref=", 1)[1].split("]", 1)[0]
    return out


async def unseen_refs(driver: Any, placed: dict[str, str] | None, locs: list[Locator]) -> frozenset[str]:
    """The refs, of where the browser placed these locators, that a person could not see (FlowDriver.reach)."""
    read = getattr(driver, "reach", None)
    refs = [r for loc in locs if (r := (placed or {}).get(key(loc)))]
    if not callable(read) or not refs:
        return frozenset()
    try:
        got = dict(await read("", refs))
    except Exception:  # noqa: BLE001 - a browser that cannot say leaves the outline's box to say it
        return frozenset()
    return frozenset(r for r, kind in got.items() if kind == "unseen")


async def submit_refs(driver: Any, placed: dict[str, str] | None, locs: list[Locator]) -> frozenset[str]:
    """The refs, of where the browser placed these locators, that submit a form (FlowDriver.kinds "submit")."""
    read = getattr(driver, "kinds", None)
    refs = [r for loc in locs if (r := (placed or {}).get(key(loc)))]
    if not callable(read) or not refs:
        return frozenset()
    try:
        got = dict(await read("", refs))
    except Exception:  # noqa: BLE001 - a browser that cannot say leaves the name checks and the window
        return frozenset()
    return frozenset(r for r, kind in got.items() if kind == "submit")


def own_locators(definition: Any, scope: dict[str, Any], records: list[Any]) -> list[Locator]:
    """What page_for marks as the flow's own (flow_locators) and what an added step pressed, rendered: the
    browser places each (placed_refs), so one the outline cannot match (CSS) is still the flow's."""
    return [*flow_locators(definition, "", scope), *acted_added(definition, records, scope)]


def page_for(outline: str, definition: Any, path: str, *, scope: dict[str, Any], records: list[Any],
             publishes: bool = True, owner_saved: bool = False, placed: dict[str, str] | None = None) -> Page:
    """`publishes`: the flow, as the run was authorized for it (its version's effect), may publish; a fix added to
    one that does not may only add a click that closes something (the `raise` check). `placed`: where the browser
    placed the fix's elements and own_locators' (placed_refs), None when no browser was asked."""
    ahead = publishing_ahead(definition, path, owner_saved=owner_saved)
    page = Page.of(outline, domain=definition.domain, own_dialogs=own_dialogs(definition, scope), publishes=publishes,
                   placed=placed, ahead_publishes=bool(ahead), publish_names=_names(ahead, scope))
    page.flow_elements, page.unplaced = own_hits(page, flow_locators(definition, path, scope))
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
        if op.op in ("set_locator", "add_alternate") and step is not None:  # any step: A3 for every relocate
            new = _rendered(op.locator, scope)
            if new is None:
                raise CheckFailed("one_element", f"{op.locator.describe()} cannot be placed on the page now")
            if css_only(new) and page.placed is None:
                continue  # no browser to place a CSS locator: the fix's own check placed it (a reuse at the stop)
            check_relocate(page, _rendered(step.locator, scope), new, step_type=step.type, attributes=attributes(new),
                           others=others_hit(page, definition, path, scope, owner_saved=owner_saved))
        elif op.op == "add_interruption":
            when = _rendered(op.interruption.when, scope)
            for added in op.interruption.steps:
                _added(page, added, scope, attributes, when=when, close_ref=close_ref, dismiss=True)
        elif op.op == "insert_steps":
            for added in op.steps:
                _added(page, added, scope, attributes, close_ref=close_ref, later_ok=True)


def _added(page: Page, step: Any, scope: dict[str, Any], attributes: Callable[[Locator], dict[str, str] | None],
           *, when: Locator | None = None, close_ref: str | None = None, dismiss: bool = False,
           later_ok: bool = False, final: bool = False) -> None:
    """One added click or press held to its checks. `later_ok`: an inserted step whose element is not on the page
    now (a later screen of a new screen's steps) is left to the same checks right before it acts
    (rescue.goes_on), when its page is there. `final`: that check, right before it acts: nothing is left for
    later, so an element no browser could place is refused."""
    if step.type not in ("click", "press"):
        return  # a wait or a pause acts on nothing
    loc = _rendered(getattr(step, "locator", None), scope)
    key_ = getattr(step, "key", None) if step.type == "press" else None
    if loc is None:
        if step.type == "press" and key_ in ENTER_KEYS:
            raise CheckFailed("flow_element", "an Enter with no element acts on whatever has focus, which may be "
                                              "the flow's own form: name the element it presses")
        return  # Escape, Tab, an arrow: a key that submits nothing
    if css_only(loc) and page.placed is None and not final:
        return  # no browser to place a CSS locator here: the check right before it presses does (rescue.goes_on)
    if not final:
        page = _deferred(page)
    if later_ok and not css_only(loc) and not quiet_hits(page, loc):
        return
    check_added_click(page, loc, attributes=attributes(loc), when=when, close_ref=close_ref, dismiss=dismiss,
                      key=key_)


def _deferred(page: Page) -> Page:
    """A page read with no browser (a reuse at the stop): what only the browser can place is left to the check
    right before the step acts, which asks it."""
    if page.placed is None and page.unplaced:
        return replace(page, unplaced=())
    return page
