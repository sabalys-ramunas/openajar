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
    marked = css_marked(outline, {css: "e2", "#count": "e3"})
    assert "[css=[data-test=\"add-to-cart\"%5D]" in marked and marked.endswith("\n")
    root = parse_outline(marked)
    button = root.children[0].children[0]
    assert button.css == (css,) and "css" not in button.attrs
    assert root.children[0].children[1].css == ("#count",)


async def _ref(h, ref):
    return h.driver.ref_locator(ref)
