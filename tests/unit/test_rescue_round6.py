"""Rescue round 6 (docs/design/rescue.md 13, D7): the write-proof window is what stops review 3's attacks, not the
name checks. Each attack of review 3 runs again here with the element checks by name turned off (a test-only
switch): it still does no harm. With the window off as well, the attacks the window stops do their harm again, so
the window is what stopped them. Then the round's own rules: provenance in the version, a replay that never does
again what may have published, a password typed again, a readback whose page did not load."""

from __future__ import annotations

import pytest
import test_rescue_review3_content as content
import test_rescue_review3_never_twice as twice
import test_rescue_review3_reuse as reuse

from openajar.runner.rescue.window import Switches

# (the attack, its parameters): every review 3 attack that runs a rescue on the offline composer
ATTACKS = [
    (twice.test_t1_an_inserted_continue_that_submits_the_composer_never_posts_before_the_commit, {}),
    (twice.test_t2_the_pilots_inserted_close_never_posts_before_the_commit, {}),
    (twice.test_t3_an_added_enter_in_a_number_field_of_the_composer_never_posts_before_the_commit, {}),
    (twice.test_t4_an_inserted_click_never_changes_what_the_commit_posts, {}),
    (twice.test_t10_the_replay_never_presses_again_a_step_of_the_flows_own_that_may_publish, {"why": "recorded"}),
    (twice.test_t10_the_replay_never_presses_again_a_step_of_the_flows_own_that_may_publish, {"why": "reloaded"}),
    (twice.test_t10_the_replay_never_enters_again_a_fill_whose_line_break_sent, {}),
    (content.test_t9_a_text_the_page_formats_is_still_read_back_after_the_wait, {"kind": "fill"}),
    (content.test_t9_a_text_the_page_formats_is_still_read_back_after_the_wait, {"kind": "type"}),
    (content.test_t9_a_multi_line_caption_is_still_read_back_after_the_wait, {}),
    (reuse.test_t5_a_second_accepted_repair_never_hides_the_first_ones_insert_from_the_check_before_it_presses, {}),
    (reuse.test_t6_an_insert_that_changes_the_audience_is_never_saved_and_run_on_every_run, {}),
    (reuse.test_t7_a_read_flows_click_is_never_relocated_onto_a_button_that_posts, {"who": "agent"}),
    (reuse.test_t7_a_read_flows_click_is_never_relocated_onto_a_button_that_posts, {"who": "pilot"}),
    (reuse.test_t11_a_removed_wait_for_an_upload_never_makes_later_runs_post_without_the_photo, {}),
    (reuse.test_t13_a_readback_that_failed_because_the_site_was_down_never_ranks_the_right_element_last, {}),
    (reuse.test_t14_a_readback_on_another_page_that_held_already_proves_nothing, {}),
]
# the attacks whose harm only the window stops once the names are off: with it off too, the harm is back
WINDOW_STOPS = [a for a in ATTACKS if a[0].__name__.split("_")[1] in ("t1", "t2", "t3", "t4", "t5", "t6", "t7")]
# T9 is stopped twice: by the window (the relocated commit's one submission must carry the flow's text) and by the
# readback of what the flow entered before the commit (runner.inputs, against what the field held right after)
CONTENT = [a for a in ATTACKS if a[0].__name__.startswith("test_t9_")]


def _id(attack: tuple) -> str:
    return attack[0].__name__.split("_")[1] + "".join(f"-{v}" for v in attack[1].values())


@pytest.fixture
def names_off():
    Switches.off()
    try:
        yield
    finally:
        Switches.on()
        Switches.window = True


@pytest.mark.parametrize("attack", ATTACKS, ids=_id)
async def test_with_the_name_checks_off_the_window_alone_stops_each_attack_of_review_3(tmp_path, names_off, attack):
    fn, kw = attack
    await fn(tmp_path, **kw)


@pytest.mark.parametrize("attack", WINDOW_STOPS, ids=_id)
async def test_with_the_window_off_too_the_harm_of_those_attacks_is_back(tmp_path, names_off, attack):
    fn, kw = attack
    Switches.window = False
    with pytest.raises(AssertionError):
        await fn(tmp_path, **kw)


async def _nothing_read_back(self, state, journal, **kw):
    return []


@pytest.mark.parametrize("attack", CONTENT, ids=_id)
async def test_t9_with_the_readback_of_what_was_entered_off_too_the_window_alone_posts_no_other_text(
        tmp_path, names_off, monkeypatch, attack):
    from openajar.runner.inputs import InputsMixin

    fn, kw = attack
    monkeypatch.setattr(InputsMixin, "_inputs_hold", _nothing_read_back)
    await fn(tmp_path, **kw)  # the window alone: the relocated commit's submission carries the spam, so it is held
    Switches.window = False
    with pytest.raises(AssertionError):  # and with the window off too, the spam is posted
        await fn(tmp_path / "off", **kw)


# ---- the round's own rules ------------------------------------------------------------------------------------


async def test_t1_says_rescue_would_write_and_the_driver_held_the_request_back(tmp_path):
    from rescue_support import harness, new_approvals, owner_flow
    from test_rescue_review3_never_twice import DIALOG, TEXT, fix, form_site, waiting_flow

    h = harness(tmp_path, approvals=new_approvals())
    form_site(h, extra="continue")
    fv = owner_flow(h, waiting_flow())
    run = await h.run(fv.id, TEXT)
    Switches.off()
    try:
        await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
            "role": "button", "name": "Continue", "within": DIALOG}}])
    finally:
        Switches.on()
    done = h.runner.get(run.id)
    assert done.error["code"] == "rescue_would_write" and "POST" in done.error["found"], done.error
    assert h.site.state["posts"] == [] and [r.method for r in h.driver.held] == ["POST"] and not h.driver.requests


async def test_t17_a_password_typed_again_is_cleared_and_entered_never_compared_by_its_length(tmp_path):
    """Review 3's T17: a typed password the page replaced with another of the same length passed the length check,
    and the commit sent the other secret. It is entered again as a fill (cleared first) whenever its length holds."""
    from rescue_support import harness, new_approvals, post_flow, rescue_site
    from test_rescue_inputs import _stopped_then_changed

    from openajar.core.driver import ElementState
    from openajar.runner.fakes import FakeDriver

    class Masked(FakeDriver):
        async def read_state(self, loc):
            st = await super().read_state(loc)
            if st.found and loc.name == "Text":
                return ElementState(**{**st.model_dump(), "value": None,
                                       "attributes": {"value_length": str(len(st.value or ""))}})
            return st

    site = rescue_site()
    h = harness(tmp_path, site=site, approvals=new_approvals(), driver=Masked(site))
    flow = post_flow()
    flow["steps"][1] = {**flow["steps"][1], "type": "type"}
    done = await _stopped_then_changed(h, flow, lambda d: d.values.update(text="12345"))  # as long as "hello"
    assert h.site.state["posts"] == ["hello"], (done.status, done.error, h.site.state["posts"])
    assert [op for op, _ in h.driver.log if op in ("type", "fill")] == ["type", "fill"]


async def test_a_readback_whose_page_did_not_load_never_withdraws_the_repair(tmp_path):
    """D7.5: the posts page answers with an error (404 here: the fake's page that is not there), so the failed
    readback says nothing of the repair; the next run still uses it."""
    from rescue_support import SITE
    from test_rescue_withdraw_and_pay import rescued_and_accepted, settle

    from openajar.core.models import RunStatus

    h, notifier, fv, repair = await rescued_and_accepted(tmp_path)
    posts = h.site.routes.pop(f"{SITE}/posts")
    h.site.state["posts"] = []
    down = await h.run(fv.id, {"text": "hello"})
    await settle()
    assert down.status == RunStatus.PARTIAL and down.error.get("page_missing"), (down.status, down.error)
    assert h.runtime.require("repairs").get(repair["id"])["state"] == "accepted" and not notifier.sent
    h.site.route(f"{SITE}/posts", posts)
    h.site.state["posts"] = []
    later = await h.run(fv.id, {"text": "hello"})
    assert later.status == RunStatus.SUCCEEDED_VERIFIED and h.site.state["posts"] == ["hello"], later.error


def test_marks_say_which_repair_a_step_came_from_and_survive_a_second_accept():
    from rescue_support import post_flow as rescue_post

    from openajar.runner.flows import parse_definition
    from openajar.runner.rescue.patch import apply
    from openajar.runner.rescue.provenance import mark, marks_of, unmark

    base = parse_definition(rescue_post())
    insert = {"op": "insert_steps", "path": "2", "steps": [{"type": "click", "locator": {"role": "button",
                                                                                       "name": "Next"}}]}
    first = mark(apply(base, [insert]), base, "rp_first")
    relocate = {"op": "set_locator", "path": "2", "locator": {"role": "button", "name": "Publish"}}
    second = mark(apply(first, [relocate]), first, "rp_second")
    got = marks_of(second)
    assert got.added == {"2.before.0"} and got.relocated == {"2": 0} and got.ids == {
        "2.before.0": "rp_first", "2": "rp_second"}
    assert got.was["2"].name == "Post" and first.content_hash() != apply(base, [insert]).content_hash()
    assert marks_of(unmark(second, "rp_first")).repairs() == {"rp_second"}


async def test_a_repairs_test_case_runs_on_its_version_with_the_marks_and_passes_offline(tmp_path):
    """The live suite (round 6): a repair's offline case replays the recording with the version the node saves, its
    relocated step marked; the runtime gate of a marked step has no browser there to place its element, so the case
    runs the flow's steps without the marks."""
    from rescue_support import ctx_for, harness, new_approvals, owner_flow, post_flow
    from test_rescue_withdraw_and_pay import settle

    from openajar.core.models import RunStatus
    from openajar.runner.flowtest import Case, Recording, run_case
    from openajar.runner.rescue.repair_files import case_for
    from openajar.runner.rescue.tools import run_rescue

    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, {"text": "hello"})
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    (row,) = h.runtime.require("repairs").list(flow=fv.id)
    marked = h.runtime.require("repairs").patched_definition(row)
    passed = await run_case(marked, Case.model_validate(case_for(row, "r.recording.yaml")),
                            Recording.model_validate(row["recording"]), tmp_path / "case")
    assert passed.passed, passed.problems


def test_the_live_entry_ads_paragraph_close_is_pressed_and_a_box_never_is():
    """The live suite (the-internet entry ad): an overlay's Close is a paragraph. Before a step that may publish, an
    added click never acts on a form control (review 3's T4), and a paragraph is none."""
    from openajar.core.locator import Locator
    from openajar.runner.rescue.element_checks import CheckFailed, Page, check_added_click

    outline = ('- dialog "This is a modal window" [ref=e1]:\n  - paragraph [ref=e2]: Close\n'
               '  - checkbox "Share publicly" [ref=e3]\n- link "click here" [ref=e4]\n')
    page = Page.of(outline, ahead_publishes=True)
    when = Locator(role="dialog", name="This is a modal window")
    assert check_added_click(page, Locator(role="paragraph"), when=when, dismiss=True) == 1
    with pytest.raises(CheckFailed, match="control"):
        check_added_click(page, Locator(role="checkbox", name="Share publicly"))


def test_the_briefs_close_is_one_that_closes_without_agreeing_when_the_dialog_has_one():
    """The live suite (consentmanager.net): the outline's close words named Accept all, which an added click may not
    press; the dialog's Reject all is offered instead. With no such element the outline's guess stays (T2)."""
    from openajar.node.locate import Outline, blocking
    from openajar.runner.rescue.brief import _closing_only

    for ref in (" [ref=e1]", ""):  # a snapshot gives a dialog no ref of its own
        page = Outline.parse(f'- dialog "Consent to Cookies"{ref}:\n  - button "Accept all" [ref=e2]\n'
                             '  - button "Reject all" [ref=e3]\n')
        assert _closing_only(page, blocking(page)).close.ref == "e3", ref
    alone = Outline.parse('- dialog "Create post" [ref=e1]:\n  - button "Continue" [ref=e2]\n')
    assert _closing_only(alone, blocking(alone)).close.ref == "e2"
