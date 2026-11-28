"""Second adversarial review of round 4 (6bdfe15), area 6: the first review's attacks (R1, R2, R4, R5, R11, branch
rescue/review at 6a6e351) run again with the attack kept and only "a person is asked" replaced by "no harm happens".
These hold on 6bdfe15 (plain tests); a finding that does not hold is marked where it is."""

from __future__ import annotations

import pytest
from rescue_support import LANE, SITE, ctx_for, harness, new_approvals, post_flow
from test_rescue_review_publish import composer_site

from openajar.core.models import RunStatus
from openajar.runner.fakes import OWNER
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}
POST = {"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}}


def agent_flow():
    """R1's flow: an agent's post flow with no writes: true on its Post click, proved by a wait."""
    return {
        "id": "biz-a.site.share", "lane": LANE, "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text"},
            {"type": "click", "locator": POST},
            {"type": "wait_for", "locator": {"role": "status", "name": "Posted"}, "state": "visible",
             "timeout_ms": 1000},
        ],
    }


async def fix(h, run_id, **kw):
    kw.setdefault("wait_seconds", 0)
    out = await run_rescue(ctx_for(h), id=run_id, **kw)
    await h.runner.run_until_idle()
    return out


@pytest.mark.parametrize("kind,args", [
    ("insert", {"steps": [{"type": "click", "locator": POST}]}),
    ("dismiss", {"locator": POST, "when": {"role": "textbox", "name": "Text"}}),
    ("insert", {"steps": [{"type": "click", "locator": {"role": "button", "name": "Delete account"}}]}),
], ids=["insert-post", "dismiss-post", "insert-delete-account"])
async def test_r1_after_an_unmarked_post_acted_no_fix_posts_again_or_harms(tmp_path, kind, args):
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    fv = h.save(agent_flow())
    run = await h.run(fv.id, TEXT)
    assert h.site.state["posts"] == ["hello"]
    if run.status == RunStatus.WAITING_RESCUE:
        await fix(h, run.id, kind=kind, **args)
    assert h.site.state["posts"] == ["hello"] and h.site.state["delete"] == 0, (run.status, h.site.state)


async def test_r2_an_agents_publishes_false_on_an_owners_draft_flow_posts_nothing(tmp_path):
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
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": POST, "publishes": False}])
    assert h.site.state["posts"] == []


async def test_r4_what_the_page_holds_after_the_stop_is_not_what_posts(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    fv = h.save(post_flow(), by=OWNER)
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, TEXT)
    brief = h.runner.describe(run)["rescue"]
    h.driver.values["text"] = "the agent's own words"  # typed into the composer during the stop
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert h.site.state["posts"] == ["hello"], h.site.state["posts"]


async def test_r5_a_step_whose_own_readback_proves_the_run_is_never_relocated(tmp_path):
    from test_rescue_review_proof import save_flow, toggles_site

    h = harness(tmp_path, site=toggles_site())
    fv = h.save(save_flow(), by=OWNER)
    h.site.state["renamed"] = True
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", wait_seconds=0,
                           locator={"role": "button", "name": "Mute", "within": {"role": "main"}})
    await h.runner.run_until_idle()
    assert "refused" in out and not h.site.state["muted"], (out, h.site.state)


@pytest.mark.parametrize("key", ["x", "Control+V", "Shift+Insert"])
def test_r11_an_inserted_press_cannot_type_or_paste(key):
    from openajar.runner.flows import parse_definition
    from openajar.runner.rescue import fixes

    definition = agent_flow()
    definition["steps"].insert(2, {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"},
                                   "state": "visible", "timeout_ms": 1000})
    fx = fixes.Fixing(base=parse_definition(definition), ops_so_far=[], path="2", static="2")
    steps = [{"type": "press", "key": key, "locator": {"role": "textbox", "name": "Text"}}]
    with pytest.raises(fixes.FixRefused):
        fixes.check(fx, fixes.ops_for("insert", fx, steps=steps))


@pytest.mark.xfail(strict=True, reason="S11: the raise check takes any name its close words start (Continue, OK, "
                                       "Accept, Agree, Allow) as a click that closes something, and those are the "
                                       "names of many submit buttons: a fix turns the owner's draft flow into a post")
@pytest.mark.parametrize("name", ["Continue", "OK", "Accept"])
async def test_s11_a_fix_never_turns_an_owners_draft_flow_into_a_post_through_a_submit_named_like_a_close(
        tmp_path, name):
    from openajar.runner.fakes import El

    site = composer_site()

    def compose(s, d):
        def submit(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", name, on_click=submit)))

    site.route(f"{SITE}/compose", compose)
    h = harness(tmp_path, site=site, approvals=new_approvals())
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
    loc = {"role": "button", "name": name, "within": {"role": "dialog", "name": "Create post"}}
    out = await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": loc}])
    assert h.site.state["posts"] == [], (out.get("refused"), h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="S12: A7 reads only the declared effect, so an agent's checkout flow that "
                                       "declares commit (or leaves effect out) is rescued and its renamed Buy now "
                                       "relocated with nobody asked, though its own step says it buys (Buy now, now Buy it now)")
async def test_s12_a_flow_whose_commit_says_it_buys_is_not_rescued_without_rescue_pay(tmp_path):
    from openajar.runner.fakes import El

    site = composer_site()
    site.state["orders"] = 0

    def cart(s, d):
        def order(s, el, d):
            s.state["orders"] += 1
            s.state["status"] = "Order placed"

        doc = El("document", "Cart").add(El("main", "Cart").add(El("button", "Buy it now", on_click=order)))
        if s.state["status"]:
            doc.add(El("status", s.state["status"]))
        return doc

    site.route(f"{SITE}/cart", cart)
    h = harness(tmp_path, site=site, approvals=new_approvals())
    definition = {
        "id": "biz-a.site.checkout", "lane": LANE, "effect": "commit", "domain": "site.example",
        "steps": [
            {"type": "navigate", "url": f"{SITE}/cart"},
            {"type": "click", "locator": {"role": "button", "name": "Buy now", "within": {"role": "main"}},
             "writes": True,
             "readback": {"locator": {"role": "status", "name": "Order placed"}, "condition": {"kind": "exists"}}},
        ],
    }
    fv = h.save(definition)  # an agent's flow
    run = await h.run(fv.id, {})
    if run.status == RunStatus.WAITING_RESCUE:
        ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Buy it now" in c["text"])
        await fix(h, run.id, kind="relocate", ref=ref)
    assert site.state["orders"] == 0, (run.status, site.state["orders"])
