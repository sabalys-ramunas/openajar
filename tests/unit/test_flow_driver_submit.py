"""A flow's click or key press that submits a form waits for the page it posts to before the next step.

Found by the agent tasks (docs/AGENT-TASKS.md) on a real Camoufox lane: a post flow (fill the text, click
Post, read the post list back) never posted. The form's POST left when the click landed, but the page's
address changes only when the answer arrives, so the click came back at once, the readback's navigate
started, and the browser cancelled the POST in flight (NS_BINDING_ABORTED): the run ended partial and
the site never saw the post. A fake page here plays the same order of events.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from openajar.core.locator import Locator
from openajar.node import flow_driver, flow_settle
from openajar.node.flow_driver import Element, PlaywrightFlowDriver

MAIN = object()


class NavigationRequest:
    """A form's POST as Playwright's Request reports it (hashable, as the driver keeps it until it finished)."""

    method = "POST"
    resource_type = "document"
    frame = MAIN

    def is_navigation_request(self) -> bool:
        return True


class FakePage:
    """The events a Playwright page emits for a form submit: the navigation request at once, the new
    document `answer_s` later and the request finished with it (or none, for a click that only changes the
    page in place)."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.main_frame = MAIN
        self.listeners: dict[str, list[Any]] = {}
        self.loads = 0

    def on(self, event: str, fn: Any) -> None:
        self.listeners.setdefault(event, []).append(fn)

    def remove_listener(self, event: str, fn: Any) -> None:
        self.listeners[event].remove(fn)

    def emit(self, event: str, arg: Any) -> None:
        for fn in list(self.listeners.get(event, [])):
            fn(arg)

    async def wait_for_load_state(self, state: str, timeout: float = 0) -> None:
        self.loads += 1

    def submit(self, to: str, answer_s: float) -> None:
        request = NavigationRequest()
        self.emit("request", request)

        async def answer() -> None:
            await asyncio.sleep(answer_s)
            self.url = to
            self.emit("framenavigated", MAIN)
            self.emit("requestfinished", request)

        asyncio.get_running_loop().create_task(answer())


def element() -> Element:
    async def evaluate(*_: Any) -> bool:
        return True

    return Element(handle=SimpleNamespace(evaluate=evaluate), path="0", role="button",
                   locator=Locator(role="button", name="Post"))


async def test_a_click_that_submits_a_form_waits_for_the_page_it_posts_to(monkeypatch):
    page = FakePage("https://social.example.org/compose")

    async def click(p: FakePage, handle: Any) -> None:
        p.submit("https://social.example.org/post/p3", answer_s=0.15)

    monkeypatch.setattr(flow_driver.human, "click", click)
    driver = PlaywrightFlowDriver(page, lane_id="acme/social", dwell_ms=(0, 0))
    await driver.click(element())
    assert page.url == "https://social.example.org/post/p3"   # the next step starts on the posted page
    assert page.loads == 1


async def test_an_enter_that_submits_waits_too(monkeypatch):
    page = FakePage("https://portal.example.net/login")

    async def press(p: FakePage, key: str) -> None:
        p.submit("https://portal.example.net/invoices", answer_s=0.1)

    monkeypatch.setattr(flow_driver.human, "press", press)
    driver = PlaywrightFlowDriver(page, lane_id="acme/portal", dwell_ms=(0, 0))
    await driver.press("Enter")
    assert page.url == "https://portal.example.net/invoices"


async def test_a_click_that_navigates_nowhere_costs_only_the_short_look(monkeypatch):
    page = FakePage("https://social.example.org/post/p2")

    async def click(p: FakePage, handle: Any) -> None:
        return None   # a like that changes the button in place

    monkeypatch.setattr(flow_driver.human, "click", click)
    driver = PlaywrightFlowDriver(page, lane_id="acme/social", dwell_ms=(0, 0))
    loop = asyncio.get_running_loop()
    started = loop.time()
    await driver.click(element())
    assert loop.time() - started < flow_settle.GRACE_S + 0.2
    assert page.loads == 0 and not page.listeners["request"] and not page.listeners["framenavigated"]
