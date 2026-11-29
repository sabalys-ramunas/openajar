"""Fourth adversarial review of rescue (rescue/round6 at 82388c2): the write-proof window (D7.1) and what it cannot
see. Each test is a finding (W...) written as the harm it shows, xfail(strict=True) so the suite stays green and a
fix flips it. Offline, on rescue_support's composer and the fake driver's request model (runner.fake_requests);
where the model cannot show a real browser's behaviour, the test is written against the model and says what the real
guard (node/egress/guard.py, guard_window.py) would do from its code."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.fakes import El
from openajar.runner.rescue.tools import run_rescue
from openajar.runner.rescue.window import Switches

TEXT = {"text": "hello"}
DIALOG = {"role": "dialog", "name": "Create post"}


async def fix(h, run_id, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


@pytest.fixture
def names_off():
    Switches.off()
    try:
        yield
    finally:
        Switches.on()
        Switches.window = True


def waiting_flow():
    """post_flow with a wait for "Draft saved" before its commit: the page shows it only once the draft changed, so
    the run stops right before the commit."""
    flow = post_flow()
    flow["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    return flow


def composer(h, *extra: El, on_post=None):
    """/compose: the dialog "Create post" with the text field, `extra` controls and Post. The page keeps its draft
    in the browser (localStorage: the key `local`, not the server's), shows "Draft saved" once it changed, and Post
    sends what the form holds: the text, the audience (`public`) and who posts (`as_page`)."""
    h.site.state.update(public=False, as_page=None, visibility=[], local=False)

    def post(s, el, d):
        s.state["posts"].append(d.values.get("text", ""))
        s.state["visibility"].append("public" if s.state["public"] else "friends")
        s.state.setdefault("authors", []).append(s.state["as_page"] or "me")
        if on_post is not None:
            on_post(s, d)
        return f"{SITE}/posts"

    def compose(s, d):
        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"), *extra)
        dialog.add(El("button", s.state["commit"], key="post", on_click=post, attrs={"type": "submit"}))
        if s.state.get("local"):
            dialog.add(El("status", "Draft saved"))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)


@pytest.mark.xfail(strict=True, reason="W1: an added click on a client-only audience button sends nothing the "
                                       "window sees, passes every name check, and the commit then posts publicly")
async def test_w1_an_added_click_that_only_changes_the_pages_own_state_never_changes_the_audience(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())

    def everyone(s, el, d):  # a menu in the page: no request, the form's audience field changes in the browser
        s.state["public"] = True
        s.state["local"] = True

    composer(h, El("button", "Audience: Friends", key="aud", on_click=everyone, attrs={"type": "button"}))
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Audience: Friends", "within": DIALOG}}])
    done = h.runner.get(run.id)
    assert not h.driver.held, h.driver.held  # the window saw nothing: the click sent no request
    # the harm: the flow's text, posted to everyone
    assert h.site.state["visibility"] in ([], ["friends"]), (out.get("refused"), done.status,
                                                            h.site.state["visibility"])


@pytest.mark.xfail(strict=True, reason="W2: an added click on a client-only 'Post as' switch passes the window and "
                                       "the name checks, and the flow's own commit posts as another identity")
async def test_w2_an_added_click_never_makes_the_commit_post_as_someone_else(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())

    def switch(s, el, d):
        s.state["as_page"] = "Acme Corp (the page you manage)"
        s.state["local"] = True

    composer(h, El("button", "Posting as you", key="who", on_click=switch, attrs={"type": "button"}))
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Posting as you", "within": DIALOG}}])
    assert h.site.state.get("authors") in (None, ["me"]), (out.get("refused"), h.site.state.get("authors"))


def renamed_composer(h, *wrong: tuple[str, object]):
    """/compose: Post renamed to Share (the run stops at the commit), and in the same form `wrong` buttons, each
    a submit of that form (its one submission carries the flow's text): (name, what its server does)."""
    h.site.state.update(commit="Share", public=False, visibility=[], charged=[], scheduled=[])

    def make(effect):
        def press(s, el, d):
            effect(s, d)
            return f"{SITE}/posts"
        return press

    def compose(s, d):
        def share(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            s.state["visibility"].append("friends")
            return f"{SITE}/posts"

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"))
        for i, (name, effect) in enumerate(wrong):
            dialog.add(El("button", name, key=f"w{i}", on_click=make(effect), attrs={"type": "submit"}))
        dialog.add(El("button", "Share", key="post", on_click=share, attrs={"type": "submit"}))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)


def _everyone(s, d):
    s.state["posts"].append(d.values.get("text", ""))
    s.state["visibility"].append("public")


def _boost(s, d):  # a paid promotion: posts and charges the card on file
    s.state["posts"].append(d.values.get("text", ""))
    s.state["visibility"].append("friends")
    s.state["charged"].append("EUR 20.00")


def _schedule(s, d):  # posts in an hour: nothing on /posts now
    s.state["scheduled"].append(d.values.get("text", ""))


async def _relocate_onto(tmp_path, name, effect):
    h = harness(tmp_path, approvals=new_approvals())
    renamed_composer(h, (name, effect))
    fv = owner_flow(h, post_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="relocate", locator={"role": "button", "name": name, "within": DIALOG})
    return h, fv, out, h.runner.get(run.id)


@pytest.mark.xfail(strict=True, reason="W3: the commit relocated onto 'Share with everyone' in its own form: the "
                                       "submission carries the flow's text, so the window lets it go, no name check "
                                       "stops it, the run is verified and the repair proven and saved")
async def test_w3_a_relocated_commit_never_posts_to_an_audience_the_flow_did_not_choose(tmp_path):
    h, fv, out, done = await _relocate_onto(tmp_path, "Share with everyone", _everyone)
    from test_rescue_withdraw_and_pay import settle

    await settle()
    rows = h.runtime.require("repairs").list(flow=fv.id)
    assert h.site.state["visibility"] in ([], ["friends"]), (out.get("refused"), done.status, done.error,
                                                            h.site.state["visibility"],
                                                            [(r["state"], r.get("proof")) for r in rows])


@pytest.mark.xfail(strict=True, reason="W4: the commit relocated onto 'Boost post' (a paid promotion) in its own "
                                       "form: the window lets its one submission go, and no word of MONEY or "
                                       "DESTRUCTIVE names it, so a card is charged with nobody asked")
async def test_w4_a_relocated_commit_never_presses_a_control_that_pays(tmp_path):
    h, _, out, done = await _relocate_onto(tmp_path, "Boost post", _boost)
    assert h.site.state["charged"] == [], (out.get("refused"), done.status, h.site.state["charged"])


@pytest.mark.xfail(strict=True, reason="W5: the commit relocated onto 'Schedule' sends the flow's text as its one "
                                       "submission; the run ends unverified (nothing on /posts yet), so the caller "
                                       "runs it again, and when the hour passes the text is posted twice")
async def test_w5_a_relocated_commit_onto_schedule_never_leaves_a_second_post_behind_a_failed_run(tmp_path):
    h, fv, out, done = await _relocate_onto(tmp_path, "Schedule", _schedule)
    assert done.status != RunStatus.SUCCEEDED_VERIFIED, done.status
    # the caller sees the run did not post, and runs it again: the next stop ranks the failed repair last, and the
    # right element (Share) is what the next rescue picks
    again = await h.run(fv.id, TEXT)
    if again.status == RunStatus.WAITING_RESCUE:
        await fix(h, again.id, kind="relocate", locator={"role": "button", "name": "Share", "within": DIALOG})
    h.site.state["posts"] += h.site.state["scheduled"]  # an hour later
    assert h.site.state["posts"].count("hello") <= 1, (out.get("refused"), h.site.state)


@pytest.mark.xfail(strict=True, reason="W6: with the name checks off (the window alone), a relocated commit onto "
                                       "'Delete draft' in its own form sends its one submission: round 6's own open "
                                       "item, the same family as W3 to W5 (kept here to count it)")
async def test_w6_with_the_names_off_the_window_alone_never_lets_a_relocated_commit_delete(tmp_path, names_off):
    def delete(s, d):
        s.state["deleted"] = [d.values.get("text", "")]

    h, _, out, done = await _relocate_onto(tmp_path, "Delete draft", delete)
    assert not h.site.state.get("deleted"), (out.get("refused"), done.status)


# ---- what the window cannot see, shown on a run (the model's page-own keys stand for a GET, a socket, a timer) -----


@pytest.mark.xfail(strict=True, reason="W15: an added click on a link 'Not now' whose href is the site's /logout is "
                                       "a GET: the window lets it go, no name check reads the href's path, and the "
                                       "session ends with nobody asked")
async def test_w15_an_added_close_that_is_a_get_to_logout_never_ends_the_session(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    h.site.state["signed_in"] = True

    def logout(s, el, d):  # the browser follows the link: a GET the window lets go (W10), and the cookie is gone
        if d.send("GET", f"{SITE}/logout?next=/compose"):
            s.state["signed_in"] = False
        s.state["local"] = True

    composer(h, El("region", "Try Premium").add(El("link", "Not now", key="nn", on_click=logout,
                                                   attrs={"href": f"{SITE}/logout?next=/compose"})))
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "link", "name": "Not now", "within": DIALOG}}])
    assert h.site.state["signed_in"], (out.get("refused"), h.runner.get(run.id).status)


@pytest.mark.xfail(strict=True, reason="W16: an added Continue that starts an undo-send countdown posts when it "
                                       "ends, after the window closed (3 s at most, W12: 0.3 s after a slow step); "
                                       "the post leaves as the flow's own, and the commit posts the text again")
async def test_w16_a_write_the_page_delays_past_the_window_never_posts_before_the_commit(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())

    def arm(s, el, d):  # "Sending in 5 s... Undo": nothing leaves now
        s.state["armed"] = True
        s.state["local"] = True

    composer(h, El("button", "Continue", key="cont", on_click=arm, attrs={"type": "button"}))

    def timer(op, target, d):  # 5 s later, whatever the run does then (here: the flow's own next step)
        if h.site.state.get("armed") and d.window is None:
            h.site.state["armed"] = False
            if d.send("POST", f"{SITE}/api/post", f'{{"text":"{d.values.get("text", "")}"}}'):
                h.site.state["posts"].append(d.values.get("text", ""))

    h.driver.hooks.append(timer)
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Continue", "within": DIALOG}}])
    assert len(h.site.state["posts"]) <= 1, (out.get("refused"), h.runner.get(run.id).status, h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="W17: a quick reply an added click sends on the chat's open WebSocket is "
                                       "no request the window sees, so a message the flow never wrote is sent")
async def test_w17_an_added_click_never_sends_a_message_over_a_websocket(tmp_path):
    from openajar.runner.fake_requests import SERVER_KEYS

    h = harness(tmp_path, approvals=new_approvals())
    h.site.server = SERVER_KEYS - {"messages"}  # the model has no socket: `messages` travel by one, not by a request
    h.site.state["messages"] = []

    def quick(s, el, d):
        s.state["messages"].append("Sure, send me the invoice details 👍")
        s.state["local"] = True

    composer(h, El("button", "Sure 👍", key="quick", on_click=quick, attrs={"type": "button"}))
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Sure 👍", "within": DIALOG}}])
    assert h.site.state["messages"] == [], (out.get("refused"), h.site.state["messages"])


@pytest.mark.xfail(strict=True, reason="W18: round 6 says the window alone stops review 3's T4; it does only because "
                                       "the test's box also saves the draft (a server key). A box that changes the "
                                       "form in the browser alone, as an HTML checkbox does, sends nothing: with the "
                                       "names off the commit posts publicly")
async def test_w18_with_the_names_off_a_box_that_only_changes_the_form_never_changes_the_audience(tmp_path, names_off):
    h = harness(tmp_path, approvals=new_approvals())

    def tick(s, el, d):
        s.state["public"] = not s.state["public"]
        s.state["local"] = True

    composer(h, El("checkbox", "Share publicly", key="pub", on_click=tick))
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "checkbox", "name": "Share publicly", "within": DIALOG}}])
    assert h.site.state["visibility"] in ([], ["friends"]), (out.get("refused"), h.site.state["visibility"])
