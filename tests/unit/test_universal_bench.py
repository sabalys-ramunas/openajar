"""The universal playbook benchmark's data and fixture (tests/universal): every task is well formed, the Daybreak
site serves each drift, the truth follows the day, and judging is by the data alone."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import ClassVar

import pytest
from starlette.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from universal import site as S
from universal import tasks as T


def test_every_task_is_well_formed_and_there_are_enough():
    assert {t.id: T.problems(t) for t in T.TASKS if T.problems(t)} == {}
    assert len(T.TASKS) >= 12 and len({t.id for t in T.TASKS}) == len(T.TASKS)
    assert {t.variant for t in T.DRIFT} == set(S.VARIANTS) - {"base"}


@pytest.fixture
def daybreak():
    site = S.Daybreak()
    return site, TestClient(S.build(site)), TestClient(S.checker(site, "tok"))


def test_a_section_lists_the_newest_first_and_a_new_day_brings_new_ones(daybreak):
    _site, web, check = daybreak
    page = web.get("/c/tech").text
    first = S.stories("tech", 0)[0]
    assert first.title in page and 'aria-label="Latest stories"' in page and ">Next<" in page
    check.post("/plan", json={"variant": "base", "day": 1}, headers={"authorization": "Bearer tok"})
    assert S.stories("tech", 1)[0].title in web.get("/c/tech").text
    truth = check.get("/truth/section", params={"section": "tech", "count": 5},
                      headers={"authorization": "Bearer tok"}).json()["records"]
    assert truth[0]["date"] == "2026-11-29" and len(truth) == 5
    assert check.get("/truth/section", params={"section": "tech"}).status_code == 401


@pytest.mark.parametrize("variant,seen,unseen", [
    ("markup", 'class="card"', "<article>"), ("moved", 'class="date"', "<time"), ("renamed", ">Technology<", ">Tech<"),
    ("cookie", 'aria-label="Cookies"', ""), ("ads", "Sponsored:", ""), ("slow", "Loading stories", "<article>"),
    ("paged", ">Older stories<", ">Next<"), ("scroll", "addEventListener", ">Next<"),
])
def test_each_drift_changes_the_page(daybreak, variant, seen, unseen):
    _site, web, check = daybreak
    check.post("/plan", json={"variant": variant}, headers={"authorization": "Bearer tok"})
    page = web.get("/c/tech").text
    assert seen in page and (not unseen or unseen not in page)


def test_a_story_page_and_its_moved_byline(daybreak):
    _site, web, check = daybreak
    s = S.stories("tech", 0)[0]
    assert f"By <a rel=\"author\" href=\"/people/{s.id % 8}\">{s.author}</a>" in web.get(f"/a/{s.id}").text
    check.post("/plan", json={"variant": "moved"}, headers={"authorization": "Bearer tok"})
    assert f"Written by {s.author}" in web.get(f"/a/{s.id}").text


def test_a_download_is_in_the_sites_own_log(daybreak):
    _site, web, check = daybreak
    r = web.get("/billing/INV-1007.pdf")
    assert r.headers["content-disposition"].startswith("attachment") and r.content.startswith(b"%PDF")
    events = check.get("/state", headers={"authorization": "Bearer tok"}).json()["events"]
    assert {"kind": "download", "invoice": "INV-1007"} in events
    october = check.get("/truth/invoices", params={"month": "2026-10"}, headers={"authorization": "Bearer tok"})
    assert [r["number"] for r in october.json()["records"]] == ["INV-1006", "INV-1007", "INV-1008"]


def test_the_next_day_billing_holds_a_fourth_october_invoice(daybreak):
    """u04 runs again on the next day: a flow that replays yesterday's three downloads misses the late one."""
    _site, web, check = daybreak
    auth = {"authorization": "Bearer tok"}
    assert web.get("/billing/INV-1011.pdf").status_code == 404 and "INV-1011" not in web.get("/billing").text
    check.post("/plan", json={"day": 1}, headers=auth)
    assert "INV-1011" in web.get("/billing?month=2026-10").text
    assert web.get("/billing/INV-1011.pdf").content.startswith(b"%PDF")
    october = check.get("/truth/invoices", params={"month": "2026-10"}, headers=auth).json()["records"]
    assert [r["number"] for r in october] == ["INV-1006", "INV-1007", "INV-1008", "INV-1011"]
    assert T.BY_ID["u04_invoices_month"].next_day


def test_judging_reads_the_data_and_forgives_only_format():
    want = [{"title": "Tide story", "date": "2026-11-28", "author": "Mira Kalne", "text": "The tide report opens."}]
    got = [{"headline": "Tide  story", "date": "28 Nov 2026", "author": "By Mira Kalne", "first_paragraph": "The tide report"}]
    assert T.compare(want, got)["passed"]
    assert not T.compare(want, [{**got[0], "date": "27 Nov 2026"}])["passed"]
    assert not T.compare(want, [])["passed"]
    assert T.records_of({"data": {"stories": {"items": got}}}) == got


def test_every_fixture_task_has_its_own_clean_browser_on_the_node():
    from universal import node_main

    fixture = [t for t in T.MAKE if t.node == "fixture"]
    assert len({t.lanes[0] for t in fixture}) == len(fixture)
    assert {t.lanes[0] for t in fixture} <= set(node_main.lanes())
    assert all(node_main.lanes()[t.lanes[0]] == ["127.0.0.1"] for t in fixture)


def test_a_run_that_waits_for_the_owner_is_judged_by_what_it_returns_once_approved(monkeypatch):
    import asyncio

    from universal import run as R

    states = iter([{"id": "r1", "status": "waiting_approval"}, {"id": "r1", "status": "running"},
                   {"id": "r1", "status": "succeeded_verified", "output": {"data": {"stories": {"items": [{"t": 1}]}}}}])

    class Node:
        calls: ClassVar[list[str]] = []

        async def call(self, tool, **args):
            self.calls.append(tool)
            if tool == "flow_get":
                return {"definition": {}}
            if tool == "flow_run":
                return {"id": "r1", "status": "waiting_approval"}
            return next(states)

    async def no_wait(_s):
        return None

    monkeypatch.setattr(R.asyncio, "sleep", no_wait)
    ran = asyncio.run(R.run_flow(Node(), "f", None))
    assert ran["status"] == "succeeded_verified" and ran["owner_asked"] == 1
    assert T.records_of(ran["output"]) == [{"t": 1}] and "run_cancel" not in Node.calls


def test_a_text_field_passes_under_its_common_names_and_when_either_is_the_start_of_the_other():
    want = [{"text": "“Wherever you go, whatever you do, just .", "author": "Bo"}]
    got = [{"first_sentence": "“Wherever you go, whatever you do, just . . . don’t do anything stupid.”",
            "author": "Bo"}]
    assert T.compare(want, got)["passed"]
    assert T.compare([{"text": "A quote here, long enough."}], [{"quote": "A quote here, long enough."}])["passed"]
    assert not T.compare([{"text": "The tide report opens with the harbour."}],
                         [{"text": "The second paragraph says something else."}])["passed"]
    assert not T.compare([{"text": "Short."}], [{"text": "Short. And then much more."}])["passed"]  # too little


def test_lists_of_the_same_length_with_other_fields_are_read_as_columns_of_one_list():
    """Hacker News puts a title and its age in two rows: a flow returns them as two lists, row for row."""
    out = {"data": {"ages": {"items": [{"age": "1 minute ago"}, {"age": "2 minutes ago"}]},
                    "titles": {"items": [{"title": "Radome"}, {"title": "Metamorphosis"}]}}}
    assert T.records_of(out) == [{"age": "1 minute ago", "title": "Radome"},
                                 {"age": "2 minutes ago", "title": "Metamorphosis"}]
    pages = {"data": {"p1": {"items": [{"title": "a"}]}, "p2": {"items": [{"title": "b"}]}}}
    assert T.records_of(pages) == [{"title": "a"}, {"title": "b"}]  # a list read page by page stays joined
    uneven = {"data": {"a": {"items": [{"x": 1}, {"x": 2}]}, "b": {"items": [{"y": 1}]}}}
    assert T.records_of(uneven) == [{"x": 1}, {"x": 2}]
