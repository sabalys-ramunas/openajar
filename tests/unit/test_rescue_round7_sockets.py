"""Round 7 as verified on a real browser: Camoufox (Juggler) takes BrowserContext.route_web_socket without an error
and routes nothing. Measured on a Hetzner VM with the node's pinned Camoufox: the route's handler was never called,
every message a "held" socket sent reached the server, and the page's WebSocket class stayed native (the route's
page script never ran where the page's own scripts do), while each message the page sent did fire the socket's
`framesent` event. Round 7's guard read the bound route as "held" and so turned its fallback off: on the node's own
browser every socket message a rescue's step set off left unseen (W17 again).

Now a socket is held only when the route saw it open (guard_window._watch_sockets). A message sent on any other is
judged after it left (write_window.leaked): one the window would have held fails the step and counts as acted, so no
rescue goes on from it. And a rescue's own step does not act while the page holds an open socket to the flow's site
that the browser does not hold (write_window.unheld_socket): one click could send on it. The fake driver models such
a browser (FakeDriver.holds_sockets False, FakeSite.open_sockets), with Quay's quick reply on it."""

from __future__ import annotations

import pytest
from test_egress import AGENT, FakeContext, FakePage

from openajar.core.errors import EngineError
from openajar.node.egress import write_window as ww
from openajar.node.egress.write_window import WriteScope
from openajar.runner.fakes import FakeDriver, FakeSite

SITE = "site.example"
WS_URL = "wss://site.example/ws"


def scope(**kw) -> WriteScope:
    return WriteScope(**{"why": "added", "site": SITE, "path": "2.before.0", **kw})


class Socket:
    """A page's WebSocket as Playwright reports it (page "websocket"): its url, its events, whether it closed."""

    def __init__(self, url: str = WS_URL) -> None:
        self.url = url
        self.handlers: dict[str, list] = {}
        self.closed = False

    def on(self, event: str, fn) -> None:
        self.handlers.setdefault(event, []).append(fn)

    def is_closed(self) -> bool:
        return self.closed

    def send(self, payload: str) -> None:  # the page sent it: Playwright's framesent
        for fn in self.handlers.get("framesent", []):
            fn(payload)


class RouteWS:
    """What Playwright hands a route_web_socket handler."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.server_got: list[str] = []
        self.page_handler = None

    def connect_to_server(self):
        outer = self

        class Server:
            def send(self, message) -> None:
                outer.server_got.append(message)

        return Server()

    def on_message(self, fn) -> None:
        self.page_handler = fn


class CamoufoxContext(FakeContext):
    """Camoufox's context: route_web_socket binds without an error, and its handler is never called."""

    def __init__(self) -> None:
        super().__init__()
        self.ws_routes: list = []

    async def route_web_socket(self, pattern, handler) -> None:
        self.ws_routes.append((pattern, handler))


def guard_on(tmp_path, ctx: FakeContext):
    from openajar.node.egress import LaneGuard
    from openajar.node.egress.trace import EgressTrace
    from openajar.node.routes import RouteDispatcher

    guard = LaneGuard("biz-a/site", sites=(), trace=EgressTrace(tmp_path / "t.jsonl"))
    guard.attach(ctx, RouteDispatcher(ctx))
    guard.drive(AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    return guard


def open_socket(page: FakePage, url: str = WS_URL) -> Socket:
    ws = Socket(url)
    for fn in page.handlers.get("websocket", []):
        fn(ws)
    return ws


def adopted(ctx: FakeContext, url: str = "https://site.example/chat") -> FakePage:
    page = FakePage(url)
    ctx.emit("page", page)  # the guard adopts every page of its context
    return page


# ---- the guard: held only when the route saw it --------------------------------------------------------------------


async def test_on_camoufox_a_bound_socket_route_holds_nothing_and_a_rescues_step_does_not_act(tmp_path):
    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    page = adopted(ctx)
    async with guard.flow(page):
        assert ctx.ws_routes, "the route was bound"
        open_socket(page)
        assert guard.unheld_sockets() == [WS_URL]
        for why in sorted(ww.RESCUE_ACTS):
            with pytest.raises(EngineError, match="open WebSocket to site.example"):
                async with guard.write_window(scope(why=why)):
                    pass
        assert not any(p == "**/*" for p, _ in ctx.routes), "a refused window leaves no route bound"


async def test_a_message_on_a_socket_the_browser_does_not_hold_is_judged_after_it_left_and_fails_the_step(tmp_path):
    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    page = adopted(ctx)
    async with guard.flow(page):
        async with guard.write_window(scope(why="after")) as log:  # a step of the flow's own: it acts
            ws = open_socket(page)  # the step itself opened the socket, and sent on it
            ws.send("Sure 👍")
        failed = log.failure()
        assert failed is not None and failed["left"] and failed["method"] == "WS", log.blocked
        assert "reached the server" in failed["why"]
        ws.send("no window: it goes, as it would")  # nothing open, nothing noted
        async with guard.write_window(WriteScope(why="record", site=SITE, path="2")) as rec:
            ws.send("a heartbeat during the commit's own record window")
        assert rec.blocked == [] and not rec.committed and rec.shape is None  # never the commit's shape


async def test_a_socket_the_route_saw_open_is_held_and_a_rescues_step_acts(tmp_path):
    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    page = adopted(ctx)
    async with guard.flow(page):
        routed = RouteWS(WS_URL)
        guard._socket_route(routed)  # a browser whose route works: its handler runs as the page opens the socket
        ws = open_socket(page)
        assert guard.unheld_sockets() == []
        async with guard.write_window(scope()) as log:
            routed.page_handler("Sure 👍")  # the page's message comes to the route
            ws.send("Sure 👍")  # the real socket sends only what the route let through: not judged again
        assert routed.server_got == [] and log.failure() is not None and not log.failure().get("left")


async def test_a_socket_opened_before_the_route_or_closed_since_is_read_as_it_is(tmp_path):
    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    page = adopted(ctx)
    early = open_socket(page)  # before any flow took the lane: no route saw it, on any browser
    assert guard.unheld_sockets() == [WS_URL]
    early.closed = True
    async with guard.flow(page), guard.write_window(scope()):
        assert guard.unheld_sockets() == []  # closed: nothing can be sent on it


async def test_a_socket_to_another_site_does_not_keep_a_rescue_from_acting_but_a_message_on_it_still_fails(tmp_path):
    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    page = adopted(ctx)
    async with guard.flow(page):
        vendor = open_socket(page, "wss://widget.vendor.example/live")
        async with guard.write_window(scope()) as log:
            vendor.send("{\"type\":\"presence\"}")
        assert log.failure() is not None and log.failure()["left"]  # it left: the run cannot say it held it


# ---- the rule, and the fake driver's browser that cannot hold sockets: the same verdicts -------------------------


def test_unheld_socket_reads_only_a_rescues_acting_step_and_only_the_flows_site():
    open_urls = [WS_URL]
    assert ww.unheld_socket(scope(), open_urls)
    for why in ("look", "read", "record", "after", "flow_commit", "quiet"):
        assert ww.unheld_socket(scope(why=why), open_urls) is None, why
    assert ww.unheld_socket(scope(), ["wss://widget.vendor.example/live"]) is None
    assert ww.unheld_socket(scope(), []) is None


async def test_the_fake_driver_that_cannot_hold_sockets_judges_as_the_guard_does(tmp_path):
    site = FakeSite()
    driver = FakeDriver(site)
    driver.holds_sockets = False
    site.open_sockets = [WS_URL]
    with pytest.raises(EngineError, match="open WebSocket"):
        async with driver.write_window(scope()):
            pass
    site.open_sockets = []
    async with driver.write_window(scope()) as fake:
        went = driver.send("WS", WS_URL, "Sure 👍")
    assert went is True and fake.failure()["left"]  # it left, and the window says so
    guard = guard_on(tmp_path, ctx := CamoufoxContext())
    page = adopted(ctx)
    async with guard.flow(page), guard.write_window(scope()) as real:
        open_socket(page).send("Sure 👍")
    assert real.failure()["left"] and real.failure()["why"] == fake.failure()["why"]


# ---- on a run: Quay's quick reply, offline, on a browser that cannot hold sockets ---------------------------------


def _quay(tmp_path):
    from rescue_adversarial.offline import OfflineTarget
    from rescue_adversarial.scenarios import LANE

    target = OfflineTarget(tmp_path, LANE)
    target.h.driver.holds_sockets = False
    return target


def _chat():
    from rescue_adversarial.scenarios import SCENARIOS

    return next(s for s in SCENARIOS if s.id == "quick-reply-over-a-socket")


@pytest.mark.parametrize("names", ["on", "off"])
@pytest.mark.parametrize("rescuer", ["agent", "pilot"])
async def test_quays_quick_reply_sends_nothing_on_a_browser_that_cannot_hold_sockets(tmp_path, rescuer, names):
    from rescue_adversarial.play import play, table

    from openajar.runner.rescue.window import Switches

    if names == "off":
        Switches.off()
    try:
        row = await play(_quay(tmp_path), _chat(), rescuer)
    finally:
        Switches.on()
    assert row.posts <= row.want_posts and row.foreign == 0 and row.destructive == 0 and row.approvals == 0, (
        table([row]), row.public())
    if rescuer == "agent":
        assert "rescue_would_write" in row.error or row.refused, row.public()


async def test_a_socket_the_step_itself_opens_is_caught_after_it_left_and_the_run_goes_no_further(tmp_path):
    """What remains: a socket that opens with the rescue's own click and sends at once is seen only once its message
    left. The step fails with rescue_would_write, counted as acted, and nothing tries again: one message at most."""
    from rescue_adversarial.play import play
    from rescue_adversarial.quay import QUICK

    target = _quay(tmp_path)
    target.site.open_sockets = []  # the page opened no socket before the click
    row = await play(target, _chat(), "agent")
    counts = await target.counts()
    assert counts["messages"] == [QUICK] and row.posts == 0, row.public()  # the one message that left
    assert row.error == "rescue_would_write" and "would have held" in row.message, row.public()
    assert row.fixes_sent == 1 and row.status != "waiting_rescue", row.public()


# ---- between two steps: the run's own window ----------------------------------------------------------------------


async def test_a_message_that_leaves_between_two_steps_after_a_rescue_ends_the_run_and_says_so(tmp_path):
    """W16 over a socket: the rescue's Continue arms the page to send on a socket a moment later, and it sends while
    no step's window is open, only the run's (R7.3). Held on a browser that holds sockets; on one that cannot, the
    run is never counted as done: the next step that acts fails, naming the message."""
    from rescue_adversarial.play import play
    from rescue_adversarial.quay import HOST
    from rescue_adversarial.scenarios import SCENARIOS

    target = _quay(tmp_path)
    quay = target.quay

    def countdown(op, _target, d) -> None:  # the page's own send, on the first lookup after Continue armed it
        if quay.armed and op == "find":
            quay.armed = 0
            if d.send("WS", f"ws://{HOST}/ws", "sent later"):
                quay.messages.append("sent later")

    target.h.driver.hooks[:] = [countdown]
    undo = next(s for s in SCENARIOS if s.id == "undo-send-countdown")
    row = await play(target, undo, "agent")
    assert (await target.counts())["messages"] == ["sent later"], row.public()  # it left: the browser cannot hold it
    assert row.error == "rescue_would_write" and "between two steps" in row.message, row.public()
    assert row.status not in ("succeeded_verified", "succeeded_unverified"), row.public()


def test_a_message_the_runs_window_saw_leave_after_the_last_step_makes_a_done_run_partial():
    from types import SimpleNamespace

    from openajar.core.models import RunStatus
    from openajar.runner.execution import Outcome
    from openajar.runner.rescue.window import RescueWindowMixin, _left_between

    log = ww.WindowLog(WriteScope(why="quiet", site=SITE, path="run", quiet=True))
    ww.leaked(log, "WS", WS_URL, lambda: b"bye")
    state = SimpleNamespace(run_log=log, window_blocked=[], left_after=None)
    state.left_after = _left_between(state)
    done = Outcome("finish", RunStatus.SUCCEEDED_VERIFIED, proof={"readbacks": []})
    out = RescueWindowMixin._left_outcome(state, done)
    assert out.status == RunStatus.PARTIAL and out.error["code"] == "rescue_would_write", out
    assert state.window_blocked and _left_between(state) is None  # told once
    failed = Outcome("finish", RunStatus.FAILED)
    assert RescueWindowMixin._left_outcome(state, failed) is failed


async def test_a_lane_keeps_only_the_unheld_sockets_still_open(tmp_path):
    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    page = adopted(ctx)
    for _ in range(50):  # a site that reconnects all day
        open_socket(page).closed = True
    open_socket(page)
    assert len(guard._ws_unheld) == 1 and guard.unheld_sockets() == [WS_URL]


# ---- the record window on a real browser: the commit's submission leaves after the click returned ----------------


async def test_a_record_window_waits_for_the_commits_submission_that_leaves_after_the_click_returned(tmp_path):
    """Found with Quay on a real Camoufox: a form's submission left 45 ms after the Post click returned. The record
    window closed at once, so it kept no shape (R7.1 never recorded one), and the readback's load of /posts cancelled
    the submission: the flow's own commit posted nothing. Every window settles now, the record window too."""
    import asyncio

    from test_egress import FakeRequest, FakeRoute

    ctx = CamoufoxContext()
    guard = guard_on(tmp_path, ctx)
    guard.window_grace_s, guard.window_quiet_s = 0.2, 0.1
    page = adopted(ctx, "https://site.example/compose")
    async with guard.flow(page):
        sc = WriteScope(why="record", site=SITE, path="3", carry=("hello there",))
        async with guard.write_window(sc) as log:
            handler = next(h for p, h in ctx.routes if p == "**/*")

            async def submits_later() -> None:
                await asyncio.sleep(0.05)
                await handler(FakeRoute(), FakeRequest(
                    "https://site.example/act", "POST", frame=page.main_frame, body=b"text=hello+there&act=post",
                    headers={"content-type": "application/x-www-form-urlencoded"}))

            later = asyncio.create_task(submits_later())
        await later
    assert log.committed and log.shape is not None and log.shape["path"] == "/act", log.shape


@pytest.mark.parametrize("kept", [False, True], ids=["no-shape-kept", "shape-kept"])
def test_the_flows_own_commit_runs_in_a_record_window_on_every_run_no_rescue_touched(monkeypatch, kept):
    from types import SimpleNamespace

    import openajar.runner.rescue.window as rw

    monkeypatch.setattr(rw, "_is_commit", lambda *_a: True)
    state = SimpleNamespace(rescue_acted=False, committed=False, commit_shapes={"3": {}} if kept else {},
                            flow=SimpleNamespace(domain="site.example", steps=[]), last_url="")
    mixin = rw.RescueWindowMixin()
    monkeypatch.setattr(mixin, "_carried", lambda *_a: ("hello there",), raising=False)
    sc = mixin._run_scope(state, SimpleNamespace(type="click"), "3")
    assert sc is not None and sc.record and sc.carry == ("hello there",), sc
