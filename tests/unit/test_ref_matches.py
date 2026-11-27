"""A ref Playwright cannot place on the page (seen on Camoufox: "Locator.count: Invalid frame in
aria-ref selector", for a ref of a frame the page no longer has) is a ref that is not on the page:
browser_inspect and run_rescue answer ref_not_found with "take a new snapshot", not "failed unexpectedly"."""

from __future__ import annotations

import asyncio

import pytest

from openajar.core.errors import RefNotFound
from openajar.node.flow_recorder import structural_locator_for
from openajar.node.interaction import PlaywrightInteraction
from openajar.node.interaction.urls import ref_matches

INVALID = 'Locator.count: Invalid frame in aria-ref selector "aria-ref=f7e63"'


class Target:
    def __init__(self, error: str | None = None, count: int = 1):
        self.error, self.n = error, count

    async def count(self) -> int:
        if self.error:
            raise RuntimeError(self.error)  # what playwright's Error is: an Exception with its message
        return self.n


class Page:
    def __init__(self, target: Target):
        self.target = target
        self.selectors: list[str] = []

    def locator(self, selector: str) -> Target:
        self.selectors.append(selector)
        return self.target


def test_a_ref_of_a_frame_the_page_no_longer_has_matches_nothing():
    assert asyncio.run(ref_matches(Target(INVALID))) == 0
    assert asyncio.run(ref_matches(Target(count=2))) == 2
    with pytest.raises(RuntimeError, match="has been closed"):
        asyncio.run(ref_matches(Target("Target page, context or browser has been closed")))


def test_inspecting_such_a_ref_finds_no_element():
    page = Page(Target(INVALID))
    assert asyncio.run(PlaywrightInteraction().element_facts(page, "f7e63")) is None
    assert page.selectors == ["aria-ref=f7e63"]


def test_a_locator_for_such_a_ref_is_ref_not_found():
    with pytest.raises(RefNotFound, match="Take a new snapshot"):
        asyncio.run(structural_locator_for(Page(Target(INVALID)), "f7e63"))
