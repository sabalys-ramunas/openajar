"""The navigation a flow's click or key press sets off (PlaywrightFlowDriver.click and press).

A form's submit sends its request when the press lands, but the page's address changes only when the answer
comes, so the address alone says nothing yet; a next step that navigates (a readback's `url`) would cancel the
submit in flight and the post would be lost. `navigation_of` watches the main frame's navigation requests and
arrivals while the act runs: one sent within `start_s` is waited for until its document arrives (at most
`load_s`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from contextlib import suppress
from typing import Any


async def navigation_of(page: Any, url_before: str, act: Awaitable[Any], *, start_s: float, load_s: float) -> bool:
    """Run `act` on `page`, then wait for the main-frame navigation it started, if any. True when a document
    arrived in the main frame while it ran or after."""
    started, landed = asyncio.Event(), asyncio.Event()

    def main_frame(frame: Any) -> bool:
        try:
            return bool(frame == page.main_frame)
        except Exception:  # noqa: BLE001 - a page closing under us
            return False

    def on_request(request: Any) -> None:
        with suppress(Exception):  # a service worker's request has no frame
            if request.is_navigation_request() and main_frame(request.frame):
                started.set()

    def on_frame(frame: Any) -> None:
        if main_frame(frame):
            landed.set()

    page.on("request", on_request)
    page.on("framenavigated", on_frame)
    try:
        await act
        if not landed.is_set() and page.url.split("#", 1)[0] == url_before.split("#", 1)[0]:
            with suppress(TimeoutError):
                await asyncio.wait_for(started.wait(), start_s)
            if started.is_set():
                with suppress(TimeoutError):
                    await asyncio.wait_for(landed.wait(), load_s)
    finally:
        for event, fn in (("request", on_request), ("framenavigated", on_frame)):
            with suppress(Exception):
                page.remove_listener(event, fn)
    return landed.is_set()
