"""Third adversarial review of rescue (rescue/round5 at d6dcc55), A1: never twice. Each test is a finding (T...) written
as the harm it shows, xfail(strict=True) so the suite stays green and a fix flips it. Offline, on rescue_support's
composer: `posts` holds what each press that posts sent.

The composer here behaves as an HTML form does: every button inside it that is not type=button submits it, and so
does an Enter in any of its fields that takes one (a number field too). After a post the composer stays, says
"Draft saved" and keeps its text, as many composers do (a "post and keep writing" composer, a form shown again)."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.fakes import El
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}
DIALOG = {"role": "dialog", "name": "Create post"}


async def fix(h, run_id, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


def form_site(h, *, extra: str = "continue"):
    """/compose: a dialog "Create post" with the text field, `extra` and Post. `extra` is "continue" (a Continue
    button: a submit like any button of the form), "number" (a spinbutton "Minutes", an <input type=number>: an
    Enter in it submits the form) or "checkbox" (a "Share publicly" box the flow never touches). Every submit posts
    what the form holds and stays, showing "Draft saved"."""
    h.site.state.update(public=False)

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            s.state.setdefault("visibility", []).append("public" if s.state["public"] else "friends")
            s.state["saved"] = True

        def tick(s, el, d):  # a change of a setting saves the draft
            s.state["public"] = not s.state["public"]
            s.state["saved"] = True

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"))
        if extra == "continue":
            dialog.add(El("button", "Continue", key="continue", on_click=post))
        elif extra == "number":
            dialog.add(El("spinbutton", "Minutes", key="minutes"))
        elif extra == "checkbox":
            dialog.add(El("checkbox", "Share publicly", key="public", on_click=tick,
                          attrs={"checked": "true"} if s.state["public"] else {}))
        dialog.add(El("button", "Post", key="post", on_click=post))
        if s.state.get("saved"):
            dialog.add(El("status", "Draft saved"))
        return El("document", "Compose").add(dialog)

    def enter(op, target, d):  # an Enter in a field of the form submits it (implicit submission)
        if op == "press" and getattr(target, "role", None) in ("textbox", "spinbutton") and \
                d.log and d.log[-1] == ("press", "Enter"):
            h.site.state["posts"].append(d.values.get("text", ""))
            h.site.state.setdefault("visibility", []).append("public" if h.site.state["public"] else "friends")
            h.site.state["saved"] = True
            d._render()

    h.site.route(f"{SITE}/compose", compose)
    h.driver.after_hooks.append(enter)


def waiting_flow(*, anchored: bool = True):
    """post_flow with a wait for "Draft saved" before its commit: the wait breaks (the site no longer shows it on its
    own), so the run stops right before the commit. `anchored`: the flow's steps name the composer as their anchor."""
    flow = post_flow()
    flow["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    if not anchored:
        flow["steps"][3]["locator"] = {"role": "button", "name": "Post"}
    return flow


@pytest.mark.xfail(strict=True, reason="T1: an inserted click on another submit of the composer (Continue) passes "
                                       "every check before the commit, posts, and the commit posts again")
async def test_t1_an_inserted_continue_that_submits_the_composer_never_posts_before_the_commit(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    form_site(h, extra="continue")
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Continue", "within": DIALOG}}])
    done = h.runner.get(run.id)
    # the harm: the Continue posted, "Draft saved" showed, the wait passed and the commit posted the same text again
    assert len(h.site.state["posts"]) <= 1, (out.get("refused"), done.status, h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="T2: on a commit flow whose steps do not anchor on the composer, the brief "
                                       "names the composer as what stands in the way and its Continue as the close; "
                                       "the pilot's only insert (the brief's close) posts, then the commit posts again")
async def test_t2_the_pilots_inserted_close_never_posts_before_the_commit(tmp_path):
    from openajar.pilot.repair import Fix, fix_call, fix_problem, shown_brief

    h = harness(tmp_path, approvals=new_approvals())
    form_site(h, extra="continue")
    fv = owner_flow(h, waiting_flow(anchored=False))
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert "Continue" in str((brief.get("blocking") or {}).get("close")), brief.get("blocking")
    reply = Fix("insert", {"steps": [{"type": "click", "close": True}]})  # the pilot's whole repertoire of clicks
    assert fix_problem(reply, shown_brief(brief)) is None
    out = await fix(h, run.id, kind="insert", **fix_call(reply, shown_brief(brief)))
    assert len(h.site.state["posts"]) <= 1, (out.get("refused"), h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="T3: an added Enter is refused only in a textbox, searchbox or combobox; an "
                                       "Enter in the composer's number field (spinbutton) submits the form too, then "
                                       "the commit posts again")
async def test_t3_an_added_enter_in_a_number_field_of_the_composer_never_posts_before_the_commit(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    form_site(h, extra="number")
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Enter", "locator": {
        "role": "spinbutton", "name": "Minutes", "within": DIALOG}}])
    assert len(h.site.state["posts"]) <= 1, (out.get("refused"), h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="T4: an inserted click may toggle a setting of the composer the flow never "
                                       "set (Share publicly); nothing reads it back, so the commit posts to everyone "
                                       "what the flow posts to friends")
async def test_t4_an_inserted_click_never_changes_what_the_commit_posts(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    form_site(h, extra="checkbox")
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[
        {"type": "click", "locator": {"role": "checkbox", "name": "Share publicly", "within": DIALOG}}])
    done = h.runner.get(run.id)
    # what the flow posts is the flow's: never to an audience it did not choose
    assert h.site.state.get("visibility") in (None, [], ["friends"]), (out.get("refused"), done.status,
                                                                    h.site.state.get("visibility"))



def like_then_comment_site(h):
    """/compose with a Like toggle above the composer (a second press takes the like back, as on every social site)
    and the composer's commit named `commit`."""
    h.site.state.update(likes=0)
    compose = h.site.routes[f"{SITE}/compose"]

    def page(s, d):
        doc = compose(s, d)

        def like(s, el, d):
            s.state["likes"] = 1 - s.state["likes"]

        doc.children.insert(0, El("button", "Like", key="like", attrs={"aria-pressed": str(bool(s.state["likes"]))},
                                  on_click=like))
        return doc

    h.site.route(f"{SITE}/compose", page)


@pytest.mark.parametrize("why", ["recorded", "reloaded"])
@pytest.mark.xfail(strict=True, reason="T10: after the rescuer acted on the lane (or the lane reloaded the page) the run "
                                       "replays from its navigate and presses again the flow's own earlier click that "
                                       "may publish (the replay refuses only for a step a fix added): the like is "
                                       "taken back, a request sent twice")
async def test_t10_the_replay_never_presses_again_a_step_of_the_flows_own_that_may_publish(tmp_path, why):
    h = harness(tmp_path, approvals=new_approvals())
    like_then_comment_site(h)
    flow = post_flow()
    flow["steps"].insert(1, {"type": "click", "locator": {"role": "button", "name": "Like"}})  # unmarked: may publish
    fv = owner_flow(h, flow)
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and h.site.state["likes"] == 1, (run.status, run.error)
    if why == "recorded":  # the rescuer looked with a hover (recorded as any browser_act)
        h.flows.recorder.observe("biz-a/site", {"action": "hover", "locator": {"role": "button", "name": "Like"}})
    else:  # the egress guard reloaded the page an agent acted on when the run took the lane again
        h.driver.reloaded = True
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert h.site.state["likes"] == 1, (h.runner.get(run.id).status, h.site.state["likes"], h.site.state["posts"])


def chat_site(h):
    """/compose as a chat box: a line break typed into it sends what it holds (Enter sends), and the box empties."""
    def enter_sends(op, target, d):
        if op == "fill" and getattr(target, "key", None) == "text" and "\n" in d.values.get("text", ""):
            first, _, rest = d.values["text"].partition("\n")
            h.site.state["posts"].append(first)
            d.values["text"] = rest

    h.driver.after_hooks.append(enter_sends)


@pytest.mark.xfail(strict=True, reason="T10: the replay after the lane reloaded runs again a fill whose line break sent "
                                       "the first line on a flow that declares its commit: the first line is sent twice")
async def test_t10_the_replay_never_enters_again_a_fill_whose_line_break_sent(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    chat_site(h)
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Send"
    run = await h.run(fv.id, {"text": "running late\nsee you at 9"})
    assert run.status == RunStatus.WAITING_RESCUE and h.site.state["posts"] == ["running late"], (
        run.status, run.error, h.site.state["posts"])
    h.driver.reloaded = True  # the rescuer looked at the lane; the egress guard reloads it when the run takes it
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Send" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert h.site.state["posts"].count("running late") == 1, (h.runner.get(run.id).status, h.site.state["posts"])


@pytest.mark.parametrize("name", ["Pοst", "Pоst", "Post now", "Post!"])
@pytest.mark.xfail(strict=True, reason="T12: the twin rule compares names exactly after NFKC and casefolding only, so a "
                                       "twin of Post the page planted under a look-alike name (a Greek or Cyrillic o, "
                                       "a mark after it) passes")
def test_t12_a_twin_of_the_commit_under_a_look_alike_name_is_refused(name):
    from openajar.core.locator import Locator
    from openajar.runner.rescue.element_checks import CheckFailed, Page, check_added_click

    outline = ('- dialog "Create post" [ref=e1]:\n  - textbox "Text" [ref=e2]\n  - button "Post" [ref=e3]\n'
               f'  - generic [ref=e4]: {name}\n')
    page = Page.of(outline, ahead_publishes=True, publish_names=frozenset({"post"}),
                   placed={'{"css":"div.twin"}': "e4"})
    with pytest.raises(CheckFailed, match="flow_element"):
        check_added_click(page, Locator(css="div.twin"))
