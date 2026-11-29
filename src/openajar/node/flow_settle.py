"""What a flow's click or key press sent, and the wait for it to settle before the next step runs.

A click on Save submits its form: the browser sends the POST, the site answers (often a redirect back to the
same address) and the new page loads. Until the request has left and been answered, a navigation by the flow's
next step cancels it, and the site never sees it. A flow recorded by an agent that reloaded the page to look at
its own work did exactly that on every replay (docs/design/intent.md, F1), and the driver used to wait only
when the address had already changed, which a form posting to its own page never does at that moment.

So the driver listens, from just before the action until it settles, to the requests the action starts: the
main frame's navigations (a link, a form's submit, a redirect after it) and the page's own writes (a fetch or
XHR that is not a GET). It waits until each was answered, and until a document they loaded is ready, within
SETTLE_S. Listening is all it does: page events, no route, so nothing is held up, repeated or changed.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Self

from openajar.node.human import quietly

Page = Any  # playwright.async_api.Page
Request = Any  # playwright.async_api.Request

GRACE_S = 0.3          # after the action, how long a request it started may take to appear
SETTLE_S = 20.0        # the longest a step waits for what its action sent
NEXT_HOP_S = 2.0       # a navigation answered with no document yet: a redirect's next hop, or the commit, comes
LOAD_TIMEOUT_MS = 10_000
POLL_S = 0.25
READS = frozenset({"GET", "HEAD", "OPTIONS"})
EVENTS = ("request", "requestfinished", "requestfailed", "framenavigated")


def _method(req: Request) -> str:
    try:
        return str(req.method).upper()
    except Exception:  # noqa: BLE001 - a request the page no longer describes counts as one that may write
        return "POST"


class Sent:
    """The requests one action started, as the page reports them. Use as a context manager around the action,
    then `await settle()`."""

    def __init__(self, page: Page):
        self.page = page
        self.pending: set[Request] = set()
        self.seen = 0
        self.navigations = 0
        self.writes = 0  # of those, the ones that may change something: a write, or a navigation that is not a GET
        self.committed = False
        self.changed = asyncio.Event()
        self._handlers = {"request": self._request, "requestfinished": self._done, "requestfailed": self._done,
                          "framenavigated": self._navigated}

    def __enter__(self) -> Self:
        for event, handler in self._handlers.items():
            with suppress(Exception):
                self.page.on(event, handler)
        return self

    def __exit__(self, *_exc: object) -> None:
        for event, handler in self._handlers.items():
            with suppress(Exception):
                self.page.remove_listener(event, handler)

    def _main_navigation(self, req: Request) -> bool:
        try:
            return bool(req.is_navigation_request()) and req.frame == self.page.main_frame
        except Exception:  # noqa: BLE001 - a request with no frame (a worker's) is no navigation of this page
            return False

    def _counts(self, req: Request) -> bool:
        if self._main_navigation(req):
            return True
        try:
            return req.resource_type in ("fetch", "xhr") and str(req.method).upper() not in READS
        except Exception:  # noqa: BLE001 - a request the page no longer describes is not waited for
            return False

    def _request(self, req: Request) -> None:
        if self._counts(req):
            self.pending.add(req)
            self.seen += 1
            if self._main_navigation(req):
                self.navigations += 1
            if _method(req) not in READS:
                self.writes += 1
            self.changed.set()

    def _done(self, req: Request) -> None:
        if req in self.pending:
            self.pending.discard(req)
            self.changed.set()

    def _navigated(self, frame: Any) -> None:
        with suppress(Exception):
            if frame == self.page.main_frame and self.navigations:
                self.committed = True
                self.changed.set()

    async def _wait(self, seconds: float) -> None:
        self.changed.clear()
        with suppress(TimeoutError):
            await asyncio.wait_for(self.changed.wait(), max(0.0, seconds))

    async def settle(self, timeout_s: float = SETTLE_S) -> None:
        """Return once what the action sent was answered and a page it loaded is ready, or after `timeout_s`."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        if not self.seen:
            await self._wait(GRACE_S)
            if not self.seen:
                return
        quiet_since: float | None = None
        while loop.time() < deadline:
            if self.pending:
                quiet_since = None
            elif not self.navigations or self.committed:
                break
            elif quiet_since is None:
                quiet_since = loop.time()
            elif loop.time() - quiet_since >= NEXT_HOP_S:
                break  # answered with no document (a 204, a download): nothing more will load
            await self._wait(min(POLL_S, deadline - loop.time()))
        if self.committed:
            await quietly(self.page.wait_for_load_state("domcontentloaded", timeout=LOAD_TIMEOUT_MS))
