"""Round two of what the agent task suite of 2026-11-28 saw agents trip on (docs/agent-tasks/failures-2026-11-28.json
on agents/tasks), after the first round (test_haiku_paths.py): one test per item, and the paths it adds to
tests/env_eval/paths.py.

1. A browser call with no `on` on a grant of account browsers said to open an environment the grant cannot open
   (p01 to p06, 8 runs): the error names the account browser for the page, its fix line says to call again with
   it, and environment_open's refusal points to the account browsers rather than a dead end.
2. Agents did not reach for the account browsers on the owner's own site (l07, l08 Haiku, d01 Sonnet): they never
   called browsers_list, so the first round's `for` there could not help. The instructions say when a job belongs
   in one, a grant of account browsers alone reads about them first, and the first results such an agent got
   (environment(), tools_more("browser"), connectors_list, a refused terminal tool) point there.
6. The instructions listed memory to a grant that cannot load it: each caller hears only the toolsets it can load.
8. l06 Haiku thought login needed an approval: the instructions said secrets wait for a person after a page, and
   nothing said a sign-out mid-task is login's to fix.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openajar.controller.guide import SAFETY_MARKERS
from openajar.core import catalog
from openajar.core.models import LaneSpec
from openajar.environments import routing
from openajar.environments.errors import NoEnvironment
from openajar.mcp.registry import with_catalog_lines
from openajar.node.tools.recipes import ACCOUNTS_ONLY, INSTRUCTIONS, for_caller
from openajar.textreview.validate import REQUIRED

HEROKU = "the-internet.herokuapp.com"


class Environments:
    """An environments service with no machine for this chat: pick says no_environment as picking.py does."""

    def pick(self, binding, family, kind=None):
        from openajar.environments.picking import _with_lanes_hint

        hint = " A browser call meant for an account browser needs `on`." if kind == "browser" else ""
        raise _with_lanes_hint(NoEnvironment("this chat has no environment. To build and test, open one first "
                                             "with environment_open(title=..." + ")." + hint), hint)


def runtime(*specs: LaneSpec, environments: bool = True) -> SimpleNamespace:
    lanes = SimpleNamespace(list=lambda: [SimpleNamespace(spec=s) for s in specs])
    svc = Environments() if environments else None
    return SimpleNamespace(lanes=lanes, get=lambda name: svc if name == routing.SERVICE else None)


def no_on(rt: SimpleNamespace, url: str | None = None, *, opens: bool, lane_ok=None) -> str:
    kwargs = {"url": url} if url else {}
    with pytest.raises(NoEnvironment) as e:
        routing.route(rt, "browser_navigate" if url else "browser_snapshot", kwargs, session=None, grant_id="g",
                      lane_ok=lane_ok, opens=opens)
    return with_catalog_lines(f"{e.value.code}: {e.value.message}")


# ---- 1. no_environment on a grant of account browsers ----

def test_a_grant_that_opens_no_environment_hears_only_of_its_account_browser():
    rt = runtime(LaneSpec(id="acme/practice", sites=[HEROKU]))
    text = no_on(rt, f"https://{HEROKU}/download", opens=False)
    assert text.startswith("no_environment: account_browser: your grant opens no environment")
    assert f'on="acme/practice" is the account browser for {HEROKU}: call again with on="acme/practice".' in text
    fix = text.split("\nfix: ", 1)[1]
    assert fix == catalog.entry("no_environment").reasons["account_browser"]
    assert "environment_open" not in text and "Call the same tool again with the `on`" in fix


def test_the_browser_whose_sites_hold_the_page_is_named_first():
    rt = runtime(LaneSpec(id="acme/brightside", sites=["social.example.org"]),
                 LaneSpec(id="acme/practice", sites=[HEROKU, "practicesoftwaretesting.com"]))
    text = no_on(rt, "practicesoftwaretesting.com/product/1", opens=False)
    assert 'on="acme/practice" is the account browser for practicesoftwaretesting.com' in text
    assert "acme/brightside" not in text


def test_a_grant_that_may_open_one_hears_the_browser_first_and_the_environment_after():
    rt = runtime(LaneSpec(id="acme/practice", sites=[HEROKU]), LaneSpec(id="acme/other", sites=["x.example"]))
    text = no_on(rt, f"https://{HEROKU}/", opens=True)
    head, rest = text.split(" For your own computer instead", 1)
    assert head.startswith("no_environment: account_browser:") and 'on="acme/practice"' in head
    assert "environment_open(title=...)" in rest
    assert text.split("\nfix: ", 1)[1] == catalog.entry("no_environment").reasons["account_browser"]


def test_with_several_browsers_and_no_page_the_list_stays_and_the_fix_names_both_ways():
    rt = runtime(LaneSpec(id="acme/a", sites=["a.example"]), LaneSpec(id="acme/b", sites=["b.example"]))
    text = no_on(rt, opens=True)
    assert "account_browser" not in text and 'on="acme/a" (a.example), on="acme/b" (b.example)' in text
    assert text.split("\nfix: ", 1)[1] == catalog.entry("no_environment").agent
    alone = no_on(rt, opens=False)  # no environment to open: only the browsers, and the fix says to pick one
    assert alone.startswith("no_environment: account_browser:") and "environment_open" not in alone


def test_a_node_with_no_environments_says_so_and_names_the_browser():
    text = no_on(runtime(LaneSpec(id="acme/practice", sites=[HEROKU]), environments=False), f"https://{HEROKU}/",
                 opens=True)
    assert text.startswith("no_environment: account_browser: this node has no environments")


def test_a_browser_the_grant_does_not_cover_is_never_named():
    rt = runtime(LaneSpec(id="acme/practice", sites=[HEROKU]), LaneSpec(id="other/practice", sites=[HEROKU]))
    text = no_on(rt, f"https://{HEROKU}/", opens=False, lane_ok=lambda lane: lane.startswith("acme/"))
    assert "other/practice" not in text and 'is the account browser for' in text


def test_environment_open_refused_on_a_grant_with_account_browsers_points_to_them():
    from openajar.mcp.registry import ACCOUNT_BROWSERS_FIX

    assert "Do not look for another way" not in ACCOUNT_BROWSERS_FIX and "browsers_list" in ACCOUNT_BROWSERS_FIX
    assert "—" not in ACCOUNT_BROWSERS_FIX


# ---- 2, 6 and 8: the instructions as each caller sees them ----

ALL = frozenset({"accounts", "browser", "flows", "workflows", "memory", "studio", "core"})


def test_the_instructions_say_when_a_job_belongs_in_an_account_browser():
    accounts = next(p for p in INSTRUCTIONS.split("\n\n") if p.startswith("Account browsers"))
    assert "a job on a site or account the owner uses" in accounts and "browsers_list: each one's sites" in accounts
    assert "flows (saved routines: run, record)" in INSTRUCTIONS and "workflows (automations on a trigger)" in INSTRUCTIONS
    assert len(INSTRUCTIONS) < 4_000 and "—" not in INSTRUCTIONS


def test_a_caller_hears_only_the_toolsets_it_can_load():
    text = for_caller(INSTRUCTIONS, frozenset({"core", "accounts", "flows", "studio"}),
                      frozenset({"environment_open", "browsers_list"}))
    assert "Toolsets: accounts, flows (saved routines: run, record), studio (ui_check, ui_diff)." in text
    assert "memory" not in text.split("Toolsets: ", 1)[1].split("\n", 1)[0]
    assert text.split("\n\n")[0] == INSTRUCTIONS.split("\n\n")[0]  # it may open one: the cloud computer first
    assert "No toolset adds more" in for_caller(INSTRUCTIONS, frozenset({"core"}), frozenset())


def test_a_grant_of_account_browsers_alone_reads_about_them_first_and_keeps_every_safety_rule():
    text = for_caller(INSTRUCTIONS, ALL - {"memory"}, frozenset({"browsers_list", "browser_snapshot"}))
    assert text.startswith(ACCOUNTS_ONLY) and "environment_open(" not in text
    assert "no_environment: call again with the `on` it names." in text
    for marker in SAFETY_MARKERS:
        assert marker in text, marker
    for rule, words in REQUIRED.items():
        assert all(w in text.lower() for w in words), rule
    assert "—" not in text


def test_the_server_serves_each_caller_its_own_instructions():
    from openajar.mcp.registry import ToolServer

    server = ToolServer("t", instructions=INSTRUCTIONS)
    server.visible_specs = lambda: {"browsers_list": SimpleNamespace(name="browsers_list", tags=("lanes",),
                                                                     toolset=None)}
    server.tailor_instructions(for_caller)
    assert server.instructions_for_caller().startswith(ACCOUNTS_ONLY)
    server.visible_specs = lambda: None  # no filter: the owner's whole text
    assert server.instructions_for_caller() == INSTRUCTIONS


def test_login_is_said_to_ask_nobody_and_to_be_the_way_back_in():
    assert "nor for login (it asks nobody)" in INSTRUCTIONS
    assert "Signed out mid-task (a sign-in page): login(on) once." in INSTRUCTIONS
    assert "never log in again on your own" in INSTRUCTIONS  # typing a login yourself is still never done
    from openajar.node.vault_tools import login

    assert "It asks nobody: call it again whenever a site logs you out" in " ".join(login.__doc__.split())


# ---- on the dev node: what an agent of the account browsers alone reads first ----

async def _first_results(home) -> dict[str, str]:
    from env_eval import paths
    from live.devnode import dev_node

    from openajar.dev.slotnode import mcp_client, text_of

    out: dict[str, str] = {}
    async with dev_node(home) as node:
        lanes_token, lanes = paths._seed(node)
        async with mcp_client(node.mcp_url, lanes_token) as c:
            await c.call_tool("browser_navigate", {"on": paths.LANE, "url": f"{paths.BASE}/compose"})
            lanes.kill(paths.LANE)
            out["died"] = text_of(await c.call_tool("browser_snapshot", {"on": paths.LANE}))
            out["list"] = text_of(await c.call_tool("tools_call", {"name": "browsers_list", "arguments": {}}))
        async with mcp_client(node.mcp_url, lanes_token) as c:
            out["instructions"] = c.instructions or ""
            listed = await c.list_tools()
            out["tools_more"] = next(t.description for t in listed.tools if t.name == "tools_more")
            out["environment"] = text_of(await c.call_tool("environment", {}))
            out["browser"] = text_of(await c.call_tool("tools_more", {"toolset": "browser"}))
            out["connectors"] = text_of(await c.call_tool("tools_call", {"name": "connectors_list", "arguments": {}}))
            out["terminal"] = text_of(await c.call_tool("terminal_job_start", {"cmd": "ls"}))
            out["navigate"] = text_of(await c.call_tool("browser_navigate", {"url": "https://shop.example/"}))
            out["open"] = text_of(await c.call_tool("tools_call", {"name": "environment_open",
                                                                   "arguments": {"title": "x"}}))
    return out


def test_an_agent_of_the_account_browsers_alone_is_pointed_at_them_from_its_first_call(tmp_path):
    import asyncio

    out = asyncio.run(_first_results(tmp_path / "home"))
    assert out["instructions"].startswith(ACCOUNTS_ONLY) and "memory, " not in out["instructions"]
    assert "accounts (" in out["tools_more"] and "memory" not in out["tools_more"]
    assert "A job on a site or an account the owner uses goes in an account browser" in out["environment"]
    assert 'tools_more(\\"accounts\\"): browsers_list' in out["browser"]
    assert "goes in its account browser: browsers_list" in out["connectors"]
    assert "A job on a site the owner uses goes in its account browser (browsers_list)" in out["terminal"]
    assert out["navigate"].startswith("no_environment: account_browser: your grant opens no environment")
    assert 'on="biz-a/shop" is the account browser for shop.example' in out["navigate"]
    assert "browsers_list (in the accounts toolset)" in out["open"] and "Do not look for another way" not in out["open"]
    # 9: the page it was on, in the blank tab's snapshot and in browsers_list
    assert out["died"].startswith("(the browser of biz-a/social had exited on its own")
    assert 'it was on https://social.example/compose: browser_navigate(on="biz-a/social", url=' in out["died"]
    assert '"was_on": "https://social.example/compose"' in out["list"]


# ---- 7. no rescue fix waits for a person ----

def test_the_brief_the_tool_and_the_skill_say_no_fix_waits_for_a_person():
    from pathlib import Path

    from openajar.runner.rescue.brief import ASKS
    from openajar.runner.rescue.tools import run_rescue
    from openajar.runner.tools import RESCUE_WORDS

    assert ASKS.startswith("nobody") and "publishes" in ASKS
    assert "No fix waits for a person, also on a step that publishes" in " ".join(run_rescue.__doc__.split())
    assert "no fix waits for a person, also on a step that publishes" in RESCUE_WORDS
    skill = (Path(__file__).resolve().parents[2] / "src/openajar/client/skills/openajar-lanes/SKILL.md").read_text()
    assert "No fix waits for a person, also on a step that publishes" in " ".join(skill.split())
    for text in (ASKS, RESCUE_WORDS, run_rescue.__doc__, skill):
        assert "—" not in text


# ---- 9. the page a browser was on before its process died ----

async def test_the_lane_manager_keeps_the_page_a_dead_browser_was_on(tmp_path):
    from edge_lanes import make_manager

    mgr, engine, _ = make_manager(tmp_path)
    await mgr.create(LaneSpec(id="acme/northwind"))
    try:
        async with mgr.using("acme/northwind") as page:
            page.url = "https://portal.example.net/invoices?month=2026-10"
        assert mgr.page_before_restart("acme/northwind") is None  # it never died
        engine.sessions[-1].alive = False  # the process died
        async with mgr.using("acme/northwind") as page:
            assert page.url == "about:blank" and mgr.restarts("acme/northwind") == 1
        assert mgr.page_before_restart("acme/northwind") == "https://portal.example.net/invoices?month=2026-10"
    finally:
        await mgr.shutdown()


def test_the_error_and_the_note_name_the_page_to_go_back_to():
    from openajar.node.tools.browser import RESTARTED_NOTE, go_back, restarted_error

    url = "https://portal.example.net/invoices"
    err = restarted_error("acme/northwind", url)
    assert f'it was on {url}: browser_navigate(on="acme/northwind", url="{url}") goes back' in err.message
    assert "browser_navigate to the page again" in restarted_error("acme/northwind").message
    assert "browser_navigate to it again" in RESTARTED_NOTE and go_back("a/b", None) == "browser_navigate to the page again"
    assert "—" not in err.message
