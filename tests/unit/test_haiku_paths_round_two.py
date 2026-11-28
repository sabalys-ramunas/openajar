"""Round two of what the agent task suite of 2026-11-28 saw agents trip on (docs/agent-tasks/failures-2026-11-28.json
on agents/tasks), after the first round (test_haiku_paths.py): one test per item, and the paths it adds to
tests/env_eval/paths.py.

1. A browser call with no `on` on a grant of account browsers said to open an environment the grant cannot open
   (p01 to p06, 8 runs): the error names the account browser for the page, its fix line says to call again with
   it, and environment_open's refusal points to the account browsers rather than a dead end.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openajar.core import catalog
from openajar.core.models import LaneSpec
from openajar.environments import routing
from openajar.environments.errors import NoEnvironment
from openajar.mcp.registry import with_catalog_lines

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
