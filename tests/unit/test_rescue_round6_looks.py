"""Review 3's item 9 on the dev node, with the real policy, the commit gate and the lane's egress guard: the pilot's
looks at a waiting run's page, on a site the node has no publish rules for (notes.example), so the commit gate never
routes what a click there sends. Until round 6 a looking click on its Post posted. Now a look never clicks
(node.rescue_looks), and what a look's key sets off is held by the write-proof window (D7.1)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from test_pilot_service import LANE, close_the_nodes, node_with, quick  # noqa: F401 (fixtures)

from openajar.core.models import ActionKind, Effect
from openajar.dev.net import DEV_HOST, DevRequest
from openajar.node import egress
from openajar.node import tools as node_tools
from openajar.node.rescue_looks import looks_of
from openajar.pilot import grant as grants
from openajar.pilot.hands import NodeTools, ToolFailed
from openajar.pilot.modes import REPAIR_LOOK
from openajar.runner.fakes import El

NOTES = "https://notes.example/edit"


def notes_site(node: Any) -> list[str]:
    """A notes page on a host with no publish rules: Post sends the note to /api/notes; Escape autosaves it."""
    driver = node.page.driver
    saved: list[str] = []
    driver.site.route(NOTES, lambda s, d: El("document", "Notes").add(El("main", "Notes").add(
        El("textbox", "Note", key="note"), El("button", "Post", key="notes_post"))))

    async def send(path: str) -> None:
        body = json.dumps({"note": driver.values.get("note", "")}).encode()
        if await driver.net.send(DevRequest(f"https://notes.example{path}", "POST", body=body,
                                            headers={"content-type": "application/json"})):
            saved.append(path)

    click, press = driver.click, driver.press

    async def clicked(element: El) -> None:
        if element.key == "notes_post":
            await send("/api/notes")
        await click(element)

    async def pressed(key: str, element: El | None = None) -> None:
        if key == "Escape":
            await send("/api/autosave")
        await press(key, element)

    driver.click, driver.press = clicked, pressed
    return saved


async def looking_tools(node: Any, *, registered: bool) -> NodeTools:
    principal = node.ctx().principal
    specs, wrap, bind = node.pilot.wiring()
    mode = REPAIR_LOOK.narrowed(Effect.COMMIT)
    child = grants.mint(node.policy, principal, run_id="run_look", lane=LANE, mode=mode, specs=specs, ttl_s=120,
                        max_usd=0.05)
    if registered:  # as the pilot's rescuer holds its look grant while it rescues (pilot.rescuer)
        looks_of(node.runtime).add(child.grant_id)
    return NodeTools(node.runtime, lane=LANE, token=child.token, grant_id=child.grant_id, run_id="run_look",
                     allowed=mode.tools, specs=specs, wrap=wrap, bind=bind, redact=lambda v: v)


async def look(node: Any, tools: NodeTools, action: ActionKind, text: str | None = None) -> Any:
    await tools.call("browser_claim", on=LANE, purpose="a rescue looks", ttl_s=60, wait_s=0)
    try:
        snap = await tools.call("browser_snapshot", on=LANE)
        shown = snap.get("snapshot") or snap.get("outline") or str(snap) if isinstance(snap, dict) else str(snap)
        ref = re.search(r'button "Post"[^\n]*\[ref=(e\d+)\]', shown)[1]
        return await tools.call("browser_act", on=LANE, ref=ref, action=action, **({"text": text} if text else {}))
    except ToolFailed as e:
        return e
    finally:
        await tools.call("browser_release", on=LANE)


async def a_node_on_notes(tmp_path: Any) -> tuple[Any, list[str]]:
    node = await node_with(tmp_path)
    await node.lanes.set_sites(LANE, [DEV_HOST, "notes.example"])
    saved = notes_site(node)
    await node_tools.browser_navigate(node.ctx(), on=LANE, url=NOTES)
    return node, saved


@pytest.mark.usefixtures("quick")
async def test_item_9_before_round_6_a_looking_click_on_a_site_with_no_rules_posted(tmp_path: Any) -> None:
    """The reproduction: a look grant the node does not know as a look (as before round 6) clicks Post at draft,
    and nothing holds the POST to a host no rule names."""
    node, saved = await a_node_on_notes(tmp_path)
    await look(node, await looking_tools(node, registered=False), ActionKind.CLICK)
    assert saved == ["/api/notes"]


@pytest.mark.usefixtures("quick")
async def test_item_9_a_pilots_look_never_clicks_and_its_keys_send_no_write(tmp_path: Any) -> None:
    node, saved = await a_node_on_notes(tmp_path)
    tools = await looking_tools(node, registered=True)
    got = await look(node, tools, ActionKind.CLICK)
    assert isinstance(got, ToolFailed) and "never does click" in str(got), got
    got = await look(node, tools, ActionKind.PRESS, "Enter")
    assert isinstance(got, ToolFailed) and "presses only" in str(got), got
    await look(node, tools, ActionKind.PRESS, "Escape")  # allowed, and its autosave is held by the window
    assert saved == [] and node.approvals.list(state="pending", limit=10) == []
    guard = egress.guard_for(node.page)
    assert any(b.rule == "rescue_would_write" for b in guard.blocks_since(0)), guard.blocks_since(0)
