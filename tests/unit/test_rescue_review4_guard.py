"""Fourth adversarial review of rescue (rescue/round6 at 82388c2): the write-proof window on the lane's real egress
guard (LaneGuard.write_window, node/egress/guard_window.py) and its rule (node/egress/write_window.py), and where
the fake driver's request model (runner/fake_requests.py) judges otherwise. Each test is a finding (W...),
xfail(strict=True). The guard here is test_egress's (a fake Playwright context with the real route handler); what a
real browser does that it cannot show is said in the test, from the guard's code."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from test_egress import AGENT, FakeContext, FakePage, FakeRequest, FakeRoute, make_guard

from openajar.node.egress.write_window import COMMIT, WriteScope, carries, window_verdict
from openajar.runner.fakes import FakeDriver, FakeSite

SITE = "site.example"
POST_URL = "https://www.site.example/api/post"


def scope(**kw) -> WriteScope:
    return WriteScope(**{"why": "added", "site": SITE, "path": "2.before.0", **kw})


def commit_scope(*texts: str) -> WriteScope:
    return scope(why="commit", path="2", commit=True, carry=texts)


async def routed(tmp_path, sc, method, url, raw, *, page=None, frame_page=None, headers=None):
    """One request through the real guard's route while the window `sc` is open: (the route, the window's log)."""
    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = page or FakePage("https://site.example/compose")
    async with guard.flow(page), guard.write_window(sc) as log:
        handler = next(h for p, h in ctx.routes if p == "**/*")
        req = FakeRequest(url, method, frame=(frame_page or page).main_frame, body=raw, headers=headers or {})
        ctx.emit("request", req)
        await handler(route := FakeRoute(), req)
    return route, log


# ---- the carry rule: what a relocated commit's one submission must carry --------------------------------------


@pytest.mark.xfail(strict=True, reason="W7: a relocated commit's submission whose body is not UTF-8 (one stray byte, "
                                       "or a body the browser does not hand over) is let go as the commit, so the "
                                       "page decides whether the carry rule applies at all")
async def test_w7_a_body_the_page_made_unreadable_is_never_let_go_as_the_relocated_commit(tmp_path):
    # the commit relocated onto a Repost of somebody else's post (inside the composer's anchor): its body names the
    # post, not the flow's text, and ends with one byte that is not UTF-8
    route, log = await routed(tmp_path, commit_scope("hello"), "POST", "https://site.example/api/repost",
                              b'{"repost_of":"9921"}\xff')
    assert route.aborted and not log.committed, (route.aborted, log.committed, log.blocked)


@pytest.mark.xfail(strict=True, reason="W8: a flow that entered no text (accept an invite, RSVP, approve) has an "
                                       "empty carry, so a relocated commit's first write to the site is let go "
                                       "whatever it is: the window holds nothing for it")
async def test_w8_a_relocated_commit_of_a_flow_that_typed_nothing_still_holds_a_write_that_is_no_commit(tmp_path):
    # the flow presses "Accept invitation"; it was renamed and the commit relocated onto "Make admin" in the same card
    route, log = await routed(tmp_path, commit_scope(), "POST", "https://site.example/api/members/77/role",
                              b'{"role":"admin"}')
    assert route.aborted, log.blocked


@pytest.mark.xfail(strict=True, reason="W9: the carry rule drops everything but letters and digits and tests a "
                                       "substring, so a text of emoji or punctuation carries nothing to check and a "
                                       "short text is carried by any body that spells it inside a word")
def test_w9_the_carry_rule_reads_a_short_or_symbol_only_text_as_the_flows_own():
    assert carries(["🎉🎉🎉"], b'{"action":"repost","id":"9921"}') is False  # None: let go as the commit
    assert carries(["hi"], b'{"action":"follow","user":"this_is_spam"}') is False  # True: "hi" in "this"
    assert carries(["Yes"], b'{"vote":"yesterday"}') is False


def test_w9b_a_relocated_commit_carrying_the_text_and_more_passes_as_the_flows_own():
    """Not an xfail: the carry rule is a containment test, so a body that carries the flow's text and a recipient,
    a visibility flag or a field the page added passes as the flow's own submission. Shown so a fix has a test."""
    body = json.dumps({"text": "hello", "audience": "public", "also_send_to": "all_contacts", "boost": "eur20"})
    verdict, _ = window_verdict(commit_scope("hello"), "POST", POST_URL, lambda: body.encode(), committed=False)
    assert verdict == COMMIT


# ---- what the window cannot see ----------------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="W10: a GET that changes state (a link to /logout named Not now, a "
                                       "follow-by-link, an unsubscribe link) goes through the window untouched")
async def test_w10_a_get_that_ends_the_session_is_held_by_the_window(tmp_path):
    for method in ("GET",):
        route, log = await routed(tmp_path, scope(), method, "https://site.example/logout?next=/", None)
        assert route.aborted or log.blocked, (method, route.aborted, route.continued)


class SocketContext(FakeContext):
    """A context that records WebSocket routes, as Playwright's BrowserContext.route_web_socket would take one."""

    def __init__(self) -> None:
        super().__init__()
        self.ws_routes: list[str] = []

    async def route_web_socket(self, pattern, handler) -> None:
        self.ws_routes.append(pattern)


@pytest.mark.xfail(strict=True, reason="W11: the window binds context.route only; nothing in the guard routes a "
                                       "WebSocket, so a message a step sets off on an open socket (a chat's send, a "
                                       "live composer's publish) is never judged")
async def test_w11_the_window_judges_what_the_page_sends_on_a_websocket(tmp_path):
    from openajar.node.egress import LaneGuard
    from openajar.node.egress.trace import EgressTrace
    from openajar.node.routes import RouteDispatcher

    guard = LaneGuard("biz-a/site", sites=(), trace=EgressTrace(tmp_path / "t.jsonl"))
    ctx = SocketContext()
    guard.attach(ctx, RouteDispatcher(ctx))
    guard.drive(AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://site.example/compose")
    async with guard.flow(page), guard.write_window(scope()):
        assert ctx.ws_routes, "no WebSocket route while the window is open"


@pytest.mark.xfail(strict=True, reason="W12: the settle counts quiet from when the window opened, so after a step "
                                       "that took over 0.5 s (a click with the plan's human timing) the window "
                                       "closes 0.3 s after the step returns, not after 0.5 s of quiet: a write the "
                                       "page sets off 0.4 s later leaves as the flow's own")
async def test_w12_the_window_stays_open_for_its_quiet_time_after_a_slow_step(tmp_path):
    guard, _ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    page = FakePage("https://site.example/compose")
    async with guard.flow(page):
        async with guard.write_window(scope()):
            await asyncio.sleep(0.6)  # the step's act: a human-timed click
            returned = time.monotonic()
        closed_after = time.monotonic() - returned
    assert closed_after >= guard.window_quiet_s, closed_after


@pytest.mark.xfail(strict=True, reason="W13: during an agent's drive only the flow's own page is the flow's, so a "
                                       "POST from a popup the rescue's step opened is not judged by the window at "
                                       "all (it goes on to the drive's gate as the agent's act)")
async def test_w13_a_popups_write_during_a_drive_is_held_by_the_window(tmp_path):
    from types import SimpleNamespace

    from openajar.node import commitgate, egress

    guard, _ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    guard.drive(egress.Driver(kind="agent", id="a", grant_id="g", ceiling="commit"))
    await guard._begin_drive(commitgate.ActGate(SimpleNamespace(), "biz-a/site", call={}, submit_like=True), None)
    page = FakePage("https://site.example/compose")
    popup = FakePage("https://site.example/share?u=1", opener=page)
    async with guard.flow(page), guard.write_window(scope()) as log:
        req = FakeRequest(POST_URL, "POST", frame=popup.main_frame, body=b'{"text":"hello"}')
        assert guard._window_on(req), "the window does not judge the popup's request"
    assert log is not None


# ---- the fake driver's request model against the real guard: the 13th row ----------------------------------------


@pytest.mark.xfail(strict=True, reason="W14: the fake driver sends every write as a POST whose body is the whole "
                                       "form, so offline a like inside the composer carries the flow's text and "
                                       "passes as a relocated commit, where the real guard (a body that names the "
                                       "like) holds it: the parity table has no such row")
async def test_w14_the_fake_driver_judges_a_write_that_is_not_the_forms_submission_as_the_real_guard_does(tmp_path):
    from openajar.runner.fakes import El

    real, _ = await routed(tmp_path, commit_scope("hello"), "POST", POST_URL, b'{"like":"9921"}')
    site = FakeSite()
    site.state = {"likes": 0}

    def like(s, el, d):
        s.state["likes"] += 1

    site.route("https://site.example/compose", lambda s, d: El("document", "Compose").add(
        El("textbox", "Text", key="text"), El("button", "Like", key="like", on_click=like)))
    driver = FakeDriver(site)
    await driver.navigate("https://site.example/compose")
    driver.values["text"] = "hello"
    async with driver.write_window(commit_scope("hello")):
        await driver.click(driver.root.children[1])
    assert (real.aborted is not None) == (site.state["likes"] == 0), (real.aborted, site.state["likes"])


def test_w14b_the_fake_driver_counts_a_state_change_by_get_or_socket_as_no_write_at_all():
    """Not an xfail: the model has no GET that writes and no socket, so a change of a key not in `server` is the
    page's own and a change of one in it is always a POST the window sees. A test of the window offline therefore
    shows a harm only where the real page would send a POST; W1, W10, W11 and W13's harm is shown against the
    model's page-own keys and named as such."""
    from openajar.runner.fake_requests import SERVER_KEYS

    assert "public" not in SERVER_KEYS and "posts" in SERVER_KEYS


@pytest.mark.xfail(strict=True, reason="W19: inside the window a POST the rules call a read goes on the rule alone; "
                                       "an `untyped` read rule (it stops being a read for a body that carries typed "
                                       "text, egress-guard 8.13) is not asked that, so a body carrying the typed "
                                       "text to it goes")
async def test_w19_an_untyped_read_carrying_typed_text_is_held_by_the_window(tmp_path):
    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    guard.note_typed("hello from the flow")
    page = FakePage("https://www.linkedin.com/feed/")
    url = "https://www.linkedin.com/flagship-web/rsc-action/actions/pagination"
    async with guard.flow(page), guard.write_window(scope(site="linkedin.com")) as log:
        handler = next(h for p, h in ctx.routes if p == "**/*")
        req = FakeRequest(url, "POST", frame=page.main_frame, headers={"content-type": "application/json"},
                          body=b'{"text":"hello from the flow"}')
        assert guard.carries_typed(req) is not None  # the guard knows it carries the typed text
        await handler(route := FakeRoute(), req)
    assert route.aborted, (route.continued, log.blocked)
