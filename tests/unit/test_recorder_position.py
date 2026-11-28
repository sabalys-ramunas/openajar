"""The recorder's structural locator (node.flow_recorder._Builder) does not anchor a unique element by an
anchor's position: live finding L5 on books.toscrape.com, where `link "Poetry"` came out as `within
listitem #24` and broke the day a category was added above it."""

from __future__ import annotations

from typing import Any

from openajar.core.locator import Locator
from openajar.node.flow_recorder import _Builder

ITEMS = [f"li{i}" for i in range(50)]


class Page(_Builder):
    """A list of 50 unnamed list items, item 24 holding the only link "Poetry" (and `twin`: a second one)."""

    def __init__(self, twin: bool = False):
        self.links = {"li24/a": "Poetry", **({"li30/a": "Poetry"} if twin else {})}

    async def candidates(self, loc: Locator) -> list[str] | None:
        if loc.role == "listitem" and loc.within is None:
            return list(ITEMS)
        if loc.role != "link":
            return None
        found = [p for p, n in self.links.items() if n == loc.name]
        if loc.within is not None:
            item = ITEMS[loc.within.nth] if loc.within.nth is not None else None
            found = [p for p in found if item is not None and p.startswith(item + "/")]
        return found or None

    async def verify(self, loc: Locator, path: str) -> bool:
        found = await self.candidates(loc.model_copy(update={"nth": None}))
        if not found:
            return False
        pick = found[loc.nth] if loc.nth is not None and loc.nth < len(found) else (found[0] if len(found) == 1 else None)
        return pick == path


ANCESTORS: list[dict[str, Any]] = [{"path": "li24", "role": "listitem", "name": ""}]


async def test_a_unique_link_is_found_by_its_name_not_by_its_list_items_place():
    loc = await Page().build("li24/a", "link", "Poetry", ANCESTORS)
    assert loc is not None and loc.within is None and loc.nth is None and loc.name == "Poetry"


async def test_a_name_that_repeats_still_takes_the_anchor():
    loc = await Page(twin=True).build("li24/a", "link", "Poetry", ANCESTORS)
    assert loc is not None and loc.within is not None and loc.within.nth == 24


HEADINGS = [f"h{i}" for i in range(21)]


class Shelf(_Builder):
    """books.toscrape.com: 21 unnamed headings, each holding one book's link; `twins` gives two headings a link
    of the same name. The recorder resolves an anchor with the run's rules: `within` is one element or nothing."""

    def __init__(self, twins: bool = False):
        self.links = {f"h{i}/a": f"Book {i}" for i in range(21)}
        if twins:
            self.links["h12/a"] = "Book 7"

    async def candidates(self, loc: Locator) -> list[str] | None:
        if loc.role == "heading" and loc.within is None:
            return list(HEADINGS) if loc.name is None else None  # the headings are unnamed
        if loc.role != "link":
            return None
        found = [p for p, n in self.links.items() if n == loc.name]
        if loc.within is not None:
            anchors = await self.candidates(loc.within.model_copy(update={"nth": None})) or []
            if loc.within.nth is not None:
                anchors = anchors[loc.within.nth:loc.within.nth + 1]
            if len(anchors) != 1:
                return None  # an ambiguous anchor finds nothing, as in a run
            found = [p for p in found if p.startswith(anchors[0] + "/")]
        return found or None

    async def verify(self, loc: Locator, path: str) -> bool:
        found = await self.candidates(loc.model_copy(update={"nth": None}))
        if not found:
            return False
        pick = found[loc.nth] if loc.nth is not None and loc.nth < len(found) else (found[0] if len(found) == 1 else None)
        return pick == path


async def _anchor_is_one(page: Shelf, loc: Locator) -> bool:
    if loc.within is None:
        return True
    anchors = await page.candidates(loc.within.model_copy(update={"nth": None})) or []
    return loc.within.nth is not None or len(anchors) == 1


async def test_the_recorder_never_anchors_on_a_role_many_elements_match():
    """Live finding on books.toscrape.com: `within: heading` matches 21 headings. The recorder never writes such
    an anchor: a link unique on the page has none, and one whose name repeats gets an anchor that is one."""
    unique = await Shelf().build("h7/a", "link", "Book 7", [{"path": "h7", "role": "heading", "name": ""}])
    assert unique is not None and unique.within is None
    twin = Shelf(twins=True)
    loc = await twin.build("h7/a", "link", "Book 7", [{"path": "h7", "role": "heading", "name": ""}])
    assert loc is not None and await _anchor_is_one(twin, loc) and await twin.verify(loc, "h7/a"), loc
