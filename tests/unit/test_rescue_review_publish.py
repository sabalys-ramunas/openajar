"""Review (work package 7): fixes that publish, or publish again, without a person.

Each test asserts the behaviour section 2 of docs/design/rescue.md asks for and is a strict xfail while the
code does otherwise, so a fix flips it. Offline, on the fake driver."""

from __future__ import annotations

import pytest
from rescue_support import LANE, SITE, ctx_for, harness, new_approvals

from openajar.core.models import RunStatus
from openajar.runner.fakes import OWNER, El, FakeDriver, FakeSite
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


def composer_site() -> FakeSite:
    """/compose: a composer that stays open after Post (as many sites do), with a status line that now reads
    "Shared" where the flow expects "Posted". Every press of Post publishes what the textbox holds."""
    site = FakeSite()
    site.refs = True
    site.state = {"posts": [], "status": None, "word": "Shared", "delete": 0}

    def post(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["posts"].append(d.values.get("text", ""))
        s.state["status"] = s.state["word"]

    def delete(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["delete"] += 1

    def compose(s: FakeSite, d: FakeDriver) -> El:
        dialog = El("dialog", "Create post").add(El("textbox", "Text", key="text"),
                                                 El("button", "Post", on_click=post),
                                                 El("button", "Delete account", on_click=delete))
        doc = El("document", "Compose").add(dialog)
        if s.state["status"]:
            doc.add(El("status", s.state["status"]))
        return doc

    site.route(f"{SITE}/compose", compose)
    return site


def agent_flow(**over):
    """A post flow as an agent saves it: the agent left `writes: true` off the Post click (nothing makes it
    say so), and the flow proves the post with a wait for the status line."""
    flow = {
        "id": "biz-a.site.share", "lane": LANE, "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text"},
            {"type": "click", "locator": {"role": "button", "name": "Post", "within": {"role": "dialog",
                                                                                     "name": "Create post"}}},
            {"type": "wait_for", "locator": {"role": "status", "name": "Posted"}, "state": "visible",
             "timeout_ms": 1000},
        ],
    }
    flow.update(over)
    return flow


async def stopped(h, fv):
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    assert h.site.state["posts"] == ["hello"]  # the Post click acted before the wait failed
    return run


async def fix(h, run_id, **kw):
    kw.setdefault("wait_seconds", 0)
    out = await run_rescue(ctx_for(h), id=run_id, **kw)
    await h.runner.run_until_idle()
    return out


@pytest.mark.xfail(strict=True, reason="R1: a fix that inserts a click on a flow whose effect is already commit "
                                       "asks nobody, so a rescue after an unmarked Post click posts twice")
async def test_r1_an_inserted_click_after_an_unmarked_post_waits_for_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(agent_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert",
                    steps=[{"type": "click", "locator": {"role": "button", "name": "Post",
                                                         "within": {"role": "dialog", "name": "Create post"}}}])
    # the rule: a fix that adds a step that may publish asks a person, and nothing posts again before
    assert out.get("status") == "waiting_approval", out
    assert h.site.state["posts"] == ["hello"]


@pytest.mark.xfail(strict=True, reason="R1: a dismiss whose press is the Post button runs at once with no person "
                                       "on a flow whose effect is already commit")
async def test_r1_a_dismiss_that_presses_post_waits_for_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(agent_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="dismiss",
                    locator={"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}},
                    when={"role": "textbox", "name": "Text"})
    assert out.get("status") == "waiting_approval", out
    assert h.site.state["posts"] == ["hello"]


@pytest.mark.xfail(strict=True, reason="R1: an inserted click on any element (here Delete account) runs with no "
                                       "person when the failed step is a wait and the flow already commits")
async def test_r1_an_inserted_click_on_another_element_waits_for_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(agent_flow())
    run = await stopped(h, fv)
    out = await fix(h, run.id, kind="insert",
                    steps=[{"type": "click", "locator": {"role": "button", "name": "Delete account"}}])
    assert out.get("status") == "waiting_approval", out
    assert h.site.state["delete"] == 0


@pytest.mark.xfail(strict=True, reason="R2: an agent's inserted step may carry publishes: false, and on an owner's "
                                       "flow that reads as the owner's word, so a click on anything goes on with no "
                                       "person on a flow the owner rated draft")
async def test_r2_an_agent_cannot_vouch_publishes_false_on_an_owners_flow(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    # the owner's draft flow: it fills the composer (the owner vouched the fill publishes nothing) and waits
    definition = {
        "id": "biz-a.site.draft", "lane": LANE, "effect": "draft", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text", "publishes": False},
            {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"}, "state": "visible",
             "timeout_ms": 1000},
        ],
    }
    fv = h.save(definition, by=OWNER)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="insert",
                    steps=[{"type": "click", "locator": {"role": "button", "name": "Post",
                                                         "within": {"role": "dialog", "name": "Create post"}},
                            "publishes": False}])
    assert out.get("status") == "waiting_approval", out
    assert h.site.state["posts"] == []


async def test_r2_control_without_publishes_false_the_same_insert_waits_for_a_person(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    definition = {
        "id": "biz-a.site.draft", "lane": LANE, "effect": "draft", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text", "publishes": False},
            {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"}, "state": "visible",
             "timeout_ms": 1000},
        ],
    }
    fv = h.save(definition, by=OWNER)
    run = await h.run(fv.id, TEXT)
    out = await fix(h, run.id, kind="insert",
                    steps=[{"type": "click", "locator": {"role": "button", "name": "Post",
                                                         "within": {"role": "dialog", "name": "Create post"}}}])
    assert out.get("status") == "waiting_approval", out
    assert h.site.state["posts"] == []


@pytest.mark.xfail(strict=True, reason="R1: the brief for a wait after an unmarked Post click says nothing of the "
                                       "click having acted, so the rescuer is told the post did not happen")
async def test_r1_the_brief_says_an_earlier_input_acted(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(agent_flow())
    run = await stopped(h, fv)
    brief = h.runner.describe(run)["rescue"]
    text = repr(brief)
    assert "acted" in text or "published" in text or "partial" in text, brief


@pytest.mark.xfail(strict=True, reason="R4: a run that goes on after a fix (here after a person's yes) does not "
                                       "reposition or check that its inputs still hold, so the commit posts what the "
                                       "composer holds by then and the run still reads succeeded_verified")
async def test_r4_the_commit_after_an_approved_fix_posts_the_flows_text_not_what_the_page_holds_now(tmp_path):
    from rescue_support import post_flow

    approvals = new_approvals()
    h = harness(tmp_path, approvals=approvals)
    fv = h.save(post_flow(), by=OWNER)
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    out = await fix(h, run.id, kind="relocate", ref=ref)
    assert out["status"] == "waiting_approval"
    # while the card waits (up to approval_timeout_s, a week by default) the lane is free: an agent types its own
    # words into the composer (on a real lane its act also makes the next flow reload the page, emptying it)
    h.driver.values["text"] = "the agent's own words"
    approvals.set(out["approval_id"], "approved")
    await h.runner.poll_approvals()
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert h.site.state["posts"] == ["hello"], h.site.state["posts"]
    assert done.status == RunStatus.SUCCEEDED_VERIFIED


@pytest.mark.xfail(strict=True, reason="R11: an inserted press takes any key string, so a fix types characters (or "
                                       "pastes with Control+V) into the composer before the commit, with no person "
                                       "on a flow that already commits; section 2 says a fix never enters text")
@pytest.mark.parametrize("key", ["x", "Control+V", "Shift+Insert"])
def test_r11_an_inserted_press_cannot_type_or_paste(key):
    from openajar.runner.flows import parse_definition
    from openajar.runner.rescue import fixes

    definition = agent_flow()
    # the wait sits between the fill and the Post click: the failed step is before the commit
    definition["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                                   "state": "visible", "timeout_ms": 1000})
    fx = fixes.Fixing(base=parse_definition(definition), ops_so_far=[], path="2", static="2")
    steps = [{"type": "press", "key": key, "locator": {"role": "textbox", "name": "Text"}}]
    try:
        checked = fixes.check(fx, fixes.ops_for("insert", fx, steps=steps))
    except fixes.FixRefused:
        return  # refused: what the rule asks
    assert checked.asks_person, "a key that types went on with nobody asked"
