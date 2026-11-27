"""browser_find and browser_inspect (openajar.node.debug_tools) over the dev node's fake site, on its
/settings page (openajar.dev.debugpage): what they say about a covered button, a hidden one, two
buttons with one name and a password field; the hard cap on what a large page returns; the grant and
lane checks; the untrusted label; and the vault scrub on what reaches the agent."""

from __future__ import annotations

import json
from typing import Any

import pytest
from mcp import Client
from test_policy_support import Clock
from test_vault_support import PASSWORD, make_vault, private_home

from openajar.core.errors import HumanInControl, InvalidRequest, PolicyDenied, RefNotFound
from openajar.core.models import AccountRef, Effect, LaneSpec
from openajar.core.runtime import Runtime
from openajar.dev.debugpage import SETTINGS_URL
from openajar.dev.lanes import DevLaneManager
from openajar.dev.web import DevInteraction, new_tab
from openajar.mcp.registry import build_mcp
from openajar.mcp.toolsets import toolset_of
from openajar.node import debug_tools
from openajar.node import tools as node_tools
from openajar.policy.scrub import REDACTED
from openajar.policy.service import PolicyService
from openajar.runner.fakes import BASE, El

LANE = "biz-a/social"
BIG_URL = f"{BASE}/big"


def big_page(site: Any, driver: Any) -> El:
    """A page far larger than any result may be: 400 long-named buttons in 40 sections."""
    main = El("main", "Big")
    for s in range(40):
        section = El("region", f"Section {s} " + "with a long name " * 4)
        section.add(*(El("button", f"Save item {s}-{i} " + "and more words " * 6) for i in range(10)))
        main.add(section)
    return El("document", "Big").add(main)


@pytest.fixture
async def node(tmp_path: Any) -> Any:
    lanes = DevLaneManager(make_page=new_tab)
    runtime = Runtime(interaction=DevInteraction())
    runtime.register("lanes", lanes)
    policy = PolicyService(tmp_path / "policy", runtime=runtime, clock=Clock())
    runtime.register("policy", policy)
    await lanes.create(LaneSpec(id=LANE, account=AccountRef(site="social", handle="@biza.coffee")))
    _, token = policy.issue(subject={"id": "reader"}, workspaces=["biz-a"], ceiling=Effect.READ)
    async with lanes.using(LANE, principal_kind="human") as page:
        page.driver.site.route(BIG_URL, big_page)
    yield lanes, policy, token
    await lanes.shutdown()


def ctx_of(policy: Any, token: str, tool: str) -> Any:
    return policy.context_for_token(token, tool=tool, lane_id=LANE)


async def open_settings(policy: Any, token: str, url: str = SETTINGS_URL) -> None:
    await node_tools.browser_navigate(ctx_of(policy, token, "browser_navigate"), on=LANE, url=url)


async def find(policy: Any, token: str, **kw: Any) -> dict[str, Any]:
    return await debug_tools.browser_find(ctx_of(policy, token, "browser_find"), on=LANE, **kw)


async def inspect(policy: Any, token: str, ref: str) -> dict[str, Any]:
    return await debug_tools.browser_inspect(ctx_of(policy, token, "browser_inspect"), on=LANE, ref=ref)


async def ref_of(policy: Any, token: str, **kw: Any) -> str:
    line = (await find(policy, token, **kw))["matches"][0]
    return line.split("[ref=")[1].split("]")[0]


# ---- browser_find ----

async def test_find_counts_and_lists_matches_one_line_each(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    out = await find(policy, token, name="save")
    assert out["count"] == 2
    assert out["matches"] == ['button "Save" [ref=e2] within region "Profile"',
                              'button "Save" [ref=e4] within region "Notifications"']
    assert out["untrusted"].startswith("page data:")
    inside = await find(policy, token, role="button", within="Notifications")
    assert inside["matches"] == ['button "Save" [ref=e4] within region "Notifications"']
    by_ref = await find(policy, token, role="button", within="e8")
    assert by_ref["count"] == 0
    assert (await find(policy, token, text="uses cookies"))["matches"] == ['text "This site uses cookies."']


async def test_find_with_a_locator_explains_an_ambiguity_and_what_tells_them_apart(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    out = await find(policy, token, locator={"role": "button", "name": "Save"})
    assert (out["count"], out["found"]) == (2, False)
    assert out["explain"]["status"] == "ambiguous"
    assert out["explain"]["apart"][0].startswith('within region "Profile"')
    assert 'attr data-testid="save-profile"' in out["explain"]["apart"][1]
    one = await find(policy, token, locator={"role": "button", "name": "Save", "within": {"role": "region",
                                                                                         "name": "Profile"}})
    assert one["found"] is True and "explain" not in one and one["matches"][0].startswith('button "Save" [ref=e2]')


async def test_find_with_a_locator_that_matches_nothing_says_where_it_stopped_and_offers_candidates(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    out = await find(policy, token, locator={"role": "button", "name": "Publish", "within": {"role": "region",
                                                                                            "name": "Profile"}})
    assert out["count"] == 0 and out["explain"]["status"] == "no_name"
    assert out["explain"]["text"] == '1 button within region "Profile", none named "Publish": "Save"'
    assert out["candidates"][0] == {"ref": "e2", "text": 'button "Save" within region "Profile"',
                                    "why": "same role, same anchor"}
    gone = await find(policy, token, locator={"role": "button", "name": "Save", "within": {"role": "region",
                                                                                          "name": "Billing"}})
    assert gone["explain"]["status"] == "anchor_not_found"
    assert 'none named "Billing": "Profile", "Notifications", "Security"' in gone["explain"]["text"]


async def test_find_on_a_large_page_stays_under_its_cap(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token, BIG_URL)
    for kw in ({"role": "button"}, {"name": "Save"}, {"locator": {"role": "button", "name": "Publish"}},
               {"locator": {"role": "button", "name": "Save item", "match": "contains"}}):
        out = await find(policy, token, **kw)
        size = len(json.dumps(out, ensure_ascii=False))
        assert size <= debug_tools.FIND_MAX_CHARS, (kw, size)
        assert len(out.get("matches", [])) <= debug_tools.MAX_MATCHES
    listed = await find(policy, token, role="button")
    assert listed["count"] == 400 and listed["more"].startswith("390 more")


async def test_find_refuses_what_it_cannot_search_for(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    for bad in ({}, {"role": "Button!"}, {"locator": {"role": "button", "name": "${caption}"}},
                {"locator": {"ref": "e2"}}, {"locator": {"role": "button"}, "name": "x"}, {"name": "x" * 500}):
        with pytest.raises(InvalidRequest):
            await find(policy, token, **bad)
    with pytest.raises(RefNotFound):
        await find(policy, token, role="button", within="e99")


# ---- browser_inspect ----

async def test_inspect_says_what_covers_a_button_and_what_closes_it(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    out = await inspect(policy, token, await ref_of(policy, token, locator={
        "role": "button", "name": "Save", "within": {"role": "region", "name": "Profile"}}))
    assert out["visible"] is True and out["enabled"] is True and out["clickable"] is False
    assert out["covered_by"]["text"] == 'dialog "Cookies"'
    assert out["covered_by"]["close"]["ref"] == "e8"
    assert out["why"] == 'covered by dialog "Cookies": a click lands on it, not here (close it with e8)'
    assert out["box"] == [48, 152, 120, 32]
    assert out["locator"] == {"role": "button", "name": "Save", "within": {"role": "region", "name": "Profile"}}
    assert out["locator_text"] == 'button "Save" within region "Profile"'
    other = await inspect(policy, token, "e4")
    assert other["clickable"] is True and "covered_by" not in other and "why" not in other


async def test_inspect_says_why_an_element_is_not_visible(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    zero = await inspect(policy, token, await ref_of(policy, token, name="Show password"))
    assert (zero["visible"], zero["why"]) == (False, "zero size")
    faded = await inspect(policy, token, await ref_of(policy, token, name="Delete account"))
    assert faded["visible"] is False and faded["enabled"] is False
    assert faded["why"] == 'transparent: opacity 0 on group "Danger zone"'


async def test_inspect_never_shows_a_password(node: Any) -> None:
    lanes, policy, token = node
    await open_settings(policy, token)
    async with lanes.using(LANE, principal_kind="human") as page:
        page.driver.values["password"] = "hunter2-secret"
        page.driver.values["display_name"] = "Acme Bakery"
    pw = await inspect(policy, token, await ref_of(policy, token, name="Password"))
    assert pw["value"] == "(not shown: a password or code field)"
    assert "hunter2-secret" not in json.dumps(pw)
    name = await inspect(policy, token, await ref_of(policy, token, name="Display name"))
    assert name["value"] == "Acme Bakery"
    snap = await node_tools.browser_snapshot(ctx_of(policy, token, "browser_snapshot"), on=LANE)
    assert "hunter2-secret" not in snap and "Acme Bakery" in snap


async def test_inspect_a_stale_or_wrong_ref(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token)
    with pytest.raises(RefNotFound):
        await inspect(policy, token, "e99")
    with pytest.raises(InvalidRequest):
        await inspect(policy, token, "the save button")


async def test_inspect_stays_under_its_cap(node: Any) -> None:
    _, policy, token = node
    await open_settings(policy, token, BIG_URL)
    out = await inspect(policy, token, "e1")
    assert len(json.dumps(out, ensure_ascii=False)) <= debug_tools.INSPECT_MAX_CHARS


# ---- the rules ----

async def test_a_lane_outside_the_grant_and_a_person_in_control_stop_them(node: Any) -> None:
    lanes, policy, token = node
    with pytest.raises(PolicyDenied):
        await debug_tools.browser_find(policy.context_for_token(token, tool="browser_find"), on="biz-b/social",
                                       role="button")
    with pytest.raises(PolicyDenied):
        await debug_tools.browser_inspect(policy.context_for_token(token, tool="browser_inspect"), on="biz-b/social",
                                          ref="e1")
    await lanes.take_control(LANE, by="owner")
    with pytest.raises(HumanInControl):
        await find(policy, token, role="button")


async def test_what_they_return_is_labelled_untrusted(node: Any, monkeypatch: Any) -> None:
    _, policy, token = node
    labelled: list[tuple[str, Any]] = []
    monkeypatch.setattr(debug_tools, "label_page_text", lambda ctx, tool, url=None: labelled.append((tool, url)))
    await open_settings(policy, token)
    await find(policy, token, role="button")
    await inspect(policy, token, "e2")
    assert labelled == [("browser_find", SETTINGS_URL), ("browser_inspect", SETTINGS_URL)]


async def test_vault_values_never_reach_the_agent(tmp_path: Any) -> None:
    vault = make_vault(private_home(tmp_path))
    await vault.add_entry(name="sh", kind="password", domain="example.org", lanes=[LANE], secret=PASSWORD)
    lanes = DevLaneManager(make_page=new_tab)
    await lanes.create(LaneSpec(id=LANE))
    runtime = Runtime(config=lanes.config, lanes=lanes, interaction=DevInteraction(), vault=vault)
    async with lanes.using(LANE, principal_kind="human") as page:
        await page.driver.navigate(SETTINGS_URL)
        page.driver.values["display_name"] = PASSWORD  # a vault value typed into a plain field
    async with Client(build_mcp(runtime, [debug_tools.tool_specs, node_tools.tool_specs])) as c:
        await c.call_tool("browser_snapshot", {"on": LANE})
        found = await c.call_tool("browser_find", {"on": LANE, "name": "Display"})
        inspected = await c.call_tool("browser_inspect", {"on": LANE, "ref": "e1"})
    for result in (found, inspected):
        text = "\n".join(b.text for b in result.content if b.type == "text")
        assert not result.is_error and PASSWORD not in text
    assert REDACTED in "\n".join(b.text for b in inspected.content if b.type == "text")
    await lanes.shutdown()


def test_they_are_reads_in_the_devtools_toolset_with_plain_descriptions() -> None:
    specs = debug_tools.tool_specs(Runtime())
    assert [s.name for s in specs] == ["browser_find", "browser_inspect"]
    for spec in specs:
        assert spec.effect is Effect.READ and toolset_of(spec) == "devtools"
        description = spec.description or spec.handler.__doc__ or ""
        assert "—" not in description and "characters" in description and "screenshot" in description
