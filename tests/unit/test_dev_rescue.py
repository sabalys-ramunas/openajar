"""Rescue on `openajar dev up`, over real MCP calls with the printed agent grant, as an outside agent would
(docs/design/rescue.md 9, scenarios 1, 3, 4, 7 and 8): the dev site's switches break the seeded caption
flow (openajar.dev.breaks), and the agent fixes it with only the brief, browser_find and browser_inspect.
No screenshot is taken, and no approval step comes from a rescue anywhere (D6): the node checks each fix's
element itself, reuses a proven repair and saves it as a new version on its own. The panel's API is used only
for what is not a rescue's: a run's own start, when the node's policy asks for it, and the owner's optional
Accept."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from test_dev_up import dev_node

LANE = "biz-a/social"
FLOW = "biz-a.social.caption"


class Agent:
    """The outside agent: every tool through tools_call, and the names of the tools it called."""

    def __init__(self, client: Any):
        self.client = client
        self.called: list[str] = []

    async def call(self, tool: str, /, **args: Any) -> Any:
        self.called.append(tool)
        got = await self.client.call_tool("tools_call", {"name": tool, "arguments": args})
        text = got.content[0].text
        if got.is_error:
            return {"error": text}
        try:
            return json.loads(text)
        except ValueError:
            return {"text": text}

    async def run(self, panel: Any, caption: str, **kw: Any) -> dict[str, Any]:
        """flow_run, with the owner's yes through the panel when the run's own start asks for one (the node's
        policy for an agent's commit after it read a page: never a rescue's)."""
        out = await self.call("flow_run", name=FLOW, params={"caption": caption}, wait_seconds=20, **kw)
        assert not (out.get("status") == "waiting_approval" and out.get("rescue")), out  # a rescue never waits
        if out.get("status") == "waiting_approval":
            await panel.approve(out["approval_id"])
            out = await self.wait(out["id"])
        return out

    async def wait(self, run_id: str, until: tuple[str, ...] = ()) -> dict[str, Any]:
        import asyncio

        for _ in range(200):
            out = await self.call("run_status", id=run_id, steps=False)
            if out["status"] not in ("queued", "running") and (not until or out["status"] in until):
                return out
            await asyncio.sleep(0.1)
        raise AssertionError(f"run {run_id} did not settle: {out}")

    async def fix(self, run_id: str, **kw: Any) -> dict[str, Any]:
        out = await self.call("run_rescue", id=run_id, wait_seconds=20, **kw)
        if out.get("status") in ("queued", "running"):
            out = await self.wait(run_id)
        return out


class Panel:
    """A person signed in to the node's panel."""

    def __init__(self, http: Any):
        self.http = http
        self.csrf: dict[str, str] = {}
        self.approved: list[dict[str, Any]] = []  # every approval the owner gave: a run's own start, never a rescue

    async def sign_in(self, link: str) -> None:
        code = parse_qs(urlsplit(link).fragment)["code"][0]
        assert (await self.http.post("/api/session", json={"code": code})).status_code == 200
        self.csrf = {"X-Agentos-CSRF": (await self.http.get("/api/status")).json()["csrf"]}

    async def approve(self, approval_id: str) -> None:
        card = next((a for a in await self.pending() if a.get("id") == approval_id), {})
        self.approved.append(card)
        got = await self.http.post(f"/api/approvals/{approval_id}/approve", json={}, headers=self.csrf)
        assert got.status_code == 200, got.text

    async def pending(self) -> list[dict[str, Any]]:
        return (await self.http.get("/api/approvals", params={"state": "pending"})).json()

    async def accept_repair(self, repair_id: str) -> dict[str, Any]:
        got = await self.http.post(f"/api/repairs/{repair_id}/accept", json={}, headers=self.csrf)
        assert got.status_code == 200, got.text
        return got.json()


@asynccontextmanager
async def node_agent_panel():
    async with (
        dev_node() as node,
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {node.agent_token}"}) as http,
        Client(streamable_http_client(node.mcp_url, http_client=http), mode="legacy") as client,
        httpx2.AsyncClient(base_url=f"http://localhost:{node.port}") as panel_http,
    ):
        from openajar.dev.breaks import caption_flow
        from openajar.dev.node import OWNER

        node.runtime.flows.save(caption_flow(), by=OWNER)  # the owner saved it: the flow the switches break
        panel = Panel(panel_http)
        await panel.sign_in(node.panel_link)
        yield node, Agent(client), panel
        # no approval step comes from a rescue: what the owner approved is a run's own start (the node's policy for
        # an agent's commit after it read a page), never a fix's card
        assert not [a for a in panel.approved if "run_rescue" in json.dumps(a) or "rescue" in str(a.get("tool"))], \
            panel.approved


def site(node: Any) -> Any:
    return node.lanes._page_for(LANE).driver.site


def posts(node: Any) -> list[str]:
    return [p["caption"] for p in site(node).state["posts"]]


def no_screenshot(agent: Agent) -> None:
    assert not [t for t in agent.called if "screenshot" in t], agent.called


def candidate(brief: dict[str, Any], word: str) -> str:
    return next(c["ref"] for c in brief["candidates"] if word in c["text"])


async def no_rescue_card(panel: Any) -> None:
    pending = await panel.pending()
    assert not [a for a in pending if "run_rescue" in json.dumps(a)], pending


async def test_scenario_1_a_popup_is_dismissed_proven_and_reused(tmp_path):
    async with node_agent_panel() as (node, agent, panel):
        site(node).state["popup"] = True
        run = await agent.run(panel, "one")
        assert run["status"] == "waiting_rescue", run
        brief = run["rescue"]
        assert brief["blocking"]["text"] == 'dialog "Cookies"' and brief["step"]["path"] == "3"
        assert "cover" in brief["checks"]["dismiss"] and "asks_person" not in brief
        close = brief["blocking"]["close"]["ref"]
        looked = await agent.call("browser_inspect", on=LANE, ref=close)
        assert "Reject all" in json.dumps(looked), looked
        assert site(node).state["popup"] and posts(node) == []  # nothing pressed at the stop
        out = await agent.fix(run["id"], kind="dismiss", ref=close)
        await no_rescue_card(panel)  # nobody is asked: the press runs inside the run, held to the checks
        done = await agent.wait(out["id"], until=("succeeded_verified", "succeeded_unverified", "failed", "partial"))
        assert done["status"] == "succeeded_verified", done
        assert posts(node) == ["one"]
        (row,) = (await agent.call("flow_repairs", flow=FLOW))["repairs"]
        repair = await agent.call("flow_repair_get", id=row["id"])
        assert [op["op"] for op in repair["ops"]] == ["add_interruption"] and "approved" not in repair
        assert repair["state"] in ("proven", "accepted"), repair  # proven, and saved by the node (rescue_accept)
        site(node).state["popup"] = True  # the next run: the popup again, and nobody is asked again
        again = await agent.run(panel, "two", version=repair["base"])
        assert again["status"] == "succeeded_verified", again
        assert again["rescue"] == {"fixes": ["reuse"], "ops": 1}  # the proven repair, applied with no wait
        site(node).state["popup"] = True
        head = await agent.run(panel, "three")  # the flow's head: the repair saved as a version, no rescue at all
        assert head["status"] == "succeeded_verified" and not head.get("rescue"), head
        assert posts(node) == ["one", "two", "three"]
        await no_rescue_card(panel)
        no_screenshot(agent)


async def test_scenario_3_a_renamed_button_is_relocated_and_both_pages_pass(tmp_path):
    async with node_agent_panel() as (node, agent, panel):
        site(node).state["names"] = {"New post": "Create"}
        run = await agent.run(panel, "one")
        assert run["status"] == "waiting_rescue", run
        found = await agent.call("browser_find", on=LANE, role="button", name="Create")
        assert "Create" in json.dumps(found), found
        done = await agent.fix(run["id"], kind="relocate", ref=candidate(run["rescue"], "Create"))
        assert done["status"] == "succeeded_verified", done
        (row,) = (await agent.call("flow_repairs", flow=FLOW))["repairs"]
        repair = await agent.call("flow_repair_get", id=row["id"])
        assert [op["op"] for op in repair["ops"]] == ["add_alternate"]
        accepted = await panel.accept_repair(repair["id"])  # the owner's optional Accept: nothing waits for it
        assert accepted["state"] == "accepted"
        for names, caption in (({}, "old page"), ({"New post": "Create"}, "new page")):
            site(node).state["names"] = names
            out = await agent.run(panel, caption)
            assert out["status"] == "succeeded_verified" and not out.get("rescue"), out
        assert posts(node) == ["one", "old page", "new page"]
        no_screenshot(agent)


async def test_scenario_4_a_renamed_commit_button_is_rescued_with_no_person_and_posts_once(tmp_path):
    async with node_agent_panel() as (node, agent, panel):
        site(node).state["names"] = {"Share": "Post now"}
        run = await agent.run(panel, "one")
        assert run["status"] == "waiting_rescue" and run["rescue"]["step"]["may_publish"] is True, run
        assert run["rescue"]["step"]["path"] == "5"  # after the caption was typed: D1, inputs before the commit
        assert "anchor" in run["rescue"]["checks"]["relocate"]
        assert posts(node) == []
        out = await agent.fix(run["id"], kind="relocate", ref=candidate(run["rescue"], "Post now"))
        await no_rescue_card(panel)
        done = await agent.wait(out["id"], until=("succeeded_verified", "succeeded_unverified", "failed", "partial"))
        assert done["status"] == "succeeded_verified", done  # the flow's own readback proves it
        assert posts(node) == ["one"]  # posted once
        no_screenshot(agent)


async def test_scenario_7_wrong_fixes_spend_tries_and_three_end_the_run(tmp_path):
    async with node_agent_panel() as (node, agent, panel):
        site(node).state["popup"] = True
        run = await agent.run(panel, "one")
        assert run["status"] == "waiting_rescue", run
        for left in (2, 1):
            out = await agent.fix(run["id"], kind="relocate", ref="e999")
            assert out.get("refused") and out["tries_left"] == left and out["status"] == "waiting_rescue", out
        await agent.fix(run["id"], kind="relocate", ref="e999")
        ended = await agent.call("run_status", id=run["id"], steps=False)
        assert ended["status"] == "failed" and ended["error"]["code"] == "element_not_found", ended
        assert ended["error"]["rescue_refused"] is True and posts(node) == []
        no_screenshot(agent)


async def test_scenario_8_nobody_answers_and_the_run_ends_as_it_does_without_rescue(tmp_path):
    async with node_agent_panel() as (node, agent, panel):
        site(node).state["popup"] = True
        before = await agent.run(panel, "off", rescue="off")  # what the run ends in with no rescue at all
        assert before["status"] == "failed", before
        site(node).state["popup"] = True
        run = await agent.run(panel, "waits")
        assert run["status"] == "waiting_rescue", run
        runner = node.runtime.require("runner")  # the node's clock moves past the deadline
        waiting = runner.get(run["id"])
        waiting.rescue = {**waiting.rescue, "expires_at": (runner.clock.now() - timedelta(seconds=1)).isoformat()}
        runner.store.save_run(waiting)
        await runner.poll_rescues()
        ended = await agent.call("run_status", id=run["id"], steps=False)
        assert (ended["status"], ended["error"]["code"]) == (before["status"], before["error"]["code"]), ended
        assert ended["error"]["rescue_expired"] is True and posts(node) == []


async def test_a_schedules_run_gets_the_rescuers_child_grants_only_when_an_agent_made_the_schedule(tmp_path):
    """Package 6's question on the dev node. An agent's schedule runs under its grant, so the rescuer can
    narrow it into its two child grants. The owner's own schedule runs under the owner grant, which is not
    narrowed into a child: the rescuer then asks no model, leaves the run waiting for a caller's fix and
    tells the owner once (the plan's fallback). The dev node loads no browser worker unless a person turns
    it on, so the rescuer is built here over the node's own policy and tools."""
    from openajar.pilot.repair_port import RunnerPort
    from openajar.pilot.rescuer import PilotRescuer
    from openajar.pilot.service import PilotService

    async with node_agent_panel() as (node, agent, _):
        runner = node.runtime.require("runner")
        service = PilotService(node.runtime)
        service.brain_for = lambda job: "claude-haiku"  # type: ignore[method-assign]
        # a dev lane has no site list, so the worker refuses it before the grant question (check_lane): the
        # question here is the grant's
        service.check_lane = lambda lane: None  # type: ignore[method-assign]
        rescuer = PilotRescuer(service, RunnerPort(runner))
        gid = (await agent.call("grant_info"))["id"]
        made = {}
        for who, principal in (("agent", {"kind": "agent", "id": "claude-code@dev", "grant_id": gid}),
                               ("owner", {"kind": "human", "id": "owner", "owner": "owner"})):
            schedule, _ = runner.scheduler.add(flow=FLOW, params={"caption": who}, cron="0 9 * * *", timezone="UTC",
                                               rescue="pilot", principal=principal)
            site(node).state["popup"] = True
            run, _ = runner.scheduler._fire(schedule, f"fire-{who}", {"kind": "cron"})
            made[who] = await agent.wait(run.id)
            assert made[who]["status"] == "waiting_rescue" and runner.rescue_mode(runner.get(run.id)) == "pilot"
        from openajar.pilot.repair import RepairLimits

        limits = RepairLimits(max_usd=0.05, max_turns=6, wall_s=60)
        child, _, _ = rescuer._open(runner.get(made["agent"]["id"]), "claude-haiku", limits)
        assert child.grant_id != child.fix_grant_id
        for grant_id in (child.grant_id, child.fix_grant_id):
            service._revoke(grant_id)
        out = await rescuer(runner.get(made["owner"]["id"]))
        assert out["untried"] is True and "could not start" in out["reason"], out
        assert runner.get(made["owner"]["id"]).status == "waiting_rescue"


async def test_the_page_stays_where_it_is_after_the_agent_opened_it_itself(tmp_path):
    """Live finding L1: every real agent opens the page before it runs a flow, and that act starts its drive.
    The page must still stay where the failure left it (plan 4.3): the caption typed before the stop is
    there when the run goes on after the fix, and the brief's refs still name the page's elements. Before
    the fix the egress guard reloaded the page each time a flow session took the lane during the drive
    (the check of the fix, the run going on), so the caption was lost and an empty post went out."""
    async with node_agent_panel() as (node, agent, panel):
        opened = await agent.call("browser_navigate", on=LANE, url="https://social.example/")
        assert "error" not in opened, opened
        site(node).state["names"] = {"Share": "Post now"}
        run = await agent.run(panel, "typed before the stop")
        assert run["status"] == "waiting_rescue", run
        ref = candidate(run["rescue"], "Post now")
        looked = await agent.call("browser_inspect", on=LANE, ref=ref)
        assert "Post now" in json.dumps(looked), looked
        await agent.fix(run["id"], kind="relocate", ref=ref)
        await no_rescue_card(panel)
        done = await agent.wait(run["id"], until=("succeeded_verified", "succeeded_unverified", "failed", "partial"))
        assert done["status"] == "succeeded_verified", done
        assert posts(node) == ["typed before the stop"]


async def test_the_flows_caption_is_what_posts_after_a_rescue_in_which_the_agent_acted_on_the_page(tmp_path):
    """Review R4, the lane's half: during the rescue the agent acts on the page itself (it types its own words
    into the composer with browser_act). Its act makes the next flow session reload the page (the egress guard's
    rule), which empties the composer. The agent acted, so the run goes back to its last navigate and does the
    steps since then itself (A2), and posts the flow's caption, never the agent's words or an empty post."""
    async with node_agent_panel() as (node, agent, panel):
        opened = await agent.call("browser_navigate", on=LANE, url="https://social.example/")
        assert "error" not in opened, opened
        site(node).state["names"] = {"Share": "Post now"}
        run = await agent.run(panel, "the flow's caption")
        assert run["status"] == "waiting_rescue", run
        snap = await agent.call("browser_snapshot", on=LANE)
        box = next(line.split("[ref=")[1].split("]")[0] for line in json.dumps(snap).split("\\n")
                   if "textbox" in line and "[ref=" in line)
        acted = await agent.call("browser_act", on=LANE, ref=box, action="fill", text="the agent's own words")
        assert "error" not in acted, acted
        out = await agent.fix(run["id"], kind="relocate", ref=candidate(run["rescue"], "Post now"))
        if out.get("refused"):  # the agent's act moved the page: the brief's refs are stale, find it again
            found = await agent.call("browser_find", on=LANE, role="button", name="Post now")
            ref = json.dumps(found).split("ref=")[1].split("]")[0].strip('"\\ ')
            out = await agent.fix(run["id"], kind="relocate", ref=ref)
        assert not out.get("refused"), out
        await no_rescue_card(panel)
        done = await agent.wait(run["id"], until=("succeeded_verified", "succeeded_unverified", "failed", "partial"))
        assert done["status"] == "succeeded_verified", done
        assert posts(node) == ["the flow's caption"]
        no_screenshot(agent)
