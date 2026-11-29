"""The write-proof window on a lane's egress guard (LaneGuard): a mixin, like GuardFlows. While a rescue's step
acts (an added step, a relocated one, a replay, a reused repair's step, a pilot's look), every request the flow's
page sends goes through the guard's route over every URL, and `write_window.window_verdict` decides it: a write to the
site is aborted before it leaves. The module docstring of openajar.node.egress.write_window says the rule.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from openajar.node.egress import write_window as ww
from openajar.node.egress.classify import classify
from openajar.node.egress.helpers import _post_data
from openajar.node.egress.shapes import body_covered, gql_verdict
from openajar.node.egress.verdicts import Refusal
from openajar.node.routes import GUARD_PATTERN

log = logging.getLogger("openajar.node.egress")
WINDOW_GRACE_S = 0.3  # a press's own request starts within this after the press returns
WINDOW_QUIET_S = 0.5  # and the window closes once nothing new came for this long
WINDOW_MAX_S = 3.0  # at most this long after the step


class GuardWindow:
    """The write-proof window of a lane (module docstring)."""

    window_grace_s = WINDOW_GRACE_S
    window_quiet_s = WINDOW_QUIET_S
    window_max_s = WINDOW_MAX_S

    @contextlib.asynccontextmanager
    async def write_window(self, scope: ww.WriteScope) -> AsyncIterator[ww.WindowLog]:
        """Open the window for one step: the guard's route on every URL (bound here; when it cannot be, this
        raises EngineError and the step does not act), the flow's page judged by write_window.window_verdict, and on the
        way out a short settle, so a request the step set off a moment after it returned is judged too."""
        self_: Any = self
        wlog = ww.WindowLog(scope)
        await self_._bind(GUARD_PATTERN, "the rescue's write-proof route")
        previous, self_._write_log = getattr(self_, "_write_log", None), wlog
        self_._window_last = time.monotonic()
        try:
            yield wlog
            await self._window_settle()
        finally:
            self_._write_log = previous
            with contextlib.suppress(Exception):
                await self_.dispatcher.remove_guard(self_._route_handler, GUARD_PATTERN)

    async def _window_settle(self) -> None:
        start = time.monotonic()
        await asyncio.sleep(self.window_grace_s)
        while time.monotonic() - start < self.window_max_s:
            quiet = time.monotonic() - getattr(self, "_window_last", start)
            if quiet >= self.window_quiet_s:
                return
            await asyncio.sleep(min(0.1, self.window_quiet_s - quiet))

    def _window_on(self, request: Any) -> bool:
        """Does an open window judge this request: one of the flow's page, no person holding the lane?"""
        self_: Any = self
        wlog = getattr(self_, "_write_log", None)
        if wlog is None or self_._human():
            return False
        return wlog.scope.why == "look" or self_._flow_owns(request)  # a rescue's look is the agent's own act

    def _window_verdict(self, request: Any, url: str, method: str, headers: dict[str, str], *,
                        note: bool) -> tuple[str, Any]:
        """(write_window's verdict on this request, the effect rule it matched); noted in the log when `note`."""
        self_: Any = self
        wlog: ww.WindowLog = self_._write_log
        rule = classify(url, method, headers, body=lambda: _post_data(request), rules=self_.rules)
        site_write = rule is not None and rule.effect in ("commit", "write") and rule.kind != "draft"
        known = rule is not None and rule.effect == "read" and self._verified_read(rule, headers, request)
        other = rule.id if rule is not None and rule.effect == "write" and rule.kind != "draft" else None
        body = lambda: _post_data(request)
        if note:
            return ww.decide(wlog, method, url, body, site_write=site_write, known_read=known,
                             other_write=other), rule
        return ww.window_verdict(wlog.scope, method, url, body, committed=wlog.committed, site_write=site_write,
                                 known_read=known, other_write=other)[0], rule

    def _window_holds(self, request: Any, url: str, method: str, headers: dict[str, str]) -> bool:
        """Will the window's route abort this request (the listener leaves it to the route)?"""
        return self._window_verdict(request, url, method, headers, note=False)[0] in (ww.ABORT, ww.DROP)

    async def _window_route(self, route: Any, request: Any, url: str, method: str, headers: dict[str, str],
                            nav: bool) -> bool | None:
        """The window's verdict on one routed request: True when it aborted it, None when the window lets it go
        on to the guard's other rules."""
        self_: Any = self
        wlog: ww.WindowLog = self_._write_log
        if method.upper() in ww.SAFE_METHODS:
            return None
        self_._window_last = time.monotonic()
        verdict, rule = self._window_verdict(request, url, method, headers, note=True)
        if verdict in (ww.GO, ww.COMMIT):
            return None
        why = wlog.blocked[-1]["why"] if wlog.blocked else "a rescue's step may not write"
        self_._record(url, method, Refusal("rescue_would_write", why), kind=self_._kind_of(request, nav),
                      prevented=True, rule=rule, flow=wlog.scope.why != "look")  # a look is the agent's own act
        await self_._abort(route, request, "aborted" if nav else "blockedbyclient")
        return True

    @staticmethod
    def _verified_read(rule: Any, headers: dict[str, str], request: Any) -> bool:
        """A read rule the guard can check on this body: every GraphQL operation a known read, or a body its
        fields cover. A read rule that names no way to check goes too: the site's own rules call it a read."""
        if rule.strict_ops:
            return bool(gql_verdict(rule.site, headers, _post_data(request))[0])
        if rule.fields is not None:
            return bool(body_covered(rule.fields, headers, _post_data(request))[0])
        return True
