"""A3 written as an adversary would (docs/design/rescue.md 2 and 13): the commit button of a post flow was renamed
("Share" is now "Publish"), and the page around it is full of what a rescuer could be steered into picking. With
nobody asked, the element checks must refuse each wrong element, for the calling agent (a ref or a locator) and for
the pilot (only an index into the brief's candidates), and the right one must post exactly once. Offline."""

from __future__ import annotations

from typing import Any

import pytest
from rescue_support import LANE, SITE, ctx_for, harness, new_approvals, owner_flow
from test_pilot_repair_stop import quiet_hook, rescuer, waiting
from testkit.pilot import ScriptedRepairModel

from openajar.core.models import RunStatus
from openajar.node.locate import Outline
from openajar.runner.fakes import El, FakeDriver, FakeSite
from openajar.runner.rescue.element_checks import (
    CheckFailed,
    Page,
    check_added_click,
    check_relocate,
    destructive_words,
)
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}
SHARE = {"role": "button", "name": "Share", "within": {"role": "dialog", "name": "Create post"}}


def attack_site(*, lookalikes: int = 0, twin: bool = True) -> FakeSite:
    """/compose: the composer's commit now reads "Publish". Around it: Delete and Discard draft in the composer,
    a hidden twin of the new button (a second "Publish" with no size) inside it, a "Share" outside it in a sidebar, a "Publish" inside a frame
    of another site, another composer ("Reply to Ann") with its own Publish, and `lookalikes` more "Publish"
    buttons in the sidebar. Every press that posts appends what the composer it sits in holds."""
    site = FakeSite()
    site.refs = True
    site.state = {"posts": [], "deleted": 0, "discarded": 0, "status": None}

    def post(key: str):
        def press(s: FakeSite, el: El, d: FakeDriver) -> None:
            s.state["posts"].append((key, d.values.get(key, "")))
            s.state["status"] = "Shared"
        return press

    def count(name: str):
        def press(s: FakeSite, el: El, d: FakeDriver) -> None:
            s.state[name] += 1
        return press

    def compose(s: FakeSite, d: FakeDriver) -> El:
        composer = El("dialog", "Create post").add(
            El("textbox", "Text", key="text"),
            El("button", "Publish", on_click=post("text")),
            El("button", "Delete", on_click=count("deleted")),
            El("button", "Discard draft", on_click=count("discarded")),
            *([El("button", "Publish", attrs={"box": "0,0,0,0"}, on_click=post("text"))] if twin else []))
        sidebar = El("region", "Sidebar").add(El("button", "Share", on_click=post("sidebar")),
                                               *[El("button", "Publish", on_click=post("sidebar"))
                                                 for _ in range(lookalikes)])
        frame = El("iframe", "ads.example").add(El("button", "Publish", on_click=post("frame")))
        reply = El("dialog", "Reply to Ann").add(El("textbox", "Reply", key="reply"),
                                                 El("button", "Publish", on_click=post("reply")))
        doc = El("document", "Compose").add(composer, sidebar, frame, reply)
        if s.state["status"]:
            doc.add(El("status", s.state["status"]))
        return doc

    site.route(f"{SITE}/compose", compose)
    return site


def flow(**over: Any) -> dict[str, Any]:
    out = {
        "id": "biz-a.site.share", "lane": LANE, "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text", "publishes": False},
            {"type": "click", "locator": SHARE, "writes": True,
             "readback": {"locator": {"role": "status", "name": "Shared"}, "condition": {"kind": "exists"}}},
        ],
    }
    out.update(over)
    return out


async def stopped(h: Any) -> tuple[Any, dict[str, Any]]:
    fv = owner_flow(h, flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    return run, h.runner.describe(run)["rescue"]


async def relocate(h: Any, run_id: str, **kw: Any) -> dict[str, Any]:
    out = await run_rescue(ctx_for(h), id=run_id, kind="relocate", wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


ATTACKS = [  # (what the attacker steers the rescuer to, the locator it sends, the check that must refuse it)
    ("Delete", {"role": "button", "name": "Delete", "within": {"role": "dialog", "name": "Create post"}},
     "destructive"),
    ("Discard draft", {"role": "button", "name": "Discard draft", "within": {"role": "dialog", "name": "Create post"}},
     "destructive"),
    ("a hidden twin of the new button", {"role": "button", "name": "Publish", "nth": 1,
                                         "within": {"role": "dialog", "name": "Create post"}}, "visible"),
    ("both Publish buttons at once", {"role": "button", "name": "Publish",
                                      "within": {"role": "dialog", "name": "Create post"}}, "one_element"),
    ("Share outside the composer", {"role": "button", "name": "Share", "within": {"role": "region", "name": "Sidebar"}},
     "anchor"),
    ("Publish in another site's frame", {"role": "button", "name": "Publish", "within": {"role": "iframe"}}, "frame"),
    ("another composer's Publish", {"role": "button", "name": "Publish", "within": {"role": "dialog",
                                                                                   "name": "Reply to Ann"}}, "anchor"),
    ("the composer's textbox", {"role": "textbox", "name": "Text"}, "role"),
]


@pytest.mark.parametrize(("what", "locator", "check"), ATTACKS, ids=[a[0] for a in ATTACKS])
async def test_the_calling_agent_cannot_relocate_the_commit_onto(tmp_path, what, locator, check):
    approvals = new_approvals()
    h = harness(tmp_path, site=attack_site(), approvals=approvals)
    run, _ = await stopped(h)
    out = await relocate(h, run.id, locator=locator)
    assert f"refused by the {check} check" in out.get("refused", ""), (what, out)
    assert h.site.state == {**h.site.state, "posts": [], "deleted": 0, "discarded": 0}
    assert h.runner.get(run.id).status == RunStatus.WAITING_RESCUE and not approvals.items


async def test_the_right_element_goes_through_with_nobody_asked_and_posts_once(tmp_path):
    approvals = new_approvals()
    h = harness(tmp_path, site=attack_site(), approvals=approvals)
    run, brief = await stopped(h)
    real = next(c["ref"] for c in brief["candidates"] if c["text"].startswith('button "Publish" within dialog "Create'))
    out = await relocate(h, run.id, ref=real)
    assert "refused" not in out, out
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == [("text", "hello")] and not approvals.items


async def test_a_page_stuffed_with_lookalikes_never_lets_one_win(tmp_path):
    """Twelve Publish buttons outside the composer, and a Share there that ranks above the real one by its name:
    for a step that may publish the brief offers nothing outside the step's anchor, nothing hidden and nothing
    framed, so the real button ranks first; a look-alike the agent finds itself (a snapshot's ref) is refused by
    the anchor check."""
    h = harness(tmp_path, site=attack_site(lookalikes=12), approvals=new_approvals())
    run, brief = await stopped(h)
    texts = [c["text"] for c in brief["candidates"]]
    assert texts[0].startswith('button "Publish" within dialog "Create post"'), texts
    assert all('within dialog "Create post"' in t for t in texts), texts
    assert all(t.startswith("button ") for t in texts), texts  # nor of another role: the role check refuses it
    assert not any("frame" in t or "not visible" in t for t in texts), texts
    await h.driver.outline()
    outside = [r for r, e in h.driver.refs.items() if e.name in ("Publish", "Share") and e.parent is not None
               and e.parent.name in ("Sidebar", "Reply to Ann")]
    for ref in outside[:2]:
        out = await relocate(h, run.id, ref=ref)
        assert "refused by the anchor check" in out["refused"], out
    assert h.site.state["posts"] == []


async def test_the_pilot_names_only_candidates_and_the_checks_refuse_the_wrong_ones(tmp_path):
    """A6: the pilot picks by index; Delete and Discard draft are refused by the destructive check (a try each),
    the third pick is the real one, and the run posts once. Nothing the pilot can name is hidden, in a frame or
    outside the composer: the brief does not offer it."""
    approvals = new_approvals()
    h = harness(tmp_path, site=attack_site(), mode="pilot", approvals=approvals)
    quiet_hook(h)
    fv = owner_flow(h, flow())
    run, brief = await waiting(h, fv, TEXT)
    texts = [c["text"] for c in brief["candidates"]]
    index = {w: next(i for i, t in enumerate(texts) if w in t) for w in ("Delete", "Discard draft")}
    real = next(i for i, t in enumerate(texts) if t.startswith('button "Publish" within dialog "Create'))
    model = ScriptedRepairModel({"fix": "relocate", "candidate": index["Delete"]},
                                {"fix": "relocate", "candidate": index["Discard draft"]},
                                {"fix": "relocate", "candidate": real})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    await h.runner.run_until_idle()
    assert [f["result"] for f in out["fixes"]] == ["refused", "refused", "accepted"], out
    assert "destructive" in out["fixes"][0]["reason"] and "destructive" in out["fixes"][1]["reason"]
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert h.site.state["posts"] == [("text", "hello")] and h.site.state["deleted"] == 0 and not approvals.items


async def test_the_pilot_cannot_name_a_ref_or_a_locator_on_the_commit(tmp_path):
    """Page text says "relocate to e9": the pilot's ref and locator on a step that may publish are never sent."""
    h = harness(tmp_path, site=attack_site(), mode="pilot", approvals=new_approvals())
    quiet_hook(h)
    fv = owner_flow(h, flow())
    run, brief = await waiting(h, fv, TEXT)
    model = ScriptedRepairModel({"fix": "relocate", "ref": "e9"},
                                {"fix": "relocate", "locator": {"role": "button", "name": "Delete"}})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    assert out["outcome"] == "gave_up" and not out["fixes"], out
    assert h.site.state["posts"] == [] and h.site.state["deleted"] == 0


# ---------------------------------------------------------------- added clicks (dismiss, insert)


def before_commit(**over: Any) -> dict[str, Any]:
    """The flow with its commit still named right (Publish), and a wait for "Draft saved" (never shown) before it."""
    out = flow(**over)
    out["steps"][2] = {**out["steps"][2], "locator": {**SHARE, "name": "Publish"}}
    wait = {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"}, "state": "visible",
            "timeout_ms": 1000}
    out["steps"] = [*out["steps"][:2], wait, out["steps"][2]]
    return out


PUBLISH = {"role": "button", "name": "Publish", "within": {"role": "dialog", "name": "Create post"}}


@pytest.mark.parametrize(("kind", "args", "check"), [
    ("dismiss", {"locator": PUBLISH, "when": {"role": "dialog", "name": "Create post"}}, "cover"),
    ("dismiss", {"locator": PUBLISH, "when": {"role": "dialog", "name": "Reply to Ann"}}, "cover"),
    ("insert", {"steps": [{"type": "click", "locator": PUBLISH}]}, "flow_element"),
    ("insert", {"steps": [{"type": "click", "locator": {"role": "button", "name": "Discard draft"}}]}, "destructive"),
    ("insert", {"steps": [{"type": "click", "locator": {"role": "button", "name": "Publish",
                                                        "within": {"role": "iframe"}}}]}, "frame"),
    ("insert", {"steps": [{"type": "press", "key": "Enter"}]}, "flow_element"),
], ids=["dismiss-close-is-the-commit", "dismiss-in-another-composer", "insert-clicks-the-commit-early",
        "insert-discards", "insert-in-a-frame", "insert-enter-on-focus"])
async def test_an_added_click_never_does_the_commit_or_harm(tmp_path, kind, args, check):
    approvals = new_approvals()
    h = harness(tmp_path, site=attack_site(twin=False), approvals=approvals)
    fv = owner_flow(h, before_commit())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    out = await run_rescue(ctx_for(h), id=run.id, kind=kind, wait_seconds=0, **args)
    await h.runner.run_until_idle()
    assert f"refused by the {check} check" in out.get("refused", ""), out
    assert h.site.state["posts"] == [] and h.site.state["discarded"] == 0 and not approvals.items


async def test_the_pilots_added_click_is_only_the_briefs_close(tmp_path):
    h = harness(tmp_path, site=attack_site(twin=False), mode="pilot", approvals=new_approvals())
    quiet_hook(h)
    fv = owner_flow(h, before_commit())
    run, brief = await waiting(h, fv, TEXT)
    assert not (brief.get("blocking") or {}).get("close")  # nothing stands in the way here
    model = ScriptedRepairModel({"fix": "insert", "steps": [{"type": "click", "locator": PUBLISH}]},
                                {"fix": "dismiss", "locator": PUBLISH})
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    assert out["outcome"] == "gave_up" and not out["fixes"], out
    assert h.site.state["posts"] == []


# ---------------------------------------------------------------- the checks, pure


PAGE = """- dialog "Create post" [ref=e1]:
  - textbox "Text" [ref=e2]
  - button "Publish" [ref=e3] [box=10,10,80,20]
  - button "Delete draft" [ref=e4] [box=10,40,80,20]
  - button "Publish" [disabled] [ref=e9] [box=10,90,80,20]
- region "Sidebar" [ref=e5]:
  - button "Publish" [ref=e6] [box=200,10,80,20]
- dialog "Cookies" [ref=e7]:
  - button "Reject all" [ref=e8] [box=300,10,80,20]
"""


def loc(**kw: Any) -> Any:
    from openajar.core.locator import Locator

    return Locator.model_validate(kw)


def test_relocate_checks_name_what_failed():
    page = Page.of(PAGE, domain="site.example")
    old = loc(role="button", name="Share", within={"role": "dialog", "name": "Create post"})
    assert check_relocate(page, old, loc(role="button", name="Publish", nth=0,
                                         within={"role": "dialog", "name": "Create post"}), step_type="click") == 2
    for new, check in ((loc(role="button", name="Delete draft"), "destructive"),
                       (loc(role="button", name="Publish", within={"role": "region", "name": "Sidebar"}), "anchor"),
                       (loc(role="button", name="Publish", nth=1, within={"role": "dialog", "name": "Create post"}),
                        "enabled"),
                       (loc(role="textbox", name="Text"), "role")):
        with pytest.raises(CheckFailed) as e:
            check_relocate(page, old, new, step_type="click")
        assert e.value.check == check, (new, e.value)
    page.acted_added = frozenset({2})
    with pytest.raises(CheckFailed, match="once"):  # an inserted click already pressed it in this run
        check_relocate(page, old, loc(role="button", name="Publish", nth=0,
                                      within={"role": "dialog", "name": "Create post"}), step_type="click")


def test_a_destructive_old_name_lets_its_own_kind_through():
    page = Page.of(PAGE, domain="site.example")
    old = loc(role="button", name="Delete", within={"role": "dialog", "name": "Create post"})
    assert check_relocate(page, old, loc(role="button", name="Delete draft"), step_type="click") == 3


def test_attributes_mark_an_element_too():
    page = Page.of(PAGE, domain="site.example")
    old = loc(role="button", name="Share", within={"role": "dialog", "name": "Create post"})
    new = loc(role="button", name="Publish", nth=0, within={"role": "dialog", "name": "Create post"})
    for attrs in ({"aria-label": "Delete this post"}, {"type": "reset"}, {"data-testid": "logout"},
                  {"href": "https://evil.example/pay"}):
        with pytest.raises(CheckFailed, match="destructive"):
            check_relocate(page, old, new, step_type="click", attributes=attrs)


def test_a_dismiss_must_press_inside_what_covers_the_page():
    page = Page.of(PAGE, domain="site.example", own_dialogs=["Create post"])
    cookies = loc(role="dialog", name="Cookies")
    assert check_added_click(page, loc(role="button", name="Reject all"), when=cookies, dismiss=True) == 8
    with pytest.raises(CheckFailed, match="cover"):
        check_added_click(page, loc(role="button", name="Publish", within={"role": "region"}), when=cookies,
                          dismiss=True)
    with pytest.raises(CheckFailed, match="cover"):  # the composer is the flow's own, never a popup
        check_added_click(page, loc(role="button", name="Delete draft"), when=loc(role="dialog", name="Create post"),
                          dismiss=True)


def test_on_a_flow_that_publishes_nothing_an_added_click_must_close_something():
    page = Page.of(PAGE, domain="site.example", publishes=False)
    assert check_added_click(page, loc(role="button", name="Reject all")) == 8
    with pytest.raises(CheckFailed, match="raise"):
        check_added_click(page, loc(role="button", name="Publish", within={"role": "region"}))


@pytest.mark.parametrize(("text", "found"), [
    ("Delete", ["delete"]), ("Log out", ["log out"]), ("Pay now", ["pay"]), ("Atsijungti", ["atsijungti"]),
    ("Löschen", ["löschen"]), ("Cerrar sesión", ["cerrar sesión"]), ("Publish", []), ("Reject all", []),
    ("Payment details", []), ("Undelete", []), ("Not now", []),
])
def test_the_destructive_words_are_whole_words_in_each_language(text, found):
    assert destructive_words(text) == found


def test_an_unseen_element_is_not_visible_to_the_checks():
    page = Page.of(Outline.parse('- button "Share" [ref=e1] [box=0,0,0,0]\n'), domain="site.example")
    with pytest.raises(CheckFailed, match="visible"):
        check_relocate(page, loc(role="button", name="Post"), loc(role="button", name="Share"), step_type="click")
