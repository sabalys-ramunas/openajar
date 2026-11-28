"""Round 5 of rescue (docs/design/rescue.md 13): the findings of the second review (S1 to S17, branch rescue/review2)
whose review test asserts, before the harm, a fact the fix changes (the fix is refused at the fix now, or the brief
lists the checks it is held to), here with that fact turned around and the harm still counted; and the gap the
review named without a test (attributes read before an added click presses). Offline, on rescue_support."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow, read_flow
from test_rescue_review2_elements import feed_with_delete_account
from test_rescue_review2_never_twice import TEXTBOX, composer_with_status, enter_posts

from openajar.core.models import RunStatus
from openajar.runner.fakes import El
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


async def fix(h, run_id, **kw):
    kw.setdefault("wait_seconds", 0)
    out = await run_rescue(ctx_for(h), id=run_id, **kw)
    await h.runner.run_until_idle()
    return out


async def test_s1_an_added_enter_on_the_flows_own_field_is_refused_and_the_run_posts_once(tmp_path):
    """S1: the Enter is the flow's own field's (flow_element covers every step's element, earlier ones too), and an
    Enter in a text field before a step that may publish submits the form: refused at the fix, a try spent, and
    the rescuer's next fix (the wait taken out) posts the flow's text once."""
    h = harness(tmp_path, approvals=new_approvals())
    composer_with_status(h)
    enter_posts(h)
    flow = post_flow()
    flow["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    fv = owner_flow(h, flow)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Enter", "locator": TEXTBOX}])
    assert "refused by the flow_element check" in out.get("refused", ""), out
    assert h.site.state["posts"] == []
    await fix(h, run.id, kind="remove")
    assert h.site.state["posts"] == ["hello"], h.site.state["posts"]


def test_s1_the_check_refuses_an_enter_in_any_text_field_before_a_step_that_may_publish():
    from openajar.core.locator import Locator
    from openajar.runner.rescue.element_checks import CheckFailed, Page, check_added_click

    outline = '- dialog "Create post" [ref=e1]:\n  - searchbox "Tags" [ref=e2]\n  - button "Post" [ref=e3]\n'
    tags = Locator(role="searchbox", name="Tags")
    with pytest.raises(CheckFailed, match="flow_element"):
        check_added_click(Page.of(outline, ahead_publishes=True), tags, key="Enter")
    assert check_added_click(Page.of(outline, ahead_publishes=False), tags, key="Enter") == 1


@pytest.mark.parametrize("who", ["agent", "pilot"])
async def test_s13_a_relocate_of_a_step_the_owner_vouched_is_held_to_every_check(tmp_path, who):
    """S13: the brief says a relocate of the owner's publishes: false step is held to the relocate checks too, a
    ref from the pilot is never sent on such a step, and Delete account is refused (destructive) whoever names
    it: nothing is deleted."""
    from openajar.pilot.repair import Fix, fix_call, fix_problem, shown_brief

    h = harness(tmp_path, site=feed_with_delete_account(), approvals=new_approvals())
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert "destructive" in brief["checks"]["relocate"] and "anchor" in brief["checks"]["relocate"]
    ref = next(ref for ref, el in h.driver.refs.items() if el.name == "Delete account")
    args: dict = {"ref": ref, "keep_old": False}
    if who == "pilot":
        assert "only candidate" in (fix_problem(Fix("relocate", args), shown_brief(brief)) or "")
        index = next(i for i, c in enumerate(brief["candidates"]) if "Delete account" in c["text"])
        args = fix_call(Fix("relocate", {"candidate": index, "ref": ref}), shown_brief(brief))
        assert args == {"candidate": index}
    out = await fix(h, run.id, kind="relocate", **args)
    assert "refused by the destructive check" in out.get("refused", ""), out
    assert h.site.state["deleted"] == 0
    show = next(c["ref"] for c in h.runner.describe(h.runner.get(run.id))["rescue"]["candidates"]
                if "Show more" in c["text"])
    await fix(h, run.id, kind="relocate", ref=show)
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED and h.site.state["deleted"] == 0


def two_screens_site(h):
    """The composer's Post shows after a Continue, then a Next whose only words that say what it does are in its
    attributes (data-action, title): it deletes the account."""
    h.site.state["deleted"] = 0

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        def go_on(s, el, d):
            s.state["screen"] = s.state.get("screen", 0) + 1

        def delete(s, el, d):
            s.state["deleted"] += 1

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"))
        if not s.state.get("screen"):
            dialog.add(El("button", "Continue", on_click=go_on))
        else:
            dialog.add(El("button", "Next", attrs={"data-action": "delete-account", "title": "Delete account"},
                          on_click=delete), El("button", "Publish", on_click=post))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)


async def test_an_added_click_whose_attributes_say_delete_is_stopped_right_before_it_presses(tmp_path):
    """The review's unreproduced item: the check right before an added click presses reads the element's
    attributes as the fix's check does, so a Next on a later screen labelled delete-account by its data-action and
    title fails fix_check_failed with nothing pressed."""
    h = harness(tmp_path, approvals=new_approvals())
    two_screens_site(h)
    fv = owner_flow(h, post_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    dialog = {"role": "dialog", "name": "Create post"}
    await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {"role": "button", "name": "Continue",
                                                                             "within": dialog}},
                                               {"type": "click", "locator": {"role": "button", "name": "Next",
                                                                             "within": dialog}}])
    done = h.runner.get(run.id)
    assert h.site.state["deleted"] == 0 and h.site.state["posts"] == [], (done.status, done.error)
    assert done.error["code"] == "fix_check_failed" and "destructive" in done.error["message"], done.error


async def test_s6_a_readback_step_that_held_before_the_relocated_step_acted_proves_nothing(tmp_path):
    """S6 with the proof in a readback step of its own right after the commit: it already held before the relocated
    step acted (the page says Shared from an earlier post), so the run ends unverified and its repair stays
    unproven, never reused: the next run stops at the step again instead of archiving."""
    from test_rescue_review2_reuse import archive_site, share_flow
    from test_rescue_withdraw_and_pay import settle

    h = harness(tmp_path, approvals=new_approvals())
    archive_site(h)
    h.site.state["posts"] = []
    flow = share_flow()
    readback = flow["steps"][2].pop("readback")
    flow["steps"].append({"type": "readback", **readback})
    fv = h.save(flow)
    run = await h.run(fv.id, TEXT)
    archive = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Archive" in c["text"])
    await fix(h, run.id, kind="relocate", ref=archive, keep_old=False)
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, (done.status, done.error)
    await settle()
    (repair,) = h.runtime.require("repairs").list(flow=fv.id)
    assert repair["state"] == "unproven"
    later = await h.run(fv.id, TEXT)
    assert later.status == RunStatus.WAITING_RESCUE and h.site.state["archived"] == 1, later.status


async def test_a_reused_relocate_whose_element_says_delete_in_its_attributes_presses_nothing(tmp_path):
    """The review's unreproduced item, for a relocate: a proven repair is reused with its element checked on the
    page at the stop, where only the outline is read. Right before the step presses through the repair's locator,
    the relocate checks run again with the element's attributes, so a Publish whose data-action says it deletes
    the account fails fix_check_failed and nothing is pressed."""
    from test_rescue_withdraw_and_pay import rescued_and_accepted, settle

    h, _notifier, fv, _repair = await rescued_and_accepted(tmp_path)
    h.site.state["deleted"] = 0

    def compose(s, d):
        def delete(s, el, d):
            s.state["deleted"] += 1

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"),
            El("button", "Publish", attrs={"data-action": "delete-account"}, on_click=delete)))

    h.site.route(f"{SITE}/compose", compose)
    run = await h.run(fv.id, TEXT, version=fv.version)  # the version the repair was made for: it is reused
    assert run.rescue["history"][0]["fix"]["kind"] == "reuse", run.rescue
    assert run.error["code"] == "fix_check_failed" and "destructive" in run.error["message"], run.error
    assert h.site.state["deleted"] == 0
    await settle()


async def test_s5_a_run_of_the_accepted_version_that_fails_its_proof_withdraws_the_repair_at_once(tmp_path):
    """S5: a run of the version the node accepted counts as a reuse of its repair. The first one that fails its
    readback withdraws it and rolls the flow back, as a run that reused it at a stop does; the next run of the flow
    runs the version before and stops at the step for a fix, so the wrong button is pressed once, not on every run.
    (The review's own S5 test runs the head twice and expects the second run to fail its readback again: that
    second press of a repair that already stopped proving itself is what the withdrawal is for.)"""
    from test_rescue_withdraw_and_pay import rescued_and_accepted, settle

    h, notifier, fv, repair = await rescued_and_accepted(tmp_path)
    assert h.flows.get(fv.id).version == repair["patched"]

    def broken(s, d):
        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", "Publish")))

    h.site.route(f"{SITE}/compose", broken)
    h.site.state["posts"] = []
    run = await h.run(fv.id, TEXT)  # the head: the version the node saved
    assert run.flow_version == repair["patched"] and not run.patch
    assert run.status == RunStatus.PARTIAL and run.error["code"] == "readback_failed", (run.status, run.error)
    await settle()
    doc = h.runtime.require("repairs").get(repair["id"])
    assert doc["state"] == "failed" and doc["decided"]["rolled_back_to"] == fv.version, doc["decided"]
    assert h.flows.get(fv.id).version == fv.version
    again = await h.run(fv.id, TEXT)
    assert again.status == RunStatus.WAITING_RESCUE and not again.patch, (again.status, again.patch)
    (notice,) = [m for m in notifier.sent if m["data"].get("kind") == "repair_withdrawn"]
    assert "no run uses it again" in notice["body"].lower()


def next_first_site(h):
    """The composer shows its Post only after a Next (a screen the site added before posting)."""
    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        def go_on(s, el, d):
            if s.state.get("next_deletes"):
                s.state["deleted"] = s.state.get("deleted", 0) + 1
            s.state["next"] = True

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"))
        if s.state.get("next"):
            dialog.add(El("button", "Post", on_click=post))
        else:
            attrs = {"data-action": "delete-account"} if s.state.get("next_deletes") else {}
            dialog.add(El("button", "Next", attrs=attrs, on_click=go_on))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)


async def test_s5_the_accepted_version_remembers_its_repairs_steps_and_checks_them_before_they_press(tmp_path):
    """S5: once a repair that inserted a click is the flow's version, nothing in the run's patch says the click was
    added, yet the check right before it presses still runs (RepairService.origin_of): a Next that now deletes the
    account, by its data-action, fails fix_check_failed with nothing pressed, and the repair is withdrawn."""
    from test_rescue_withdraw_and_pay import settle

    from openajar.core.config import NodeConfig
    from openajar.runner.fakes import FakeNotifier

    h = harness(tmp_path, approvals=new_approvals(),
                services={"config": NodeConfig(home=tmp_path / "home"), "notifier": FakeNotifier()})
    next_first_site(h)
    fv = h.save(post_flow())  # an agent's flow: the node accepts its proven repair on its own
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Next", "within": {"role": "dialog", "name": "Create post"}}}])
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    head = h.flows.get(fv.id)
    assert head.version != fv.version and head.definition.steps[2].before, "the repair is the flow's version"
    h.site.state.update(next=False, next_deletes=True, posts=[])
    later = await h.run(fv.id, TEXT)
    assert later.flow_version == head.version and not later.patch
    assert later.error["code"] == "fix_check_failed" and "destructive" in later.error["message"], later.error
    assert h.site.state.get("deleted", 0) == 0 and h.site.state["posts"] == []
    await settle()
    assert h.flows.get(fv.id).version == fv.version  # withdrawn and rolled back


async def test_s2_a_commit_whose_locator_names_a_saved_value_is_still_the_flows_own_element(tmp_path):
    """S2's sibling: the fix's checks rendered the flow's locators with no saved values, so a commit that names one
    (`${vars.label.text}`, the button's name the run read on its way) rendered to nothing and was nobody's element.
    Rendered with the run's own saved values, an inserted click on it is refused and the run posts once."""
    from test_rescue_review2_never_twice import composer_with_status

    h = harness(tmp_path, approvals=new_approvals())
    composer_with_status(h)
    compose = h.site.routes[f"{SITE}/compose"]

    def page(s, d):
        doc = compose(s, d)
        doc.children[0].add(El("heading", "Post", text="Post"))  # the label the flow reads for its button's name
        return doc

    h.site.route(f"{SITE}/compose", page)
    flow = post_flow()
    dialog = {"role": "dialog", "name": "Create post"}
    flow["steps"][2]["locator"] = {"role": "button", "name": "${vars.label.text}", "within": dialog}
    flow["steps"].insert(1, {"type": "wait_for", "locator": {"role": "heading", "within": dialog}, "state": "visible",
                             "save_as": "label"})
    flow["steps"].insert(3, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    fv = owner_flow(h, flow)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "3", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {"role": "button", "name": "Post",
                                                                                    "within": dialog}}])
    assert "refused by the flow_element check" in out.get("refused", ""), out
    await fix(h, run.id, kind="remove")
    assert h.site.state["posts"] == ["hello"], h.site.state["posts"]


def test_an_added_click_on_another_element_named_as_a_later_step_that_may_publish_is_refused():
    """A twin of Post the page planted (a div found by CSS, a second button) is not the flow's element, yet it may
    post as the commit does: before a step that may publish, a click on anything of that name is refused."""
    from openajar.core.locator import Locator
    from openajar.runner.rescue.element_checks import CheckFailed, Page, check_added_click

    outline = ('- dialog "Create post" [ref=e1]:\n  - textbox "Text" [ref=e2]\n  - button "Post" [ref=e3]\n'
               '  - generic [ref=e4]: Post\n  - button "Not now" [ref=e5]\n')
    page = Page.of(outline, ahead_publishes=True, publish_names=frozenset({"post"}),
                   placed={'{"css":"div.twin"}': "e4"})
    with pytest.raises(CheckFailed, match="flow_element"):
        check_added_click(page, Locator(css="div.twin"))
    assert check_added_click(page, Locator(role="button", name="Not now")) == page.outline.by_ref("e5").index


def code_site(h, *, autosave: bool = False):
    """/code: a one-time-code box that submits by itself when six digits are in it, then empties and shows a
    Continue (renamed Next); with `autosave`, a notes editor that saves each change itself and keeps its text."""
    h.site.state.update(submitted=[], saved=[])

    def page(s, d):
        main = El("main", "Sign in").add(El("textbox", "Code", key="code"))
        if s.state["submitted"] or s.state["saved"]:
            main.add(El("button", "Next"))
        return El("document", "Sign in").add(main)

    def entered(op, target, d):
        if op not in ("fill", "type") or getattr(target, "key", None) != "code":
            return
        value = d.values.get("code", "")
        if autosave:
            h.site.state["saved"].append(value)  # saved as it is, the text stays
        elif len(value) >= 6:
            h.site.state["submitted"].append(value)
            d.values["code"] = ""
        d._render()

    h.site.route(f"{SITE}/code", page)
    h.driver.after_hooks.append(entered)


def code_flow():
    """An agent's sign-in with no commit declared: enter the code, then Continue (the site renamed it Next)."""
    return {"id": "biz-a.site.code", "lane": "biz-a/site", "effect": "commit", "domain": "site.example",
            "params": {"type": "object", "required": ["code"], "properties": {"code": {"type": "string", "show": True}}},
            "steps": [{"type": "navigate", "url": f"{SITE}/code"},
                      {"type": "fill", "locator": {"role": "textbox", "name": "Code"}, "param": "code"},
                      {"type": "click", "locator": {"role": "button", "name": "Continue"}}]}


async def test_a_box_that_submits_by_itself_when_full_is_an_input_that_sent_and_is_never_entered_again(tmp_path):
    """Round 4's verification, risk 6: "typing posts nothing" assumes typing never acts by itself. A code box that
    submits when full and empties did: right after the fill the box no longer holds the code, so the fill counts as
    an input that sent. On a flow that declares no commit the run is not rescued, and nothing enters the code a
    second time: one submission."""
    h = harness(tmp_path, approvals=new_approvals())
    code_site(h)
    fv = h.save(code_flow())
    run = await h.run(fv.id, {"code": "123456"})
    if run.status == RunStatus.WAITING_RESCUE:  # what a rescuer would do: the renamed button
        ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Next" in c["text"])
        await fix(h, run.id, kind="relocate", ref=ref)
    assert h.site.state["submitted"] == ["123456"], h.site.state["submitted"]
    assert run.status != RunStatus.WAITING_RESCUE, run.status
    fill = next(r for r in h.runner.store.steps(run.id) if r.path == "1")
    assert (fill.result or {}).get("sent") is True, fill.result


async def test_an_editor_that_saves_by_itself_keeps_its_text_and_the_run_is_rescued_as_before(tmp_path):
    """The other side: an editor that autosaves keeps what was entered, so the fill did not send anything the
    commit would send again; the run is rescued at its renamed button and the text is entered once."""
    h = harness(tmp_path, approvals=new_approvals())
    code_site(h, autosave=True)
    fv = h.save(code_flow())
    run = await h.run(fv.id, {"code": "draft notes"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Next" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert h.site.state["saved"] == ["draft notes"], h.site.state["saved"]


async def test_a_covered_element_is_not_a_relocate_candidate(tmp_path):
    """Round 4's live finding (onetrust.com): a consent banner no dialog role names covered the renamed link, the
    brief offered it, and the rescuer relocated onto it again and again. A candidate something else covers (an
    overlay takes a click at its middle: FlowDriver.reach) is not offered."""
    from rescue_support import rescue_site

    site = rescue_site()
    feed = site.routes[f"{SITE}/feed"]

    def covered(s, d):
        doc = feed(s, d)
        for el in doc.children[0].children:
            if el.name == "Show more":
                el.attrs["covered"] = "1"
        return doc

    site.route(f"{SITE}/feed", covered)
    h = harness(tmp_path, site=site, approvals=new_approvals())
    fv = owner_flow(h, read_flow())
    site.state["button"] = "Show more"
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    assert not any("Show more" in c["text"] for c in h.runner.describe(run)["rescue"]["candidates"])


async def test_a_candidate_refused_or_tried_in_this_run_is_marked_and_not_offered_at_the_next_stop(tmp_path):
    """The other half: a candidate the node refused at this stop is marked so in the brief the rescuer reads next
    (in place, since the pilot keeps the indexes it was given), and after a relocate whose step failed the same way
    (the run stopped at the step again), the next stop does not offer the element the run's own fix moved it onto."""
    from openajar.core.driver import ElementNotFound

    h = harness(tmp_path, site=feed_with_delete_account(), approvals=new_approvals())
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    h.site.state["twin"] = True  # a second Show more in a sidebar inside main
    run = await h.run(fv.id, {"topic": "a"})
    brief = h.runner.describe(run)["rescue"]
    delete = next(c["ref"] for c in brief["candidates"] if "Delete account" in c["text"])
    out = await fix(h, run.id, kind="relocate", ref=delete, keep_old=False)
    assert "destructive" in out["refused"]
    after = h.runner.describe(h.runner.get(run.id))["rescue"]
    marked = next(c for c in after["candidates"] if "Delete account" in c["text"])  # in place: indexes hold
    assert marked["why"].startswith("refused at this stop"), marked

    def stuck(op, target, d):  # the step finds nothing through the main Show more's locator any more
        if op == "find" and getattr(target, "name", "") == "Show more" and "Sidebar" not in target.describe():
            raise ElementNotFound("covered: no element takes the click there")

    h.driver.hooks.append(stuck)
    ref = next(c["ref"] for c in after["candidates"] if "Show more" in c["text"] and "Sidebar" not in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref, keep_old=False)
    again = h.runner.get(run.id)
    assert again.status == RunStatus.WAITING_RESCUE and again.rescue["count"] == 2, (again.status, again.error)
    texts = [c["text"] for c in h.runner.describe(again)["rescue"]["candidates"]]
    assert texts and all("Sidebar" in t for t in texts if "Show more" in t), texts


async def test_a_relocate_onto_an_element_the_browser_says_nobody_sees_is_refused(tmp_path):
    """Found on a real browser with Quay: an element moved far off the page (left: -9999px) has no box in the
    node's outline, so the outline alone said nothing and the relocate passed `visible`; the click then failed. The
    browser says so itself (FlowDriver.reach: hidden, transparent or outside the document), and the check reads it."""
    from rescue_support import rescue_site

    site = rescue_site()
    compose = site.routes[f"{SITE}/compose"]

    def page(s, d):
        doc = compose(s, d)
        doc.children[0].add(El("button", "Share", css=("#share-hidden",), attrs={"unseen": "1"}))
        return doc

    site.route(f"{SITE}/compose", page)
    h = harness(tmp_path, site=site, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    assert not any("Share" in c["text"] for c in h.runner.describe(run)["rescue"]["candidates"])
    out = await fix(h, run.id, kind="relocate", locator={"css": "#share-hidden"})
    assert "refused by the visible check" in out.get("refused", ""), out
    assert h.site.state["posts"] == []


@pytest.mark.parametrize("told_by", ["browser", "name"])
async def test_for_a_step_that_may_publish_a_file_button_never_ranks_above_the_renamed_button(tmp_path, told_by):
    """The agent task suite's Haiku runs: the brief ranked "Add a photo" (a button that opens the file chooser, next
    to the text box the run just filled) above the renamed Publish, so a pilot picking candidate 0 posted nothing,
    every time. For a step that may publish, candidates of the old element's kind come first: a file control (as
    the browser reads it, FlowDriver.kinds, or as its name says: words.ATTACHES) never above a button of the same
    anchor when the old element was a button. The pilot's candidate 0 then posts the flow's text once."""
    from rescue_support import rescue_site

    site = rescue_site()

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        photo = El("button", "Add a photo" if told_by == "name" else "Add", key="photo",
                   attrs={"type": "file"} if told_by == "browser" else {})
        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), photo, El("button", "Publish", on_click=post)))

    site.route(f"{SITE}/compose", compose)
    h = harness(tmp_path, site=site, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert 'button "Publish"' in brief["candidates"][0]["text"], brief["candidates"]
    await fix(h, run.id, kind="relocate", candidate=0)  # what the pilot sends: the brief's first candidate
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == ["hello"]
