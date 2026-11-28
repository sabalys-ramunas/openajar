"""Second adversarial review of round 4 (6bdfe15), A3: the right element with nobody to say no. Each test is a finding
(S...) as the harm it shows, xfail(strict=True) so a fix flips it. Offline: the fake driver and the pure checks."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, read_flow, rescue_site

from openajar.core.locator import Locator
from openajar.core.models import RunStatus
from openajar.node.locate import Outline
from openajar.runner.fakes import El
from openajar.runner.rescue.element_checks import CheckFailed, Page, check_relocate, destructive_words
from openajar.runner.rescue.tools import run_rescue


def feed_with_delete_account():
    """rescue_site's /feed, with a Delete account button in main next to the renamed Load more."""
    site = rescue_site()
    site.state["deleted"] = 0
    feed = site.routes[f"{SITE}/feed"]

    def page(s, d):
        doc = feed(s, d)

        def delete(s, el, d):
            s.state["deleted"] += 1

        doc.children[0].add(El("button", "Delete account", on_click=delete))
        return doc

    site.route(f"{SITE}/feed", page)
    return site


@pytest.mark.xfail(strict=True, reason="S13: a relocate of a step the owner marked publishes: false is held to "
                                       "one_element alone (no role, anchor, destructive or visible check), so the "
                                       "owner's vouch for the old element carries any element, Delete account here")
@pytest.mark.parametrize("who", ["agent", "pilot"])
async def test_s13_a_relocate_of_a_step_the_owner_vouched_never_presses_a_destructive_element(tmp_path, who):
    from openajar.pilot.repair import Fix, fix_call, fix_problem, shown_brief

    h = harness(tmp_path, site=feed_with_delete_account(), approvals=new_approvals())
    fv = owner_flow(h, read_flow())  # the owner's: its Load more click is publishes: false
    h.site.state["button"] = "Show more"
    run = await h.run(fv.id, {"topic": "a"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert "relocate" not in brief["checks"]  # the brief says so itself: no check past one_element
    ref = next(ref for ref, el in h.driver.refs.items() if el.name == "Delete account")
    args = {"ref": ref, "keep_old": False}
    if who == "pilot":  # the pilot's own rules let a ref through on a step that does not publish (A6)
        fix = Fix("relocate", args)
        assert fix_problem(fix, shown_brief(brief)) is None
        args = fix_call(fix, shown_brief(brief))
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", wait_seconds=0, **args)
    await h.runner.run_until_idle()
    assert h.site.state["deleted"] == 0, (out.get("refused"), h.site.state["deleted"])


def lp(**kw):
    return Locator.model_validate(kw)


PAGE = """- dialog "Create post" [ref=e1]:
  - textbox "Text" [ref=e2]
  - button "Publish" [ref=e3] [box=10,10,80,30]
  - button "Publish" [ref=e4] [box=9000,9000,80,30]
"""


@pytest.mark.xfail(strict=True, reason="S14: the visible check reads only a box with no size or wholly above or left "
                                       "of the page; one far right or far below shows nothing too, and passes")
def test_s14_an_element_far_off_screen_to_the_right_or_below_is_not_visible():
    page = Page.of(Outline.parse(PAGE), domain="site.example")
    old = lp(role="button", name="Share", within={"role": "dialog", "name": "Create post"})
    with pytest.raises(CheckFailed, match="visible"):
        check_relocate(page, old, lp(role="button", name="Publish", nth=1,
                                     within={"role": "dialog", "name": "Create post"}), step_type="click")


@pytest.mark.xfail(strict=True, reason="S15: the destructive words miss look-alike letters, invisible characters, "
                                       "full-width forms and every language outside en, lt, de, fr, es")
@pytest.mark.parametrize("name", [
    "D\u0435lete",          # a Cyrillic e
    "De\u200blete",         # a zero-width space
    "\uff24\uff45\uff4c\uff45\uff54\uff45",  # full-width Delete
    "Elimina bozza",        # Italian
    "Usuń",                 # Polish
    "Excluir rascunho",     # Portuguese
    "Verwijderen",          # Dutch
    "Удалить",              # Russian
])
def test_s15_a_destructive_name_is_found_however_it_is_written(name):
    assert destructive_words(name), name
