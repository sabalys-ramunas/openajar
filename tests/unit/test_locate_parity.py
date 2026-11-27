"""Explain agrees with the driver: "found here" means found in a run. Every locator case of the
driver parity suite (tests/unit/test_flow_driver_parity.py) runs here through explain_on (the
driver's own read_state counts) and through explain over the outline alone, against the reference
FakeDriver; tests/node/test_debug_tools_node.py runs the same over PlaywrightFlowDriver on real pages.

- explain_on's status is "found" exactly when FlowDriver.find succeeds, and its count is
  read_state's count.
- For a locator the outline can decide (role, name, level, within, own, nth; no css, no attr), the
  outline alone reaches the same status as the driver.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_flow_driver_parity import CASES, PAGES, L, to_el

from openajar.core.driver import AmbiguousLocator, ElementNotFound
from openajar.core.locator import Locator
from openajar.node.locate import Outline, explain
from openajar.node.locate_page import explain_on, gather
from openajar.runner.fakes import El, FakeDriver, FakeSite


def tree_outline(root: El) -> str:
    """The El tree as Playwright's AI snapshot reads a page: one node a line, a ref on each."""
    lines: list[str] = []
    count = 0

    def walk(el: El, depth: int) -> None:
        nonlocal count
        count += 1
        name = f' "{el.name}"' if el.name else ""
        level = f" [level={el.attrs['level']}]" if "level" in el.attrs else ""
        lines.append(f"{'  ' * depth}- {el.role}{name}{level} [ref=e{count}]")
        for child in el.children:
            walk(child, depth + 1)

    for child in root.children:
        walk(child, 0)
    return "\n".join(lines)


def driver_for(page: str) -> tuple[FakeDriver, str]:
    root = El("document", "parity", children=[to_el(node) for node in PAGES[page]])
    site = FakeSite()
    site.route("https://parity.example/", lambda s, d: root)
    driver = FakeDriver(site, url="https://parity.example/")
    driver._render()
    return driver, tree_outline(driver.root)


async def find_ok(driver: Any, loc: Locator) -> bool:
    try:
        await driver.find(loc)
    except (ElementNotFound, AmbiguousLocator):
        return False
    return True


def decidable(loc: Locator | None) -> bool:
    while loc is not None:
        if loc.css or loc.attr is not None or loc.role is None or loc.names is not None:
            return False
        loc = loc.within
    return True


# Locators that stop at each stage on the parity pages, beyond the suite's own cases.
STAGES: list[tuple[str, str, Locator, str]] = [
    ("no such anchor", "social", L(role="button", name="Like", within={"role": "article", "name": "Post by Jo"}),
     "anchor_not_found"),
    ("anchor of several", "wrapped", L(role="button", name="Like", within={"role": "article", "name": "Reply by Bo"}),
     "anchor_ambiguous"),
    ("no role in scope", "wrapped", L(role="link", within={"role": "article", "name": "Post 2"}), "no_role"),
    ("no name in scope", "wrapped", L(role="button", name="Unlike", within={"role": "article", "name": "Empty post"}),
     "no_name"),
    ("nested only", "wrapped", L(role="button", name="Like", within={"role": "article", "name": "Empty post"}),
     "nested_only"),
    ("no attr", "custom", L(role="button", name="Like", attr={"name": "data-action", "equals": "share"}), "no_attr"),
    ("ambiguous", "wrapped", L(role="button", name="Like"), "ambiguous"),
    ("nth past the end", "social", L(role="button", name="Like", nth=9), "nth_out_of_range"),
    ("css matches nothing", "social", L(css=".nothing-here"), "no_match"),
]


@pytest.mark.parametrize(("case_id", "page", "loc", "expected", "diverges"), CASES, ids=[c[0] for c in CASES])
async def test_explain_agrees_with_the_drivers_find(case_id: str, page: str, loc: Locator, expected: dict[str, Any],
                                                    diverges: bool) -> None:
    driver, outline = driver_for(page)
    expl = await explain_on(driver, loc, outline)
    assert expl.found is await find_ok(driver, loc), expl.text
    assert expl.count == (await driver.read_state(loc)).count or expl.status.startswith("anchor")
    if decidable(loc):
        assert explain(loc, outline).status == expl.status, (explain(loc, outline).text, expl.text)


@pytest.mark.parametrize(("case_id", "page", "loc", "status"), STAGES, ids=[s[0] for s in STAGES])
async def test_each_stage_is_reached_with_the_driver_and_with_the_outline(case_id: str, page: str, loc: Locator,
                                                                          status: str) -> None:
    driver, outline = driver_for(page)
    expl = await explain_on(driver, loc, outline)
    assert expl.status == status, expl.text
    assert not await find_ok(driver, loc)
    if decidable(loc):
        assert explain(loc, outline).status == status


async def test_a_found_explanation_points_at_the_element_the_driver_found() -> None:
    driver, outline = driver_for("wrapped")
    loc = L(role="button", name="Like", within={"role": "article", "name": "Post 2"})
    expl = await explain_on(driver, loc, outline)
    el = await driver.find(loc)
    node = Outline.parse(outline).by_ref(expl.refs[0])
    assert node is not None and (node.role, node.name) == (el.role, el.name)
    assert node.index == [i for i, n in enumerate(Outline.parse(outline).nodes)
                          if n.ref == expl.refs[0]][0]


async def test_gather_reads_no_further_than_the_stage_that_failed() -> None:
    driver, _ = driver_for("social")
    reads: list[str] = []
    driver.hooks.append(lambda op, target, d: reads.append(target.describe()) if op == "read_state" else None)
    await gather(driver, L(role="button", name="Like", within={"role": "article", "name": "Post by Jo"}))
    assert reads == ['article "Post by Jo"', "article"]  # the anchor, then its role alone: nothing inside
