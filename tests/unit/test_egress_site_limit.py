"""The lane's site limit ("Only these sites", LaneSpec.sites_limit): off, the list limits nothing and
the browser reaches any site; on, the guard enforces it. A limited list still loads a site's own
challenge and asset frames (companion_frames), never as a page. The grant's own egress list judges
an agent either way."""

from __future__ import annotations

import pytest
from test_egress import OPEN_AGENT, FakeContext, FakeFrame, FakeRequest

from openajar.core.errors import EgressRefused
from openajar.core.models import LaneSpec
from openajar.node.egress import CHALLENGE_FRAMES, Driver, LaneGuard, admits, companion_frames, judge
from openajar.node.routes import RouteDispatcher

FACEBOOK = ("facebook.com", "*.facebook.com", "fbcdn.net")
GRANT = Driver(kind="agent", id="claude", grant_id="g1", lists=(("*.facebook.com", "facebook.com"),))


def guard_for(sites=FACEBOOK, *, limit: bool, driver: Driver | None = OPEN_AGENT) -> tuple[LaneGuard, FakeContext]:
    guard = LaneGuard("isearchfrom/matthew-facebook", sites=sites, limit=limit)
    ctx = FakeContext()
    guard.attach(ctx, RouteDispatcher(ctx))
    guard.drive(driver)
    return guard, ctx


def subframe(url: str) -> FakeRequest:
    return FakeRequest(url, nav=True, frame=FakeFrame("about:blank", parent=FakeFrame("https://www.facebook.com/")))


# ---- off: any site --------------------------------------------------------------------------

async def test_off_an_agent_reaches_a_host_outside_the_list():
    guard, ctx = guard_for(limit=False)
    assert guard.sites == () and guard.listed_sites == FACEBOOK
    guard.check_url("https://elsewhere.example/page")  # nothing refused before the act
    ctx.emit("request", FakeRequest("https://elsewhere.example/page", nav=True))
    ctx.emit("request", subframe("https://captcha.example.net/challenge"))
    ctx.emit("request", FakeRequest("https://elsewhere.example/api", "POST"))
    assert guard.blocks_since(0) == []


async def test_off_the_grants_own_egress_list_still_judges_an_agent():
    guard, _ = guard_for(limit=False, driver=GRANT)
    with pytest.raises(EgressRefused, match="outside the egress list of the grant"):
        guard.check_url("https://elsewhere.example/")
    [block] = guard.blocks_since(0)
    assert block.rule == "grant_egress"


def test_a_lane_is_off_by_default_also_when_stored_before_the_switch():
    stored = LaneSpec.model_validate({"id": "isearchfrom/matthew-facebook", "sites": list(FACEBOOK)})
    assert stored.sites_limit is False and stored.enforced_sites == [] and stored.sites == list(FACEBOOK)
    on = stored.model_copy(update={"sites_limit": True})
    assert on.enforced_sites == list(FACEBOOK)


# ---- on: only these sites -------------------------------------------------------------------

async def test_on_a_host_outside_the_list_is_refused():
    guard, ctx = guard_for(limit=True)
    with pytest.raises(EgressRefused, match="not on this browser's site list"):
        guard.check_url("https://elsewhere.example/page")
    ctx.emit("request", FakeRequest("https://elsewhere.example/page", nav=True))
    assert [b.rule for b in guard.blocks_since(0)] == ["lane_sites", "lane_sites"]


@pytest.mark.parametrize("url", [
    "https://www.fbsbx.com/captcha/recaptcha/iframe/?referer=x",  # Facebook's own captcha frame
    "https://static.xx.facebook.net/rsrc/frame",
    "https://www.messenger.com/frame",
    "https://www.google.com/recaptcha/api2/anchor?k=1",
    "https://www.recaptcha.net/recaptcha/api2/anchor",
    "https://www.gstatic.com/recaptcha/releases/x/frame.html",
    "https://newassets.hcaptcha.com/captcha/v1/x/static/hcaptcha.html",
    "https://challenges.cloudflare.com/cdn-cgi/challenge-platform/h/b/turnstile",
    "https://client-api.arkoselabs.com/fc/gc/",
    "https://facebook-api.arkoselabs.com/v2/x/enforcement.html",
])
async def test_on_a_sites_challenge_and_asset_frames_still_load(url):
    guard, ctx = guard_for(limit=True)
    ctx.emit("request", subframe(url))
    assert guard.blocks_since(0) == []


async def test_on_a_companion_host_is_a_frame_only_never_a_page():
    guard, ctx = guard_for(limit=True)
    with pytest.raises(EgressRefused):
        guard.check_url("https://www.fbsbx.com/")
    ctx.emit("request", subframe("https://ads.example.net/frame"))
    assert [b.rule for b in guard.blocks_since(0)] == ["lane_sites", "lane_sites"]


def test_companion_frames_follow_the_platforms_the_list_names():
    facebook = companion_frames(FACEBOOK)
    assert "frame:fbsbx.com" in facebook and "frame:*.fbsbx.com" in facebook and "frame:*.facebook.net" in facebook
    assert set(CHALLENGE_FRAMES) <= set(facebook)
    reddit = companion_frames(("reddit.com", "*.reddit.com"))
    assert "frame:*.fbsbx.com" not in reddit and "frame:challenges.cloudflare.com" in reddit
    assert not admits(("reddit.com",), "www.fbsbx.com", frame=True)
    assert companion_frames(()) == ()  # an empty list limits nothing


def test_judge_lets_an_unlisted_host_go_on_an_empty_enforced_list():
    """What an off limit hands the judge: no list, so only the grant and the effect rules judge."""
    assert judge("https://elsewhere.example/", "GET", navigation=True, sites=(), driver=OPEN_AGENT,
                 human=False) is None
    refusal = judge("https://elsewhere.example/", "GET", navigation=True, sites=FACEBOOK, driver=OPEN_AGENT,
                    human=False)
    assert refusal is not None and refusal.rule == "lane_sites"


# ---- the switch -----------------------------------------------------------------------------

async def test_the_switch_takes_effect_on_a_running_guard():
    guard, ctx = guard_for(limit=False)
    guard.set_sites(FACEBOOK, limit=True)
    ctx.emit("request", FakeRequest("https://elsewhere.example/", nav=True))
    assert len(guard.blocks_since(0)) == 1
    guard.set_sites(FACEBOOK, limit=False)
    ctx.emit("request", FakeRequest("https://elsewhere.example/other", nav=True))
    assert len(guard.blocks_since(0)) == 1
    stored = {"value": (list(FACEBOOK), False, True)}
    guard.settings = lambda: stored["value"]
    guard._settings_at = -1e9
    assert guard.sites == FACEBOOK and guard.limit
    stored["value"] = (list(FACEBOOK), False)  # an older store's pair keeps the limit as it is
    guard._settings_at = -1e9
    assert guard.sites == FACEBOOK
