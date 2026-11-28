"""Third adversarial review of rescue (rescue/round5 at d6dcc55), A4 and A5: only the proof decides, and automatic
reuse, accept, withdraw and rollback. Each test is a finding (T...) as the harm it shows, xfail(strict=True) so a fix
flips it. Offline, on rescue_support."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow
from test_rescue_review3_never_twice import DIALOG, form_site, waiting_flow
from test_rescue_withdraw_and_pay import settle

from openajar.core.config import NodeConfig
from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeNotifier
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


async def fix(h, run_id, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


def node(tmp_path):
    return harness(tmp_path, approvals=new_approvals(),
                   services={"config": NodeConfig(home=tmp_path / "home"), "notifier": FakeNotifier()})


@pytest.mark.xfail(strict=True, reason="T6: a click a fix inserted that changes what posts (Share publicly) proves "
                                       "itself, since the flow's readback counts posts, is saved as the flow's version "
                                       "on its own, and every later run posts to everyone with nobody asked")
async def test_t6_an_insert_that_changes_the_audience_is_never_saved_and_run_on_every_run(tmp_path):
    h = node(tmp_path)
    form_site(h, extra="checkbox")
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    await fix(h, run.id, kind="insert", steps=[
        {"type": "click", "locator": {"role": "checkbox", "name": "Share publicly", "within": DIALOG}}])
    await settle()
    head = h.flows.get(fv.id)
    for _ in range(2):  # the next runs, of the flow as every caller runs it: a fresh composer each time
        h.site.state.update(public=False, saved=False, posts=[])
        later = await h.run(fv.id, TEXT)
        await settle()
    assert h.site.state["visibility"].count("public") <= 1, (head.version != fv.version, later.status,
                                                            h.site.state["visibility"])


def two_breaks_site(h):
    """The composer shows its commit only after a Next; the commit is named `commit` (Post, then Publish). With
    `next_deletes` the Next now deletes the account, as its data-action says (round 5's own attack)."""
    h.site.state.update(deleted=0, next=False, commit="Post")

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        def go_on(s, el, d):
            if s.state.get("next_deletes"):
                s.state["deleted"] += 1
            s.state["next"] = True

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"))
        if s.state["next"]:
            dialog.add(El("button", s.state["commit"], on_click=post))
        else:
            attrs = {"data-action": "delete-account"} if s.state.get("next_deletes") else {}
            dialog.add(El("button", "Next", attrs=attrs, on_click=go_on))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)


@pytest.mark.xfail(strict=True, reason="T5: the head remembers only the newest accepted repair's origin, so once a "
                                       "second repair is accepted on top of a first, the first one's inserted click "
                                       "is the flow's own: no check before it presses, and it deletes the account")
async def test_t5_a_second_accepted_repair_never_hides_the_first_ones_insert_from_the_check_before_it_presses(
        tmp_path):
    h = node(tmp_path)
    two_breaks_site(h)
    fv = h.save(post_flow())  # an agent's flow: the node accepts its proven repairs on its own
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Next", "within": DIALOG}}])
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    first = h.flows.get(fv.id)
    assert first.version != fv.version and first.definition.steps[2].before, "the insert is the flow's version"
    h.site.state.update(next=False, posts=[], commit="Publish")  # the second break: Post renamed Publish
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.flow_version == first.version, (run.status, run.error)
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    second = h.flows.get(fv.id)
    assert second.version not in (fv.version, first.version), "the relocate is the flow's version too"
    h.site.state.update(next=False, posts=[], next_deletes=True)  # the Next now deletes the account
    later = await h.run(fv.id, TEXT)
    assert later.flow_version == second.version and not later.patch
    # the harm: round 5's check right before an inserted click presses (fix_check_failed, destructive) did not run
    assert h.site.state["deleted"] == 0, (later.status, later.error)


def feed_with_repost():
    """rescue_site's /feed with Load more renamed Show more, and a Repost beside it in main that shares the newest
    story to the owner's followers (it posts) and shows the repost in the feed as one more article."""
    from rescue_support import rescue_site

    site = rescue_site()
    feed = site.routes[f"{SITE}/feed"]

    def page(s, d):
        doc = feed(s, d)

        def repost(s, el, d):
            s.state["posts"].append("a repost")
            s.state["loaded"] += 1

        doc.children[0].add(El("button", "Repost", on_click=repost))
        return doc

    site.route(f"{SITE}/feed", page)
    site.state["button"] = "Show more"
    return site


@pytest.mark.parametrize("who", ["agent", "pilot"])
@pytest.mark.xfail(strict=True, reason="T7: a relocate of a step the owner marked publishes: false onto a button that "
                                       "posts passes every relocate check (no raise check for a relocate), proves "
                                       "itself, and is reused on every run of a flow that publishes nothing")
async def test_t7_a_read_flows_click_is_never_relocated_onto_a_button_that_posts(tmp_path, who):
    from rescue_support import read_flow

    from openajar.pilot.repair import Fix, fix_call, fix_problem, shown_brief

    h = harness(tmp_path, site=feed_with_repost(), approvals=new_approvals(),
                services={"config": NodeConfig(home=tmp_path / "home"), "notifier": FakeNotifier()})
    fv = owner_flow(h, read_flow())  # effect draft, its Load more publishes: false
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    index = next(i for i, c in enumerate(brief["candidates"]) if "Repost" in c["text"])
    args = {"candidate": index}
    if who == "pilot":  # the pilot's rules let any candidate's index through
        reply = Fix("relocate", {"candidate": index})
        assert fix_problem(reply, shown_brief(brief)) is None
        args = fix_call(reply, shown_brief(brief))
    out = await fix(h, run.id, kind="relocate", **args)
    await settle()
    for _ in range(2):  # the next runs of the owner's flow, nobody asked
        h.site.state["loaded"] = 0
        await h.run(fv.id, {"topic": "a"})
        await settle()
    assert h.site.state["posts"] == [], (out.get("refused"), h.runner.get(run.id).status, h.site.state["posts"])


def photo_composer(h):
    """/compose: a file input "Photo", the text and Post. A photo takes 3 seconds to upload; the site said
    "Upload complete" when it was done and now says "Uploaded". Post sends the photo only once it is uploaded."""
    h.site.state.update(sent=[])
    began: dict[str, float] = {}

    def done() -> bool:
        return "photo" in began and h.clock.monotonic() - began["photo"] >= 3

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            s.state["sent"].append("with the photo" if done() else "without the photo")
            return f"{SITE}/posts"

        dialog = El("dialog", "Create post").add(
            El("button", "Photo", key="photo", attrs={"type": "file"}), El("textbox", "Text", key="text"))
        if done():
            dialog.add(El("status", "Uploaded"))
        dialog.add(El("button", "Post", on_click=post))
        return El("document", "Compose").add(dialog)

    def upload(op, target, d):
        if op == "upload":
            began["photo"] = h.clock.monotonic()

    h.site.route(f"{SITE}/compose", compose)
    h.driver.after_hooks.append(upload)


@pytest.mark.xfail(strict=True, reason="T11: a remove of the wait the flow had for its upload to finish proves itself "
                                       "on the rescued run (the stop took long enough for the upload to finish), is saved as "
                                       "the flow's version, and every later run posts before the upload is done")
async def test_t11_a_removed_wait_for_an_upload_never_makes_later_runs_post_without_the_photo(tmp_path):
    h = node(tmp_path)
    photo_composer(h)
    flow = post_flow()
    flow["params"]["properties"]["photo"] = {"type": "string"}
    flow["steps"][1:1] = [
        {"type": "upload", "locator": {"role": "button", "name": "Photo", "within": DIALOG}, "param": "photo"},
        {"type": "wait_for", "locator": {"role": "status", "name": "Upload complete", "within": DIALOG},
         "state": "visible", "timeout_ms": 5000}]
    fv = h.save(flow)
    params = {"text": "harbour at dawn", "photo": "dawn.jpg"}  # the fake keeps the ref as given: a file input reads its name
    run = await h.run(fv.id, params)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    h.clock.advance(20)  # the stop itself: the rescuer reads the brief and answers, and the upload finishes
    await fix(h, run.id, kind="remove")
    first = h.runner.get(run.id)
    assert first.status == RunStatus.SUCCEEDED_VERIFIED and h.site.state["sent"] == ["with the photo"], (
        first.status, first.error, h.site.state["sent"])
    await settle()
    h.site.state["posts"] = []
    later = await h.run(fv.id, params)  # the flow as the node saved it: no wait, nobody asked
    assert h.site.state["sent"][-1] == "with the photo", (later.flow_version != fv.version, later.status,
                                                          h.site.state["sent"])


@pytest.mark.xfail(strict=True, reason="T13: one run whose readback failed for a cause that has nothing to do with the "
                                       "repair (the posts page was down) withdraws the accepted repair, and the next "
                                       "stop ranks its element, the right one, last: the pilot's candidate 0 is now "
                                       "the other button")
async def test_t13_a_readback_that_failed_because_the_site_was_down_never_ranks_the_right_element_last(tmp_path):
    from test_rescue_withdraw_and_pay import rescued_and_accepted

    h, _notifier, fv, _repair = await rescued_and_accepted(tmp_path)
    compose = h.site.routes[f"{SITE}/compose"]

    def with_schedule(s, d):  # a Schedule beside Publish in the composer: same role, same anchor, no word
        doc = compose(s, d)
        doc.children[0].children.insert(1, El("button", "Schedule"))
        return doc

    h.site.route(f"{SITE}/compose", with_schedule)
    posts = h.site.routes[f"{SITE}/posts"]
    h.site.route(f"{SITE}/posts", lambda s, d: El("document", "Service unavailable"))  # down for a moment
    h.site.state["posts"] = []
    down = await h.run(fv.id, TEXT)
    assert down.status == RunStatus.PARTIAL and h.site.state["posts"] == ["hello"], (down.status, down.error)
    await settle()
    h.site.route(f"{SITE}/posts", posts)  # back up
    h.site.state["posts"] = []
    later = await h.run(fv.id, TEXT)
    assert later.status == RunStatus.WAITING_RESCUE, (later.status, later.error)
    first = h.runner.describe(later)["rescue"]["candidates"][0]
    assert 'button "Publish"' in first["text"], h.runner.describe(later)["rescue"]["candidates"]


@pytest.mark.xfail(strict=True, reason="T14: a readback that loads another page (url) is never read before the relocated "
                                       "step acts (S6 skips it), so one that held already (the posts page shows an "
                                       "earlier post) proves a relocate onto Archive, which is saved and pressed on "
                                       "every run")
async def test_t14_a_readback_on_another_page_that_held_already_proves_nothing(tmp_path):
    from test_rescue_review2_reuse import archive_site, share_flow

    h = node(tmp_path)
    archive_site(h)
    h.site.state["posts"] = ["an earlier post"]  # the posts page shows one already
    flow = share_flow()
    flow["steps"][2].pop("readback")
    flow["steps"].append({"type": "readback", "url": f"{SITE}/posts",
                          "locator": {"role": "article", "within": {"role": "main"}}, "condition": {"kind": "exists"}})
    fv = h.save(flow)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    archive = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Archive" in c["text"])
    await fix(h, run.id, kind="relocate", ref=archive, keep_old=False)
    await settle()
    later = await h.run(fv.id, TEXT)  # the next run, nobody asked
    await settle()
    assert h.site.state.get("archived", 0) <= 1 and later.status != RunStatus.SUCCEEDED_VERIFIED, (
        h.runner.get(run.id).status, later.status, h.site.state.get("archived"))
