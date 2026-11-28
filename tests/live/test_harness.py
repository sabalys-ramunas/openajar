"""The live suite's harness, offline: no network and no browser (these run in `make check`).

The table and report, the skip logic, the feature checks, the broken and fixed copies of a flow, the
scripted rescuer on tool answers recorded on real pages (tests/live/recorded/), the rule that a
screenshot fails the test, and the whole harness end to end on the dev node's fake web.
"""

from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from live import features as feat
from live import report, rescuer, stages
from live.meter import Meter, ScreenshotTaken, screenshot_tokens, tokens
from live.node import skip_reason
from live.report import FAILED, PASSED, SKIPPED, XFAIL, FlowRow, QuestionRow
from live.sites import DEV_FLOWS, DEV_SITE, DROPPED, FLOWS, SITES, Drift, flows_of

RECORDED = Path(__file__).parent / "recorded"


def recorded(name: str) -> dict[str, Any]:
    return json.loads((RECORDED / name).read_text())


# ---- the site list ---------------------------------------------------------------------------


def test_the_site_list_meets_the_plan():
    assert len(SITES) >= 8 and len(FLOWS) >= 20
    ids = [s.id for s in SITES]
    assert len(set(ids)) == len(ids)
    for f in FLOWS:
        assert f.site in ids, f.site
        assert f.start.startswith(("https://", "http://"))
        if f.drift is not None and f.drift.kind == "stale":
            assert f.drift.name and f.drift.step >= 1
    for s in SITES:
        assert s.robots and s.terms and s.gives, s.id
        assert flows_of(s.id), f"{s.id} has no flow"
    for host, why in DROPPED.items():
        assert why and not any(host in s.domains for s in SITES)


def test_a_flow_that_types_a_demo_password_takes_it_as_a_param_and_hides_it():
    for f in FLOWS:
        for name in f.secret_params:
            if name in f.params:
                assert stages.params_schema(f)["properties"][name] == {"type": "string"}
        for step in f.steps:
            target = step.get("locator") or {}
            if step.get("type") == "type" and (target.get("name") == "Password" or "password" in target.get("css", "")):
                assert "param" in step and "text" not in step, f.name


def test_every_written_flow_and_its_broken_copy_can_be_a_flow_file_that_flow_test_reads():
    """Live finding (quotes/login on rescue/join): the site names its user name box "Username Password", so a
    literal typed into it read as a password and `openajar flow test` refused the repaired file. A flow file
    never holds what looks like a secret, so each written flow passes that check, broken or not."""
    from openajar.runner.flowfiles import secret_problems
    from openajar.runner.flows import parse_definition

    for f in FLOWS:
        if f.how != "yaml":
            continue
        d = stages.written(f, f.lane)
        for definition in (d, *([stages.broken(d, f.drift)] if f.drift else [])):
            assert secret_problems(parse_definition(definition)) == [], f.id


# ---- report ------------------------------------------------------------------------------------


def row(**stages_: str) -> FlowRow:
    r = FlowRow("books", "poetry", "record", 'renamed: "Poems"')
    for stage, status in stages_.items():
        r.set(stage, status, "because" if status != PASSED else "")
    return r


def test_a_skipped_stage_needs_its_reason():
    r = FlowRow("books", "poetry", "record", "none")
    with pytest.raises(ValueError, match="reason"):
        r.set("rescue", SKIPPED)
    with pytest.raises(ValueError, match="unknown stage"):
        r.set("dance", PASSED)


def test_a_row_passes_on_passed_skipped_with_a_reason_or_xfail_and_never_with_a_screenshot():
    good = row(author=PASSED, run=PASSED, drift=PASSED, data_fix=SKIPPED, rescue=SKIPPED, repair=SKIPPED,
               rerun=XFAIL, accepted=SKIPPED)
    assert good.passed
    assert not row(author=PASSED, run=FAILED).passed
    assert not row(author=PASSED).passed  # stages never decided count as not run
    good.screenshots = 1
    assert not good.passed


def test_skip_rest_fills_only_what_is_not_decided():
    r = row(author=PASSED)
    r.skip_rest("the site did not load")
    assert r.stages["author"].status == PASSED
    assert {s.why for k, s in r.stages.items() if k != "author"} == {"the site did not load"}
    assert r.passed


def test_the_table_has_one_line_per_flow_and_says_why_a_stage_did_not_pass(tmp_path):
    r1 = row(author=PASSED, run=PASSED, drift=PASSED, data_fix=SKIPPED, rescue=PASSED, repair=PASSED,
             rerun=PASSED, accepted=PASSED)
    r1.rescued, r1.tries, r1.brief_tokens, r1.rescuer_calls, r1.read_tokens, r1.seconds = True, 1, 180, 3, 420, 12.4
    r2 = row(author=PASSED, run=FAILED)
    r2.skip_rest("the flow did not run")
    q = QuestionRow("books", "is it there", "browser_find", PASSED, answer_chars=900, answer_tokens=225,
                    snapshot_chars=28000, snapshot_tokens=7000, screenshot_tokens=screenshot_tokens())
    rep = report.build([r1, r2], [q], meta={"date": "2026-11-27", "commit": "abc1234", "dirty": False})
    text = report.render(rep)
    lines = text.splitlines()
    assert lines[0].startswith("live suite, 2026-11-27, commit abc1234: 2 flows on 1 sites, 1 passed")
    assert "| books | poetry | renamed: \"Poems\" | ok | ok | ok | skip | ok | ok | ok | ok | yes | 1 | 180 | 3 | 420 | 0 | 12 |" \
        in lines
    assert any(line.startswith("| books | poetry |") and "FAIL" in line for line in lines)
    assert "| books | is it there | browser_find | 225 | 7000 | 1366 | 97% |" in lines
    assert any("FAIL run: because" in line for line in lines)
    assert rep["summary"]["all_passed"] is False and rep["summary"]["stages"]["run"] == {"passed": 1, "failed": 1}
    path = tmp_path / "live.json"
    report.write(rep, path)
    assert report.main([str(path)]) == 1
    rep2 = report.build([r1], [q], meta={"date": "2026-11-27", "commit": "abc1234", "dirty": False})
    report.write(rep2, path)
    assert report.main([str(path)]) == 0
    assert report.main([]) == 2


def test_run_again_that_waits_for_a_person_is_its_own_result_and_both_passes_are_counted():
    waiting = row(author=PASSED, run=PASSED, drift=PASSED, data_fix=PASSED, rescue=PASSED, repair=PASSED)
    waiting.rescued = True
    waiting.set("rerun", report.WAITS, "the repair waits for a person")
    waiting.set("accepted", PASSED)
    failed = row(author=PASSED, run=PASSED, drift=PASSED, data_fix=PASSED, rescue=PASSED, repair=PASSED,
                 rerun=FAILED, accepted=FAILED)
    failed.rescued = True
    assert not waiting.passed and waiting.stages["rerun"].status != FAILED
    built = report.build([waiting, failed], [], meta={"date": "d", "commit": "c"})
    s = built["summary"]
    assert (s["rescued"], s["repaired"], s["run_again"], s["run_again_waits"], s["after_accept"]) == (2, 2, 0, 1, 1)
    text = report.render(built)
    assert "| person | ok |" in text and "rescued 2, repaired 2, run again 0 (1 wait for a person)" in text
    assert "person run again: the repair waits for a person" in text


def test_tokens_and_the_screenshot_estimate():
    assert tokens(0) == 0 and tokens(1) == 1 and tokens(4) == 1 and tokens(5) == 2
    assert screenshot_tokens(1280, 800) == 1366


# ---- where it runs --------------------------------------------------------------------------


def test_the_suite_skips_with_a_reason_that_says_how_to_run_it():
    mac = skip_reason(platform="darwin", env={})
    assert mac and "live-rescue.sh" in mac and "Linux" in mac
    no_x = skip_reason(platform="linux", which=lambda _: None, env={})
    assert no_x and "Xvfb" in no_x
    no_fox = skip_reason(platform="linux", which=lambda _: "/usr/bin/Xvfb",
                         has_module=lambda m: None if m == "camoufox" else object(), env={})
    assert no_fox and "camoufox" in no_fox
    offline = skip_reason(platform="linux", which=lambda _: "/usr/bin/Xvfb", has_module=lambda m: object(),
                          env={"OPENAJAR_TEST_NO_INTERNET": "1"})
    assert offline and "no way out" in offline
    assert skip_reason(platform="linux", which=lambda _: "/usr/bin/Xvfb", has_module=lambda m: object(),
                       env={}) is None


def test_live_tests_are_marked_live_and_network_and_deselected_by_default():
    import tomllib

    from live import test_live

    marks = {m.name for m in test_live.pytestmark}
    assert marks == {"live", "network"}
    conf = tomllib.loads((Path(__file__).resolve().parents[2] / "pyproject.toml").read_text())["tool"]["pytest"][
        "ini_options"]
    assert "not live" in conf["addopts"]
    assert any(m.startswith("live:") for m in conf["markers"])


# ---- features: a stage that waits for a feature skips with "not built yet" ------------------


def test_a_missing_tool_skips_its_stage_as_not_built_yet():
    f = feat.Features({"browser_find": {}, "flow_run": {"properties": {"name": {}}}})
    assert f.missing("find") is None
    assert f.missing("rescue") == "not built yet: no run_rescue"
    assert f.missing("inspect") == "not built yet: no browser_inspect"
    assert not f.takes("flow_run", "rescue")
    f.tools["flow_run"]["properties"]["rescue"] = {}
    assert f.takes("flow_run", "rescue")
    assert f.public()["find"] is True and f.public()["rescue"] is False


def test_the_executor_feature_is_read_from_the_run_result():
    assert not feat.executor_reports_matched({"steps": [{"path": "1", "status": "done"}]})
    assert feat.executor_reports_matched({"steps": [{"path": "1", "status": "done", "matched": 0}]})
    assert not feat.executor_reports_matched(None)


# ---- the broken and the fixed copies -------------------------------------------------------------


BASE = {"id": "live.books.poetry", "title": "Open Poetry", "lane": "live/books", "effect": "read",
        "params": {"type": "object", "properties": {}},
        "steps": [{"type": "navigate", "url": "https://books.toscrape.com/"},
                  {"type": "branch", "if": {"locator": {"role": "dialog"}, "condition": {"kind": "exists"}},
                   "then": [{"type": "click", "locator": {"role": "button", "name": "Close"}}]},
                  {"type": "click", "locator": {"role": "link", "name": "Poetry"}},
                  {"type": "readback", "locator": {"role": "heading", "name": "Poetry"},
                   "condition": {"kind": "exists"}}]}


def test_the_stale_copy_changes_one_name_and_its_fix_as_data_keeps_todays_as_an_alternate():
    drift = Drift("stale", "relocate", ("add_alternate",), step=2, name="Poems")
    bad = stages.broken(BASE, drift)
    assert bad["id"] == "live.books.poetry-stale"
    assert bad["steps"][2]["locator"] == {"role": "link", "name": "Poems"}
    assert BASE["steps"][2]["locator"]["name"] == "Poetry"  # the original is untouched
    fixed = stages.fixed_as_data(BASE, drift)
    assert fixed["id"] == "live.books.poetry-data"
    assert fixed["steps"][2]["locator"]["name"] == "Poems"
    assert fixed["steps"][2]["alternates"] == [{"role": "link", "name": "Poetry"}]


def test_the_popup_copy_drops_the_handler_and_its_fix_as_data_declares_it_as_an_interruption():
    drift = Drift("popup", "dismiss", ("add_interruption",))
    bad = stages.broken(BASE, drift)
    assert bad["id"].endswith("-nopopup") and [s["type"] for s in bad["steps"]] == ["navigate", "click", "readback"]
    fixed = stages.fixed_as_data(BASE, drift)
    assert fixed["interruptions"] == [{"name": "popup", "when": {"role": "dialog"},
                                       "steps": [{"type": "click", "locator": {"role": "button", "name": "Close"}}]}]


def test_a_written_flow_starts_at_its_page_and_hides_its_secret_params():
    flow = next(f for f in FLOWS if f.site == "internet" and f.name == "login")
    d = stages.written(flow, "live/internet")
    assert d["id"] == "live.internet.login" and d["steps"][0] == {"type": "navigate", "url": flow.start}
    assert d["params"]["properties"]["password"] == {"type": "string"}
    assert d["params"]["required"] == ["password"]


def test_helpers_read_refs_briefs_and_errors():
    snap = '- link "Poetry" [ref=f7e63] [cursor=pointer]:\n- link "Poems and more" [ref=e9]'
    assert stages.ref_in(snap, "link", "Poetry") == "f7e63"
    assert stages.ref_in(snap, "link", "Poem") is None
    assert stages.brief_of({"rescue": {"needed": {"step": {"path": "1"}}}}) == {"step": {"path": "1"}}
    assert stages.brief_of({"rescue": {"step": {"path": "1"}}}) == {"step": {"path": "1"}}
    assert stages.brief_of({"status": "failed"}) is None
    assert stages.drift_text(next(f for f in FLOWS if f.name == "poetry")) == 'renamed: "Poems"'


# ---- the scripted rescuer, on tool answers recorded on real pages -----------------------------


class Answers:
    """A stand-in MCP session: each tool answers from a list, in order; every call is kept."""

    def __init__(self, answers: dict[str, list[Any]]):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, tool: str, args: dict[str, Any]) -> Any:
        self.calls.append((tool, args))
        queue = self.answers.get(tool) or [{"error": f"no answer for {tool}"}]
        value = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(value, SimpleNamespace):
            return value
        text = value if isinstance(value, str) else json.dumps(value)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], is_error=False)


def test_matches_are_read_from_browser_find_lines():
    els = rescuer.matches_of({"matches": ['link "Poetry" [ref=f7e63]', 'button "Save" [ref=e12] within region "P"',
                                          "[ref=e3]", 'button [ref=e4]']})
    assert [(e.ref, e.role, e.name) for e in els] == [("f7e63", "link", "Poetry"), ("e12", "button", "Save"),
                                                      ("e4", "button", "")]


def test_the_rescuer_relocates_to_the_top_candidate_of_a_real_find_answer():
    found = recorded("books-find-stale.json")  # browser_find on books.toscrape.com, link "Poems" (yesterday's name)
    brief = {"step": {"path": "1", "type": "click"}, "error": {"code": "element_not_found"},
             "candidates": found["candidates"]}
    client = Answers({"browser_inspect": [{"element": 'link "Poetry"', "clickable": True, "visible": True}]})
    fix = asyncio.run(rescuer.decide(Meter(client), "live/books", brief))
    assert fix.kind == "relocate" and fix.args == {"ref": "f7e63", "keep_old": True}
    assert fix.call_args("run_1") == {"id": "run_1", "kind": "relocate", "ref": "f7e63", "keep_old": True}
    assert [t for t, _ in client.calls] == ["browser_inspect"]


def test_the_rescuer_answers_a_consent_dialog_with_the_least_it_can_agree_to():
    brief = {"blocking": {"ref": "e31", "text": 'dialog "Cookies"'}, "candidates": [{"ref": "e44", "text": "x"}]}
    client = Answers({"browser_find": [{"count": 3, "matches": [
        'button "Accept all" [ref=e40]', 'button "Reject all" [ref=e41]', 'button "Settings" [ref=e42]']}]})
    fix = asyncio.run(rescuer.decide(Meter(client), "live/x", brief))
    assert fix.kind == "dismiss" and fix.args == {"ref": "e41", "when": "e31"}
    assert client.calls[0] == ("browser_find", {"on": "live/x", "role": "button", "within": "e31"})


def test_the_rescuer_dismisses_what_covers_the_top_candidate():
    brief = {"candidates": [{"ref": "e13", "text": 'link "click here"'}]}
    inspect = {"element": 'link "click here"', "clickable": False, "why": "covered by generic",
               "covered_by": {"ref": "e20", "text": "generic"}}
    client = Answers({"browser_inspect": [inspect],
                      "browser_find": [{"count": 0, "matches": []}, {"count": 0, "matches": []},
                                       {"count": 1, "matches": ['paragraph "Close" [ref=e22]']}]})
    fix = asyncio.run(rescuer.decide(Meter(client), "live/internet", brief))
    assert fix.kind == "dismiss" and fix.args == {"ref": "e22", "when": "e20"}
    inspect["covered_by"]["close"] = {"ref": "e23", "text": 'button "Close"'}
    client = Answers({"browser_inspect": [inspect]})
    fix = asyncio.run(rescuer.decide(Meter(client), "live/internet", brief))
    assert fix.args == {"ref": "e23", "when": "e20"}


def test_the_rescuer_gives_up_when_the_brief_names_nothing():
    fix = asyncio.run(rescuer.decide(Meter(Answers({})), "live/x", {"candidates": []}))
    assert fix.kind == "give_up" and fix.args["reason"]


# ---- a screenshot anywhere fails the test --------------------------------------------------------


def test_a_screenshot_call_fails_before_it_reaches_the_node():
    client = Answers({"browser_snapshot": ["- button \"Post\" [ref=e1]"]})
    meter = Meter(client)
    with pytest.raises(ScreenshotTaken, match="browser_screenshot"):
        asyncio.run(meter.call("browser_screenshot", {"on": "live/x"}, role="rescuer"))
    with pytest.raises(ScreenshotTaken, match="browser_screenshot"):
        asyncio.run(meter.call("tools_call", {"name": "browser_screenshot", "arguments": {"on": "live/x"}}))
    assert client.calls == []
    image = SimpleNamespace(content=[SimpleNamespace(type="image", data="...")], is_error=False)
    with pytest.raises(ScreenshotTaken, match="image"):
        asyncio.run(Meter(Answers({"browser_snapshot": [image]})).call("browser_snapshot", {"on": "live/x"}))
    res = asyncio.run(meter.call("browser_snapshot", {"on": "live/x"}, role="question"))
    assert res.text.startswith("- button") and meter.totals()["calls"] == 1 and meter.totals()["screenshots"] == 0


# ---- the whole harness on the dev node: no network, no browser ----------------------------------


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@asynccontextmanager
async def dev_node(home: Path):
    from openajar.dev.node import run

    announced: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    stop = asyncio.Event()
    task = asyncio.create_task(run(home=home, port=free_port(), seed_lanes=True,
                                   announce=lambda n: announced.done() or announced.set_result(n), stop=stop))
    try:
        yield await asyncio.wait_for(announced, 30)
    finally:
        stop.set()
        await asyncio.wait_for(task, 30)


async def no_pause(seconds: float) -> None:
    return None


def approve_here(home: Path, approval_id: str) -> bool:
    """What `openajar approvals approve` does (live.node.approve_in), in this process: the CLI's start
    alone takes seconds on a Mac."""
    from openajar.core.config import load_config
    from openajar.policy.service import PolicyService

    PolicyService(home, node_config=load_config(home)).approvals.decide(approval_id, "approve", by="owner:cli")
    return True


def accept_here(home: Path, repair_id: str) -> dict[str, Any]:
    """What `openajar flows repair accept` does (live.node.accept_in), in this process."""
    from openajar.core.models import Principal
    from openajar.core.runtime import Runtime
    from openajar.runner.rescue.repair_cli import CLI_OWNER
    from openajar.runner.service import build

    runtime = Runtime()
    runner = build(runtime, home=home)
    try:
        owner = Principal(kind="human", id="owner", owner="owner", grant_id="owner")
        return runtime.require("repairs").accept_in_person(repair_id, owner=owner, by=CLI_OWNER)
    finally:
        runner.store.close()


def dev_target(node: Any) -> stages.Target:
    async def approve(approval_id: str) -> bool:
        return await asyncio.to_thread(approve_here, node.home, approval_id)

    async def accept(repair_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(accept_here, node.home, repair_id)

    return stages.Target(url=node.mcp_url, token=node.agent_token, approve=approve, accept=accept,
                         lane_of=lambda site: "biz-a/social", pause=no_pause, poll_s=0.1)


async def test_the_harness_runs_end_to_end_on_the_dev_node(tmp_path):
    async with dev_node(tmp_path / "home") as node:
        target = dev_target(node)
        flow = DEV_FLOWS[0]
        r, definition, features = await stages.run_flow(target, DEV_SITE, flow)
        assert features["find"] is True
        assert r.stages["author"].status == PASSED, r.stages
        assert r.stages["run"].status == PASSED, r.stages["run"]
        assert r.stages["drift"].status == PASSED, r.stages["drift"]
        assert "element_not_found" in r.stages["drift"].why or "waits" in r.stages["drift"].why
        for stage in ("data_fix", "rescue", "repair", "rerun", "accepted"):
            st = r.stages[stage]
            assert st.status in (PASSED, FAILED) or st.why, (stage, st)
        if r.rescued:  # the second pass: the owner accepted the repair, and the flow ran with no rescue
            assert r.stages["accepted"].status == PASSED, r.stages["accepted"]
            assert r.stages["rerun"].status in (PASSED, report.WAITS), r.stages["rerun"]
        if r.stages["rescue"].status != SKIPPED:  # run_rescue is on this node: the rescuer read a brief
            assert r.tries >= 1 and r.brief_tokens > 0 and r.rescuer_calls >= 1
        assert r.screenshots == 0
        assert r.approvals >= 1  # the agent read the page, so its run of a commit flow waited for the owner
        assert definition is not None and definition["id"] == "biz-a.social.compose"
        asked = await stages.ask(target, DEV_SITE, flow, definition)
        assert [q.question for q in asked] == [q for q, _, _ in stages.QUESTIONS]
        for q in asked:
            assert q.passed, q
            if q.status == PASSED:
                assert 0 < q.answer_tokens and q.snapshot_tokens > 0


async def test_the_dev_node_brief_names_what_browser_find_names(tmp_path):
    """Once a finding (a dev tab's run read no outline, so the brief named no candidate): the dev tab's
    outline is now the one its snapshot reads (openajar.dev.web.DevDriver.outline)."""
    async with dev_node(tmp_path / "home") as node:
        target = dev_target(node)
        async with stages.session(target) as (meter, features):
            if features.missing("rescue"):
                pytest.skip(features.missing("rescue"))
            fr = stages.FlowRun(target, meter, features, DEV_SITE, DEV_FLOWS[0])
            await fr.author()
            await fr.run_plain()
            await fr.break_it()
            brief = stages.brief_of(fr.drift_run) or {}
            await meter.call("run_rescue", {"id": fr.drift_run["id"], "kind": "give_up", "reason": "test"})
        assert [c["text"] for c in brief.get("candidates") or []][:1] == ['button "New post"']


def test_a_recorded_flow_breaks_the_step_named_like_the_recording():
    d = {"id": "live.internet.challenging", "title": "Challenging", "steps": [
        {"type": "navigate", "url": "https://x.example/"},
        {"type": "wait_for", "locator": {"role": "heading", "name": "Challenging DOM"}},
        {"type": "click", "locator": {"role": "link", "name": "baz", "within": {"role": "row", "nth": 0}}}]}
    drift = Drift("stale", "relocate", ("add_alternate",), name="quux", of="foo|bar|baz|qux")
    assert stages.stale_index(d, drift) == 2
    assert stages.broken(d, drift)["steps"][2]["locator"]["name"] == "quux"
    with pytest.raises(ValueError, match="no step"):
        stages.stale_index(d, Drift("stale", "relocate", ("add_alternate",), name="x", of="nothing"))


def test_a_site_that_does_not_load_is_trouble_not_a_failure_of_the_flow():
    slow = {"status": "failed", "error": {"code": "engine_error", "step": "0", "type": "navigate",
                                          "message": "navigation to https://x.example/ failed: Page.goto: Timeout"}}
    assert stages.site_trouble(slow).startswith("the site did not load")
    broken_flow = {"status": "failed", "error": {"code": "element_not_found", "step": "1", "type": "click",
                                                 "message": "no element matches button \"Post\""}}
    assert stages.site_trouble(broken_flow) is None


def test_the_rescuer_finds_a_candidate_again_when_its_ref_is_refused():
    """Seen on the real browser: the brief's refs were refused (`Invalid frame in aria-ref selector`)."""
    refused = SimpleNamespace(content=[SimpleNamespace(type="text", text="engine_error: browser_inspect failed")],
                              is_error=True)
    brief = {"candidates": [{"ref": "f7e63", "text": 'link "Poetry"', "why": "same role, same anchor"}]}
    client = Answers({"browser_inspect": [refused, {"element": 'link "Poetry"', "clickable": True}],
                      "browser_find": [{"count": 1, "matches": ['link "Poetry" [ref=f9e63]']}]})
    fix = asyncio.run(rescuer.decide(Meter(client), "live/books", brief))
    assert fix.kind == "relocate" and fix.args == {"ref": "f9e63", "keep_old": True}
    assert client.calls[1] == ("browser_find", {"on": "live/books", "role": "link", "name": "Poetry"})
    assert rescuer.role_and_name('button "Publish" within dialog "Create post"') == ("button", "Publish")
