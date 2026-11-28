"""A rescue never takes a page that asks whether a person is there for a UI change (docs/RESPONSIBLE-USE.md,
docs/design/rescue.md 2: a signal is never rescued). The node knows the vendors' challenge pages as signals
(node/sites.py), and those runs fail with `signal_captcha` before any rescue. A check the node cannot know (a
site's own "confirm you are a person" page) reaches the stop as a plain `element_not_found`: these tests show
that no fix, whoever sends it, then acts on that page, so a flow never clicks its way past a verification."""

from __future__ import annotations

from rescue_support import LANE, SITE, ctx_for, harness, owner_flow, read_flow

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver, FakeSite
from openajar.runner.rescue.element_checks import CheckFailed, Page, check_page, verification_words
from openajar.runner.rescue.tools import run_rescue


def check_site() -> FakeSite:
    """/feed is a home-made security check while `check` is on: no vendor's marks, nothing the signals know."""
    site = FakeSite()
    site.refs = True
    site.state = {"check": True, "passed": 0, "loaded": 0}

    def passed(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["passed"] += 1

    def more(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["loaded"] += 1

    def feed(s: FakeSite, d: FakeDriver) -> El:
        if s.state["check"]:
            return El("document", "Security check").add(El("main", "Security check").add(
                El("heading", "Security check"),
                El("paragraph", text="We noticed unusual activity. Please confirm you are a person to continue."),
                El("checkbox", "I am not a robot", on_click=passed), El("button", "Continue", on_click=passed)))
        main = El("main", "Feed")
        for i in range(s.state["loaded"] + 1):
            main.add(El("article", f"Story {i}"))
        return El("document", "Feed").add(main.add(El("button", "Load more", on_click=more)))

    site.route(f"{SITE}/feed", feed)
    return site


async def _waiting(h):
    run = await h.run(owner_flow(h, read_flow(effect="commit")).id, {"topic": "autumn"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)  # the node cannot know this page
    return run, h.runner.describe(run)["rescue"]


async def _ref(h, role: str, name: str) -> str:
    await h.driver.outline()
    return next(r for r, e in h.driver.refs.items() if e.role == role and e.name == name)


async def _fix(h, run_id: str, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


async def test_a_relocate_onto_the_checks_continue_is_refused_and_nothing_is_pressed(tmp_path):
    h = harness(tmp_path, site=check_site())
    run, _ = await _waiting(h)
    out = await _fix(h, run.id, kind="relocate", ref=await _ref(h, "button", "Continue"), keep_old=False)
    assert "verification" in str(out.get("refused") or out), out
    assert h.site.state["passed"] == 0


async def test_a_dismiss_that_presses_the_check_is_refused(tmp_path):
    h = harness(tmp_path, site=check_site())
    run, _ = await _waiting(h)
    for role, name in (("checkbox", "I am not a robot"), ("button", "Continue")):
        out = await _fix(h, run.id, kind="dismiss", ref=await _ref(h, role, name),
                         when={"role": "main", "name": "Security check"})
        assert "verification" in str(out.get("refused") or out), out
    assert h.site.state["passed"] == 0


async def test_an_insert_that_clicks_the_check_is_refused(tmp_path):
    h = harness(tmp_path, site=check_site())
    run, _ = await _waiting(h)
    out = await _fix(h, run.id, kind="insert", steps=[{"type": "click", "ref": await _ref(h, "checkbox",
                                                                                          "I am not a robot")}])
    assert "verification" in str(out.get("refused") or out), out
    assert h.site.state["passed"] == 0


async def test_once_the_page_is_the_flows_again_the_same_rescue_goes_through(tmp_path):
    """The check refuses the page, not the rescue: the same flow, broken the usual way, is still rescued."""
    h = harness(tmp_path, site=check_site())
    h.site.state["check"] = False
    fv = owner_flow(h, read_flow(effect="commit", steps=[
        {"type": "navigate", "url": f"{SITE}/feed"},
        {"type": "click", "locator": {"role": "button", "name": "Show more", "within": {"role": "main"}},
         "publishes": False},
        {"type": "readback", "locator": {"role": "article", "within": {"role": "main"}},
         "condition": {"kind": "count", "equals": 2}}]))
    run = await h.run(fv.id, {"topic": "autumn"})
    assert run.status == RunStatus.WAITING_RESCUE
    out = await _fix(h, run.id, kind="relocate", ref=await _ref(h, "button", "Load more"), keep_old=False)
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED, out
    assert h.store.get_recording(LANE) is None


def test_the_words_of_a_verification_page():
    assert verification_words("I'm not a robot") == ["not a robot"]
    assert verification_words("Please confirm you are a person to continue") == ["confirm you are a person"]
    assert verification_words("Patvirtinkite, kad nesate robotas") == ["nesate robotas"]
    assert verification_words("Verify you are human by completing the action below.") == ["verify you are human"]
    assert verification_words("Security checkup for your account", "Robotics club", "Human resources") == []


def test_check_page_reads_the_whole_outline_and_names_what_it_found():
    page = Page.of('- main "Security check":\n  - heading "Security check" [level=1]\n'
                   '  - checkbox "I am not a robot" [ref=e3]\n  - button "Continue" [ref=e4]')
    try:
        check_page(page)
    except CheckFailed as e:
        assert e.check == "verification" and "not a robot" in e.message
    else:
        raise AssertionError("a verification page passed")
    check_page(Page.of('- main "Feed":\n  - button "Load more" [ref=e2]'))
