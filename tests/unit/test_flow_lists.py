"""Lists in flows: an extract's checks, a plain flow's outputs, further pages, and the list fixes the node learns
on its own (runner.extracting, runner.flowoutput, runner.rescue.lists; docs/WORKFLOWS.md "Lists")."""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any

import pytest

from openajar.core.config import NodeConfig
from openajar.core.errors import InvalidRequest
from openajar.core.models import RunStatus, Signal
from openajar.runner.fakes import El, FakeSite, Harness
from openajar.runner.flows import parse_definition
from openajar.runner.rescue.patch import PatchRefused, apply

NEWS = "https://news.example"
LANE = "biz-a/news"


def article_card(i: int, *, markup: str = "base") -> El:
    title = f"Story {i}"
    link = El("link", name=title, text=title, attrs={"href": f"/a/{i}"})
    date = El("time", name="", text=f"2026-11-{10 + i:02d}")
    if markup == "wrapped":  # each story inside an article in its list item, as most sites write it
        return El("listitem", children=[El("article", name="", children=[
            El("heading", name=title, children=[link]), date])])
    if markup == "cards":  # the list's markup changed: articles in a feed, the date in a paragraph
        return El("article", name="", children=[El("heading", name=title, children=[link]),
                                                 El("paragraph", text=f"2026-11-{10 + i:02d}")])
    return El("listitem", children=[El("heading", name=title, children=[link]), date])


def news_site(state: dict[str, Any]) -> FakeSite:
    site = FakeSite()
    site.state = state

    def home(s: FakeSite, d: Any) -> El:
        n = s.state.get("count", 6)
        markup = s.state.get("markup", "base")
        if s.state.get("slow") and s.state.setdefault("loads", 0) < s.state["slow"]:
            s.state["loads"] += 1  # the list is not there yet: each read of it counts one load
            items: list[El] = []
        else:
            items = [article_card(i, markup=markup) for i in range(s.state.get("first", 0), n)]
            if s.state.get("ads"):  # a sponsored row after every second story: a link, no date
                for at in range(len(items) - 1, 0, -2):
                    items.insert(at, El("listitem", children=[El("link", name="Sponsored offer", text="Sponsored offer",
                                                                 attrs={"href": "https://ads.example/x"})]))
        if markup == "cards":
            lst = El("feed", name="Latest", children=items)
        else:
            lst = El("list", name="Latest", children=items)
        nav = El("link", name=s.state.get("next_name", "Next"), attrs={"href": "/?page=2"})
        main = [lst] if s.state.get("no_next") else [lst, nav]  # a list that loads as the reader scrolls: no link
        return El("document", name="News", children=[El("main", children=main)])

    def page2(s: FakeSite, d: Any) -> El:
        items = [article_card(i) for i in range(10, 13)]
        return El("document", name="News 2", children=[El("main", children=[El("list", name="Latest",
                                                                                 children=items)])])

    def story(s: FakeSite, d: Any) -> El:
        i = int(d.url.rsplit("/", 1)[1])
        by = El("paragraph", text="By", children=[El("link", name=f"Writer {i}", text=f"Writer {i}",
                                                     attrs={"href": f"/w/{i}"})])
        body = El("paragraph", text=f"First paragraph of story {i}.")
        kids = [El("heading", name=f"Story {i}", text=f"Story {i}"), by, body] if not s.state.get("byline_moved") else \
            [El("heading", name=f"Story {i}", text=f"Story {i}"), body, El("group", name="", children=[El("strong", text=f"By Writer {i}")])]
        return El("document", name=f"Story {i}", children=[El("article", name="", children=kids)])

    site.route(f"{NEWS}/", home)
    site.route(f"{NEWS}/?page=2", page2)
    site.route(f"{NEWS}/a/*", story)
    site.refs = True  # the outline is the page itself, as browser_snapshot reads it
    return site


LIST_STEP: dict[str, Any] = {
    "type": "extract", "save_as": "articles", "max_items": 10, "min_items": 3,
    "items": {"role": "listitem", "within": {"role": "list", "name": "Latest"}},
    "fields": {"title": {"locator": {"role": "heading"}, "read": "text", "required": True},
               "url": {"locator": {"role": "link"}, "attr": "href", "format": "uri", "required": True},
               "date": {"locator": {"role": "time"}, "read": "text", "pattern": r"^\d{4}-\d{2}-\d{2}$",
                        "required": True}},
}


def list_flow(**extra: Any) -> dict[str, Any]:
    step = copy.deepcopy(LIST_STEP)
    step.update(extra.pop("step", {}))
    return {"id": "biz-a.news.latest", "lane": LANE, "domain": "news.example", "effect": "read",
            "description": "The newest stories on the front page.",
            "steps": [{"type": "navigate", "url": f"{NEWS}/"}, step], "outputs": {"articles": "articles"}, **extra}


def each_flow(byline_pattern: str = r"^By ") -> dict[str, Any]:
    flow = list_flow()
    flow["id"] = "biz-a.news.read"
    flow["params"] = {"type": "object", "properties": {"count": {"type": "integer", "default": 2}}}
    flow["steps"].append({"type": "for_each", "over": "articles", "as": "item", "max_items": 5, "count": "count",
                          "steps": [{"type": "navigate", "url": "${vars.item.url}"},
                                    {"type": "extract", "save_as": "story", "max_items": 1, "min_items": 1,
                                     "items": {"role": "article"},
                                     "fields": {"title": {"locator": {"role": "heading"}, "read": "text",
                                                          "required": True},
                                                "author": {"locator": {"role": "paragraph", "nth": 0}, "read": "text",
                                                           "pattern": byline_pattern, "required": True}}}]})
    flow["outputs"] = {"stories": "story"}
    return flow


def harness(tmp_path: Path, state: dict[str, Any] | None = None, accept: str = "proven") -> Harness:
    return Harness(tmp_path, site=news_site(state if state is not None else {}),
                   services={"config": NodeConfig(home=tmp_path, rescue_accept=accept)})


async def run(h: Harness, flow_id: str, params: dict[str, Any] | None = None, **kw: Any) -> Any:
    out = await h.run(flow_id, params or {}, **kw)
    for _ in range(20):  # the repair is kept from a background task after the run ends
        await asyncio.sleep(0)
    return out


# ---------------------------------------------------------------- the format


def test_a_flow_without_the_new_fields_keeps_its_version():
    raw = list_flow()
    del raw["outputs"]
    step = raw["steps"][1]
    for f in step["fields"].values():
        f.pop("required")
    step.pop("min_items")
    canonical = parse_definition(raw).canonical()
    assert "outputs" not in canonical
    assert not {"required", "min_items", "alternates", "timeout_ms", "more"} & (
        set(canonical["steps"][1]) | {k for f in canonical["steps"][1]["fields"].values() for k in f})


def test_outputs_name_an_extract_and_count_an_integer_param():
    with pytest.raises(InvalidRequest, match="no extract step saves"):
        parse_definition(list_flow(outputs={"articles": "nothing"}))
    bad = each_flow()
    bad["params"]["properties"]["count"]["type"] = "string"
    with pytest.raises(InvalidRequest, match="integer param"):
        parse_definition(bad)


def test_an_alternate_shape_names_the_steps_fields_all_and_only():
    step = {"alternates": [{"items": {"role": "article"}, "fields": {"title": {"read": "text"}}}]}
    with pytest.raises(InvalidRequest, match="missing"):
        parse_definition(list_flow(step=step))


# ---------------------------------------------------------------- reading and returning


@pytest.mark.asyncio
async def test_a_read_flow_returns_its_checked_records_verified(tmp_path: Path):
    h = harness(tmp_path)
    h.save(list_flow())
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    data = r.output["data"]["articles"]
    assert data["count"] == 6 and data["items"][0] == {"title": "Story 0", "url": f"{NEWS}/a/0", "date": "2026-11-10"}
    assert "articles.items[].title" in r.output["untrusted_fields"] and r.output["checked"] is True


@pytest.mark.asyncio
async def test_without_checks_the_records_come_back_unverified(tmp_path: Path):
    h = harness(tmp_path)
    flow = list_flow()
    flow["steps"][1].pop("min_items")
    h.save(flow)
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_UNVERIFIED and r.output["data"]["articles"]["count"] == 6
    assert r.output["checked"] is False


@pytest.mark.asyncio
async def test_for_each_reads_each_item_and_count_takes_fewer(tmp_path: Path):
    h = harness(tmp_path)
    h.save(each_flow())
    r = await run(h, "biz-a.news.read", {"count": 3})
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    stories = r.output["data"]["stories"]["items"]
    assert [s["title"] for s in stories] == ["Story 0", "Story 1", "Story 2"]
    assert stories[1]["author"] == "By Writer 1"


@pytest.mark.asyncio
async def test_too_few_records_fail_the_checks_with_rescue_off(tmp_path: Path):
    h = harness(tmp_path, {"count": 2})
    h.save(list_flow())
    r = await run(h, "biz-a.news.latest", rescue="off")
    assert r.status == RunStatus.FAILED
    assert r.error["code"] == "extract_check_failed" and "at least 3" in r.error["message"]
    assert "Story" not in str(r.error)  # what a run shows names records and fields, never a value


@pytest.mark.asyncio
async def test_more_next_reads_further_pages(tmp_path: Path):
    h = harness(tmp_path, {"count": 3})
    h.save(list_flow(step={"min_items": 5, "more": {"next": {"role": "link", "name": "Next"}, "max_pages": 3}}))
    r = await run(h, "biz-a.news.latest", rescue="off")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert [i["title"] for i in r.output["data"]["articles"]["items"]] == [
        "Story 0", "Story 1", "Story 2", "Story 10", "Story 11", "Story 12"]


# ---------------------------------------------------------------- what the node learns


async def _repairs(h: Harness) -> list[dict[str, Any]]:
    return h.runtime.require("repairs").list(flow="biz-a.news.latest")


@pytest.mark.asyncio
async def test_a_list_whose_markup_changed_is_learned_proven_and_saved(tmp_path: Path):
    state: dict[str, Any] = {}
    h = harness(tmp_path, state)
    first = h.save(list_flow())
    state["markup"] = "cards"
    off = await run(h, "biz-a.news.latest", rescue="off")
    assert off.status == RunStatus.FAILED and off.error["code"] == "extract_check_failed"
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert [i["date"] for i in r.output["data"]["articles"]["items"]][:2] == ["2026-11-10", "2026-11-11"]
    repairs = await _repairs(h)
    assert len(repairs) == 1 and repairs[0]["ops"][0]["op"] == "add_list_alternate"
    head = h.flows.get("biz-a.news.latest")
    assert head.version != first.version and head.definition.steps[1].alternates  # accepted on its own
    again = await run(h, "biz-a.news.latest")  # the next run needs nothing learned
    assert again.status == RunStatus.SUCCEEDED_VERIFIED and not (again.patch or {}).get("ops")


@pytest.mark.asyncio
async def test_a_slower_page_teaches_a_longer_wait_bounded(tmp_path: Path):
    state: dict[str, Any] = {"slow": 3}
    h = harness(tmp_path, state)

    def later(op: str, target: Any, d: Any) -> None:  # a script renders the list a few reads after the load
        if op == "extract":
            d._render()

    h.driver.hooks.append(later)
    h.save(list_flow())
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    ops = (await _repairs(h))[0]["ops"]
    assert ops[0]["op"] == "set_extract_wait" and 1000 <= ops[0]["timeout_ms"] <= 60_000


@pytest.mark.asyncio
async def test_a_field_that_moved_on_each_items_page_is_learned_once(tmp_path: Path):
    state: dict[str, Any] = {"byline_moved": True}
    h = harness(tmp_path, state)
    h.save(each_flow())
    r = await run(h, "biz-a.news.read", {"count": 3})
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert [s["author"] for s in r.output["data"]["stories"]["items"]] == ["By Writer 0", "By Writer 1", "By Writer 2"]
    ops = r.patch["ops"]
    assert len(ops) == 1 and ops[0]["path"] == "2.steps.1"


@pytest.mark.asyncio
async def test_a_renamed_next_link_is_learned(tmp_path: Path):
    state: dict[str, Any] = {"count": 3, "next_name": "Older stories"}
    h = harness(tmp_path, state)
    h.save(list_flow(step={"min_items": 5, "more": {"next": {"role": "link", "name": "Next"}, "max_pages": 3}}))
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert r.patch["ops"][0]["shape"]["next"]["name"] == "Older stories"


@pytest.mark.asyncio
async def test_nothing_is_learned_on_a_flow_that_acts(tmp_path: Path):
    state: dict[str, Any] = {"markup": "cards"}
    h = harness(tmp_path, state)
    flow = list_flow()
    flow["effect"] = "commit"
    flow["steps"].insert(1, {"type": "click", "locator": {"role": "link", "name": "Next"}, "idempotent": True})
    flow["steps"].insert(2, {"type": "navigate", "url": f"{NEWS}/"})
    h.save(flow)
    r = await run(h, "biz-a.news.latest")
    assert r.error["code"] == "extract_check_failed" and not (r.patch or {}).get("ops")


@pytest.mark.asyncio
async def test_nothing_is_learned_on_a_challenge_page_or_without_checks(tmp_path: Path):
    state: dict[str, Any] = {"markup": "cards"}
    h = harness(tmp_path, state)
    flow = list_flow()
    for f in flow["steps"][1]["fields"].values():
        f.pop("required")
    flow["steps"][1]["min_items"] = 1
    flow["steps"][1]["fields"]["date"]["required"] = None
    h.save(flow)
    r = await run(h, "biz-a.news.latest")
    assert not (r.patch or {}).get("ops")  # no field must be there: nothing would prove a fix
    h2 = harness(tmp_path / "b", {"markup": "cards"})
    h2.save(list_flow())
    h2.site.signal = Signal.CAPTCHA
    r2 = await run(h2, "biz-a.news.latest")
    assert not (r2.patch or {}).get("ops")


def test_a_list_fix_never_changes_a_check():
    defn = parse_definition(list_flow())
    shape = {"items": {"role": "article"}, "fields": {"title": {"read": "text"}, "url": {"attr": "href"},
                                                       "date": {"read": "text"}}}
    ok = apply(defn, [{"op": "add_list_alternate", "path": "1", "shape": shape}])
    assert ok.steps[1].alternates[0].items.role == "article"
    with pytest.raises(PatchRefused, match="names other fields"):
        apply(defn, [{"op": "add_list_alternate", "path": "1",
                      "shape": {**shape, "fields": {"title": {"read": "text"}}}}])
    with pytest.raises(PatchRefused, match="only an extract"):
        apply(defn, [{"op": "add_list_alternate", "path": "0", "shape": shape}])
    with pytest.raises(PatchRefused):
        apply(defn, [{"op": "set_extract_wait", "path": "1", "timeout_ms": 120_000}])
    from openajar.runner.rescue.patch import check_fix_scope

    loosened = copy.deepcopy(list_flow())
    loosened["steps"][1]["min_items"] = 0
    with pytest.raises(PatchRefused, match="its checks are its proof"):
        check_fix_scope(defn, parse_definition(loosened))


@pytest.mark.asyncio
async def test_rows_of_a_new_kind_are_left_out_by_the_element_each_story_holds(tmp_path: Path):
    state: dict[str, Any] = {"markup": "wrapped"}
    h = harness(tmp_path, state)
    h.save(list_flow())
    assert (await run(h, "biz-a.news.latest")).status == RunStatus.SUCCEEDED_VERIFIED
    state["ads"] = True
    off = await run(h, "biz-a.news.latest", rescue="off")
    assert off.error["code"] == "extract_check_failed"
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert [i["title"] for i in r.output["data"]["articles"]["items"]] == [f"Story {i}" for i in range(6)]
    assert r.patch["ops"][0]["shape"]["items"]["role"] == "article"


@pytest.mark.asyncio
async def test_a_run_that_asks_for_n_records_fails_with_fewer_and_learns_the_renamed_next_link(tmp_path: Path):
    state: dict[str, Any] = {"count": 3, "next_name": "Older stories"}
    h = harness(tmp_path, state)
    flow = list_flow(step={"min_items": 1, "count": "count", "more": {"next": {"role": "link", "name": "Next"},
                                                                      "max_pages": 3}})
    flow["params"] = {"type": "object", "properties": {"count": {"type": "integer", "default": 5}}}
    h.save(flow)
    off = await run(h, "biz-a.news.latest", {"count": 5}, rescue="off")
    assert off.error["code"] == "extract_check_failed" and "at least 5" in off.error["message"]
    r = await run(h, "biz-a.news.latest", {"count": 5})
    assert r.status == RunStatus.SUCCEEDED_VERIFIED and r.output["data"]["articles"]["count"] == 5


@pytest.mark.asyncio
async def test_a_refound_field_never_takes_another_fields_words_and_the_rest_stay(tmp_path: Path):
    """With no pattern to hold it (a byline read as any text), the moved author is found on its own element: not the
    headline, not the paragraph another field reads."""
    state: dict[str, Any] = {"byline_moved": True}
    h = harness(tmp_path, state)
    flow = each_flow(byline_pattern=".")
    flow["steps"][2]["steps"][1]["fields"]["author"]["locator"] = {"role": "link"}  # it was the byline's link
    h.save(flow)
    r = await run(h, "biz-a.news.read", {"count": 2})
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    got = r.output["data"]["stories"]["items"]
    assert [s["author"] for s in got] == ["By Writer 0", "By Writer 1"]
    assert [s["title"] for s in got] == ["Story 0", "Story 1"]
    shape = r.patch["ops"][0]["shape"]["fields"]
    assert shape["title"]["locator"]["role"] == "heading" and shape["author"]["locator"]["role"] != "heading"


@pytest.mark.asyncio
async def test_a_list_that_now_loads_more_as_the_reader_scrolls_is_learned(tmp_path: Path):
    state: dict[str, Any] = {"count": 3}
    h = harness(tmp_path, state)

    def more(op: str, target: Any, d: Any) -> None:  # the page adds three stories when the last one comes into view
        if op == "scroll_to":
            state["count"] = state.get("count", 3) + 3
            d._render()

    h.driver.after_hooks.append(more)
    flow = list_flow(step={"min_items": 1, "count": "count"})
    flow["params"] = {"type": "object", "properties": {"count": {"type": "integer", "default": 5}}}
    h.save(flow)
    off = await run(h, "biz-a.news.latest", {"count": 5}, rescue="off")
    assert off.error["code"] == "extract_check_failed"
    state["count"] = 3
    r = await run(h, "biz-a.news.latest", {"count": 5})
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert r.output["data"]["articles"]["count"] == 5
    assert r.patch["ops"] == [{"op": "set_extract_scroll", "path": "1", "scroll": 5}]


@pytest.mark.asyncio
async def test_a_first_page_with_no_records_yet_is_never_paged_past(tmp_path: Path):
    """The real browser's d06: a list a script brings late, on a page with a next link. Paging on from a page with
    no records read the next pages instead (their records as the list's, or a reload that restarts the script's
    wait each time); the reader waits on the first page, and learns the longer wait there."""
    state: dict[str, Any] = {"slow": 3}
    h = harness(tmp_path, state)
    seen: list[str] = []

    def later(op: str, target: Any, d: Any) -> None:
        if op == "extract":
            d._render()
        if op == "navigate":
            seen.append(str(target))

    h.driver.hooks.append(later)
    h.save(list_flow(step={"more": {"next": {"role": "link", "name": "Next"}, "max_pages": 3}}))
    r = await run(h, "biz-a.news.latest")
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    titles = [i["title"] for i in r.output["data"]["articles"]["items"]]
    assert titles[:6] == [f"Story {i}" for i in range(6)]
    assert (await _repairs(h))[0]["ops"][0]["op"] == "set_extract_wait"


def _loads_near_its_end(state: dict[str, Any]) -> Any:
    """Daybreak's `scroll`: three more stories once the reader scrolls on down to the page's end (bringing the last
    story into view loads nothing: it was in view already)."""
    def more(op: str, target: Any, d: Any) -> None:
        if op == "scroll_down":
            state["count"] = state.get("count", 3) + 3
            d._render()
    return more


@pytest.mark.asyncio
async def test_a_list_that_stopped_paging_and_loads_as_the_reader_scrolls_is_learned(tmp_path: Path):
    """The real browser's d08: the list moved from pages to scrolling, so its next link is gone and the run read 5 of
    12. A fix may not change how the step loads more; it adds its own shape that scrolls in place of the link."""
    state: dict[str, Any] = {"count": 3, "no_next": True}
    h = harness(tmp_path, state)
    h.driver.after_hooks.append(_loads_near_its_end(state))
    flow = list_flow(step={"min_items": 1, "count": "count", "more": {"next": {"role": "link", "name": "Next"},
                                                                      "max_pages": 3}})
    flow["params"] = {"type": "object", "properties": {"count": {"type": "integer", "default": 5}}}
    h.save(flow)
    off = await run(h, "biz-a.news.latest", {"count": 5}, rescue="off")
    assert off.error["code"] == "extract_check_failed" and "found 3 records, at least 5" in off.error["message"]
    state["count"] = 3
    r = await run(h, "biz-a.news.latest", {"count": 5})
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    assert [i["title"] for i in r.output["data"]["articles"]["items"]] == [f"Story {i}" for i in range(5)]
    op = r.patch["ops"][0]
    assert op["op"] == "add_list_alternate" and op["shape"]["scroll"] == 3 and "next" not in op["shape"]
    head = h.flows.get("biz-a.news.latest").definition.steps[1]
    assert head.more.next.name == "Next" and head.alternates[0].scroll == 3  # its own more stays as it was
    state["count"] = 3
    again = await run(h, "biz-a.news.latest", {"count": 5})
    assert again.status == RunStatus.SUCCEEDED_VERIFIED and not (again.patch or {}).get("ops")
    state.update(count=3, no_next=False)  # the pages came back: the step's own shape reads them again
    back = await run(h, "biz-a.news.latest", {"count": 5})
    assert back.status == RunStatus.SUCCEEDED_VERIFIED and back.output["data"]["articles"]["count"] == 5


@pytest.mark.asyncio
async def test_scrolling_stops_when_no_records_come_or_the_page_ends(tmp_path: Path):
    state: dict[str, Any] = {"count": 3, "no_next": True}
    h = harness(tmp_path, state)
    h.driver.scroll_room = 2
    flow = list_flow(step={"min_items": 1, "count": "count", "more": {"next": {"role": "link", "name": "Next"},
                                                                      "max_pages": 3}})
    flow["params"] = {"type": "object", "properties": {"count": {"type": "integer", "default": 5}}}
    h.save(flow)
    r = await run(h, "biz-a.news.latest", {"count": 5})
    assert r.error["code"] == "extract_check_failed" and not (r.patch or {}).get("ops")  # nothing came: nothing kept
    downs = [x for x in h.driver.log if x[0] == "scroll_down"]
    assert 1 <= len(downs) <= 3  # it read on until the page could not move, then stopped


def test_a_shape_shows_more_one_way():
    shape = {"items": {"role": "listitem"}, "fields": {"title": {"read": "text"}}, "scroll": 3,
             "next": {"role": "link", "name": "Next"}}
    from openajar.runner.listshape import ListShape

    with pytest.raises(ValueError, match="one way"):
        ListShape.model_validate(shape)
