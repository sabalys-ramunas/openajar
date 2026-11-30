"""flow_probe (openajar.runner.probe) over the dev node's /settings page: per step, resolves (and
which alternate), not found, ambiguous, or cannot tell yet; never an action on the page; hidden params
and vault values never in what it returns; the caller's grant on the flow and the browser; the cap."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from test_policy_support import Clock

from openajar.core.errors import InvalidRequest, NotFound, PolicyDenied
from openajar.core.locator import Locator
from openajar.core.models import AccountRef, Effect, LaneSpec
from openajar.core.runtime import Runtime
from openajar.dev.debugpage import SETTINGS_URL
from openajar.dev.lanes import DevLaneManager
from openajar.dev.web import DevInteraction, new_tab
from openajar.mcp.toolsets import toolset_of
from openajar.node import tools as node_tools
from openajar.node.locate import Outline
from openajar.policy.service import PolicyService
from openajar.runner import probe
from openajar.runner.flows import FlowService
from openajar.runner.store import RunnerStore
from openajar.runner.tools import tool_specs as runner_specs

LANE = "biz-a/social"
SECRET = "Quince-Tart-77"  # a hidden param's value: never in a result
PROFILE = {"role": "region", "name": "Profile"}


def settings_flow(**over: Any) -> dict[str, Any]:
    flow = {
        "id": "biz-a.social.settings", "title": "Rename the profile", "lane": LANE, "effect": "commit",
        "domain": "social.example",
        "params": {"type": "object", "properties": {
            "display_name": {"type": "string"},
            "section": {"type": "string", "show": True},
        }},
        "steps": [
            {"type": "navigate", "url": SETTINGS_URL},
            {"type": "fill", "locator": {"role": "textbox", "name": "Display name", "within": PROFILE},
             "param": "display_name"},
            {"type": "wait_for", "state": "any", "locator": {"role": "region", "name": "${section}"}},
            {"type": "click", "locator": {"role": "button", "name": "Publish", "within": PROFILE}},
            {"type": "click", "locator": {"role": "button", "name": "Save"}},
            {"type": "readback", "locator": {"role": "textbox", "name": "Display name"},
             "condition": {"kind": "value", "equals": "${display_name}"}},
        ],
    }
    flow.update(over)
    return flow


@pytest.fixture
async def node(tmp_path: Any) -> Any:
    lanes = DevLaneManager(make_page=new_tab)
    runtime = Runtime(interaction=DevInteraction())
    runtime.register("lanes", lanes)
    flows = FlowService(RunnerStore(tmp_path / "runner.db"))
    runtime.register("flows", flows)
    policy = PolicyService(tmp_path / "policy", runtime=runtime, clock=Clock())
    runtime.register("policy", policy)
    for lane in (LANE, "biz-b/social"):
        await lanes.create(LaneSpec(id=lane, account=AccountRef(site="social", handle="@biza.coffee")))
    _, token = policy.issue(subject={"id": "reader"}, workspaces=["biz-a"], ceiling=Effect.READ)
    flows.save(flows.parse(settings_flow()), by={"kind": "agent", "id": "t"})
    flows.save(flows.parse(settings_flow(id="biz-b.social.settings", lane="biz-b/social")), by={"kind": "agent", "id": "t"})
    yield lanes, policy, token, flows
    await lanes.shutdown()


def ctx_of(policy: Any, token: str, tool: str = "flow_probe") -> Any:
    return policy.context_for_token(token, tool=tool, lane_id=LANE)


async def open_settings(policy: Any, token: str) -> None:
    await node_tools.browser_navigate(ctx_of(policy, token, "browser_navigate"), on=LANE, url=SETTINGS_URL)


def by_step(out: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["step"]: row for row in out["steps"]}


async def test_each_step_says_whether_it_matches_this_page(node: Any) -> None:
    lanes, policy, token, _ = node
    await open_settings(policy, token)
    async with lanes.using(LANE, principal_kind="human") as page:
        before = (page.driver.url, page.driver.version, dict(page.driver.values))
    out = await probe.flow_probe(ctx_of(policy, token), name="biz-a.social.settings",
                                 params={"display_name": SECRET, "section": "Security"})
    rows = by_step(out)
    assert rows["0"]["status"] == "here"
    assert rows["1"] == {"step": "1", "type": "fill", "locator": 'textbox "Display name" within region "Profile"',
                         "status": "resolves", "matched": 0, "ref": "e1"}
    assert rows["2"]["status"] == "resolves" and rows["2"]["locator"] == 'region "${section}"'
    assert rows["3"]["status"] == "not_found"
    assert rows["3"]["why"] == '1 button within region "Profile", none named "Publish": "Save"'
    assert rows["4"]["status"] == "cannot_tell" and rows["4"]["why"] == "after step 3 (click), which may change the page"
    assert out["summary"] == {"here": 1, "resolves": 2, "not_found": 1, "cannot_tell": 2}
    async with lanes.using(LANE, principal_kind="human") as page:  # nothing was clicked, typed or loaded
        assert (page.driver.url, page.driver.version, dict(page.driver.values)) == before


async def test_a_hidden_param_never_appears_but_a_shown_one_may(node: Any) -> None:
    _, policy, token, _ = node
    await open_settings(policy, token)
    flow = settings_flow(steps=[
        {"type": "click", "locator": {"role": "button", "name": "${display_name}"}},
        {"type": "wait_for", "state": "any", "locator": {"role": "region", "name": "${section}"}},
    ])
    out = await probe.flow_probe(ctx_of(policy, token), definition=flow,
                                 params={"display_name": "Save", "section": "Notifications"})
    text = json.dumps(out)
    assert out["steps"][0]["locator"] == 'button "${display_name}"'
    assert out["steps"][0]["status"] == "ambiguous"
    assert '"Save"' not in text and "${display_name}" in text  # the page's "Save" is the hidden value: scrubbed
    assert out["steps"][1]["status"] == "cannot_tell"


async def test_a_step_that_needs_a_param_or_a_saved_value_cannot_be_told(node: Any) -> None:
    _, policy, token, _ = node
    await open_settings(policy, token)
    flow = settings_flow(steps=[
        {"type": "wait_for", "state": "any", "locator": {"role": "region", "name": "${section}"}},
        {"type": "wait_for", "state": "any", "locator": {"role": "region", "name": "${vars.last.name}"}},
    ])
    rows = (await probe.flow_probe(ctx_of(policy, token), definition=flow))["steps"]
    assert rows[0]["why"] == "needs the param section: pass it in params to probe this step"
    assert rows[1]["why"] == "needs ${vars.last.name}, which the run saves on its way: probe it in a run"


async def test_a_navigation_elsewhere_stops_what_can_be_told(node: Any) -> None:
    _, policy, token, _ = node
    await node_tools.browser_navigate(ctx_of(policy, token, "browser_navigate"), on=LANE,
                                      url="https://social.example/")
    rows = (await probe.flow_probe(ctx_of(policy, token), name="biz-a.social.settings"))["steps"]
    assert rows[0]["status"] == "navigates"
    assert {r["status"] for r in rows[1:]} == {"cannot_tell"}
    later = await probe.flow_probe(ctx_of(policy, token), name="biz-a.social.settings", from_step="4")
    assert [r["step"] for r in later["steps"]] == ["4", "5"]


async def test_alternates_are_tried_only_when_the_primary_is_not_found() -> None:
    """A step's alternates (the rescue format's `alternates`) count as a run counts them: matched n."""
    outline = Outline.parse('- region "Profile" [ref=e1]:\n  - button "Save" [ref=e2]\n'
                            '- region "More" [ref=e3]:\n  - button "Save" [ref=e4]')

    class Driver:
        async def read_state(self, loc: Locator) -> Any:
            from openajar.node.locate import facts_from_outline
            f = facts_from_outline(outline, loc)
            return SimpleNamespace(count=f.count, found=f.found, attributes={})

    p = probe._Probe(Driver(), outline, "https://x/", {"vars": {}}, set())
    step = SimpleNamespace(type="click", locator=Locator(role="button", name="Publish"),
                           alternates=[{"role": "link", "name": "Save"},
                                       {"role": "button", "name": "Save", "within": {"role": "region", "name": "More"}}])
    row = await p.locator(step)
    assert (row["status"], row["matched"], row["ref"]) == ("resolves", 2, "e4")
    ambiguous = SimpleNamespace(type="click", locator=Locator(role="button", name="Save"),
                                alternates=[{"role": "button", "name": "Save", "within": {"role": "region", "name": "More"}}])
    assert (await p.locator(ambiguous))["status"] == "ambiguous"


async def test_the_grant_decides_which_flows_and_browsers_it_reads(node: Any) -> None:
    _, policy, token, _ = node
    with pytest.raises(NotFound):  # a flow on a browser outside the grant is not there
        await probe.flow_probe(ctx_of(policy, token), name="biz-b.social.settings")
    with pytest.raises(PolicyDenied):
        await probe.flow_probe(policy.context_for_token(token, tool="flow_probe"),
                               definition=settings_flow(id="biz-b.social.x", lane="biz-b/social"))
    with pytest.raises(InvalidRequest):
        await probe.flow_probe(ctx_of(policy, token), name="biz-a.social.settings", on="biz-a/shop")
    for bad in ({}, {"name": "biz-a.social.settings", "definition": settings_flow()},
                {"name": "biz-a.social.settings", "from_step": "three"},
                {"name": "biz-a.social.settings", "params": ["x"]}):
        with pytest.raises(InvalidRequest):
            await probe.flow_probe(ctx_of(policy, token), **bad)
    with pytest.raises(PolicyDenied):
        await probe.flow_probe(ctx_of(policy, token), name="connector.social.post")


async def test_a_long_flow_stays_under_its_cap(node: Any) -> None:
    _, policy, token, _ = node
    await open_settings(policy, token)
    steps = [{"type": "wait_for", "state": "any", "label": f"look {i}",
              "locator": {"role": "button", "name": f"Nothing like this {i} " + "with a long name " * 8}}
             for i in range(60)]
    out = await probe.flow_probe(ctx_of(policy, token), definition=settings_flow(steps=steps))
    assert len(json.dumps(out, ensure_ascii=False)) <= probe.PROBE_MAX_CHARS
    assert len(out["steps"]) <= probe.MAX_ROWS and "pass from_step" in out["more"]


def test_it_is_a_read_in_the_flows_toolset() -> None:
    [spec] = [s for s in runner_specs(None) if s.name == "flow_probe"]
    assert spec.effect is Effect.READ and toolset_of(spec) == "flows"
    description = spec.description or spec.handler.__doc__ or ""
    assert "—" not in description and "characters" in description and "screenshot" in description


async def test_a_saved_flows_alternate_is_named_when_it_is_what_resolves(node: Any) -> None:
    """The format's `alternates` on a saved flow (rescue.md 3.1): the probe says which one a run would use."""
    _, policy, token, flows = node
    definition = settings_flow(id="biz-a.social.alts")
    definition["steps"][3]["alternates"] = [{"role": "link", "name": "Publish", "within": PROFILE},
                                            {"role": "button", "name": "Save", "within": PROFILE}]
    flows.save(flows.parse(definition), by={"kind": "agent", "id": "t"})
    await open_settings(policy, token)
    rows = by_step(await probe.flow_probe(ctx_of(policy, token), name="biz-a.social.alts",
                                          params={"display_name": SECRET, "section": "Security"}))
    assert rows["3"]["status"] == "resolves" and rows["3"]["matched"] == 2, rows["3"]
    assert "Publish" in rows["3"]["primary"]


# ---- the task suite's d02 (2026-11-28): a count is not ambiguous, and follow looks past a navigation ----

PROFILE_URL = "https://social.example/u/biz-a"
POSTS = {"role": "article", "within": {"role": "main"}}


def posting_flow() -> dict[str, Any]:
    """d02's routine on the dev site: count the posts, open the composer, type, Post (the site says Share now),
    and read the count back on the profile."""
    return {
        "id": "biz-a.social.post", "title": "Post an update", "lane": LANE, "effect": "commit",
        "domain": "social.example",
        "params": {"type": "object", "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": PROFILE_URL},
            {"type": "wait_for", "state": "any", "locator": POSTS, "save_as": "before"},
            {"type": "navigate", "url": "https://social.example/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Write a caption..."}, "param": "text"},
            {"type": "click", "locator": {"role": "button", "name": "Post"}, "writes": True},
            {"type": "readback", "url": PROFILE_URL, "locator": POSTS,
             "condition": {"kind": "count", "changed_by": 1, "baseline": "before"}},
        ],
    }


async def on_profile_with_two_posts(lanes: Any, policy: Any, token: str) -> None:
    async with lanes.using(LANE, principal_kind="human") as page:
        page.driver.site.state["posts"].extend([{"id": "1", "caption": "Open on Sunday"},
                                                {"id": "2", "caption": "New loppers"}])
    await node_tools.browser_navigate(ctx_of(policy, token, "browser_navigate"), on=LANE, url=PROFILE_URL)


async def test_a_step_that_counts_several_matches_resolves_and_the_next_step_says_how_to_look_further(node: Any):
    lanes, policy, token, _ = node
    await on_profile_with_two_posts(lanes, policy, token)
    out = await probe.flow_probe(ctx_of(policy, token), definition=posting_flow(), params={"text": "hi"})
    rows = by_step(out)
    assert rows["0"]["status"] == "here"
    assert rows["1"]["status"] == "resolves" and rows["1"]["count"] == 2, rows["1"]  # was "ambiguous"
    assert rows["2"]["status"] == "navigates" and "follow=true" in rows["2"]["why"]
    assert {rows[k]["status"] for k in ("3", "4", "5")} == {"cannot_tell"}
    assert "follow=true" in out["next"]
    async with lanes.using(LANE, principal_kind="human") as page:  # nothing opened without follow
        assert page.driver.url == PROFILE_URL


async def test_follow_opens_each_navigation_and_finds_the_renamed_button(node: Any):
    lanes, policy, token, _ = node
    await on_profile_with_two_posts(lanes, policy, token)
    out = await probe.flow_probe(ctx_of(policy, token), definition=posting_flow(), params={"text": "hi"},
                                 follow=True)
    rows = by_step(out)
    assert rows["1"]["count"] == 2 and rows["2"]["status"] == "navigates"
    assert rows["3"]["status"] == "resolves"
    assert rows["4"]["status"] == "not_found" and '"Share"' in rows["4"]["why"], rows["4"]
    assert rows["5"]["status"] == "resolves" and rows["5"]["count"] == 2  # the readback, on the profile again
    assert "next" not in out and out["url"] == PROFILE_URL
    async with lanes.using(LANE, principal_kind="human") as page:  # it opened pages, and posted nothing
        assert page.driver.site.state["posts"][-1]["id"] == "2" and page.driver.url == PROFILE_URL


async def test_a_page_with_a_challenge_stops_the_follow(node: Any):
    from openajar.dev.web import CHALLENGE_URL

    lanes, policy, token, _ = node
    await on_profile_with_two_posts(lanes, policy, token)
    flow = posting_flow()
    flow["steps"][2]["url"] = CHALLENGE_URL
    rows = by_step(await probe.flow_probe(ctx_of(policy, token), definition=flow, params={"text": "hi"},
                                          follow=True))
    assert rows["3"]["status"] == "cannot_tell" and "captcha" in rows["3"]["why"]
