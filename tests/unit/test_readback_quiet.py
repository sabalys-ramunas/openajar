"""The read-back of an act ends once an unchanged target's page has gone quiet (no request in flight, no DOM
change for READBACK_QUIET_MS), and waits the whole budget while the page is busy (interaction.actions._read_back)."""

from __future__ import annotations

import asyncio
import time

from openajar.core.models import ActionKind
from openajar.node.interaction import PlaywrightInteraction
from openajar.node.interaction.pages import _PageState


class _Still:
    """A target whose state never changes; the page's DOM reports quiet at once."""

    def __init__(self, dom_quiet: bool = True):
        self.dom_quiet = dom_quiet

    async def evaluate(self, js, *args):
        if "isConnected" in js:
            return True
        if "MutationObserver" in js:
            await asyncio.sleep(0.3)
            return self.dom_quiet
        return {"name": "Add"}


class _ReadPage:
    url = "http://localhost:3000/"

    def __init__(self):
        self.state = _PageState()

    def on(self, *a):
        pass


async def _read_back(page, target, budget_ms=1500):
    from openajar.node.interaction import pages

    inter = PlaywrightInteraction(readback_timeout_ms=budget_ms)
    pages._PAGES[page] = page.state
    began = time.monotonic()
    out = await inter._read_back(page, target, {"name": "Add"}, ActionKind.CLICK, page.url)
    return out, time.monotonic() - began


async def test_an_unchanged_target_on_a_quiet_page_ends_early():
    (changed, detail, _), took = await _read_back(_ReadPage(), _Still())
    assert changed is False and detail == "no change in the target's own state"
    assert took < 1.0


async def test_a_request_in_flight_or_a_busy_dom_waits_the_whole_budget():
    page = _ReadPage()
    page.state.request_started(object())  # a request that has not ended
    (changed, _, _), took = await _read_back(page, _Still(), budget_ms=900)
    assert changed is False and took >= 0.85
    (changed, _, _), took = await _read_back(_ReadPage(), _Still(dom_quiet=False), budget_ms=900)
    assert changed is False and took >= 0.85


async def test_a_change_is_still_read_back_with_its_detail():
    class _Changes(_Still):
        def __init__(self):
            super().__init__()
            self.reads = 0

        async def evaluate(self, js, *args):
            if "isConnected" in js or "MutationObserver" in js:
                return await super().evaluate(js, *args)
            self.reads += 1
            return {"name": "Add"} if self.reads < 2 else {"name": "Added"}

    (changed, detail, after), _ = await _read_back(_ReadPage(), _Changes())
    assert changed is True and detail == 'name "Add" -> "Added"' and after == {"name": "Added"}
