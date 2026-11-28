"""Review (work package 7): the egress guard's changed reload rule (docs/design/rescue.md 13, L1).

The rule as built: a page a flow reloaded since the agent's last act is not reloaded again when the next flow
takes the lane, and "an act" is only what goes through node.tools.guarding.guarded (browser_act, browser_navigate,
browser_scroll), whose LaneGuard.acting(route=True) clears the list of clean pages. Before the change every flow
taking the lane during a drive reloaded the page, so nothing the agent did to the page between two flows reached
the flow's ungated window. Acts that change the page through other tools never clear the list, so what they leave
on the page (an attached file, a prompt's answer) is still there when the flow's commit runs. Strict xfails."""

from __future__ import annotations

import pytest
from test_commit_gate_guard import Gate
from test_egress import COMMITTER, FakePage, make_guard
from test_io_tabs_dialogs import open_dialog
from test_io_tools import LANE, Ctx, Interaction, Lanes, put

from openajar.core.config import NodeConfig
from openajar.core.runtime import Runtime
from openajar.node import io_tools


@pytest.fixture
def env(tmp_path):
    """test_io_tools' env: a lane, its tabs and an interaction that uploads."""
    config = NodeConfig(home=tmp_path / "home", ssh_host="mynode")
    lanes = Lanes(config)
    lanes.add(LANE)
    interaction = Interaction()
    return Runtime(config=config, lanes=lanes, interaction=interaction), lanes, interaction


async def _clean_after_a_flow(tmp_path, monkeypatch):
    guard, _, _, _ = make_guard(tmp_path, sites=(), driver=COMMITTER)
    monkeypatch.setattr(io_tools.egress, "guard_for", lambda page: guard)
    flow_page = FakePage()
    async with guard.acting(gate=Gate()):
        pass  # the agent opened the page: its drive is on
    async with guard.flow(flow_page):
        pass  # a flow took the lane (a rescue stop): the page is reloaded and now counts as clean
    assert flow_page.reloads == 1
    return guard, flow_page


@pytest.mark.xfail(strict=True, reason="R3: browser_upload clicks the file button and attaches a file outside "
                                       "guarded(), so the page stays 'clean' and the next flow's commit sends the "
                                       "agent's attachment under the flow's approval, ungated")
async def test_r3_an_upload_between_two_flows_makes_the_next_flow_reload(tmp_path, monkeypatch, env):
    runtime, _, interaction = env
    guard, flow_page = await _clean_after_a_flow(tmp_path, monkeypatch)
    ctx = Ctx(runtime)
    a = (await put(ctx))["file"]
    await io_tools.browser_upload(ctx, on=LANE, ref="e7", file_id=a["id"])
    assert interaction.uploads  # the agent's file is on the page now
    async with guard.flow(flow_page):
        pass
    assert flow_page.reloads == 2


@pytest.mark.xfail(strict=True, reason="R3: answering a prompt dialog with text is an act outside guarded(), so it "
                                       "does not clear the clean pages and the next flow does not reload")
async def test_r3_a_dialog_answer_between_two_flows_makes_the_next_flow_reload(tmp_path, monkeypatch, env):
    runtime, lanes, _ = env
    guard, flow_page = await _clean_after_a_flow(tmp_path, monkeypatch)
    page = await lanes.tracker.page()
    page.url = "https://www.instagram.com/p/1/"
    open_dialog(page, "prompt", "Caption?")
    await io_tools.browser_dialog(Ctx(runtime), on=LANE, accept=True, text="the agent's own words")
    async with guard.flow(flow_page):
        pass
    assert flow_page.reloads == 2


async def test_r3_control_a_guarded_act_does_clear_it(tmp_path, monkeypatch):
    guard, flow_page = await _clean_after_a_flow(tmp_path, monkeypatch)
    async with guard.acting(gate=Gate()):
        pass  # browser_act
    async with guard.flow(flow_page):
        pass
    assert flow_page.reloads == 2
