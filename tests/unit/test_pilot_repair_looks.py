"""The unattended rescuer's looking clicks on the dev node's fake lane, with the real policy, approvals and
commit gate (docs/design/rescue.md 6): a click it makes while it looks, outside the flow, is held at draft, so
a publish is refused before it leaves and no approval card appears that nobody could ever use."""

from __future__ import annotations

import re
from typing import Any

import pytest
from test_pilot_service import LANE, close_the_nodes, node_with, quick  # noqa: F401 (fixtures)

from openajar.core.models import ActionKind, Effect
from openajar.node import tools as node_tools
from openajar.pilot import grant as grants
from openajar.pilot.hands import NodeTools, ToolFailed
from openajar.pilot.modes import REPAIR, REPAIR_FIX, REPAIR_LOOK
from openajar.runner.fakes import BASE


async def press_share_under(node: Any, mode: Any) -> Any:
    """Mint the rescuer's child grant in `mode`, claim the lane and click the composer's Share button."""
    await node_tools.browser_navigate(node.ctx(), on=LANE, url=f"{BASE}/compose")
    principal = node.ctx().principal
    specs, wrap, bind = node.pilot.wiring()
    child = grants.mint(node.policy, principal, run_id="run_rescue_look", lane=LANE, mode=mode, specs=specs,
                        ttl_s=120, max_usd=0.05)
    tools = NodeTools(node.runtime, lane=LANE, token=child.token, grant_id=child.grant_id, run_id="run_rescue_look",
                      allowed=mode.tools, specs=specs, wrap=wrap, bind=bind, redact=lambda v: v)
    await tools.call("browser_claim", on=LANE, purpose="a rescue looks", ttl_s=60, wait_s=0)
    snap = await tools.call("browser_snapshot", on=LANE)
    text = snap.get("snapshot") or snap.get("outline") or str(snap) if isinstance(snap, dict) else str(snap)
    match = re.search(r'button "Share"[^\n]*\[ref=(e\d+)\]', text)
    assert match, text
    ref = match[1]
    try:
        return await tools.call("browser_act", on=LANE, ref=ref, action=ActionKind.CLICK)
    except ToolFailed as e:
        return e
    finally:
        await tools.call("browser_release", on=LANE)


def pending(node: Any) -> list[Any]:
    return [a for a in node.approvals.list(state="pending", limit=50)]


def test_the_looking_grant_is_draft_and_only_the_fix_reaches_the_runs_ceiling() -> None:
    assert REPAIR_LOOK.ceiling is Effect.DRAFT and "run_rescue" not in REPAIR_LOOK.tools
    assert REPAIR_LOOK.tools | REPAIR_FIX.tools == REPAIR.tools and REPAIR_FIX.tools == {"run_rescue"}
    assert REPAIR_LOOK.narrowed(Effect.COMMIT).ceiling is Effect.DRAFT
    assert REPAIR_LOOK.narrowed(Effect.READ).ceiling is Effect.READ
    assert REPAIR_FIX.narrowed(Effect.COMMIT).ceiling is Effect.COMMIT


@pytest.mark.usefixtures("quick")
async def test_a_looking_click_on_a_publish_opens_no_card_and_posts_nothing(tmp_path: Any) -> None:
    node = await node_with(tmp_path)
    got = await press_share_under(node, REPAIR_LOOK.narrowed(Effect.COMMIT))
    assert node.posts == [] and pending(node) == [], got
    assert isinstance(got, ToolFailed) or "blocked" in str(got).lower() or "refused" in str(got).lower(), got


@pytest.mark.usefixtures("quick")
async def test_at_a_commit_ceiling_the_same_click_would_open_a_card(tmp_path: Any) -> None:
    """Why the looking grant is capped: the old single grant at the run's ceiling made a stray card."""
    node = await node_with(tmp_path)
    await press_share_under(node, REPAIR.narrowed(Effect.COMMIT))
    assert node.posts == [] and len(pending(node)) == 1
