"""A rescued run's recording holds every page the patched flow passes through, so the test case written from
its repair passes offline on the patched flow and fails on the old one (docs/design/rescue.md 5.2, 5.3).

Live findings on `rescue/join` (docs/BENCH.md, "After the join"): five repairs failed their offline case.
- books/next-page, quotes/tag, hn/new: a click on a link navigates after the click returns. The outline read
  right after it was empty (the page was between two documents), so the page the link led to was never kept,
  and the replay stayed on the old address where the flow's `url contains` readback failed.
- demoqa/text-box, demoqa/modal: a step finds its element by CSS (`#output #name`, `#closeSmallModal`), and an
  outline has no CSS, so the replay could not find it. The recording now marks `[css=...]` on the element's
  line and names such a click `click css #...`.
"""

from __future__ import annotations

import asyncio

from rescue_support import LANE, OWNER, SITE, ctx_for

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver, FakeSite, Harness
from openajar.runner.flowtest import Case, Recording, parse_outline, run_case
from openajar.runner.rescue.patch import apply as apply_ops
from openajar.runner.rescue.repair_files import case_for
from openajar.runner.rescue.tools import run_rescue
from openajar.runner.trail import css_flag, css_marked


def shelf_site() -> FakeSite:
    """/shelf: a link to page 2 (its name in `state["next"]`). /shelf/2: a count in a plain paragraph with
    id `count`, a button Show that opens a dialog, and in the dialog a Close found by its id."""
    site = FakeSite()
    site.refs = True
    site.state = {"next": "next", "open": False}

    def to_two(s: FakeSite, el: El, d: FakeDriver) -> str:
        return f"{SITE}/shelf/2"

    def show(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["open"] = True

    def close(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["open"] = False

    def shelf(s: FakeSite, d: FakeDriver) -> El:
        return El("document", "Shelf").add(El("main", "Shelf").add(
            El("heading", "All books"), El("link", s.state["next"], on_click=to_two)))

    def two(s: FakeSite, d: FakeDriver) -> El:
        main = El("main", "Shelf").add(El("heading", "Page 2"),
                                       El("paragraph", text="Showing 2 of 2", css=("#count",)),
                                       El("button", "Show", on_click=show))
        doc = El("document", "Shelf page 2").add(main)
        if s.state["open"]:
            doc.add(El("dialog", "Details").add(El("paragraph", text="Two books."),
                                                El("button", "Close", css=("#close",), on_click=close)))
        return doc

    site.route(f"{SITE}/shelf", shelf)
    site.route(f"{SITE}/shelf/2", two)
    return site


class Lagging(FakeDriver):
    """A real browser after a click on a link: the click returns before the navigation lands. Until the page is
    read again its address is the old one, and that first read finds nothing (between two documents). A click
    that opens a dialog shows it only after a moment, so the read right after the click is the page before."""

    def __init__(self, site: FakeSite):
        super().__init__(site)
        self.lag: str | None = None
        self.stale: str | None = None

    async def current_url(self) -> str:
        return self.lag or self.url

    async def outline(self) -> str:
        now = await super().outline()
        if self.lag is not None:
            self.lag = None
            return ""
        if self.stale is not None:
            out, self.stale = self.stale, None
            return out
        return now

    async def click(self, el: El) -> None:
        before_url = self.url
        before = await super().outline()
        await super().click(el)
        if self.url != before_url:
            self.lag = before_url
        else:
            self.stale = before


def shelf_flow() -> dict:
    return {
        "id": "biz-a.site.shelf", "lane": LANE, "effect": "read", "domain": "site.example",
        "params": {"type": "object", "properties": {}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/shelf"},
            # the owner vouched these clicks publish nothing, so a fix on one asks no person
            {"type": "click", "locator": {"role": "link", "name": "next"}, "publishes": False},
            {"type": "readback", "condition": {"kind": "url", "contains": "/shelf/2"}},
            {"type": "readback", "locator": {"css": "#count"}, "condition": {"kind": "text", "contains": "2 of 2"}},
            {"type": "click", "locator": {"role": "button", "name": "Show"}, "publishes": False},
            # right after a click, with no step that only reads between them
            {"type": "click", "locator": {"css": "#close"}, "publishes": False},
            {"type": "readback", "locator": {"role": "dialog"}, "condition": {"kind": "absent"}},
        ],
    }


async def settle() -> None:
    for _ in range(3):  # the rescued run's end reaches the repairs service as a task
        await asyncio.sleep(0)


async def test_the_recording_holds_the_page_a_link_led_to_and_what_a_css_step_finds(tmp_path):
    site = shelf_site()
    h = Harness(tmp_path, site=site, driver=Lagging(site), rescue_default="caller", rescue_scheduled="caller")
    h.runner.rescue_hooks.ref_locator = lambda ctx, lane, ref: _ref(h, ref)
    fv = h.save(shelf_flow(), by=OWNER)
    site.state["next"] = "Next page"
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Next page" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, done.error
    await settle()
    (row,) = h.runtime.require("repairs").list(flow=fv.id)
    pages = row["recording"]["pages"]
    led = next(p for p in pages if p.get("after") == 'click link "Next page"')
    assert led["url"] == f"{SITE}/shelf/2" and "Page 2" in led["outline"]  # read again once it settled
    assert f"[{css_flag('#count')}]" in led["outline"]
    shown = next(p for p in pages if p.get("after") == 'click button "Show"')
    assert 'dialog "Details"' in shown["outline"] and f"[{css_flag('#close')}]" in shown["outline"]
    assert any(p.get("after") == "click css #close" and "Details" not in p["outline"] for p in pages)
    case = Case.model_validate(case_for(row, "r.recording.yaml"))
    recording = Recording.model_validate(row["recording"])
    passed = await run_case(apply_ops(fv.definition, row["ops"]), case, recording, tmp_path / "new")
    assert passed.passed, passed.problems
    failed = await run_case(fv.definition, case, recording, tmp_path / "old")
    assert not failed.passed


def test_a_css_mark_survives_a_selector_with_brackets_and_reads_back_as_the_selector():
    outline = '- main [ref=e1]:\n  - button "Add" [ref=e2]\n  - paragraph [ref=e3]: 1 item\n'
    css = '[data-test="add-to-cart"]'
    marked = css_marked(outline, {css: 1, "#count": 2})  # the lines of button "Add" and of the paragraph
    assert "[css=[data-test=\"add-to-cart\"%5D]" in marked and marked.endswith("\n")
    root = parse_outline(marked)
    button = root.children[0].children[0]
    assert button.css == (css,) and "css" not in button.attrs
    assert root.children[0].children[1].css == ("#count",)


async def _ref(h, ref):
    return h.driver.ref_locator(ref)


def login_site() -> FakeSite:
    """/login: a user name box, a password box found by its id only, and a Login button (its name in `state`)."""
    site = FakeSite()
    site.refs = True
    site.state = {"submit": "Login"}

    def submit(s: FakeSite, el: El, d: FakeDriver) -> str:
        return f"{SITE}/home" if d.values.get("pw") else f"{SITE}/login"

    def login(s: FakeSite, d: FakeDriver) -> El:
        return El("document", "Login").add(El("main", "Login").add(
            El("textbox", "Username Password", key="user"), El("textbox", "", key="pw", css=("#password",)),
            El("button", s.state["submit"], on_click=submit)))

    site.route(f"{SITE}/login", login)
    site.route(f"{SITE}/home", lambda s, d: El("document", "Home").add(El("main", "Home").add(El("link", "Logout"))))
    return site


async def test_the_page_at_the_failure_marks_what_a_step_before_it_found_by_css(tmp_path):
    """Live finding (quotes/login on rescue/round2): the step before the failure typed into `#password`, and the
    recording's first page, the one at the failure, did not mark it, so the replay could not type there."""
    site = login_site()
    h = Harness(tmp_path, site=site, rescue_default="caller", rescue_scheduled="caller")
    h.runner.rescue_hooks.ref_locator = lambda ctx, lane, ref: _ref(h, ref)
    flow = {"id": "biz-a.site.login", "lane": LANE, "effect": "read", "domain": "site.example",
            "params": {"type": "object", "required": ["user", "password"],
                       "properties": {"user": {"type": "string", "show": True}, "password": {"type": "string"}}},
            "steps": [{"type": "navigate", "url": f"{SITE}/login"},
                      {"type": "type", "locator": {"role": "textbox", "name": "Username Password"}, "param": "user",
                       "publishes": False},
                      {"type": "type", "locator": {"css": "#password"}, "param": "password", "publishes": False},
                      {"type": "click", "locator": {"role": "button", "name": "Login"}, "publishes": False},
                      {"type": "readback", "locator": {"role": "link", "name": "Logout"}, "condition": {"kind": "exists"}}]}
    fv = h.save(flow, by=OWNER)
    site.state["submit"] = "Sign in"
    run = await h.run(fv.id, {"user": "ana", "password": "s3cret-pw"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Sign in" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    (row,) = h.runtime.require("repairs").list(flow=fv.id)
    first = row["recording"]["pages"][0]
    assert f"[{css_flag('#password')}]" in first["outline"] and "s3cret-pw" not in str(row["recording"])
    case = Case.model_validate(case_for(row, "r.recording.yaml"))
    recording = Recording.model_validate(row["recording"])
    passed = await run_case(apply_ops(fv.definition, row["ops"]), case, recording, tmp_path / "new")
    assert passed.passed, passed.problems
    assert not (await run_case(fv.definition, case, recording, tmp_path / "old")).passed


def test_a_branchs_css_condition_is_marked_too():
    from types import SimpleNamespace

    from openajar.runner.flows import parse_definition
    from openajar.runner.trail import flow_css

    flow = parse_definition({
        "id": "biz-a.site.cart", "lane": LANE, "effect": "read", "domain": "site.example",
        "params": {"type": "object", "properties": {}},
        "steps": [{"type": "navigate", "url": f"{SITE}/shop"},
                  {"type": "branch", "if": {"locator": {"css": "#remove-backpack"}, "condition": {"kind": "exists"}},
                   "then": [{"type": "click", "locator": {"css": "#remove-backpack"}}]},
                  {"type": "click", "locator": {"css": "#add-backpack"}},
                  {"type": "readback", "locator": {"css": ".badge"}, "condition": {"kind": "text", "equals": "1"}}]})
    state = SimpleNamespace(flow=flow, scope={"vars": {}})
    assert flow_css(state) == ["#remove-backpack", "#add-backpack", ".badge"]


def consent_site(presses: int = 1) -> FakeSite:
    """/: a modal consent dialog that, as an aria-modal one does in a real outline, hides the page under it; Reject
    all closes it. Then a link to /features."""
    site = FakeSite()
    site.refs = True
    site.state = {"consent": True, "presses": presses}

    def reject(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["presses"] -= 1  # a dialog that comes back once (`presses` 2): the run's interruption presses it
        s.state["consent"] = s.state["presses"] > 0

    def home(s: FakeSite, d: FakeDriver) -> El:
        if s.state["consent"]:
            return El("document", "Home").add(El("dialog", "Consent to Cookies", attrs={"modal": "true"}).add(
                El("button", "Reject all", on_click=reject), El("button", "Accept all", on_click=reject)))
        return El("document", "Home").add(El("main", "Home").add(
            El("link", "See all solutions", on_click=lambda s, el, d: f"{SITE}/features")))

    site.route(f"{SITE}/", home)
    site.route(f"{SITE}/features", lambda s, d: El("document", "Features").add(El("heading", "Features")))
    return site


class Closing(FakeDriver):
    """A dialog that is closing: for `reads` outline reads after a press, the outline still shows the page as it
    was (an aria-modal dialog that is fading out still hides the page under it)."""

    def __init__(self, site: FakeSite, reads: int):
        super().__init__(site)
        self.reads, self.left, self.before = reads, 0, ""

    async def outline(self) -> str:
        now = await super().outline()
        if self.left:
            self.left -= 1
            return self.before
        return now

    async def click(self, el: El) -> None:
        self.before = await super().outline()
        await super().click(el)
        self.left = self.reads


async def test_a_dismiss_of_a_dialog_that_hides_the_page_replays_to_the_page_under_it(tmp_path):
    await _dismiss_case(tmp_path, FakeDriver)


async def test_the_page_after_a_dismiss_is_read_again_while_the_dialog_is_still_closing(tmp_path):
    await _dismiss_case(tmp_path, lambda site: Closing(site, reads=2))


async def test_the_page_after_a_dismiss_is_the_one_the_runs_own_interruption_press_left(tmp_path):
    """consentmanager.net on rescue/round2: the press the run's interruption made came after the page right after
    the fix was read (on that press's own action), so the page kept still had the dialog."""
    await _dismiss_case(tmp_path, FakeDriver, presses=2)


async def _dismiss_case(tmp_path, make_driver, presses: int = 1):
    """Live finding (consentmanager.net, rescue/round2): its aria-modal dialog hides the page from the outline, so
    the replay's interruption pressed Reject all and stayed on the page at the failure, where the link is not.
    The page after a dismiss is recorded after that press, as the replay names it."""
    from rescue_support import new_approvals

    site, approvals = consent_site(presses), new_approvals()
    h = Harness(tmp_path, site=site, driver=make_driver(site), services={"approvals": approvals},
                rescue_default="caller", rescue_scheduled="caller")
    h.runner.rescue_hooks.ref_locator = lambda ctx, lane, ref: _ref(h, ref)
    flow = {"id": "biz-a.site.consent", "lane": LANE, "effect": "read", "domain": "site.example",
            "params": {"type": "object", "properties": {}},
            "steps": [{"type": "navigate", "url": f"{SITE}/"},
                      {"type": "click", "locator": {"role": "link", "name": "See all solutions"}, "publishes": False},
                      {"type": "readback", "condition": {"kind": "url", "contains": "/features"}}]}
    fv = h.save(flow, by=OWNER)
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    close = h.runner.describe(run)["rescue"]["blocking"]["close"]
    assert close["text"].startswith('button "Reject all"')
    out = await run_rescue(ctx_for(h), id=run.id, kind="dismiss", ref=close["ref"], wait_seconds=0)
    await h.runner.run_until_idle()
    if out.get("status") == "waiting_approval":  # a dismiss's click on a flow that reads asks a person (D2)
        approvals.set(out["approval_id"], "approved")
        await h.runner.poll_approvals()
        await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    (row,) = h.runtime.require("repairs").list(flow=fv.id)
    assert row["recording"]["pages"][1]["after"] == 'click button "Reject all"'
    case = Case.model_validate(case_for(row, "r.recording.yaml"))
    recording = Recording.model_validate(row["recording"])
    passed = await run_case(apply_ops(fv.definition, row["ops"]), case, recording, tmp_path / "new")
    assert passed.passed, passed.problems
    assert not (await run_case(fv.definition, case, recording, tmp_path / "old")).passed
