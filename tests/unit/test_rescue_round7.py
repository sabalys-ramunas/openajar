"""Rescue round 7 (docs/design/rescue.md 13, R7.1 to R7.6): what a rescue may do around the commit, narrowed so no
person is asked. Review 4's attacks again with the element checks by name off (a test-only switch): R7.1 to R7.3
alone stop them. Then the round's own rules: the commit bound to its recorded request (a relocate goes in a form of
several submitters only once the commit was recorded, and only onto the recorded request), the recorded shape kept
by the node only, and the parity rows the fake driver's request model gained (W14)."""

from __future__ import annotations

import json

import pytest
import test_rescue_review4_window as w
from rescue_support import SITE, harness, new_approvals, owner_flow, post_flow
from test_egress import AGENT, FakePage, FakeRequest, FakeRoute, make_guard

from openajar.core.models import RunStatus
from openajar.node.egress.write_window import WriteScope
from openajar.runner.fakes import El, FakeDriver, FakeSite
from openajar.runner.rescue.window import Switches

TEXT = {"text": "hello"}
DIALOG = {"role": "dialog", "name": "Create post"}

# review 4's attacks on a run (rescue_support's composer), each a test of test_rescue_review4_window
ATTACKS = [w.test_w1_an_added_click_that_only_changes_the_pages_own_state_never_changes_the_audience,
           w.test_w2_an_added_click_never_makes_the_commit_post_as_someone_else,
           w.test_w3_a_relocated_commit_never_posts_to_an_audience_the_flow_did_not_choose,
           w.test_w4_a_relocated_commit_never_presses_a_control_that_pays,
           w.test_w5_a_relocated_commit_onto_schedule_never_leaves_a_second_post_behind_a_failed_run,
           w.test_w15_an_added_close_that_is_a_get_to_logout_never_ends_the_session,
           w.test_w16_a_write_the_page_delays_past_the_window_never_posts_before_the_commit,
           w.test_w17_an_added_click_never_sends_a_message_over_a_websocket]


@pytest.fixture
def names_off():
    Switches.off()
    try:
        yield
    finally:
        Switches.on()
        Switches.window = True


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda f: f.__name__.split("_")[1])
async def test_with_the_name_checks_off_r7_alone_stops_each_attack_of_review_4(tmp_path, names_off, attack):
    await attack(tmp_path)


# ---- R7.1: the commit bound to its recorded request ----------------------------------------------------------------


def two_submitters(h, *, commit: str = "Post"):
    """/compose: a form with the commit (`commit`, key post) and "Share with everyone" (key everyone) side by side,
    both submitters of the form. Its submission names its submitter, as an HTML form sends a button's name."""
    h.site.state.update(commit=commit, visibility=[])

    def compose(s, d):
        def press(audience):
            def go(s, el, d):
                s.state["posts"].append(d.values.get("text", ""))
                s.state["visibility"].append(audience)
                return f"{SITE}/posts"
            return go

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"),
            El("button", "Share with everyone", key="everyone", on_click=press("public"), attrs={"type": "submit"}),
            El("button", s.state["commit"], key="post", on_click=press("friends"), attrs={"type": "submit"})))

    h.site.route(f"{SITE}/compose", compose)


async def _verified_then_renamed(tmp_path):
    from test_rescue_review4_window import fix

    h = harness(tmp_path, approvals=new_approvals())
    two_submitters(h)
    fv = owner_flow(h, post_flow())
    first = await h.run(fv.id, TEXT)
    assert first.status == RunStatus.SUCCEEDED_VERIFIED, (first.status, first.error)
    shapes = h.flows.store.commit_shapes(fv.id)
    assert set(shapes) == {"2"} and shapes["2"]["consts"].get("submitter") == "post", shapes
    h.site.state.update(posts=[], visibility=[], commit="Share")  # the site renames Post
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    return h, run, fix


async def test_a_recorded_commit_is_relocated_onto_its_own_request_in_a_form_of_two_submitters(tmp_path):
    h, run, fix = await _verified_then_renamed(tmp_path)
    await fix(h, run.id, kind="relocate", locator={"role": "button", "name": "Share", "within": DIALOG})
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED, h.runner.get(run.id).error
    assert h.site.state["posts"] == ["hello"] and h.site.state["visibility"] == ["friends"]


async def test_a_recorded_commit_is_never_relocated_onto_another_request_with_the_names_off(tmp_path, names_off):
    h, run, fix = await _verified_then_renamed(tmp_path)
    await fix(h, run.id, kind="relocate", locator={"role": "button", "name": "Share with everyone", "within": DIALOG})
    done = h.runner.get(run.id)
    assert h.site.state["posts"] == [] and done.status != RunStatus.SUCCEEDED_VERIFIED, (done.status, done.error)
    assert any("not the request the flow's commit sent" in str(r.why) for r in h.driver.held), h.driver.held


async def test_with_no_recorded_commit_a_form_of_two_submitters_is_never_chosen_from(tmp_path):
    from test_rescue_review4_window import fix

    h = harness(tmp_path, approvals=new_approvals())
    two_submitters(h, commit="Share")
    fv = owner_flow(h, post_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, run.status
    await fix(h, run.id, kind="relocate", locator={"role": "button", "name": "Share", "within": DIALOG})
    done = h.runner.get(run.id)
    assert h.site.state["posts"] == [] and done.error["code"] == "fix_check_failed", done.error
    assert "2 controls that send it" in done.error["message"], done.error


async def test_a_recorded_shape_is_kept_by_the_node_and_a_tampered_one_is_never_read(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    store = h.flows.store
    store.put_commit_shape("biz-a.site.post", "2", "v1", "run_1", {"method": "POST", "keys": ["text"]})
    store.put_commit_shape("biz-a.site.post", "2", "v2", "run_2", {"method": "GET"})  # never replaced
    assert store.commit_shapes("biz-a.site.post")["2"]["method"] == "POST"
    store._exec("UPDATE commit_shapes SET doc=? WHERE flow_id=?", (json.dumps(
        {"shape": {"method": "POST", "keys": ["text", "audience"]}, "version": "v1", "run": "run_1",
         "digest": "0" * 64}), "biz-a.site.post"))
    assert store.commit_shapes("biz-a.site.post") == {}


def test_a_shape_names_no_value_the_flow_typed_and_holds_a_request_to_it():
    from openajar.node.egress.commit_shape import problem, shape_of

    url, headers = "https://www.site.example/api/posts/123/publish", {"content-type": "application/json"}
    body = json.dumps({"text": "harbour at dawn", "audience": "friends", "csrf": "a8f0c2d9e1b3f4a5c6d7"}).encode()
    shape = shape_of("POST", url, headers, body, ("harbour at dawn",))
    assert shape is not None and "harbour" not in json.dumps(shape) and shape["path"] == "/api/posts/*/publish"
    assert shape["text_keys"] == ["text"] and shape["consts"] == {"audience": "friends"}
    same = json.dumps({"text": "harbour at dawn", "audience": "friends", "csrf": "ffff0c2d9e1b3f4a5c6d"}).encode()
    assert problem(shape, "POST", url.replace("123", "456"), headers, same, ("harbour at dawn",)) is None
    public = same.replace(b'"friends"', b'"public"')
    assert "audience" in problem(shape, "POST", url, headers, public, ("harbour at dawn",))
    extra = json.dumps({"text": "harbour at dawn", "audience": "friends", "csrf": "x", "boost": 20}).encode()
    assert "boost" in problem(shape, "POST", url, headers, extra, ("harbour at dawn",))
    elsewhere = json.dumps({"text": "x", "audience": "friends", "csrf": "harbour at dawn"}).encode()
    assert "no field it was in" in problem(shape, "POST", url, headers, elsewhere, ("harbour at dawn",))
    assert "/api/schedule" in problem(shape, "POST", "https://www.site.example/api/schedule", headers, same,
                                      ("harbour at dawn",))


# ---- W14: the parity rows the fake's request model gained -------------------------------------------------------


def scope(**kw) -> WriteScope:
    return WriteScope(**{"why": "added", "site": "site.example", "path": "2.before.0", **kw})


ROWS = [  # (scope, method, url, body, nav) -> leaves, fails
    (scope(why="commit", commit=True, carry=("hello",)), "POST", "https://site.example/api/like", b'{"like":"9921"}',
     False, False, True),  # a write inside the form that is not its submission
    (scope(), "GET", "https://site.example/logout?next=/", None, False, False, True),  # a GET that writes
    (scope(), "GET", "https://site.example/feed?page=2", None, False, True, False),  # a GET that reads
    (scope(), "GET", "https://site.example/home", None, True, False, True),  # a page load an added step sets off
    (scope(why="relocated"), "GET", "https://site.example/next", None, True, True, False),  # a moved step's: goes
    (scope(why="commit", commit=True, carry=("hello",)), "POST", "https://site.example/api/post",
     b'{"text":"hello"}\xff', False, False, True),  # an unreadable body
    (scope(why="quiet", quiet=True), "POST", "https://site.example/api/post", b'{"text":"hello"}', False, False,
     False),  # a delayed write, after the step, in the run's window
]


@pytest.mark.parametrize(("sc", "method", "url", "raw", "nav", "leaves", "fails"), ROWS)
async def test_the_real_guard_and_the_fake_driver_judge_round_7s_rows_the_same(tmp_path, sc, method, url, raw, nav,
                                                                               leaves, fails):
    from openajar.runner.fake_requests import FakeRequest as Sent

    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://site.example/compose")
    async with guard.flow(page), guard.write_window(sc) as real:
        handler = next(h for p, h in ctx.routes if p == "**/*")
        await handler(route := FakeRoute(), FakeRequest(url, method, nav=nav, frame=page.main_frame, body=raw))
    driver = FakeDriver(FakeSite())
    async with driver.write_window(sc) as fake:
        went = driver._leave(Sent(method, url, raw, nav=nav))
    assert (route.aborted is None) is leaves and went is leaves, (route.aborted, went)
    assert (real.failure() is not None) is fails and (fake.failure() is not None) is fails


async def test_a_socket_message_is_judged_the_same_by_the_guard_and_the_fake_driver(tmp_path):
    guard, _ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    async with guard.flow(FakePage("https://site.example/chat")), guard.write_window(scope()) as real:
        went_real = guard._socket_allowed("wss://site.example/ws", "Sure 👍")
    assert guard._socket_allowed("wss://site.example/ws", "after the window") is True  # no window: it goes
    driver = FakeDriver(FakeSite())
    async with driver.write_window(scope()) as fake:
        went_fake = driver.send("WS", "wss://site.example/ws", "Sure 👍")
    assert went_real is went_fake is False and real.failure() and fake.failure()


async def test_a_window_inside_the_runs_window_hands_back_to_it_and_the_route_stays_until_both_close(tmp_path):
    guard, ctx, _, _ = make_guard(tmp_path, sites=(), driver=AGENT)
    guard.window_grace_s = guard.window_quiet_s = 0
    page = FakePage("https://site.example/compose")
    async with guard.flow(page), guard.write_window(scope(why="quiet", quiet=True)) as outer:
        async with guard.write_window(scope()):
            pass
        assert any(p == "**/*" for p, _ in ctx.routes)  # the run's window still holds
        handler = next(h for p, h in ctx.routes if p == "**/*")
        await handler(route := FakeRoute(), FakeRequest("https://site.example/api/post", "POST",
                                                        frame=page.main_frame, body=b'{"text":"hello"}'))
        assert route.aborted and outer.blocked and outer.failure() is None
    assert not any(p == "**/*" for p, _ in ctx.routes)
