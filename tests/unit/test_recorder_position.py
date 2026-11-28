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
