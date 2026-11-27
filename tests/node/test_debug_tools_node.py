"""browser_find, browser_inspect and explain on real Camoufox (run on the node).

Run on the node:  OPENAJAR_TEST_SLOT=37 scripts/node-test.sh debug tests/node/test_debug_tools_node.py -q

- Parity: every locator case of tests/unit/test_flow_driver_parity.py (and the stage cases of
  tests/unit/test_locate_parity.py), rendered as HTML, goes through explain_on with
  PlaywrightFlowDriver: "found" exactly when the driver's find succeeds, and for a locator the
  outline can decide, the raw AI snapshot alone reaches the same status.
- The fixture site's debug.html: a Save under a fixed cookie banner (what covers it, and its Accept),
  a zero-size button, one in a transparent block, one clipped by its parent, one far below the view,
  two Saves with one name, and a password field whose value never comes back.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from openajar.core.driver import AmbiguousLocator, ElementNotFound
from openajar.core.locator import Locator
from openajar.core.models import Principal
from openajar.core.runtime import Runtime
from openajar.node import debug_tools
from openajar.node import flow_driver as fd
from openajar.node.interaction import PlaywrightInteraction
from openajar.node.locate import blocking, explain
from openajar.node.locate_page import explain_on

pytestmark = [pytest.mark.node, pytest.mark.asyncio(loop_scope="session")]

LANE = "dbg/site"
UNIT = Path(__file__).resolve().parent.parent / "unit"


def _load(name: str, file: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, UNIT / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


parity = _load("test_flow_driver_parity", "test_flow_driver_parity.py")  # the name locate_parity imports
stages = _load("locate_parity_cases", "test_locate_parity.py")


class Lanes:
    def __init__(self, page: Any):
        self.page = page

    @asynccontextmanager
    async def using(self, lane_id: str) -> AsyncIterator[Any]:
        yield self.page


class Ctx:
    def __init__(self, page: Any):
        self.principal = Principal(id="tester", kind="agent")
        self.runtime = Runtime(lanes=Lanes(page), interaction=PlaywrightInteraction(allow_private_targets=True))

    async def authorize(self, *args: Any, **kwargs: Any) -> None:
        return None


async def find_ok(driver: Any, loc: Locator) -> bool:
    try:
        await driver.find(loc)
    except (ElementNotFound, AmbiguousLocator):
        return False
    return True


async def check_parity(page: Any, page_name: str, loc: Locator, status: str | None = None) -> None:
    await page.set_content(parity.to_html(parity.PAGES[page_name]))
    driver = fd.PlaywrightFlowDriver(page, lane_id=LANE, dwell_ms=(0, 0))
    raw = await page.aria_snapshot(mode="ai")
    expl = await explain_on(driver, loc, raw)
    assert expl.found is await find_ok(driver, loc), (loc.describe(), expl.text)
    if status is not None:
        assert expl.status == status, expl.text
    if stages.decidable(loc):
        assert explain(loc, raw).status == expl.status, (loc.describe(), explain(loc, raw).text, expl.text)


@pytest.mark.parametrize(("case_id", "page_name", "loc", "expected", "diverges"), parity.CASES,
                         ids=[c[0] for c in parity.CASES])
async def test_explain_agrees_with_the_real_drivers_find(page, case_id, page_name, loc, expected, diverges):
    await check_parity(page, page_name, loc)


@pytest.mark.parametrize(("case_id", "page_name", "loc", "status"), stages.STAGES, ids=[s[0] for s in stages.STAGES])
async def test_each_stage_on_a_real_page(page, case_id, page_name, loc, status):
    await check_parity(page, page_name, loc, status)


async def open_debug(page: Any, site_url: str) -> Ctx:
    await page.goto(f"{site_url}/debug.html", wait_until="load")
    return Ctx(page)


async def ref_of(ctx: Ctx, **kw: Any) -> str:
    out = await debug_tools.browser_find(ctx, on=LANE, **kw)
    return out["matches"][0].split("[ref=")[1].split("]")[0]


async def test_find_counts_the_two_saves_and_explains_the_ambiguity(page, site_url):
    ctx = await open_debug(page, site_url)
    out = await debug_tools.browser_find(ctx, on=LANE, role="button", name="save")
    assert out["count"] == 2, out
    assert out["matches"][0].startswith('button "Save" [ref=') and 'within region "Profile"' in out["matches"][0]
    loose = await debug_tools.browser_find(ctx, on=LANE, locator={"role": "button", "name": "Save"})
    assert loose["explain"]["status"] == "ambiguous", loose
    assert loose["explain"]["apart"][0].startswith('within region "Profile"'), loose
    assert 'attr data-testid="save-profile"' in loose["explain"]["apart"][1], loose
    missing = await debug_tools.browser_find(ctx, on=LANE, locator={"role": "button", "name": "Publish"})
    assert missing["explain"]["status"] == "no_name" and missing["candidates"], missing
    print("find:", json.dumps(loose), len(json.dumps(loose)))


async def test_inspect_names_the_banner_over_the_first_save(page, site_url):
    ctx = await open_debug(page, site_url)
    ref = await ref_of(ctx, locator={"role": "button", "name": "Save", "within": {"role": "region", "name": "Profile"}})
    out = await debug_tools.browser_inspect(ctx, on=LANE, ref=ref)
    assert out["visible"] is True and out["clickable"] is False, out
    assert out["covered_by"]["text"] == 'dialog "Cookies"' and out["covered_by"]["ref"], out
    assert out["covered_by"]["close"]["text"].startswith('button "Accept"'), out
    assert out["locator"]["role"] == "button" and out["locator_text"].startswith('button "Save"'), out
    other = await debug_tools.browser_inspect(ctx, on=LANE, ref=await ref_of(
        ctx, locator={"role": "button", "name": "Save", "within": {"role": "region", "name": "Notifications"}}))
    assert other["clickable"] is True and "covered_by" not in other, other
    tree = await page.aria_snapshot(mode="ai")
    assert blocking(tree) is not None and blocking(tree).text == 'dialog "Cookies"'
    print("inspect:", json.dumps(out), len(json.dumps(out)))


async def test_a_zero_size_button_is_found_but_has_no_ref(page, site_url):
    """Playwright's tree gives no ref to an element with no visible box: find says so, and the
    driver still counts it (a run would find it, and a click would land nowhere)."""
    ctx = await open_debug(page, site_url)
    out = await debug_tools.browser_find(ctx, on=LANE, role="button", name="Show password")
    assert out["matches"] == ['button "Show password" (no ref: it has no visible box, so nothing can act on it) '
                              'within region "Security"'], out
    probe = await debug_tools.browser_find(ctx, on=LANE, locator={"role": "button", "name": "Show password"})
    assert probe["found"] is True, probe


@pytest.mark.parametrize(("name", "why"), [
    ("Delete account", "transparent: opacity 0 on div#ghost"),
    ("Clipped away", "clipped by div#shut"),
    ("Far below", "off screen (below the view"),
])
async def test_inspect_says_why_a_button_is_not_visible(page, site_url, name, why):
    ctx = await open_debug(page, site_url)
    out = await debug_tools.browser_inspect(ctx, on=LANE, ref=await ref_of(ctx, role="button", name=name))
    assert out["visible"] is False and out["why"].startswith(why), out


async def test_inspect_never_returns_a_password(page, site_url):
    ctx = await open_debug(page, site_url)
    out = await debug_tools.browser_inspect(ctx, on=LANE, ref=await ref_of(ctx, role="textbox", name="Password"))
    assert out["value"] == "(not shown: a password or code field)" and "fixture-pass-1" not in json.dumps(out), out
    shown = await debug_tools.browser_inspect(ctx, on=LANE, ref=await ref_of(ctx, role="textbox", name="Display"))
    assert shown["value"] == "Acme Bakery", shown
    found = await debug_tools.browser_find(ctx, on=LANE, role="textbox")
    assert "fixture-pass-1" not in json.dumps(found) and "Acme Bakery" not in json.dumps(found), found


async def test_refs_an_agent_holds_keep_working_after_a_find(page, site_url):
    ctx = await open_debug(page, site_url)
    ia = ctx.runtime.interaction
    snap = await ia.snapshot(page)
    before = [line for line in snap.text.splitlines() if '"Accept"' in line][0]
    ref = before.split("[ref=")[1].split("]")[0]
    await debug_tools.browser_find(ctx, on=LANE, role="button")
    out = await debug_tools.browser_inspect(ctx, on=LANE, ref=ref)
    assert out["element"].startswith('button "Accept"'), out
