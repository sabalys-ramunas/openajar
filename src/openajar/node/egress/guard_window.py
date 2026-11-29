"""The write-proof window on a lane's egress guard (LaneGuard): a mixin, like GuardFlows. While a rescue's step
acts (an added step, a relocated one, a replay, a reused repair's step, a pilot's look), and from then on until the
run ends (round 7's R7.3), every request of the lane's context (the flow's page, its frames and every popup) goes
through the guard's route over every URL, and `write_window.window_verdict` decides it: a write to the site is
aborted before it leaves. The module docstring of openajar.node.egress.write_window says the rule.

Windows nest: a run's window (quiet, between steps) holds one step's window at a time, and the innermost judges.
A message the page sends on a WebSocket is judged too: the context's sockets are routed (BrowserContext
`route_web_socket`) once a flow takes the lane, and a message a window holds never reaches the server. A browser
that cannot route sockets has every message the page sent while a window was open noted as a write that fails the
step (it left: the window could not hold it), which a step's failure then says.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from openajar.node.egress import write_window as ww
from openajar.node.egress.classify import classify
from openajar.node.egress.helpers import _in_subframe, _post_data
from openajar.node.egress.shapes import body_covered, gql_verdict
from openajar.node.egress.verdicts import Refusal
from openajar.node.routes import GUARD_PATTERN

log = logging.getLogger("openajar.node.egress")
WINDOW_GRACE_S = 0.3  # a press's own request starts within this after the press returns
WINDOW_QUIET_S = 0.5  # and the window closes once nothing new came for this long, counted from the step's return
WINDOW_MAX_S = 3.0  # at most this long after the step
_EVERY_SOCKET = re.compile(r".*")


class GuardWindow:
    """The write-proof window of a lane (module docstring)."""

    window_grace_s = WINDOW_GRACE_S
    window_quiet_s = WINDOW_QUIET_S
    window_max_s = WINDOW_MAX_S

    @contextlib.asynccontextmanager
    async def write_window(self, scope: ww.WriteScope) -> AsyncIterator[ww.WindowLog]:
        """Open the window for one step: the guard's route on every URL (bound here; when it cannot be, this
        raises EngineError and the step does not act), the context's requests judged by write_window.window_verdict,
        and on the way out a settle that waits for quiet counted from when the step returned (W12), so a request
        the step set off a moment after it returned is judged too."""
        self_: Any = self
        wlog = ww.WindowLog(scope)
        await self_._bind(GUARD_PATTERN, "the rescue's write-proof route")
        wlog.sockets = await self.route_sockets()
        previous, self_._write_log = getattr(self_, "_write_log", None), wlog
        self_._window_last = time.monotonic()
        try:
            yield wlog
            if not scope.record:  # a record window holds nothing: no settle
                await self._window_settle()
        finally:
            self_._write_log = previous
            with contextlib.suppress(Exception):
                await self_.dispatcher.remove_guard(self_._route_handler, GUARD_PATTERN)

    async def _window_settle(self) -> None:
        returned = time.monotonic()
        self._window_last = returned  # quiet counts from the step's return, never from the window's opening
        await asyncio.sleep(self.window_grace_s)
        while time.monotonic() - returned < self.window_max_s:
            quiet = time.monotonic() - self._window_last
            if quiet >= self.window_quiet_s:
                return
            await asyncio.sleep(min(0.1, self.window_quiet_s - quiet))

    def _window_on(self, request: Any) -> bool:
        """Does an open window judge this request: any of the lane's context (the flow's page, its frames, a popup
        a step opened: W13), with no person holding the lane?"""
        self_: Any = self
        return getattr(self_, "_write_log", None) is not None and not self_._human()

    def _window_verdict(self, request: Any, url: str, method: str, headers: dict[str, str], *,
                        note: bool, nav: bool = False) -> tuple[str, Any]:
        """(write_window's verdict on this request, the effect rule it matched); noted in the log when `note`."""
        self_: Any = self
        wlog: ww.WindowLog = self_._write_log
        top = nav and not _in_subframe(request)
        body = lambda: _post_data(request)
        if method.upper() in ww.SAFE_METHODS:
            kw: dict[str, Any] = {"nav": top, "headers": headers}
            if note:
                return ww.decide(wlog, method, url, body, **kw), None
            return ww.window_verdict(wlog.scope, method, url, body, committed=wlog.committed, **kw)[0], None
        rule = classify(url, method, headers, body=body, rules=self_.rules)
        site_write = rule is not None and rule.effect in ("commit", "write") and rule.kind != "draft"
        known = rule is not None and rule.effect == "read" and self._verified_read(rule, headers, request)
        other = rule.id if rule is not None and rule.effect == "write" and rule.kind != "draft" else None
        kw = {"site_write": site_write, "known_read": known, "other_write": other, "nav": top, "headers": headers}
        if note:
            return ww.decide(wlog, method, url, body, **kw), rule
        return ww.window_verdict(wlog.scope, method, url, body, committed=wlog.committed, **kw)[0], rule

    def _window_holds(self, request: Any, url: str, method: str, headers: dict[str, str]) -> bool:
        """Will the window's route abort this request (the listener leaves it to the route)?"""
        return self._window_verdict(request, url, method, headers, note=False)[0] in (ww.ABORT, ww.DROP)

    async def _window_route(self, route: Any, request: Any, url: str, method: str, headers: dict[str, str],
                            nav: bool) -> bool | None:
        """The window's verdict on one routed request: True when it aborted it, None when the window lets it go
        on to the guard's other rules."""
        self_: Any = self
        wlog: ww.WindowLog = self_._write_log
        if method.upper() not in ww.SAFE_METHODS:
            self_._window_last = time.monotonic()
        verdict, rule = self._window_verdict(request, url, method, headers, note=True, nav=nav)
        if verdict in (ww.GO, ww.COMMIT):
            return None
        why = wlog.blocked[-1]["why"] if wlog.blocked else "a rescue's step may not write"
        self_._record(url, method, Refusal("rescue_would_write", why), kind=self_._kind_of(request, nav),
                      prevented=True, rule=rule, flow=wlog.scope.why != "look")  # a look is the agent's own act
        await self_._abort(route, request, "aborted" if nav else "blockedbyclient")
        return True

    def _verified_read(self, rule: Any, headers: dict[str, str], request: Any) -> bool:
        """A read rule the guard can check on this body: every GraphQL operation a known read, or a body its
        fields cover, and for an `untyped` rule a body that carries none of the typed text (egress-guard 8.13,
        W19). A read rule that names no way to check goes too: the site's own rules call it a read."""
        self_: Any = self
        if getattr(rule, "untyped", False) and self_.carries_typed(request) is not None:
            return False
        if rule.strict_ops:
            return bool(gql_verdict(rule.site, headers, _post_data(request))[0])
        if rule.fields is not None:
            return bool(body_covered(rule.fields, headers, _post_data(request))[0])
        return True

    # ---- WebSockets (R7.3) ---------------------------------------------------------------------------------------

    async def route_sockets(self) -> bool:
        """Route the context's WebSockets through the guard, once (they stay routed: a message no window holds goes
        on to the server as it would). False when this browser cannot route them."""
        self_: Any = self
        if getattr(self_, "_ws_routed", None) is not None:
            return bool(self_._ws_routed)
        bind = getattr(getattr(self_, "_context", None), "route_web_socket", None)
        if bind is None:
            self_._ws_routed = False
            return False
        try:
            await bind(_EVERY_SOCKET, self._socket_route)
            self_._ws_routed = True
        except Exception:
            log.info("%s: this browser cannot route WebSockets; a window notes their messages instead",
                     self_.lane_id, exc_info=True)
            self_._ws_routed = False
        return bool(self_._ws_routed)

    def _socket_route(self, ws: Any) -> None:
        """One routed WebSocket: the page's messages go on to the server unless an open window holds them."""
        server = ws.connect_to_server()

        def from_page(message: Any) -> None:
            if self._socket_allowed(getattr(ws, "url", ""), message):
                server.send(message)

        ws.on_message(from_page)

    def _socket_allowed(self, url: str, message: Any) -> bool:
        """Does a message the page sends on a socket go (no window, or the window's verdict lets it)?"""
        self_: Any = self
        wlog = getattr(self_, "_write_log", None)
        if wlog is None or self_._human():
            return True
        raw = message.encode() if isinstance(message, str) else bytes(message or b"")
        self_._window_last = time.monotonic()
        verdict = ww.decide(wlog, "WS", url, lambda: raw)
        return verdict in (ww.GO, ww.COMMIT)

    def _socket_sent(self, url: str) -> None:
        """A message the page sent on a socket this browser could not route: while a window is open it is noted as a
        write that fails the step (it left before anything could hold it)."""
        self_: Any = self
        wlog = getattr(self_, "_write_log", None)
        if wlog is None or self_._human() or getattr(self_, "_ws_routed", None):
            return
        wlog.note("WS", url, ww.ABORT, "a WebSocket message left while a rescue's window was open, and this "
                                       "browser cannot hold socket messages")

    def _watch_sockets(self, page: Any) -> None:
        """For a browser that cannot route sockets: note each message a page sends on one (_socket_sent)."""
        def opened(ws: Any) -> None:
            with contextlib.suppress(Exception):
                ws.on("framesent", lambda _payload: self._socket_sent(getattr(ws, "url", "")))

        with contextlib.suppress(Exception):
            page.on("websocket", opened)
