"""flow_record_list and the recorder's lists (runner.record_tools, runner.listpropose, runner.recordlists) on the
dev node's fake tab over a news site: point at one item, get the list and its fields in a few lines, open one
item and mark its page for each item, make literals params at the stop, and read only."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_flow_lists import NEWS, news_site
from test_policy_support import Clock

from openajar.core.errors import InvalidRequest, NotFound
from openajar.core.models import AccountRef, Effect, LaneSpec
from openajar.core.runtime import Runtime
from openajar.dev.lanes import DevLaneManager, FakePage
from openajar.dev.web import DevDriver, DevInteraction
from openajar.node import tools as node_tools
from openajar.policy.service import PolicyService
from openajar.runner import record_tools
from openajar.runner.flows import FlowService, parse_definition
from openajar.runner.recorder import Recorder
from openajar.runner.store import RunnerStore

LANE = "biz-a/news"


def tab(lane_id: str) -> FakePage:
    driver = DevDriver(news_site({}))
    page = FakePage(lane_id, driver=driver)
    driver.page = page
    return page


@pytest.fixture
async def node(tmp_path: Any) -> Any:
    lanes = DevLaneManager(make_page=tab)
    runtime = Runtime(interaction=DevInteraction())
    runtime.register("lanes", lanes)
    flows = FlowService(RunnerStore(tmp_path / "runner.db"))
    flows.recorder = Recorder(flows.store)
    runtime.register("flows", flows)
    policy = PolicyService(tmp_path / "policy", runtime=runtime, clock=Clock())
    runtime.register("policy", policy)
    await lanes.create(LaneSpec(id=LANE, account=AccountRef(site="news", handle="@reader")))
    _, token = policy.issue(subject={"id": "reader"}, workspaces=["biz-a"], ceiling=Effect.DRAFT)
    yield lanes, policy, token, flows
    await lanes.shutdown()


def _budget() -> dict[str, int]:
    import tomllib
    from pathlib import Path

    return tomllib.loads((Path(__file__).resolve().parents[1] / "env_eval" / "budgets.toml").read_text())["universal"]


def ctx(policy: Any, token: str, tool: str) -> Any:
    return policy.context_for_token(token, tool=tool, lane_id=LANE)


async def snapshot(policy: Any, token: str) -> str:
    return await node_tools.browser_snapshot(ctx(policy, token, "browser_snapshot"), on=LANE)


def ref_of(text: str, words: str) -> str:
    line = next(line for line in text.splitlines() if words in line and "[ref=" in line)
    return line.split("[ref=")[1].split("]")[0]


async def open_page(policy: Any, token: str, url: str) -> str:
    await node_tools.browser_navigate(ctx(policy, token, "browser_navigate"), on=LANE, url=url)
    return await snapshot(policy, token)


async def test_marking_a_list_finds_its_items_and_fields(node: Any) -> None:
    _lanes, policy, token, flows = node
    flows.recorder.start(LANE)
    shot = await open_page(policy, token, f"{NEWS}/")
    out = await record_tools.flow_record_list(ctx(policy, token, "flow_record_list"), on=LANE,
                                              ref=ref_of(shot, '"Story 2"'), name="articles")
    assert out["list"] == "articles" and out["items"] == 6
    assert set(out["fields"]) >= {"title", "url"} and out["first"]["title"] == "Story 2"  # the item pointed at
    budget = _budget()
    assert len(json.dumps(out)) // 4 <= budget["record_list_reply_tokens"]  # a few lines, for a small model
    from openajar.runner.tools import flow_record_stop
    assert len(record_tools.flow_record_list.__doc__ or "") <= budget["record_list_description_chars"]
    assert len(flow_record_stop.__doc__ or "") <= budget["record_stop_description_chars"]
    events = flows.recorder.store.get_recording(LANE)["events"]
    assert [e["action"] for e in events][-1] == "list"


async def test_each_item_becomes_a_for_each_and_params_come_from_literals(node: Any) -> None:
    _lanes, policy, token, flows = node
    flows.recorder.start(LANE)
    shot = await open_page(policy, token, f"{NEWS}/")
    rl = ctx(policy, token, "flow_record_list")
    await record_tools.flow_record_list(rl, on=LANE, ref=ref_of(shot, '"Story 1"'), name="articles")
    flows.recorder.observe(LANE, {"action": "click", "url": f"{NEWS}/a/1", "from": f"{NEWS}/", "ok": True,
                                  "wrote": False, "locator": {"role": "link", "name": "Story 1"}})
    item = await open_page(policy, token, f"{NEWS}/a/1")
    out = await record_tools.flow_record_list(rl, on=LANE, ref=ref_of(item, '"Writer 1"'), each=True)
    assert out["list"] == "article" and "title" in out["fields"]
    rec = flows.recorder.stop(LANE)
    draft, _notes, problem = flows.recorder.build_checked(rec["events"], lane=LANE, flow_id="biz-a.news.read",
                                                         params={"count": 3})
    assert problem is None, problem
    defn = parse_definition(draft)
    loop = defn.steps[-1]
    assert loop.type == "for_each" and loop.count == "count" and loop.steps[0].url == "${vars.item.url}"
    assert defn.outputs == {"articles": "article"} and defn.effective_effect(owner_saved=False)[0] == Effect.READ
    assert defn.steps[1].type == "extract" and defn.steps[1].checked
    assert defn.steps[1].count == "count"  # the list reads as many as the loop takes, not all it could
    required = sorted(n for n, f in defn.steps[1].fields.items() if f.required)
    assert required == ["title", "url"]  # what the visits need: the other fields are not what the flow returns


async def test_a_field_is_added_by_pointing_and_renamed_or_dropped(node: Any) -> None:
    _lanes, policy, token, flows = node
    flows.recorder.start(LANE)
    shot = await open_page(policy, token, f"{NEWS}/")
    rl = ctx(policy, token, "flow_record_list")
    await record_tools.flow_record_list(rl, on=LANE, ref=ref_of(shot, '"Story 0"'), name="articles")
    out = await record_tools.flow_record_list(rl, on=LANE, name="articles", fields={"title": "headline"})
    assert "headline" in out["fields"] and "title" not in out["fields"]
    with pytest.raises(InvalidRequest):
        await record_tools.flow_record_list(rl, on=LANE, name="articles", fields={"nothing": "x"})


async def test_it_needs_a_recording_and_reads_only(node: Any) -> None:
    lanes, policy, token, flows = node
    shot = await open_page(policy, token, f"{NEWS}/")
    with pytest.raises(NotFound, match="flow_record_start"):
        await record_tools.flow_record_list(ctx(policy, token, "flow_record_list"), on=LANE, ref=ref_of(shot, "Story 0"))
    flows.recorder.start(LANE)
    async with lanes.using(LANE, principal_kind="human") as page:
        before = (page.driver.url, page.driver.version)
    await record_tools.flow_record_list(ctx(policy, token, "flow_record_list"), on=LANE, ref=ref_of(shot, "Story 0"))
    async with lanes.using(LANE, principal_kind="human") as page:
        assert (page.driver.url, page.driver.version) == before


def test_a_link_that_only_went_somewhere_is_recorded_as_a_visit(tmp_path: Any) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    events = [{"action": "navigate", "url": f"{NEWS}/", "ok": True},
              {"action": "click", "url": f"{NEWS}/c/world", "from": f"{NEWS}/", "ok": True, "wrote": False,
               "locator": {"role": "link", "name": "World"}},
              {"action": "click", "url": f"{NEWS}/c/world", "from": f"{NEWS}/c/world", "ok": True, "wrote": True,
               "locator": {"role": "button", "name": "Follow"}}]
    draft, _notes, _ = rec.build_checked(events, lane=LANE, params={"category": "world"})
    assert draft["steps"][0] == {"type": "navigate", "url": f"{NEWS}/c/${{category}}"}  # the home page's load merged
    assert draft["steps"][-1]["type"] == "click"  # a button that sent a write stays a click
    assert draft["params"]["properties"]["category"]["examples"] == ["world"]


def _invoices() -> dict[str, Any]:
    return {"action": "list", "name": "invoices", "url": f"{NEWS}/billing", "kind": "list", "count": 3,
            "items": {"role": "row", "within": {"role": "table", "name": "Invoices"}},
            "fields": {"number": {"locator": {"role": "cell", "nth": 0}, "read": "text"},
                       "url": {"locator": {"role": "link"}, "attr": "href", "format": "uri"}},
            "present": {"number": 1.0, "url": 1.0}}


def test_a_click_on_an_items_link_that_stays_on_the_page_becomes_a_loop_of_visits(tmp_path: Any) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    click = {"action": "click", "url": f"{NEWS}/billing", "from": f"{NEWS}/billing", "ok": True, "wrote": False,
             "locator": {"role": "link", "name": "Download", "within": {"role": "row", "nth": 1}}}
    events = [{"action": "navigate", "url": f"{NEWS}/billing", "ok": True}, _invoices(), click, dict(click)]
    draft, notes, problem = rec.build_checked(events, lane=LANE)
    assert problem is None
    defn = parse_definition(draft)
    loop = defn.steps[-1]
    assert loop.type == "for_each" and [s.url for s in loop.steps] == ["${vars.item.url}"]
    assert defn.effective_effect(owner_saved=False)[0] == Effect.READ and any("download" in n for n in notes)


def test_a_list_with_a_next_link_reads_its_pages_and_a_number_caps_it(tmp_path: Any) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    ev = {**_invoices(), "next": {"role": "link", "name": "Next"}}
    draft, _, _ = rec.build_checked([{"action": "navigate", "url": f"{NEWS}/billing", "ok": True}, ev], lane=LANE,
                                    params={"count": 12})
    step = parse_definition(draft).steps[1]
    assert step.more is not None and step.more.next.name == "Next" and step.count == "count"
    assert draft["params"]["properties"]["count"]["default"] == 12


def test_a_search_sent_with_get_is_a_visit_whose_address_carries_the_typed_word(tmp_path: Any) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    box = {"role": "searchbox", "name": "Search stories"}
    events = [{"action": "navigate", "url": f"{NEWS}/", "ok": True},
              {"action": "type", "text": "harbour", "locator": box, "ok": True, "state_after": {"value": "harbour"}},
              {"action": "click", "url": f"{NEWS}/search?q=harbour", "from": f"{NEWS}/", "ok": True, "wrote": False,
               "locator": {"role": "button", "name": "Search"}}]
    draft, _notes, _ = rec.build_checked(events, lane=LANE, params={"q": "harbour"})
    assert [s["type"] for s in draft["steps"]] == ["navigate", "navigate"]
    assert draft["steps"][-1]["url"] == f"{NEWS}/search?q=${{q}}" and draft["effect"] == "read"
    assert parse_definition(draft).effective_effect(owner_saved=False)[0] == Effect.READ


def test_a_list_marked_on_the_page_already_open_loads_that_page_first(tmp_path: Any) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    events = [_invoices(), {"action": "navigate", "url": f"{NEWS}/billing", "ok": True}]
    draft, notes, _ = rec.build_checked(events, lane=LANE)
    assert [s["type"] for s in draft["steps"]] == ["navigate", "extract"]  # and the load after it, which read nothing, went
    assert draft["steps"][0]["url"] == f"{NEWS}/billing" and any("read nothing" in n for n in notes)


async def test_each_on_an_items_page_needs_no_ref_and_takes_a_field_with_it(node: Any) -> None:
    _lanes, policy, token, flows = node
    flows.recorder.start(LANE)
    shot = await open_page(policy, token, f"{NEWS}/")
    rl = ctx(policy, token, "flow_record_list")
    await record_tools.flow_record_list(rl, on=LANE, ref=ref_of(shot, '"Story 1"'), name="articles")
    item = await open_page(policy, token, f"{NEWS}/a/1")
    out = await record_tools.flow_record_list(rl, on=LANE, each=True)
    assert out["list"] == "article" and "title" in out["fields"]
    out = await record_tools.flow_record_list(rl, on=LANE, each=True, ref=ref_of(item, '"Writer 1"'), field="writer")
    assert "writer" in out["fields"]


def _download(n: int, **over: Any) -> dict[str, Any]:
    return {"action": "click", "url": f"{NEWS}/billing", "from": f"{NEWS}/billing", "ok": True, "wrote": False,
            "sent": True, "no_document": True,
            "locator": {"role": "link", "name": "Download", "within": {"role": "row", "nth": n}}, **over}


def test_links_that_downloaded_before_the_list_was_marked_become_a_loop_of_visits(tmp_path: Any) -> None:
    """The agent clicked each invoice's Download, then marked the list (the real browser's u04 session): the flow
    visits every item's link, a read, instead of three fixed clicks that ask the owner on every run."""
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    events = [{"action": "navigate", "url": f"{NEWS}/billing", "ok": True}, _download(1), _download(2),
              _download(3), _invoices()]
    draft, notes, problem = rec.build_checked(events, lane=LANE)
    assert problem is None
    defn = parse_definition(draft)
    assert [s.type for s in defn.steps] == ["navigate", "extract", "for_each"]
    assert [s.url for s in defn.steps[-1].steps] == ["${vars.item.url}"]
    assert defn.effective_effect(owner_saved=False)[0] == Effect.READ
    assert any("3 click(s)" in n and "downloaded" in n for n in notes)


@pytest.mark.parametrize("why,click", [
    ("it loaded a page", _download(1, no_document=False)),
    ("it sent a write", _download(1, wrote=True)),
    ("it is no item's", _download(1, locator={"role": "link", "name": "Download all"})),
])
def test_a_click_before_a_list_stays_a_click_unless_it_downloaded_from_an_item(tmp_path: Any, why: str,
                                                                              click: dict[str, Any]) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    events = [{"action": "navigate", "url": f"{NEWS}/billing", "ok": True}, click, _invoices()]
    draft, _notes, _problem = rec.build_checked(events, lane=LANE)
    assert [s["type"] for s in draft["steps"]][-2:] == ["click", "extract"], why


def test_clicks_that_downloaded_with_no_list_marked_say_what_they_cost_and_the_fix(tmp_path: Any) -> None:
    """The real browser's u04, pass 2: three Download clicks, no list marked; the stop's notes said nothing."""
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    events = [{"action": "navigate", "url": f"{NEWS}/billing", "ok": True}, _download(1), _download(2), _download(3)]
    draft, notes, _problem = rec.build_checked(events, lane=LANE)
    assert [s["type"] for s in draft["steps"]].count("click") == 3
    assert any("3 click(s) downloaded" in n and "flow_record_list" in n for n in notes)
    marked = [*events, _invoices()]
    _draft, notes, _problem = rec.build_checked(marked, lane=LANE)
    assert not any("stay clicks" in n for n in notes)  # made a loop of visits: nothing to say


SHOP = f"{NEWS}/shop"


def _choose(name: str, option: str, value: str | None, **over: Any) -> dict[str, Any]:
    """A choice in one of the shop's menus, as the real browser records it (node.flow_recorder.record_act)."""
    return {"action": "select", "url": SHOP, "from": SHOP, "ok": True, "wrote": False, "sent": False,
            "option": option, "choice": {"name": name, "value": value},
            "locator": {"role": "combobox", "name": name.capitalize()},
            "state_after": {"attributes": {"name": name}, "value": option}, **over}


def _products(url: str = f"{SHOP}?cat=lamp&sort=price_asc") -> dict[str, Any]:
    return {"action": "list", "name": "products", "url": url, "kind": "list",
            "count": 8, "items": {"role": "listitem", "within": {"role": "list", "name": "Products"}},
            "fields": {"name": {"locator": {"role": "heading"}, "read": "text"},
                       "price": {"locator": {"role": "paragraph"}, "read": "text"}},
            "present": {"name": 1.0, "price": 1.0}}


@pytest.mark.parametrize("how", ["show", "navigate"])
def test_menu_choices_the_next_address_carries_become_part_of_the_visit(tmp_path: Any, how: str) -> None:
    """The real browser's u03: Haiku chose the category and the sort in the shop's menus, then went to the filtered
    address (pressing Show, a GET form, or by browser_navigate). Both choices were kept as select steps, which
    count as input, so every run asked the owner. The address carries them: the flow only visits it and reads."""
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    filtered = f"{SHOP}?cat=lamp&sort=price_asc"
    go = ({"action": "click", "url": filtered, "from": SHOP, "ok": True, "wrote": False, "sent": True,
           "locator": {"role": "button", "name": "Show"}} if how == "show" else
          {"action": "navigate", "url": filtered, "ok": True})
    events = [{"action": "navigate", "url": SHOP, "ok": True}, _choose("cat", "Lamps", "lamp"),
              _choose("sort", "Price, low to high", "price_asc"), go, _products()]
    draft, notes, problem = rec.build_checked(events, lane=LANE, params={"cat": "lamp"})
    assert problem is None
    assert [s["type"] for s in draft["steps"]] == ["navigate", "extract"]
    assert draft["steps"][0]["url"] == f"{SHOP}?cat=${{cat}}&sort=price_asc"
    assert draft["effect"] == "read" and any("became part of the address" in n for n in notes)
    assert parse_definition(draft).effective_effect(owner_saved=False)[0] == Effect.READ


@pytest.mark.parametrize("why,choice", [
    ("the address has no such field", _choose("layout", "Grid", "grid")),
    ("the address holds another value", _choose("sort", "Newest", "new")),
    ("the menu has no name and its value is not in the address", _choose("", "Large", "xl", choice={})),
])
def test_a_menu_choice_the_address_does_not_carry_stays_a_step(tmp_path: Any, why: str, choice: dict[str, Any]) -> None:
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    if why.startswith("the menu has no name"):
        choice["state_after"] = {"attributes": {}, "value": "Large"}
    events = [{"action": "navigate", "url": SHOP, "ok": True}, _choose("cat", "Lamps", "lamp"), choice,
              {"action": "navigate", "url": f"{SHOP}?cat=lamp&sort=price_asc", "ok": True}, _products()]
    draft, _notes, _problem = rec.build_checked(events, lane=LANE)
    kinds = [s["type"] for s in draft["steps"]]
    assert kinds.count("select") == 1, why  # the category went into the address; this one did not
    assert next(s for s in draft["steps"] if s["type"] == "select")["option"] == choice["option"]
    assert parse_definition(draft).effective_effect(owner_saved=False)[0] != Effect.READ


def test_a_menu_that_opens_its_own_filtered_address_is_a_visit(tmp_path: Any) -> None:
    """A menu whose choice loads the page at once (onchange): the address it opened carries the choice."""
    rec = Recorder(RunnerStore(tmp_path / "r.db"))
    events = [{"action": "navigate", "url": SHOP, "ok": True},
              _choose("cat", "Lamps", "lamp", url=f"{SHOP}?cat=lamp", sent=True), _products(f"{SHOP}?cat=lamp")]
    draft, _notes, problem = rec.build_checked(events, lane=LANE)
    assert problem is None and [s["type"] for s in draft["steps"]] == ["navigate", "extract"]
    assert draft["steps"][0]["url"] == f"{SHOP}?cat=lamp" and draft["effect"] == "read"


DELFI = Path(__file__).resolve().parents[1] / "fixtures" / "outlines" / "delfi_en_business.txt"
DELFI_URL = "https://www.delfi.lt/en/business/"


def test_a_section_split_into_unnamed_blocks_is_one_list():
    """The real-site task w10: Delfi's English section lists its stories as articles in blocks of five that nothing
    names (a saved copy of the page's outline, three of its ten blocks). Each block alone was refused, as `article
    within main` reads more than the block, so no list was found and the agent was told the article "is not the only
    one on the page". The blocks are siblings of one shape: one list of all of them."""
    from openajar.runner.listpropose import propose
    from openajar.runner.siteapis.discover import discover

    outline = DELFI.read_text()
    cands = discover(outline.replace("-> /", "-> https://www.delfi.lt/"), DELFI_URL)["candidates"]
    assert [(c["items"], c["count"]) for c in cands] == [({"role": "article", "within": {"role": "main"}}, 15)]
    got = propose(outline, DELFI_URL, "e215")  # the third story's headline link
    assert got["kind"] == "list" and got["count"] == 15
    assert got["fields"]["title"]["locator"] == {"role": "heading"}  # not the "Business" label every story shows
    assert got["first"]["title"].startswith("Rising fuel prices expected")  # the story pointed at
    assert got["fields"]["url"] == {"locator": {"role": "link", "nth": 0}, "attr": "href", "format": "uri"}
    assert not any(f.get("read") and f["locator"] == {"role": "link", "nth": 0} for f in got["fields"].values())


def test_a_record_that_repeats_but_forms_no_list_is_refused_plainly():
    """When the blocks are not one list (one sits elsewhere), the refusal says that no list was found, what was looked
    for, and what to try, instead of reading the page as one article that "is not the only one on the page"."""
    from openajar.runner.listpropose import propose

    lines = DELFI.read_text().splitlines()
    third = [i for i, ln in enumerate(lines) if ln == "          - generic:"][2]
    block_end = next(i for i in range(third + 1, len(lines)) if not lines[i].startswith("           "))
    moved = lines[:third] + ["          - generic:"] + ["  " + ln for ln in lines[third:block_end]] + lines[block_end:]
    with pytest.raises(InvalidRequest) as e:
        propose("\n".join(moved), DELFI_URL, "e215")
    msg = e.value.message
    assert msg.startswith("no list was found around that element") and "15 article elements" in msg
    assert "looked for a list, a table, or items of one shape" in msg and "article within main" in msg
    assert "not the only one" not in msg and "—" not in msg
