"""Every act of any tool makes a page a flow reloaded count as touched again (review R3; the egress guard's
rule in docs/design/rescue.md 13, L1). The one choke point is node.tools.session.lane_session: every tool
call's session passes it, and every session that is not a read calls LaneGuard.page_touched."""

from __future__ import annotations

import ast
import inspect
import textwrap
from contextlib import asynccontextmanager
from typing import Any

import pytest
from test_commit_gate_guard import Gate
from test_egress import COMMITTER, FakePage, make_guard

from openajar.core.config import NodeConfig
from openajar.core.models import Effect
from openajar.core.runtime import Runtime
from openajar.mcp.providers import ProviderCatalog
from openajar.node import egress
from openajar.node.claims import ACT, READ
from openajar.node.tools.session import lane_session

# the helpers a browser tool takes its session with: each ends in lane_session (session.py)
SESSION_HELPERS = {"driven_session", "ctx_session", "lane_session", "_session"}
# tools that act only through other tools (each of those takes its own session)
DELEGATES = {
    "browser_task": "the pilot acts with the browser tools themselves, each through lane_session",
}


class Lanes:
    def __init__(self, page: Any):
        self.page = page
        self.modes: list[str] = []

    @asynccontextmanager
    async def using(self, on: str, *, principal_kind: str = "agent", mode: str = ACT, **_: Any):
        self.modes.append(mode)
        yield self.page


async def _clean(tmp_path, monkeypatch):
    guard, _, _, _ = make_guard(tmp_path, sites=(), driver=COMMITTER)
    page = FakePage()
    monkeypatch.setattr(egress, "guard_for", lambda p: guard)
    async with guard.acting(gate=Gate()):
        pass  # the agent's drive is on
    async with guard.flow(page):
        pass  # a flow reloaded the page: it is clean
    assert page.reloads == 1
    return guard, page


@pytest.mark.parametrize("mode, reloads", [(ACT, 2), (READ, 1)])
async def test_a_session_that_is_not_a_read_touches_the_page(tmp_path, monkeypatch, mode, reloads):
    guard, page = await _clean(tmp_path, monkeypatch)
    lanes = Lanes(page)
    async with lane_session(lanes, "biz-a/site", "agent", mode=mode):
        pass
    async with guard.flow(page):
        pass
    assert lanes.modes == [mode] and page.reloads == reloads


def _source_of(fn: Any, depth: int = 3) -> str:
    """The handler's source and that of the module-level functions it calls in its own module (a few levels)."""
    fn = inspect.unwrap(fn)
    module = inspect.getmodule(fn)
    seen: set[str] = set()
    out: list[str] = []

    def walk(f: Any, left: int) -> None:
        if f.__name__ in seen:
            return
        seen.add(f.__name__)
        src = textwrap.dedent(inspect.getsource(f))
        out.append(src)
        if left == 0:
            return
        for node in ast.walk(ast.parse(src)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                called = getattr(module, node.func.id, None)
                if inspect.isfunction(called) and inspect.getmodule(called) is module:
                    walk(called, left - 1)

    walk(fn, depth)
    return "\n".join(out)


def _sessions(src: str) -> list[tuple[str, bool]]:
    """(helper, is a read) for every session the source takes."""
    found = []
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in SESSION_HELPERS:
            read = any((k.arg == "mode" and isinstance(k.value, ast.Name) and k.value.id == "READ")
                       or (k.arg == "read" and isinstance(k.value, ast.Constant) and k.value.value is True)
                       for k in node.keywords)
            found.append((node.func.id, read))
    return found


def test_every_tool_that_can_change_the_page_takes_a_session_that_touches_it():
    """Walk the registry: a browser tool that can change the page (its effect is not read, or it is tagged
    changes_state) takes the browser through the session helpers (never lanes.using itself), and at least one
    of its sessions is not a read, so lane_session tells the guard. A new tool that acts any other way fails
    here."""
    specs = ProviderCatalog(Runtime(config=NodeConfig())).specs(served_only=False)
    changing = [s for s in specs if s.lane_arg and "browser" in s.tags
                and (s.effect != Effect.READ or "changes_state" in s.tags)]
    assert {"browser_act", "browser_upload", "browser_dialog", "browser_tabs", "vault_fill", "login"} <= {
        s.name for s in changing}
    problems = []
    for spec in changing:
        if spec.name in DELEGATES:
            continue
        src = _source_of(spec.handler)
        if ".using(" in src:
            problems.append(f"{spec.name} takes the browser with lanes.using, past lane_session")
        sessions = _sessions(src)
        if not any(not read for _, read in sessions):
            problems.append(f"{spec.name} takes no session that is not a read: {sessions}")
    assert problems == []


async def test_the_clean_pages_are_bounded_and_closed_ones_let_go(tmp_path, monkeypatch):
    """Review R12: the list of pages a flow reloaded grew until the agent's next act."""
    from openajar.node.egress.guard_flows import MAX_CLEAN_PAGES

    guard, first = await _clean(tmp_path, monkeypatch)
    first.is_closed = lambda: True  # its tab closed
    pages = [FakePage() for _ in range(MAX_CLEAN_PAGES * 2)]
    for page in pages:
        async with guard.flow(page):
            pass
    assert len(guard._clean_pages) == MAX_CLEAN_PAGES
    assert first not in guard._clean_pages and guard._clean_pages[-1] is pages[-1]


def test_a_recorded_act_that_failed_is_refused_with_the_reason():
    """Review R6, the reason the rescuer reads."""
    from openajar.runner.rescue.fixes import FixRefused, recorded_steps

    with pytest.raises(FixRefused, match="did not work"):
        recorded_steps([{"action": "click", "ok": False, "locator": {"role": "button", "name": "Continue"}},
                        {"action": "click", "ok": True, "locator": {"role": "button", "name": "Got it"}}])
    assert recorded_steps([{"action": "click", "ok": True, "locator": {"role": "button", "name": "Got it"}}])
