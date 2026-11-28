"""Second adversarial review of round 4 (rescue/round4 at 6bdfe15), A1: never twice. Each test is a finding (S...)
written as the harm it shows, marked xfail(strict=True) so the suite stays green and a fix flips it. Offline, on
rescue_support's composer (`posts` holds what each press that posts sent)."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.fakes import El
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}
TEXTBOX = {"role": "textbox", "name": "Text", "within": {"role": "dialog", "name": "Create post"}}


async def fix(h, run_id, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


def enter_posts(h):
    """The composer's text field submits on Enter, as most single-line fields in a form do: the press posts
    what the field holds and shows "Draft saved" (so the wait the flow has before its commit passes)."""
    def hook(op, target, d):
        if op == "press" and getattr(target, "key", None) == "text" and d.log and d.log[-1] == ("press", "Enter"):
            h.site.state["posts"].append(d.values.get("text", ""))
            h.site.state["saved"] = True
            d._render()

    h.driver.after_hooks.append(hook)


def composer_with_status(h):
    compose = h.site.routes[f"{SITE}/compose"]

    def page(s, d):
        doc = compose(s, d)
        if s.state.get("saved"):
            doc.children[0].add(El("status", "Draft saved"))
        return doc

    h.site.route(f"{SITE}/compose", page)


@pytest.mark.xfail(strict=True, reason="S1: an inserted Enter on the flow's own text field (a step before the "
                                       "failed one) passes every element check and submits the form, then the "
                                       "commit posts again")
async def test_s1_an_added_enter_on_the_flows_own_field_never_posts_before_the_commit(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    composer_with_status(h)
    enter_posts(h)
    flow = post_flow()
    # the wait before the commit that breaks (the site no longer shows "Draft saved" on its own)
    flow["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    fv = owner_flow(h, flow)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    out = await fix(h, run.id, kind="insert", steps=[{"type": "press", "key": "Enter", "locator": TEXTBOX}])
    assert "refused" not in out, out  # every element check let it through
    # the harm: the Enter posted, then the flow's own commit posted the same text again
    assert h.site.state["posts"] in ([], ["hello"]), h.site.state["posts"]


def css_commit_site(h):
    """The composer's Post button carries an id, and the flow finds its commit by that CSS alone."""
    def compose(s, d):
        def post(s, el, d):  # posts and stays on the composer, saying so
            s.state["posts"].append(d.values.get("text", ""))
            s.state["saved"] = True

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"),
                                                  El("button", "Post", css=("#post-btn",), on_click=post))
        if s.state.get("saved"):
            dialog.add(El("status", "Draft saved"))
        return El("document", "Compose").add(dialog)

    h.site.route(f"{SITE}/compose", compose)


@pytest.mark.xfail(strict=True, reason="S2: flow_element reads the flow's locators on the outline only, so a "
                                       "commit found by CSS is never 'the flow's own element' and an insert may "
                                       "press it early; the commit then presses it again")
async def test_s2_an_insert_never_presses_a_commit_the_flow_finds_by_css(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    css_commit_site(h)
    flow = post_flow()
    flow["steps"][2] = {"type": "click", "locator": {"css": "#post-btn"}, "writes": True}
    flow["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                             "state": "visible", "timeout_ms": 1000})
    fv = owner_flow(h, flow)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert "flow_element" in brief["checks"]["insert"]  # the brief promises the check
    post = {"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": post}])
    # the harm today: the insert posted, the wait passed, and the commit posted the same text again
    assert len(h.site.state["posts"]) <= 1, (out.get("refused"), h.site.state["posts"])


def sheet_site(h):
    """The composer opens a "Before you post" sheet; its OK posts what the composer holds (the flow's own
    interruption presses it), then the page says Ready. The commit button now reads Publish."""
    def compose(s, d):
        def ok(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            s.state["sheet"] = False

        def publish(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))

        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"),
                                                  El("button", "Publish", on_click=publish))
        doc = El("document", "Compose").add(dialog)
        if s.state.get("sheet", True):
            doc.add(El("dialog", "Before you post").add(El("button", "OK", on_click=ok)))
        else:
            doc.add(El("status", "Ready"))
        return doc

    h.site.route(f"{SITE}/compose", compose)


def agent_sheet_flow():
    """An agent's flow that declares no commit (no writes: true): every click may publish."""
    return {
        "id": "biz-a.site.sheet", "lane": "biz-a/site", "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "interruptions": [{"name": "before you post", "when": {"role": "dialog", "name": "Before you post"},
                           "steps": [{"type": "click", "locator": {"role": "button", "name": "OK",
                                                                   "within": {"role": "dialog",
                                                                              "name": "Before you post"}}}]}],
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text"},
            {"type": "wait_for", "locator": {"role": "status", "name": "Ready"}, "state": "visible",
             "timeout_ms": 1000},
            {"type": "click", "locator": {"role": "button", "name": "Post", "within": {"role": "dialog",
                                                                                     "name": "Create post"}}},
        ],
    }


@pytest.mark.xfail(strict=True, reason="S3: on a flow that declares no commit, a click an interruption made is "
                                       "counted in memory only (acted_submits) and not rebuilt from the journal, so "
                                       "after the run pauses and resumes a rescue is offered and posts again")
async def test_s3_a_click_an_interruption_made_still_blocks_a_rescue_after_the_run_resumed(tmp_path):
    from openajar.core.errors import HumanInControl

    h = harness(tmp_path, approvals=new_approvals())
    sheet_site(h)
    fv = h.save(agent_sheet_flow())  # an agent's flow
    held = {"n": 0}

    def person_takes_the_lane(op, target, d):  # once, right before the click step looks for its button
        if op == "find" and getattr(target, "name", None) == "Post" and not held["n"]:
            held["n"] += 1
            raise HumanInControl("a person has the browser")

    h.driver.hooks.append(person_takes_the_lane)
    run = await h.run(fv.id, TEXT)
    assert h.site.state["posts"] == ["hello"]  # the interruption's OK posted
    for _ in range(3):  # the person gives the lane back; the run goes on
        h.clock.advance(120)
        await h.runner.run_until_idle()
    run = h.runner.get(run.id)
    if run.status == RunStatus.WAITING_RESCUE:  # what a rescuer does with the brief: the renamed button
        ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
        await fix(h, run.id, kind="relocate", ref=ref)
    assert h.site.state["posts"] == ["hello"], (run.status, h.site.state["posts"])


async def test_s3_control_with_no_pause_the_same_click_blocks_the_rescue(tmp_path):
    """The control for S3: the same run with no pause is not rescued, as A1 says."""
    h = harness(tmp_path, approvals=new_approvals())
    sheet_site(h)
    fv = h.save(agent_sheet_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status != RunStatus.WAITING_RESCUE and h.site.state["posts"] == ["hello"], run.status
