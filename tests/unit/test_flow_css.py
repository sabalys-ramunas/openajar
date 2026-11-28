"""A rescued run's recording marks what the flow's CSS finds (openajar.node.flow_css), and the flow driver's
outline waits out a page between two documents. Live findings of rescue/round2 on demoqa.com (`#output #name`,
a paragraph with no ref in the outline), saucedemo.com (`.shopping_cart_badge`, a count inside a link) and
books.toscrape.com / news.ycombinator.com (the read right after a link's navigation found the old document going)."""

from __future__ import annotations

from typing import Any

from openajar.core.errors import EngineError
from openajar.node.flow_css import css_lines
from openajar.node.flow_driver import PlaywrightFlowDriver

OUTLINE = """\
- main:
  - link "Cart" [ref=e1]: "1"
  - textbox "Full Name" [ref=e2]
  - textbox [ref=e3]
  - paragraph: Name:Live Suite
  - paragraph: Email:live@example.com
  - button "Submit" [ref=e4]
"""

# css -> (path, role, text); aria refs -> paths
ELEMENTS = {"#output #name": ("m/p1", "", "Name:Live Suite"), ".shopping_cart_badge": ("m/a/span", "", "1"),
            "#password": ("m/in2", "textbox", ""), "#submit": ("m/b", "button", "Submit"),
            ".missing": None, "li": ("x", "", "two")}
REFS = {"e1": "m/a", "e2": "m/in1", "e3": "m/in2", "e4": "m/b"}


class Loc:
    def __init__(self, page: Page, query: str):
        self.page, self.query = page, query

    def _what(self) -> Any:
        if self.query.startswith("aria-ref="):
            path = REFS.get(self.query[9:])
            return None if path is None else (path, "", "")
        return ELEMENTS.get(self.query.removeprefix("css="))

    async def count(self) -> int:
        if self.query == "css=li":
            return 2
        return 0 if self._what() is None else 1

    async def evaluate(self, js: str, *args: Any, timeout: int = 0) -> Any:
        path, role, _ = self._what()
        if "password" in js:  # the outline's role for a field ARIA names none for
            return "textbox" if path == "m/in2" else ""
        return ("" if path == "m/in2" else role) if "getAttribute('role')" in js else path

    async def text_content(self, timeout: int = 0) -> str:
        return self._what()[2]


class Page:
    def locator(self, query: str) -> Loc:
        return Loc(self, query)


async def test_each_selector_is_placed_on_its_outline_line_with_or_without_a_ref():
    lines = OUTLINE.splitlines()
    at = await css_lines(Page(), OUTLINE, list(ELEMENTS))
    assert lines[at["#password"]].startswith("  - textbox [ref=e3]")  # by its ref (ARIA names no role for it)
    assert lines[at["#submit"]].startswith('  - button "Submit"')
    assert lines[at["#output #name"]] == "  - paragraph: Name:Live Suite"  # no ref: the one line with its text
    assert lines[at[".shopping_cart_badge"]].startswith('  - link "Cart"')  # inside a link that shows its text
    assert ".missing" not in at and "li" not in at  # nothing there, or more than one element


class Snapshots:
    """interaction.snapshot that fails once, as a read during a navigation does."""

    def __init__(self) -> None:
        self.calls = 0

    async def snapshot(self, page: Any, *, max_chars: int | None = None) -> Any:
        self.calls += 1
        if self.calls == 1:
            raise EngineError("snapshot failed: Execution context was destroyed, most likely because of a navigation")
        return type("Snap", (), {"text": '- heading "Page 2"'})()


class LoadingPage:
    def __init__(self) -> None:
        self.waits = 0

    async def wait_for_load_state(self, *args: Any, **kwargs: Any) -> None:
        self.waits += 1


async def test_the_outline_waits_for_the_page_and_reads_again_after_a_navigation_destroyed_the_first_read():
    page, snaps = LoadingPage(), Snapshots()
    driver = PlaywrightFlowDriver(page, lane_id="live/books", interaction=snaps, dwell_ms=(0, 0))
    assert await driver.outline() == '- heading "Page 2"'
    assert snaps.calls == 2 and page.waits == 2  # before the first read, and before the second
