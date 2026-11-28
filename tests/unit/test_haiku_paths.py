"""What a Haiku-class agent tripped on in the agent task suite of 2026-11-28 (docs/agent-tasks/failures-2026-11-28.json
on agents/tasks), one test per item, and the free measure that replays the paths (tests/env_eval/paths.py) held to
[paths] in tests/env_eval/budgets.toml.

1. tools_more answers were most of what an agent read: a toolset's listing is a line a tool.
2. "Run our routine" went to workflows: summaries in a person's words, a wrong guess names the toolset.
3. browsers_list did not say which site a browser is for.
4. No way to give the person a browser's download, and file_read's error said to ask for exec.
5. A dead browser answered form_changed.
6. browser_snapshot with no `on` on an account job: the error names the browser to pass.
7. `cat` inside a `git status` command: the terminal tool and the skill say so, and the eval counts it.
8. A grant's domains were matched two ways (login by the vault entry's domain, navigation by the host).
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from env_eval import metrics
from test_policy_support import make_service

from openajar.core.models import AccountRef, Effect, LaneSpec
from openajar.core.toolsets import TOOLSETS, WORDS
from openajar.mcp import toolsets as ts
from openajar.node.tools.lanes import NO_SITE_LIST, lane_for, lane_sites_short
from openajar.policy.errors import Denied
from openajar.policy.scope import domain_words

REPO = Path(__file__).resolve().parents[2]
SUMMARY = {t.name: t.summary for t in TOOLSETS}


# ---- 1. compact listings ----

def tool(name, description, schema):
    return SimpleNamespace(name=name, description=description, input_schema=schema)


def test_a_listing_is_one_line_a_tool_with_its_arguments():
    t = tool("browser_upload", "Attach inbox files to a file field: ref is the input. Then wait with browser_wait.",
             {"properties": {"on": {}, "ref": {}, "file_id": {}}, "required": ["ref", "file_id"]})
    assert ts.line_of(t) == {"name": "browser_upload", "does": "Attach inbox files to a file field: ref is the input.",
                             "args": "ref, file_id, on?"}
    long = "Every account browser you may use on this node, " * 6
    assert len(ts.first_sentence(long)) <= ts.DOES_CHARS and ts.first_sentence(long).endswith("...")
    many = {"properties": {f"a{i}": {} for i in range(9)}}
    assert ts.arg_line(many).endswith("+3 more")


def test_a_listing_names_how_to_get_one_tool_whole_and_says_where_else_to_look():
    rows = [tool("workflow_run", "Run a workflow now.", {"properties": {"id": {}}, "required": ["id"]})]
    listing = ts.detail("workflows", rows, state="loaded")
    assert listing["tools"] == [{"name": "workflow_run", "does": "Run a workflow now.", "args": "id"}]
    assert 'tools_more("<a tool\'s name>")' in listing["next"] and 'tools_more("flows")' in listing["not_here"]
    whole = ts.detail("workflows", rows, state="loaded", whole=True)
    assert whole["tools"][0]["description"] == "Run a workflow now." and "not_here" not in whole
    text = ts.render(listing)
    assert text.count("\n") >= 3 and '{"name": "workflow_run"' in text and "\n  " in text


# ---- 2. toolsets in a person's words ----

def test_a_saved_routine_is_said_to_be_a_flow_and_workflows_say_so_too():
    assert "routine" in SUMMARY["flows"] and "playbook" in SUMMARY["flows"]
    assert "routine" not in SUMMARY["workflows"]  # Haiku read workflows first because it said "routines"
    assert "download" in SUMMARY["browser"]
    assert all(target in SUMMARY for target in WORDS.values())


@pytest.mark.parametrize(("guess", "toolset"), [("routines", "flows"), ("Playbook", "flows"),
                                                ("saved steps", "flows"), ("schedule", "workflows"),
                                                ("downloads", "browser"), ("passwords", "vault")])
def test_a_wrong_guess_names_the_toolset(guess, toolset):
    groups = {name: [tool("x", "", {})] for name in SUMMARY}
    result, error, _ = ts.more(groups, frozenset({"core"}), guess, lambda _name: True)
    assert result is None and f'tools_more("{toolset}")' in error
    assert "—" not in error


# ---- 3. which site a browser is for ----

def test_a_browser_says_its_sites_and_account_in_one_line():
    spec = LaneSpec(id="acme/northwind", sites=["portal.example.net", "frame:auth.example.net"],
                    account=AccountRef(site="northwind", handle="acme-billing"))
    assert lane_for(spec) == "portal.example.net; the northwind account acme-billing"
    assert lane_sites_short(spec) == "portal.example.net"
    assert lane_for(LaneSpec(id="acme/portal")) == NO_SITE_LIST and lane_sites_short(LaneSpec(id="a/b")) == ""


# ---- 7. cat inside git status ----

def test_reading_a_file_inside_a_git_status_is_a_wrong_turn_and_the_tools_say_so():
    haiku = "git status && git log --oneline -5 && ls -la && cat package.json"  # e01, line 21
    rows = [{"tool": "terminal_exec", "args": {"cmd": haiku}, "ok": True, "text": "{}"}]
    assert [w for w in metrics.wrong_turns(rows) if w.startswith("read a file through terminal_exec")]
    from openajar.env.tools import lane_exec

    assert "never cat or head, also after git status" in " ".join(lane_exec.__doc__.split())
    skill = (REPO / "src/openajar/client/skills/openajar-environment/SKILL.md").read_text()
    assert "not even after `git status &&`" in skill


# ---- 8. one rule for a grant's domains ----

def test_the_domain_error_names_the_value_that_covers_the_host():
    words = domain_words("portal.example.net")
    assert "does not cover portal.example.net" in words and "*.example.net" in words
    assert "*.example.net for its subdomains" in domain_words("example.net")
    assert "*." not in domain_words("198.51.100.10")


async def test_a_login_and_a_navigation_meet_the_same_rule(tmp_path):
    """The login checks the host it types on (test_vault_login.test_full_login), so a grant for
    portal.example.net covers both the page and its login, and a grant for example.net neither."""
    svc, _ = make_service(tmp_path)
    try:
        for domains, host, allowed in ((["portal.example.net"], "portal.example.net", True),
                                       (["example.net"], "portal.example.net", False),
                                       (["*.example.net"], "portal.example.net", True)):
            _, tok = svc.issue(subject={"id": "a"}, workspaces=["acme"], domains=domains, ceiling=Effect.COMMIT,
                               specials={"secret": {}})
            p, g = svc.resolve(tok)
            for effect in (Effect.READ, Effect.SECRET):  # a navigation, a login
                ctx = svc.context(g, principal=p, tool="t", token=tok)
                if allowed:
                    await ctx.authorize(effect, lane_id="acme/portal", domain=host)
                else:
                    with pytest.raises(Denied) as e:
                        await ctx.authorize(effect, lane_id="acme/portal", domain=host)
                    assert e.value.reason == "domain" and "*.example.net" in e.value.message
    finally:
        svc.close()


# ---- 3 to 6 on the dev node, and the measure ----

async def _dev_checks(home: Path) -> dict[str, str]:
    from env_eval import paths
    from live.devnode import dev_node

    from openajar.dev.slotnode import json_of, mcp_client, text_of

    out: dict[str, str] = {}
    async with dev_node(home) as node:
        lanes_token, lanes = paths._seed(node)
        async with mcp_client(node.mcp_url, node.agent_token) as c:
            out["no_on"] = text_of(await c.call_tool("browser_snapshot", {}))
            out["list"] = text_of(await c.call_tool("tools_call", {"name": "browsers_list", "arguments": {}}))
            await c.call_tool("browser_navigate", {"on": paths.LANE, "url": f"{paths.BASE}/compose"})
            snap = text_of(await c.call_tool("browser_snapshot", {"on": paths.LANE}))
            ref = re.findall(r"\[ref=(e\d+)\]", snap)[0]
            lanes.kill(paths.LANE)
            out["died"] = text_of(await c.call_tool("browser_act", {"on": paths.LANE, "ref": ref, "action": "click"}))
            lanes.kill(paths.LANE)
            out["blank"] = text_of(await c.call_tool("browser_snapshot", {"on": paths.LANE}))
        async with mcp_client(node.mcp_url, lanes_token) as c:
            out["file_read"] = text_of(await c.call_tool("file_read", {"path": "invoices/a.pdf"}))
            files = json_of(await c.call_tool("tools_call", {"name": "browser_files", "arguments": {"on": paths.LANE}}))
            got = await c.call_tool("tools_call", {"name": "browser_file_get",
                                                   "arguments": {"on": paths.LANE, "file_id": files["outbox"][0]["id"]}})
            out["file_get"] = text_of(got)
    return out


def test_the_dev_node_answers_say_what_happened(tmp_path):
    out = asyncio.run(_dev_checks(tmp_path / "home"))
    # 6: the browsers to pass, each with its sites
    assert 'on="biz-a/social" (social.example)' in out["no_on"] and 'on="biz-a/shop" (shop.example)' in out["no_on"]
    # 3: the site, and the page a warm browser is on
    assert '"for": "social.example"' in out["list"] and '"page": "https://social.example/' in out["list"]
    # 5: a dead browser is said to be one, with what to do
    assert out["died"].startswith("browser_restarted: the browser of biz-a/social exited on its own")
    assert "fix: Go to the page again with browser_navigate" in out["died"] and "form_changed" not in out["died"]
    assert out["blank"].startswith("(the browser of biz-a/social had exited on its own")
    # 4: the browser's download, not a grant change
    assert "browser_files" in out["file_read"] and "--special exec" not in out["file_read"]
    assert "fix: For a browser's download, call browser_files and browser_file_get" in out["file_read"]
    assert '"fetch": "scp ' in out["file_get"] and "tell them to run `fetch`" in out["file_get"]


def test_haikus_paths_hold_their_budgets():
    """The five paths with no wrong turn, each within its characters, and every listing within its own."""
    from env_eval import paths

    result = paths.measure()
    failing = {name: c for name, c in paths.checks(result).items() if not c["ok"]}
    assert not failing, f"over a budget in tests/env_eval/budgets.toml [paths]: {failing}"
