"""The counts behind an explanation, asked of the driver itself (openajar.node.locate is the pure
part). Only FlowDriver.read_state is used, which never raises for zero or many matches and changes
nothing on the page, so the same code runs on the node's driver, the fake one, and in a run that
stopped (the rescue brief).

A stage that already failed is not asked further: an anchor that is not found ends it, a locator
that matched reads at most SAMPLES of its matches (to tell them apart), and one that matched
nothing reads the same locator with less in it (no name, no attr, `own` off) to say which part
found nothing. At most 4 + SAMPLES reads per locator level.
"""

from __future__ import annotations

from typing import Any

from openajar.core.locator import Locator
from openajar.node.locate import Explanation, Facts, Outline, explain

SAMPLES = 5  # matches read to tell an ambiguous locator's matches apart


def _less(loc: Locator, **update: Any) -> Locator:
    return loc.model_copy(update={"nth": None, **update})


async def gather(driver: Any, locator: Locator) -> Facts:
    """Facts for a rendered locator (params filled in), stage by stage, from driver.read_state."""
    if locator.names is not None and locator.name is None:
        return Facts(known=False)  # not rendered for the account language: nothing on the page can tell
    anchor = None
    if locator.within is not None:
        anchor = await gather(driver, locator.within)
        if not anchor.found:
            return Facts(anchor=anchor)
    state = await driver.read_state(locator)
    if state.count:
        samples: tuple[dict[str, str], ...] = ()
        if not state.found and locator.nth is None and state.count > 1:
            reads = [await driver.read_state(locator.model_copy(update={"nth": i}))
                     for i in range(min(state.count, SAMPLES))]
            samples = tuple(dict(r.attributes) for r in reads if r.found)
        return Facts(count=state.count, found=state.found, anchor=anchor, samples=samples)
    nested = None
    if locator.within is not None and locator.own:
        nested = (await driver.read_state(_less(locator, own=False))).count
    role_count = named_count = None
    if locator.role:
        role_count = (await driver.read_state(_less(locator, name=None, match="exact", attr=None, level=None,
                                                    css=None))).count
        if role_count and locator.name is not None:
            narrowed = locator.attr is not None or locator.level is not None or bool(locator.css)
            named_count = (await driver.read_state(_less(locator, attr=None, level=None, css=None))).count \
                if narrowed else 0  # nothing else narrowed it: the name found nothing
    return Facts(anchor=anchor, nested_count=nested, role_count=role_count, named_count=named_count)


async def explain_on(driver: Any, locator: Locator, outline: Outline | str) -> Explanation:
    """explain() with the driver's counts: "found" here is found in a run."""
    return explain(locator, outline, await gather(driver, locator))
