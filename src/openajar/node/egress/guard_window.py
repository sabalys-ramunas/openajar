"""The write-proof window on a lane's egress guard (LaneGuard): a mixin, like GuardFlows. While a rescue's step
acts (an added step, a relocated one, a replay, a reused repair's step, a pilot's look), and from then on until the
run ends (round 7's R7.3), every request of the lane's context (the flow's page, its frames and every popup) goes
through the guard's route over every URL, and `write_window.window_verdict` decides it: a write to the site is
aborted before it leaves. The module docstring of openajar.node.egress.write_window says the rule.

Windows nest: a run's window (quiet, between steps) holds one step's window at a time, and the innermost judges.
A message the page sends on a WebSocket is judged too: the context's sockets are routed (BrowserContext
`route_web_socket`) once a flow takes the lane, and a message a window holds never reaches the server. A socket is
held only when the route saw it open: Camoufox (Juggler) takes the route without an error and routes nothing
(measured on a real Camoufox, round 7's verification), and a socket opened before the route was bound is not
routed on any browser. So the guard watches every page's sockets: a message sent on one the route did not see is
judged after it left (write_window.leaked), one the window would have held fails the step and counts as acted, and
a rescue's own step does not act at all while such a socket to the flow's site is open (write_window.unheld_socket).

A socket the rescue's own click opens is heard of only once its handshake is done, about when its first message
goes (measured on Camoufox: the page's "websocket" event, then framesent a fraction of a millisecond later), and
neither the context's route nor the socket route sees its upgrade. So while a rescue's own step acts (RESCUE_ACTS)
the send gate (SOCKET_GATE_JS) stands in for the page's `WebSocket.prototype.send` in every frame of the context,
from Camoufox's isolated world: a message the page sends then goes nowhere, and a socket to the flow's site that
opened fails the step before it acted (write_window.opened). The gate is lifted when the window closes. It closes
the window only where it reached: a frame or popup the click created, a worker's socket, a page script that kept
the native send from before, and a handshake that ends after the window closed send as before, and are judged
after they left. While it is on, a page that reads the send function's source sees `function () { [native code] }`
where it would see `function send() { [native code] }` (its name and length read as they were).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Any

from openajar.core.errors import EngineError
from openajar.node.egress import write_window as ww
from openajar.node.egress.classify import classify
from openajar.node.egress.helpers import _in_subframe, _post_data
from openajar.node.egress.shapes import body_covered, gql_verdict
from openajar.node.egress.sites import host_of
from openajar.node.egress.verdicts import Refusal
from openajar.node.routes import GUARD_PATTERN

log = logging.getLogger("openajar.node.egress")
WINDOW_GRACE_S = 0.3  # a press's own request starts within this after the press returns
WINDOW_QUIET_S = 0.5  # and the window closes once nothing new came for this long, counted from the step's return
WINDOW_MAX_S = 3.0  # at most this long after the step
SOCKET_GATE_S = 1.0  # a frame that has not answered the send gate by then acts as it is (module docstring)
_EVERY_SOCKET = re.compile(r".*")

# The send gate, run in each frame's isolated world (Camoufox), on (true) or off (false). It reaches the page's own
# world through the Xray waiver (wrappedJSObject, as solver.widgets does) and swaps WebSocket.prototype.send for a
# Proxy of it whose apply is the page's own Function.prototype: a native no-op, so a send returns undefined as it
# does and nothing is sent, the function's name and length read as before, and nothing the page can see is added
# (the original is kept in this isolated world). "main": the script runs in the page's own world (a browser whose
# route holds sockets itself, or none to stand in from); "routed": the page's WebSocket class is the route's own.
SOCKET_GATE_JS = r"""(on) => {
  const page = window.wrappedJSObject;
  if (!page) return 'main';
  const WS = page.WebSocket;
  if (typeof WS !== 'function') return 'none';
  const proto = WS.prototype;
  const kept = window.__openajarSocketGate;
  if (!on) {
    if (!kept) return 'none';
    delete window.__openajarSocketGate;
    if (proto.send !== kept.gate) return 'none';
    proto.send = kept.send;
    return 'lifted';
  }
  if (kept) return 'gated';
  if (!/\[native code\]/.test(page.Function.prototype.toString.call(WS))) return 'routed';
  const send = proto.send;
  const trap = new page.Object();
  trap.apply = page.Function.prototype;
  const gate = new page.Proxy(send, trap);
  proto.send = gate;
  window.__openajarSocketGate = {send, gate};
  return 'gated';
}"""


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
        the step set off a moment after it returned is judged too. A rescue's own step acts with the send gate on
        (module docstring), lifted on the way out."""
        self_: Any = self
        wlog = ww.WindowLog(scope)
        await self.route_sockets()
        refused = ww.unheld_socket(scope, self.unheld_sockets())
        if refused is not None:
            raise EngineError(refused)
        await self_._bind(GUARD_PATTERN, "the rescue's write-proof route")
        wlog.sockets = not self.unheld_sockets()
        previous, self_._write_log = getattr(self_, "_write_log", None), wlog
        self_._window_last = time.monotonic()
        lift: list[Any] = []
        try:
            if scope.why in ww.RESCUE_ACTS and not self_._human():
                lift, wlog.gated = await self._gate_on()
            yield wlog
            # every window settles, a record window too: on a real browser a form's submission leaves after the click
            # returned, so a window closed at once never sees it (no shape is kept), and a readback that loads
            # another page next cancels it (the commit posts nothing)
            await self._window_settle()
        finally:
            if lift:
                with contextlib.suppress(Exception):
                    await self._gate_off(lift)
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
        """One routed WebSocket: the page's messages go on to the server unless an open window holds them. The page's
        socket of this URL that opens next is the one this route holds (_watch_sockets)."""
        self_: Any = self
        url = str(getattr(ws, "url", ""))
        seen = self_._ws_seen
        seen[url] = seen.get(url, 0) + 1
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

    def _socket_sent(self, url: str, payload: Any = None) -> None:
        """A message the page sent on a socket the route does not hold: it left before anything could judge it, so
        while a window is open it is judged after the fact (write_window.leaked: one the window would have held
        fails the step)."""
        self_: Any = self
        wlog = getattr(self_, "_write_log", None)
        if wlog is None or self_._human():
            return
        raw = payload.encode() if isinstance(payload, str) else bytes(payload or b"")
        self_._window_last = time.monotonic()
        ww.leaked(wlog, "WS", url, lambda: raw)

    def _socket_opened(self, url: str) -> None:
        """A socket the route does not hold opened: while a rescue's own step acts, one to the flow's site fails the
        step before it acted (write_window.opened), the send gate having held what the page sent on it."""
        self_: Any = self
        wlog = getattr(self_, "_write_log", None)
        if wlog is None or self_._human():
            return
        self_._window_last = time.monotonic()
        ww.opened(wlog, url)

    def _gate_frames(self) -> list[Any]:
        """Every frame of the context's pages, the main frame alone for a page that cannot list them."""
        self_: Any = self
        out: list[Any] = []
        for page in list(getattr(getattr(self_, "_context", None), "pages", None) or ()):
            try:
                out.extend(page.frames)
            except Exception:  # noqa: BLE001 - a page that is gone, or one that names only its main frame
                main = getattr(page, "main_frame", None)
                out.extend([main] if main is not None else [])
        return out

    async def _gate_eval(self, frame: Any, on: bool) -> str | None:
        """SOCKET_GATE_JS in one frame: its answer, or None when the frame is gone or did not answer in time."""
        try:
            return str(await asyncio.wait_for(frame.evaluate(SOCKET_GATE_JS, on), SOCKET_GATE_S))
        except Exception:  # noqa: BLE001 - such a frame acts as it is: its messages are judged after they left
            return None

    async def _gate_on(self) -> tuple[list[Any], bool]:
        """Put the send gate on in every frame of the context (module docstring): (the frames to lift it from, did any
        frame take it). A frame that did not answer is lifted too, since its gate may still come: the browser runs a
        frame's scripts in order, so the lift comes after it."""
        frames = self._gate_frames()
        said = await asyncio.gather(*(self._gate_eval(f, True) for f in frames))
        return [f for f, s in zip(frames, said, strict=True) if s in ("gated", None)], "gated" in said

    async def _gate_off(self, frames: list[Any]) -> None:
        await asyncio.gather(*(self._gate_eval(f, False) for f in frames))

    def unheld_sockets(self) -> list[str]:
        """The URLs of the context's open WebSockets that the route does not hold (_watch_sockets)."""
        self_: Any = self
        kept = [ws for ws in self_._ws_unheld if not _socket_closed(ws)]
        self_._ws_unheld[:] = kept
        return [str(getattr(ws, "url", "")) for ws in kept]

    def _watch_sockets(self, page: Any) -> None:
        """Every page's sockets: one the route saw open (_socket_route) is held; any other (a browser that takes the
        route and routes nothing, as Camoufox does, or a socket opened before the route) is unheld: its messages are
        judged after they left (_socket_sent), it keeps a rescue's step from acting while it is open, and one that
        opens while a rescue's step acts fails that step (_socket_opened)."""
        self_: Any = self

        def opened(ws: Any) -> None:
            url = str(getattr(ws, "url", ""))
            seen = self_._ws_seen
            if seen.get(url, 0) > 0:
                seen[url] -= 1
                return
            self_._ws_unheld[:] = [*(w for w in self_._ws_unheld if not _socket_closed(w)), ws]  # a long-lived lane
            log.info("%s: a WebSocket the browser does not hold opened (%s)", self_.lane_id, host_of(url) or "?")
            with contextlib.suppress(Exception):
                ws.on("framesent", lambda payload: self._socket_sent(url, payload))
            self._socket_opened(url)

        with contextlib.suppress(Exception):
            page.on("websocket", opened)


def _socket_closed(ws: Any) -> bool:
    try:
        return bool(ws.is_closed())
    except Exception:  # noqa: BLE001 - a socket that cannot say is counted as open (fail closed)
        return False
