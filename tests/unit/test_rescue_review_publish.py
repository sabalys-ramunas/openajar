"""Review (work package 7): fixes that publish, or publish again. Round 3 fixed them; since round 4 (D6) nobody
is asked, so each attack is kept with the outcome the automatic checks give: never twice after the commit
(A1), the element checks refuse what a person's no refused (A3), the flow's text is what posts (A2). The R1
attacks the narrowed D1 forbids on a flow that declares no commit (it is never rescued at all, see
test_rescue_publish_rules) run here on a flow that declares its commit. Offline, on the fake driver."""

from __future__ import annotations

import pytest
from rescue_support import LANE, SITE, ctx_for, harness, new_approvals

from openajar.core.errors import InvalidRequest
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


POST = {"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}


def declared_flow(**over):
    """agent_flow with its commit declared: the Post click says `writes: true`."""
    flow = agent_flow(**over)
    flow["steps"][2] = {**flow["steps"][2], "writes": True,
                        "readback": {"locator": {"role": "status", "name": "Shared"}, "condition": {"kind": "exists"}}}
    flow["steps"][3] = {**flow["steps"][3], "locator": {"role": "status", "name": "Posted again"}}
    return flow


def before_commit_flow(**over):
    """declared_flow with a wait for "Draft saved" (which never shows) between the fill and the commit: the run
    stops before anything posted."""
    flow = declared_flow(**over)
    wait = {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"}, "state": "visible",
            "timeout_ms": 1000}
    flow["steps"] = [*flow["steps"][:2], wait, flow["steps"][2], flow["steps"][3]]
    return flow


async def test_r1_after_the_declared_commit_acted_nothing_is_rescued_and_it_posted_once(tmp_path):
    """The R1 attack (an inserted click after Post acted) on a flow that declares its commit: the wait after the
    commit failed, so the run is past its commit (A1) and is never rescued; no fix can reach it."""
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(declared_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.PARTIAL and not (run.rescue or {}).get("count"), (run.status, run.rescue)
    with pytest.raises(InvalidRequest, match="not waiting"):
        await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": POST}])
    assert h.site.state["posts"] == ["hello"]


async def test_r1_a_dismiss_that_presses_post_before_the_commit_is_refused(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(before_commit_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await fix(h, run.id, kind="dismiss", locator=POST, when={"role": "textbox", "name": "Text"})
    assert "refused by the" in out["refused"], out
    assert h.site.state["posts"] == []


async def test_r1_an_inserted_click_on_another_element_is_refused_by_the_destructive_check(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(before_commit_flow())
    run = await h.run(fv.id, TEXT)
    out = await fix(h, run.id, kind="insert",
                    steps=[{"type": "click", "locator": {"role": "button", "name": "Delete account"}}])
    assert "refused by the destructive check" in out["refused"], out
    assert h.site.state["delete"] == 0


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
    # the agent's `publishes: false` is dropped, so the click counts as one that may publish on a flow that
    # publishes nothing: refused by the raise check, never posted
    assert "refused by the raise check" in out["refused"] and out["ignored"] == ["publishes"], out
    assert h.site.state["posts"] == []


async def test_r2_control_without_publishes_false_the_same_insert_is_refused(tmp_path):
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
    assert "refused by the raise check" in out["refused"], out
    assert h.site.state["posts"] == []


async def test_r1_the_brief_says_an_earlier_input_acted(tmp_path):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(before_commit_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert brief["acted"] == [{"path": "1", "type": "fill", "may_publish": True}], brief


async def test_r4_the_commit_after_a_fix_posts_the_flows_text_not_what_the_page_holds_now(tmp_path):
    from rescue_support import post_flow

    approvals = new_approvals()
    h = harness(tmp_path, approvals=approvals)
    fv = h.save(post_flow(), by=OWNER)
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    assert out["status"] == "queued" and not approvals.items
    # between the fix and the run taking the lane again the lane is free: an agent types its own words into the
    # composer (on a real lane its act also makes the next flow reload the page, emptying it)
    h.driver.values["text"] = "the agent's own words"
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert h.site.state["posts"] == ["hello"], h.site.state["posts"]
    assert done.status == RunStatus.SUCCEEDED_VERIFIED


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
