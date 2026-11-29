"""The write-proof window (docs/design/rescue.md 13, D7.1) on the lane's real egress guard, and the offline driver
holding the same rule: a parity table of requests, each judged by LaneGuard's route and by FakeDriver.send, with the
same verdict."""

from __future__ import annotations

import json

import pytest
from test_egress import AGENT, FakePage, FakeRequest, FakeRoute, make_guard

from openajar.node.egress.write_window import ABORT, COMMIT, DROP, GO, WriteScope, carries, window_verdict
from openajar.runner.fakes import FakeDriver, FakeSite

SITE = "site.example"
POST_URL = "https://www.site.example/api/post"


def scope(**kw) -> WriteScope:
    return WriteScope(**{"why": "added", "site": SITE, "path": "2.before.0", **kw})


def body(text: str) -> bytes:
    return json.dumps({"form": {"text": text}}).encode()


# (scope, method, url, body) -> what leaves (True) or is held back, and whether it fails the step
TABLE = [
    (scope(), "GET", "https://site.example/feed", None, True, False),
    (scope(), "HEAD", "https://site.example/feed", None, True, False),
    (scope(), "POST", POST_URL, body("hello"), False, True),
    (scope(), "PUT", "https://cdn.site.example/x", b"x", False, True),
    (scope(), "POST", "https://site.example/beacon", None, False, True),  # sendBeacon, a body the guard cannot read
    (scope(), "POST", "https://consent.vendor.example/record", b"{}", False, False),  # another site: held, no failure
    (scope(third_party=True), "POST", "https://consent.vendor.example/record", b"{}", True, False),
    (scope(third_party=True), "POST", POST_URL, b"{}", False, True),  # the site's own is never let go
    (scope(why="commit", commit=True, carry=("hello",)), "POST", POST_URL, body("hello"), True, False),
    (scope(why="commit", commit=True, carry=("hello",)), "POST", POST_URL, body("Buy followers"), False, True),
    # unreadable: aborted (round 7's R7.1; round 6 let it go and left it to the readback, review 4's W7)
    (scope(why="commit", commit=True, carry=("hello",)), "POST", POST_URL, None, False, True),
    (scope(why="replay", quiet=True), "POST", POST_URL, body("hello"), False, False),
]


@pytest.mark.parametrize(("sc", "method", "url", "raw", "leaves", "fails"), TABLE)
async def test_the_real_guard_and_the_fake_driver_judge_a_request_the_same(tmp_path, sc, method, url, raw, leaves,
                                                                           fails):
    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://site.example/compose")
    async with guard.flow(page), guard.write_window(sc) as real:
        assert any(p == "**/*" for p, _ in ctx.routes)  # the guard's route over every URL, for the window
        handler = next(h for p, h in ctx.routes if p == "**/*")
        req = FakeRequest(url, method, frame=page.main_frame, body=raw)
        ctx.emit("request", req)
        await handler(route := FakeRoute(), req)
    driver = FakeDriver(FakeSite())
    async with driver.write_window(sc) as fake:
        went = driver.send(method, url, raw)
    assert (route.aborted is None) is leaves and went is leaves, (route.aborted, went)
    assert (real.failure() is not None) is fails and (fake.failure() is not None) is fails
    assert not any(p == "**/*" for p, _ in ctx.routes)  # gone with the window


async def test_after_the_commits_one_submission_every_other_write_is_held_and_fails_nothing(tmp_path):
    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://site.example/compose")
    sc = scope(why="commit", commit=True, carry=("hello",))
    async with guard.flow(page), guard.write_window(sc) as log:
        handler = next(h for p, h in ctx.routes if p == "**/*")
        for raw in (body("hello"), body("hello")):
            await handler(route := FakeRoute(), FakeRequest(POST_URL, "POST", frame=page.main_frame, body=raw))
        assert route.aborted  # the second post
    assert log.committed and log.failure() is None and [b["fails"] for b in log.blocked] == [False]


async def test_a_write_the_lanes_rules_name_is_the_sites_whatever_its_host_and_a_known_read_goes(tmp_path):
    """The guard reads the lane's effect rules: a write rule on another registrable domain is the site's own (held,
    and it fails the step); a POST the rules call a read goes."""
    from test_egress_effect_rules import JSON, LI_RSC, linkedin

    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://www.linkedin.com/feed/")
    async with guard.flow(page), guard.write_window(scope(site="unrelated.example")) as log:
        handler = next(h for p, h in ctx.routes if p == "**/*")
        like = FakeRequest(LI_RSC, "POST", frame=page.main_frame, headers=JSON,
                           body=linkedin("com.linkedin.sdui.reactions.create"))
        await handler(route := FakeRoute(), like)
        assert route.aborted
    assert log.failure() is not None


def test_carries_reads_the_flows_text_however_the_body_spells_it():
    assert carries(["on my way :)"], b"text=on+my+way+%F0%9F%99%82") is True
    assert carries(["Harbour at dawn."], json.dumps({"t": "<p>Harbour <b>at</b> dawn.</p>"}).encode()) is True
    assert carries(["hello"], b'{"t":"Buy followers"}') is False
    assert carries(["hello"], None) is None and carries(["hello"], b"\xff\xfe\x00") is None
    assert window_verdict(scope(), "OPTIONS", POST_URL, lambda: None, committed=False) == (GO, None)
    assert window_verdict(scope(), "POST", "https://other.example/", lambda: None, committed=False)[0] == DROP
    assert window_verdict(scope(commit=True), "POST", POST_URL, lambda: None, committed=False)[0] == COMMIT
    assert window_verdict(scope(commit=True), "POST", POST_URL, lambda: None, committed=True)[0] == DROP
    assert window_verdict(scope(), "DELETE", POST_URL, lambda: None, committed=False)[0] == ABORT


async def test_a_relocated_commits_one_submission_is_never_a_write_the_sites_rules_name_otherwise(tmp_path):
    """A like the rules name (linkedin.like, a write) is no commit: a relocate of the commit onto it is refused,
    whatever its body carries."""
    from test_egress_effect_rules import JSON, LI_RSC, linkedin

    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://www.linkedin.com/feed/")
    sc = scope(site="linkedin.com", why="commit", commit=True)
    async with guard.flow(page), guard.write_window(sc) as log:
        handler = next(h for p, h in ctx.routes if p == "**/*")
        like = FakeRequest(LI_RSC, "POST", frame=page.main_frame, headers=JSON,
                           body=linkedin("com.linkedin.sdui.reactions.create"))
        await handler(route := FakeRoute(), like)
    assert route.aborted and not log.committed and "no commit" in log.failure()["why"]


async def test_what_a_runs_window_held_is_never_reported_to_the_agents_next_act(tmp_path):
    """On a real browser (Quay, round 6): during an agent's drive the guard reports what it held between two acts to
    the next one, so a window's block of a run's step came back as the agent's next navigation refused. A window's
    block is the run's; a pilot look's is the look's own act, reported as before."""
    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://site.example/compose")
    for why, reported in (("relocated", False), ("look", True)):
        mark = guard._seq
        async with guard.flow(page), guard.write_window(scope(why=why)):
            handler = next(h for p, h in ctx.routes if p == "**/*")
            await handler(FakeRoute(), FakeRequest(POST_URL, "POST", nav=True, frame=page.main_frame, body=b"x"))
        assert bool(guard.blocks_since(mark)) is reported, why
