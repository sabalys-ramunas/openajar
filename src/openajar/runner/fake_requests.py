"""What the offline driver's page sends (runner.fakes.FakeDriver), so the write-proof window (docs/design/rescue.md
13, D7.1) holds offline as it holds on a real browser: the same verdict (openajar.node.egress.write_window.judge)
on the same facts, a method, a URL and a body.

A FakeSite's `state` is what its server holds, and by the tests' habit some of what its page shows. The keys in
`FakeSite.server` (SERVER_KEYS unless a test names others) are the server's: a click handler or an after-hook
that changes one of them sent a write, a POST to the page's URL whose body is what the page's fields hold and what
it changed. Any other key is the page's own (a screen shown, a list loaded with a GET). A page can also send a
request itself (`FakeDriver.send`), to its own site or to another one (a consent vendor).

While a window is open, a write it refuses never reaches the server: the server's keys are put back as they were
before the handler ran (the request was aborted before it left), and what the page's own keys changed stays, as
it would in a browser. `requests` holds every write that left, `held` every one a window held back.
"""

from __future__ import annotations

import contextlib
import copy
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

# what a test site's server holds: what a press that posts, likes, deletes, buys or saves changes
SERVER_KEYS = frozenset({"posts", "likes", "deleted", "delete", "archived", "visibility", "sent", "saved", "orders",
                         "submitted", "discarded", "comments", "follows", "reposts", "messages", "charged"})
_MISSING = object()


@dataclass
class FakeRequest:
    method: str
    url: str
    body: bytes | None = None
    why: str | None = None


class FakeRequestsMixin:
    """FakeDriver's requests (the module docstring)."""

    site: Any
    url: str
    values: dict[str, str]

    def _requests_init(self) -> None:
        self.requests: list[FakeRequest] = []  # every write that left
        self.held: list[FakeRequest] = []  # every write a window held back
        self.window: Any = None  # the open write_window.WindowLog, or None

    def _server_keys(self) -> frozenset[str]:
        keys = getattr(self.site, "server", None)
        return frozenset(keys) if keys is not None else SERVER_KEYS

    def _body(self, changed: dict[str, Any]) -> bytes:
        return json.dumps({"form": self.values, "changed": changed}, default=str, ensure_ascii=False).encode()

    def send(self, method: str, url: str, body: bytes | str | None = None) -> bool:
        """The page sends a request itself: True when it left, False when a window held it back."""
        raw = body.encode() if isinstance(body, str) else body
        return self._leave(FakeRequest(method.upper(), url, raw))

    def _leave(self, req: FakeRequest) -> bool:
        from openajar.node.egress import write_window as ww

        if self.window is not None:
            verdict = ww.decide(self.window, req.method, req.url, lambda: req.body)
            if verdict in (ww.ABORT, ww.DROP):
                req.why = self.window.blocked[-1]["why"] if self.window.blocked else None
                self.held.append(req)
                return False
        if req.method not in ww.SAFE_METHODS:
            self.requests.append(req)
        return True

    def _page_acts(self, act: Callable[[], Any]) -> Any:
        """Run what the page does on an input (a click handler, an after-hook); a change it made to the server's
        keys is a write it sent, judged by the window (the module docstring)."""
        keys = self._server_keys()
        state = self.site.state
        before = {k: copy.deepcopy(state[k]) if k in state else _MISSING for k in keys}
        out = act()
        changed = {k: state.get(k) for k in keys if state.get(k, _MISSING) != before[k]}
        if changed and not self._leave(FakeRequest("POST", self.url, self._body(changed))):
            for k in changed:  # aborted before it left: the server never saw it
                if before[k] is _MISSING:
                    state.pop(k, None)
                else:
                    state[k] = before[k]
        return out

    @contextlib.asynccontextmanager
    async def write_window(self, scope: Any) -> AsyncIterator[Any]:
        """FlowDriver.write_window: the window for one step, judged as the lane's guard judges it."""
        from openajar.node.egress import write_window as ww

        log, previous = ww.WindowLog(scope), self.window
        self.window = log
        try:
            yield log
        finally:
            self.window = previous

    @contextlib.asynccontextmanager
    async def elsewhere(self) -> AsyncIterator[Any]:
        """FlowDriver.elsewhere: a page of its own on the same site (a side tab), for a readback on another page read
        before a rescue's step acts (rescue.own_proof). It shares the site and the window, never this page's
        fields, hooks or log."""
        other = type(self)(self.site)
        other.window = self.window
        try:
            yield other
        finally:
            self.requests += other.requests
            self.held += other.held
