"""The live suite's stages for one flow, and the three debugging questions for one site.

Everything goes over the node's MCP tools with an agent's grant, as an outside agent's calls would:
browser_navigate, browser_find, browser_act, flow_record_start and flow_record_stop to record;
flow_save, flow_run and run_status to run; run_rescue, flow_repairs and flow_repair_accept once
the node has them. The owner is the only other party: a run that waits for a person (an agent's
commit after it read a web page, docs/CONFIRMATIONS.md) is approved by the owner, who is present
for this suite, and each approval is counted in the row.

Stages (report.STAGES), each passed, failed, skipped with its reason, or xfail with a finding:

author    the flow is recorded on the real page (or written by hand) and saved
run       a run with no model ends succeeded_verified
drift     the copy with yesterday's locator (or with its popup handler taken out) breaks where it
          should: failed with element_not_found today, waiting_rescue once the rescue stop is built
data_fix  the same break, fixed as data: the old locator with an alternate, or the popup as an
          interruption, runs verified with no model (package 2)
rescue    the waiting run is rescued over run_rescue by the scripted rescuer (rescuer.py) from the
          brief, browser_find and browser_inspect only (package 3)
repair    the repair holds the patch operations expected, `openajar flow repair apply` on a copy of
          the YAML changes only that step, and `openajar flow test` passes offline (package 4)
rerun     the broken copy runs again with no rescue (the proven repair is reused), and the accepted
          patched version runs verified; `waits` (not a pass) when the repair waits for a person (D4)
accepted  the second pass: the owner accepts the repair in person (`openajar flows repair accept`), and the
          flow then runs again verified with no rescue
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from live import features as feat
from live import rescuer
from live.meter import Meter, Result, screenshot_tokens, tokens
from live.report import FAILED, NOT_BUILT, PASSED, SKIPPED, WAITS, XFAIL, FlowRow, QuestionRow
from live.sites import Drift, LiveFlow, Site

DONE = frozenset({"succeeded_verified", "succeeded_unverified", "partial", "failed", "cancelled"})
WAITING_RESCUE = "waiting_rescue"
RUN_WAIT_S = 240.0
POLL_S = 1.5
MAX_TRIES = 3


@dataclass
class Target:
    """Where the suite runs: a live node with a real browser, or the dev node's fake web."""
    url: str
    token: str
    approve: Callable[[str], Awaitable[bool]]      # the owner, present, approves one approval id
    lane_of: Callable[[Site], str]
    pause: Callable[[float], Awaitable[None]] = asyncio.sleep
    cli_env: dict[str, str] = field(default_factory=dict)  # env for `openajar flow ...` against this node
    client: Callable[[], Any] | None = None         # an async context manager giving an MCP session
    poll_s: float = POLL_S                          # how often a waiting run is read again
    # the owner, present, accepts one repair in person (`openajar flows repair accept`): its answer, or None
    accept: Callable[[str], Awaitable[dict[str, Any] | None]] | None = None


def flow_id(flow: LiveFlow, lane: str) -> str:
    return lane.replace("/", ".") + "." + flow.name


def params_schema(flow: LiveFlow) -> dict[str, Any]:
    props = {name: {"type": "string", **({} if name in flow.secret_params else {"show": True})}
             for name in flow.params}
    return {"type": "object", "properties": props, "required": sorted(props), "additionalProperties": False}


def written(flow: LiveFlow, lane: str) -> dict[str, Any]:
    """A hand-written flow (how == "yaml") as flow_save takes it."""
    return {"id": flow_id(flow, lane), "title": flow.title, "lane": lane, "effect": "read",
            "description": f"Live suite: {flow.title}.", "params": params_schema(flow),
            "steps": [{"type": "navigate", "url": flow.start}, *copy.deepcopy(list(flow.steps))]}


def stale_index(definition: dict[str, Any], drift: Drift) -> int:
    """The step that gets yesterday's name: `drift.step`, or for a recorded flow the first step whose
    locator has one of the names in `drift.of`."""
    if not drift.of:
        return drift.step
    names = drift.of.split("|")
    for i, step in enumerate(definition["steps"]):
        if (step.get("locator") or {}).get("name") in names:
            return i
    raise ValueError(f"no step of {definition['id']} has a locator named {drift.of}")


def broken(definition: dict[str, Any], drift: Drift) -> dict[str, Any]:
    """The copy that breaks: yesterday's name on one step, or the popup handler taken out."""
    out = copy.deepcopy(definition)
    if drift.kind == "stale":
        step = out["steps"][stale_index(definition, drift)]
        step["locator"] = {**step["locator"], "name": drift.name}
        out["id"] = definition["id"] + "-stale"
    else:
        out["steps"] = [s for s in out["steps"] if s.get("type") != "branch"]
        out["id"] = definition["id"] + "-nopopup"
    out["title"] = f"{definition['title']} (broken on purpose)"
    return out


def fixed_as_data(definition: dict[str, Any], drift: Drift) -> dict[str, Any]:
    """The same break, fixed with the plan's data: the stale locator keeps today's as an alternate,
    or the popup handler becomes an interruption (docs/design/rescue.md section 3)."""
    out = broken(definition, drift)
    if drift.kind == "stale":
        i = stale_index(definition, drift)
        out["steps"][i]["alternates"] = [copy.deepcopy(definition["steps"][i]["locator"])]
    else:
        branch = next(s for s in definition["steps"] if s.get("type") == "branch")
        out["interruptions"] = [{"name": "popup", "when": branch["if"]["locator"],
                                 "steps": copy.deepcopy(branch["then"])}]
    out["id"] = definition["id"] + "-data"
    return out


def drift_text(flow: LiveFlow) -> str:
    if flow.drift is None:
        return "none"
    if flow.drift.kind == "popup":
        return "popup"
    return f"renamed: \"{flow.drift.name}\""


def ref_in(text: str, role: str, name: str) -> str | None:
    """The ref of `role "name"` in a snapshot or a find answer."""
    pattern = re.compile(rf'{re.escape(role)} "{re.escape(name)}"[^\n]*?\[ref=([a-z0-9]+)\]')
    m = pattern.search(text)
    return m.group(1) if m else None


def run_status(run: dict[str, Any] | None) -> str:
    return str((run or {}).get("status") or "")


def error_of(run: dict[str, Any] | None) -> dict[str, Any]:
    return (run or {}).get("error") or {}


def site_trouble(run: dict[str, Any] | None) -> str | None:
    """Why a run says nothing about the flow: the site did not load (a navigation that failed or timed
    out). Such a row skips with the reason; a slow or absent site never fails the suite."""
    err = error_of(run)
    text = f"{err.get('code', '')} {err.get('message', '')}"
    if err.get("type") == "navigate" or "navigation to" in text or "Page.goto" in text:
        return f"the site did not load: {err.get('message', '')}"[:240]
    return None


def brief_of(run: dict[str, Any] | None) -> dict[str, Any] | None:
    rescue = (run or {}).get("rescue")
    if not isinstance(rescue, dict):
        return None
    needed = rescue.get("needed")
    return needed if isinstance(needed, dict) else rescue


@dataclass
class FlowRun:
    """One flow through every stage, on one MCP session."""
    target: Target
    meter: Meter
    features: feat.Features
    site: Site
    flow: LiveFlow
    row: FlowRow = field(init=False)
    definition: dict[str, Any] | None = None
    params: dict[str, str] = field(default_factory=dict)
    base_run: dict[str, Any] | None = None
    drift_run: dict[str, Any] | None = None
    rescued_run: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        self.lane = self.target.lane_of(self.site)
        self.id = flow_id(self.flow, self.lane)
        self.row = FlowRow(self.site.id, self.flow.name, self.flow.how, drift_text(self.flow))
        self.params = dict(self.flow.params)

    async def call(self, tool: str, args: dict[str, Any], role: str = "author") -> Result:
        return await self.meter.call(tool, args, role=role)

    async def page_load(self) -> None:
        await self.target.pause(self.site.delay_s)

    # ---- running a flow ------------------------------------------------------------------

    async def run(self, name: str, *, rescue: bool = False, version: str | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {"name": name, "params": self.params, "wait_seconds": 30}
        if version:
            args["version"] = version
        if rescue and self.features.takes("flow_run", "rescue"):
            args["rescue"] = "caller"
        res = await self.call("flow_run", args, role="runner")
        if res.error or not isinstance(res.data, dict):
            return {"status": "error", "error": {"code": "tool_error", "message": res.text[:400]}}
        return await self.follow(res.data)

    async def follow(self, run: dict[str, Any]) -> dict[str, Any]:
        """Approve what waits for the owner and poll until the run ends or waits for a rescue."""
        approved: set[str] = set()
        deadline = time.monotonic() + RUN_WAIT_S
        while run_status(run) not in DONE and run_status(run) != WAITING_RESCUE:
            ap = run.get("approval_id")
            if run_status(run) == "waiting_approval" and ap and ap not in approved:
                approved.add(ap)
                if await self.target.approve(ap):
                    self.row.approvals += 1
            if time.monotonic() > deadline:
                run["status"] = run.get("status") or "timeout"
                run.setdefault("error", {"code": "suite_timeout", "message": f"no end in {RUN_WAIT_S:.0f} s"})
                return run
            await asyncio.sleep(self.target.poll_s)
            res = await self.call("run_status", {"id": run["id"]}, role="runner")
            if isinstance(res.data, dict) and res.data.get("id"):
                run = res.data
        return run

    # ---- author ----------------------------------------------------------------------------

    async def author(self) -> None:
        mark = self.meter.mark()
        try:
            await self._author()
        finally:
            self.row.author_tokens = self.meter.totals(mark, "author")["tokens"]

    async def _author(self) -> None:
        if self.flow.how == "record":
            definition = await self.record()
        else:
            definition = written(self.flow, self.lane)
        if definition is None:
            return
        res = await self.call("flow_save", {"definition": definition})
        if res.error:
            self.row.set("author", FAILED, f"flow_save refused it: {res.text[:300]}")
            return
        self.definition = definition
        note = res.get("effect_note")
        if note:
            self.row.notes.append(f"saved: {note}")
        self.row.set("author", PASSED)

    async def find_ref(self, role: str, name: str) -> str | None:
        if self.features.has("browser_find"):
            names = name.split("|")
            res = await self.call("browser_find", {"on": self.lane, "role": role,
                                                   **({"name": name} if len(names) == 1 else {})})
            for el in rescuer.matches_of(res.data):
                if el.role == role and el.name in names:
                    return el.ref
            return None
        snap = await self.call("browser_snapshot", {"on": self.lane})
        return next((ref for n in name.split("|") if (ref := ref_in(snap.text, role, n))), None)

    async def record(self) -> dict[str, Any] | None:
        nav = await self.call("browser_navigate", {"on": self.lane, "url": self.flow.start})
        await self.page_load()
        if nav.error:
            self.row.set("author", SKIPPED, f"the site did not load: {nav.text[:200]}")
            return None
        started = await self.call("flow_record_start", {"on": self.lane})
        if started.error:
            self.row.set("author", FAILED, f"flow_record_start: {started.text[:300]}")
            return None
        typed: list[str] = []
        try:
            for act in self.flow.record:
                ref = await self.find_ref(act.role, act.name)
                if ref is None:
                    self.row.set("author", FAILED, f'{act.role} "{act.name}" is not on the page to record')
                    return None
                args: dict[str, Any] = {"on": self.lane, "ref": ref, "action": act.action}
                if act.text is not None:
                    args["text"] = act.text
                    typed.append(act.text)
                res = await self.call("browser_act", args)
                if res.error or res.get("ok") is False:
                    self.row.set("author", FAILED, f"browser_act on {act.role} \"{act.name}\": {res.text[:300]}")
                    return None
                await self.page_load()
        finally:
            stop = await self.call("flow_record_stop", {"on": self.lane, "name": self.id, "effect": "read",
                                                        "title": self.flow.title, "save": False})
        definition = stop.get("definition")
        if stop.error or not isinstance(definition, dict):
            self.row.set("author", FAILED, f"flow_record_stop: {stop.text[:300]}")
            return None
        steps = definition.get("steps") or []
        if not steps or steps[0].get("type") != "navigate":
            steps.insert(0, {"type": "navigate", "url": self.flow.start})
        steps += copy.deepcopy(list(self.flow.readbacks))
        definition["steps"] = steps
        first = next((s for s in steps if s.get("locator")), None)
        if first is not None:
            self.row.notes.append(f"recorded: {json.dumps(first['locator'], sort_keys=True)}")
        # the recorder turns typed text into params: give each the text that was typed, in order
        inputs = [s.get("param") for s in steps if s.get("type") in ("type", "fill") and s.get("param")]
        self.params = {**{p: t for p, t in zip(inputs, typed, strict=False)}, **self.params}
        return definition

    # ---- run, then break -------------------------------------------------------------------

    async def run_plain(self) -> None:
        self.base_run = run = await self.run(self.id)
        await self.page_load()
        status = run_status(run)
        if status == "succeeded_verified":
            self.row.set("run", PASSED)
        elif site_trouble(run):
            self.row.set("run", SKIPPED, site_trouble(run) or "")
        elif self.flow.varies:
            self.row.set("run", XFAIL, f"{status} {error_of(run).get('code', '')}: {self.flow.varies}".strip())
        elif self.flow.known:
            self.row.set("run", XFAIL, self.flow.known)
        else:
            err = error_of(run)
            self.row.set("run", FAILED, f"{status} at step {err.get('step', '?')}: {err.get('code', '')} "
                                        f"{err.get('message', '')}"[:300])

    async def break_it(self) -> None:
        drift = self.flow.drift
        assert drift is not None and self.definition is not None
        bad = broken(self.definition, drift)
        res = await self.call("flow_save", {"definition": bad})
        if res.error:
            self.row.set("drift", FAILED, f"flow_save refused the broken copy: {res.text[:300]}")
            return
        mark = self.meter.mark()
        t0 = time.monotonic()
        self.drift_run = run = await self.run(bad["id"], rescue=True)
        self.rescue_mark, self.rescue_t0 = mark, t0
        await self.page_load()
        status, err = run_status(run), error_of(run)
        if status == WAITING_RESCUE:
            self.row.set("drift", PASSED, "waits for a rescue")
        elif site_trouble(run):
            self.row.set("drift", SKIPPED, site_trouble(run) or "")
        elif status in ("failed", "partial") and err.get("acted") is not True:
            where = err.get("step")
            expected = str(stale_index(self.definition, drift)) if drift.kind == "stale" else None
            if expected is not None and where != expected:
                self.row.set("drift", FAILED, f"broke at step {where}, not at step {expected}: {err.get('code')}")
            else:
                self.row.set("drift", PASSED, f"failed at step {where} with {err.get('code')} (no rescue yet)")
        elif status == "succeeded_verified" and drift.kind == "popup":
            self.row.set("drift", SKIPPED, "the popup did not show on this load, so nothing broke")
        else:
            self.row.set("drift", FAILED, f"{status}: the broken copy did not break as expected "
                                          f"({err.get('code', '')} {err.get('message', '')})"[:300])

    async def data_fix(self) -> None:
        """The break fixed as data. Whether the executor tries alternates and interruptions (package 2)
        is read from the run itself: a step result with `matched` or `interruptions`. A run that fails
        at the broken step with neither, right after the same locator passed in the plain run, comes
        from an executor that did not try them."""
        assert self.flow.drift is not None and self.definition is not None
        fixed = fixed_as_data(self.definition, self.flow.drift)
        res = await self.call("flow_save", {"definition": fixed})
        if res.error:
            if "alternates" in res.text or "interruptions" in res.text:
                self.row.set("data_fix", SKIPPED, f"{NOT_BUILT}: flow_save does not take alternates or "
                                                  "interruptions (package 1)")
            else:
                self.row.set("data_fix", FAILED, f"flow_save refused the fix as data: {res.text[:300]}")
            return
        run = await self.run(fixed["id"])
        await self.page_load()
        used = feat.executor_reports_matched(run) or any(
            isinstance(s, dict) and ("interruptions" in s or "interruption" in s) for s in run.get("steps") or [])
        verified = run_status(run) == "succeeded_verified"
        if site_trouble(run):
            self.row.set("data_fix", SKIPPED, site_trouble(run) or "")
        elif verified and (used or self.flow.drift.kind == "stale"):
            self.row.set("data_fix", PASSED, "alternate matched" if feat.executor_reports_matched(run) else "")
        elif verified:
            self.row.set("data_fix", SKIPPED, "the popup did not show on this load, so its interruption had "
                                              "nothing to do")
        elif not used and run_status(self.base_run) == "succeeded_verified":
            self.row.set("data_fix", SKIPPED, f"{NOT_BUILT}: the run tried no alternate or interruption "
                                              "(they run with package 2)")
        else:
            self.row.set("data_fix", FAILED, f"{run_status(run)}: {error_of(run).get('message', '')}"[:300])

    # ---- rescue, repair, run again -----------------------------------------------------------

    async def rescue(self) -> None:
        missing = self.features.missing("rescue")
        run = self.drift_run or {}
        if missing:
            self.row.set("rescue", SKIPPED, missing)
            return
        if run_status(run) != WAITING_RESCUE:
            self.row.set("rescue", FAILED, f"the broken run ended {run_status(run)} instead of waiting for a rescue")
            return
        first = brief_of(run) or {}
        self.row.brief_chars = len(json.dumps(first))
        self.row.brief_tokens = tokens(self.row.brief_chars)
        for secret in self.flow.secret_params:
            if self.params.get(secret) and self.params[secret] in json.dumps(first):
                self.row.set("rescue", FAILED, f"the brief shows the hidden param {secret}")
                return
        read = await self._rescue_rounds(run)
        rescuer_calls = self.meter.since(self.rescue_mark, "rescuer")
        self.row.rescuer_calls = len(rescuer_calls)
        self.row.read_chars = read + sum(c.chars for c in rescuer_calls)
        self.row.read_tokens = tokens(self.row.read_chars)
        self.row.seconds = round(time.monotonic() - self.rescue_t0, 1)
        run = self.rescued_run or run
        self.row.rescued = run_status(run) == "succeeded_verified"
        if self.row.rescued:
            self.row.set("rescue", PASSED)
        else:
            self.row.set("rescue", FAILED, f"{run_status(run)} after {self.row.tries} tries: "
                                           f"{error_of(run).get('message', '')}"[:300])

    async def _rescue_rounds(self, run: dict[str, Any]) -> int:
        """The rescuer's tries; the characters of the briefs it read. A fix whose action ran and whose readback
        then failed ends that run (it never goes back: the action may have published). The next run of the broken
        copy stops at the same step with a brief that ranks the candidate tried last, and the rescuer tries the
        next one, while tries are left."""
        self.reread = 0
        read = self.row.brief_chars
        while True:
            run = await self._rescue_one(run)
            err = error_of(run)
            if run_status(run) not in ("failed", "partial") or err.get("code") != "readback_failed" \
                    or self.row.tries >= MAX_TRIES:
                break
            self.row.notes.append(f"the fix ran and its readback failed ({err.get('message', '')[:80]}): a new "
                                  "run of the broken copy, whose brief ranks the candidate tried last")
            assert self.flow.drift is not None and self.definition is not None
            run = await self.run(broken(self.definition, self.flow.drift)["id"], rescue=True)
            await self.page_load()
            if run_status(run) != WAITING_RESCUE:
                break
            read += len(json.dumps(brief_of(run) or {}))
        self.rescued_run = run
        return read + self.reread

    async def _rescue_one(self, run: dict[str, Any]) -> dict[str, Any]:
        """Fixes from the scripted rescuer while this run waits and tries are left; the run as it ended."""
        tried_here = False
        while run_status(run) == WAITING_RESCUE and self.row.tries < MAX_TRIES:
            brief = brief_of(run) or {}
            if tried_here:  # the brief again, after a refused fix
                self.reread += len(json.dumps(brief))
            fix = await rescuer.decide(self.meter, self.lane, brief)
            self.row.tries += 1
            tried_here = True
            self.row.notes.append(f"rescue try {self.row.tries}: {fix.kind} ({fix.why})")
            res = await self.call("run_rescue", fix.call_args(run["id"]), role="rescuer")
            answer = res.text[:200] if res.error else f"{res.get('status')} {res.get('refused') or ''}".strip()
            self.row.notes.append(f"run_rescue answered: {answer}")
            if fix.kind == "give_up":
                break
            got = await self.call("run_status", {"id": run["id"]}, role="runner") if res.error else res
            run = await self.follow(got.data if isinstance(got.data, dict) and got.data.get("id") else run)
        if run_status(run) == WAITING_RESCUE:  # out of tries: end it now rather than leave it to expire
            await self.call("run_rescue", {"id": run["id"], "kind": "give_up",
                                           "reason": f"the scripted rescuer is out of its {MAX_TRIES} tries"},
                            role="runner")
        return run

    async def repairs(self) -> list[dict[str, Any]]:
        assert self.flow.drift is not None and self.definition is not None
        res = await self.call("flow_repairs", {"flow": broken(self.definition, self.flow.drift)["id"]})
        return [r for r in (res.get("repairs") or []) if isinstance(r, dict)]

    async def repair(self) -> None:
        missing = self.features.missing("repair")
        if missing:
            self.row.set("repair", SKIPPED, missing)
            return
        if not self.row.rescued:
            self.row.set("repair", SKIPPED, "no rescued run to repair from")
            return
        listed = sorted(await self.repairs(), key=lambda r: r.get("state") not in ("proven", "accepted"))
        if not listed:
            self.row.set("repair", FAILED, "the rescued run left no repair")
            return
        got = await self.call("flow_repair_get", {"id": listed[0]["id"]})
        rep = got.data if isinstance(got.data, dict) else {}
        self.repair_id, self.repair_doc = rep.get("id"), rep
        kinds = sorted({op.get("op") for op in rep.get("ops") or [] if isinstance(op, dict)})
        assert self.flow.drift is not None
        if kinds != sorted(self.flow.drift.ops):
            self.row.set("repair", FAILED, f"the repair holds {kinds}, expected {sorted(self.flow.drift.ops)}")
            return
        if rep.get("state") not in ("proven", "accepted"):
            self.row.set("repair", FAILED, f"the repair is {rep.get('state')}, not proven")
            return
        self.row.notes.append(f"repair {rep.get('id')}: {'; '.join(rep.get('changes') or [])}"[:300])
        if self.flow.secret_params:  # nothing kept holds a hidden param's value (docs/design/rescue.md 2)
            full = await self.call("flow_repair_get", {"id": rep.get("id"), "recording": True, "definition": True})
            leaked = [p for p in self.flow.secret_params if self.params.get(p) and self.params[p] in full.text]
            if leaked:
                self.row.set("repair", FAILED, f"the repair's recording or definition shows the hidden param {leaked[0]}")
                return
        problem = await asyncio.to_thread(self.apply_in_git, rep)
        if problem == NOT_BUILT:
            self.row.set("repair", PASSED, f"ops {kinds}; `openajar flow repair apply` {NOT_BUILT}")
        elif problem and self.flow.repair_known:
            self.row.set("repair", XFAIL, f"{self.flow.repair_known}: {problem[:160]}")
        elif problem:
            self.row.set("repair", FAILED, problem)
        else:
            self.row.set("repair", PASSED, f"ops {kinds}; the YAML changed only that step and its test passes")

    def apply_in_git(self, rep: dict[str, Any]) -> str | None:
        """`openajar flow repair apply` on a copy of the broken flow's YAML, then `openajar flow test`."""
        from openajar.runner.flowdoc import FlowDefinition
        from openajar.runner.flowfiles import file_for, load_flow, render

        env = {**os.environ, **self.target.cli_env}
        cli = [sys.executable, "-m", "openajar.cli", "flow"]
        helped = subprocess.run([*cli, "repair", "apply", "--help"], env=env, capture_output=True, text=True,
                                timeout=60, check=False)
        if helped.returncode != 0:
            return NOT_BUILT
        assert self.definition is not None and self.flow.drift is not None
        bad = FlowDefinition.model_validate(broken(self.definition, self.flow.drift))
        with tempfile.TemporaryDirectory(prefix="live-repair-") as tmp:
            root = Path(tmp) / "flows"
            path = file_for(root, bad)
            path.parent.mkdir(parents=True, exist_ok=True)
            before = render(bad)
            path.write_text(before)
            url = self.target.cli_env.get("OPENAJAR_URL")
            where = ["--url", url] if url else []
            done = subprocess.run([*cli, "repair", "apply", str(root), str(rep.get("id")), *where], env=env,
                                  capture_output=True, text=True, timeout=120, check=False)
            if done.returncode != 0:
                return f"flow repair apply exited {done.returncode}: {(done.stderr or done.stdout)[-300:]}"
            after = load_flow(path, root=root).definition.model_dump(mode="json", exclude_none=True)
            old = bad.model_dump(mode="json", exclude_none=True)
            changed = [i for i, (a, b) in enumerate(zip(old["steps"], after["steps"], strict=False)) if a != b]
            want = stale_index(self.definition, self.flow.drift)
            if self.flow.drift.kind == "stale" and changed != [want]:
                return f"flow repair apply changed steps {changed}, not only step {want}"
            tested = subprocess.run([*cli, "test", str(root)], env=env, capture_output=True, text=True,
                                    timeout=120, check=False)
            if tested.returncode != 0:
                return f"flow test after the repair: {(tested.stdout or tested.stderr)[-300:]}"
        return None

    async def rerun(self) -> None:
        if not self.row.rescued:
            self.row.set("rerun", SKIPPED, "nothing was rescued, so there is nothing to run again")
            return
        assert self.flow.drift is not None
        name = broken(self.definition or {}, self.flow.drift)["id"]
        again = await self.run(name, rescue=True)
        await self.page_load()
        if run_status(again) != "succeeded_verified":
            await self.end_waiting(again, "run again: the repair was not reused")
            doc = getattr(self, "repair_doc", None) or {}
            decided = doc.get("decided") or {}
            if doc.get("touches_publishing") and not (doc.get("state") == "accepted" and decided.get("person")):
                step = (doc.get("failure") or {}).get("path", "?")
                self.row.set("rerun", WAITS, f"the repair waits for a person: it changes step {step}, which may "
                                             "publish on a flow an agent saved (docs/design/rescue.md D4)")
                return
            self.row.set("rerun", FAILED, f"the broken copy ran {run_status(again)} after its rescue "
                                          "(the proven repair was not reused)")
            return
        if self.features.missing("accept") or not getattr(self, "repair_id", None):
            self.row.set("rerun", PASSED, f"the repair was reused; accepting it: {NOT_BUILT}")
            return
        accepted = await self.call("flow_repair_accept", {"id": self.repair_id})
        if accepted.error:
            self.row.set("rerun", FAILED, f"flow_repair_accept: {accepted.text[:300]}")
            return
        version = (accepted.get("decided") or {}).get("version") or accepted.get("version")
        patched = await self.run(name, version=version)
        await self.page_load()
        if run_status(patched) == "succeeded_verified":
            self.row.set("rerun", PASSED, "reused, then the patched version ran verified")
        else:
            self.row.set("rerun", FAILED, f"the patched version ran {run_status(patched)}")

    async def end_waiting(self, run: dict[str, Any], why: str) -> None:
        """A run left waiting for a rescue is ended now, so nothing waits for its expiry."""
        if run_status(run) == WAITING_RESCUE and run.get("id"):
            await self.call("run_rescue", {"id": run["id"], "kind": "give_up", "reason": why}, role="runner")

    async def accept_pass(self) -> None:
        """The second pass: the owner accepts the repair in person (`openajar flows repair accept`, as a waiting fix
        is approved), and the flow then runs again with no rescue: its head is the patched version."""
        if not self.row.rescued or not getattr(self, "repair_id", None):
            self.row.set("accepted", SKIPPED, "no repair to accept")
            return
        if self.target.accept is None:
            self.row.set("accepted", SKIPPED, "no owner at this node to accept a repair")
            return
        assert self.flow.drift is not None
        got = await self.target.accept(str(self.repair_id))
        if not got or got.get("state") != "accepted":
            self.row.set("accepted", FAILED, f"the owner's accept answered {json.dumps(got)[:200]}")
            return
        name = broken(self.definition or {}, self.flow.drift)["id"]
        run = await self.run(name, rescue=True)
        await self.page_load()
        if run_status(run) == "succeeded_verified" and not run.get("rescue"):
            self.row.set("accepted", PASSED, f"accepted as version {str(got.get('version'))[:20]}, then ran verified "
                                             "with no rescue")
            return
        await self.end_waiting(run, "after accept: the patched version still broke")
        ran = f"after the owner accepted it, the flow ran {run_status(run)} {error_of(run).get('code', '')}".strip()
        if self.flow.varies:  # the page renamed the element again on this load: what the row's flow is about
            self.row.set("accepted", XFAIL, f"{ran}: {self.flow.varies}")
        else:
            self.row.set("accepted", FAILED, ran)

    # ---- the whole flow ------------------------------------------------------------------------

    async def reachable(self) -> str | None:
        """None when the start page loads as a page; else why every stage of this row skips (the
        site is down, or it shows a bot wall: a result to record, never something to get around)."""
        nav = await self.call("browser_navigate", {"on": self.lane, "url": self.flow.start}, role="setup")
        await self.page_load()
        if nav.error and "dialog_pending" in nav.text:  # left open by an earlier page: answer it as an agent would
            await self.call("browser_dialog", {"on": self.lane, "accept": False}, role="setup")
            self.row.notes.append(f"a dialog was open on the lane and was dismissed: {nav.text[:160]}")
            nav = await self.call("browser_navigate", {"on": self.lane, "url": self.flow.start}, role="setup")
            await self.page_load()
        if nav.error:
            first = nav.text[:160]
            nav = await self.call("browser_navigate", {"on": self.lane, "url": self.flow.start}, role="setup")
            await self.page_load()
            if nav.error:
                return f"the site did not load: {nav.text[:200]}"
            self.row.notes.append(f"the first load failed and the second worked: {first}")
        status, signal = nav.get("status"), nav.get("signal")
        if isinstance(status, int) and status >= 400:
            return f"the site answered {status}"
        if signal not in (None, "ok"):
            return f"the site showed a bot wall or a block (signal {signal}): recorded, not worked around"
        return None

    async def all(self) -> FlowRow:
        t0 = time.monotonic()
        reason = await self.reachable()
        if reason:
            self.row.skip_rest(reason)
            return self.done(t0)
        await self.author()
        if self.row.stages.get("author") is None or self.row.stages["author"].status != PASSED:
            self.row.skip_rest("the flow was not saved")
            return self.done(t0)
        popup = self.flow.drift is not None and self.flow.drift.kind == "popup"
        if not popup:  # a real popup shows on the first visit only: it is broken before anything answers it
            await self.run_plain()
        if self.flow.drift is None:
            self.row.skip_rest("this flow has no drift")
            return self.done(t0)
        await self.break_it()
        if self.row.stages["drift"].status == PASSED:  # the rescue first, while the page is as the failure left it
            await self.rescue()
            await self.repair()
            await self.rerun()
            await self.accept_pass()
        if popup:
            await self.run_plain()
        await self.data_fix()
        self.row.skip_rest("the broken copy did not break as expected")
        return self.done(t0)

    def done(self, t0: float) -> FlowRow:
        self.row.screenshots = self.meter.totals()["screenshots"]
        if not self.row.seconds:
            self.row.seconds = round(time.monotonic() - t0, 1)
        return self.row


# ---- the three questions -----------------------------------------------------------------------

QUESTIONS = (("is it there", "browser_find", "find"),
             ("why does my click do nothing", "browser_inspect", "inspect"),
             ("which steps still match", "flow_probe", "probe"))


async def questions(target: Target, meter: Meter, features: feat.Features, site: Site,
                    flow: LiveFlow, definition: dict[str, Any]) -> list[QuestionRow]:
    """The debugging tools alone on one page: each answer's size next to a full snapshot of that page
    and the estimated cost of a screenshot (never taken)."""
    lane = target.lane_of(site)
    assert flow.drift is not None and flow.drift.kind == "stale"
    bad = broken(definition, flow.drift)
    at = stale_index(definition, flow.drift)
    nav = await meter.call("browser_navigate", {"on": lane, "url": flow.start}, role="question")
    await target.pause(max(site.delay_s, 2.0))
    if nav.error:
        return [QuestionRow(site.id, q, tool, SKIPPED, f"the page did not load: {nav.text[:120]}")
                for q, tool, _ in QUESTIONS]
    snap = await meter.call("browser_snapshot", {"on": lane}, role="question")
    shot = screenshot_tokens()
    rows = []
    for question, tool, stage in QUESTIONS:
        missing = features.missing(stage)
        row = QuestionRow(site.id, question, tool, SKIPPED, missing or "", snapshot_chars=len(snap.text),
                          snapshot_tokens=tokens(len(snap.text)), screenshot_tokens=shot)
        if missing:
            rows.append(row)
            continue
        mark = meter.mark()
        if stage == "find":
            res = await meter.call("browser_find", {"on": lane, "locator": bad["steps"][at]["locator"]},
                                   role="question")
            ok = not res.error and res.get("count") == 0 and bool(res.get("candidates") or res.get("explain"))
            why = "" if ok else f"no explanation for the stale locator: {res.text[:160]}"
        elif stage == "inspect":
            found = await meter.call("browser_find", {"on": lane, "locator": definition["steps"][at]["locator"]},
                                     role="question")
            els = rescuer.matches_of(found.data)
            res = await meter.call("browser_inspect", {"on": lane, "ref": els[0].ref}, role="question") \
                if els else found
            ok = bool(els) and not res.error and "clickable" in (res.data or {})
            why = "" if ok else f"could not inspect today's element: {res.text[:160]}"
        else:
            # the broken copy as written: by name it is the head, which the owner's accept has made the patched one
            res = await meter.call("flow_probe", {"definition": bad, "on": lane}, role="question")
            rows_ = res.get("steps") or []
            stale = next((r for r in rows_ if r.get("step") == str(at)), None)
            ok = not res.error and stale is not None and stale.get("status") in ("not_found", "ambiguous")
            why = "" if ok else f"the probe did not flag step {at}: {res.text[:160]}"
        spent = meter.totals(mark, "question")
        row.answer_chars, row.answer_tokens = spent["chars"], spent["tokens"]
        row.status, row.why = (PASSED, "") if ok else (FAILED, why)
        rows.append(row)
    return rows


@contextlib.asynccontextmanager
async def session(target: Target):
    """A Meter on a fresh MCP session with the agent's grant, every toolset loaded."""
    if target.client is not None:
        maker = target.client()
    else:
        from openajar.dev.slotnode import mcp_client

        maker = mcp_client(target.url, target.token)
    async with maker as client:
        meter = Meter(client)
        features = await feat.load(meter)
        yield meter, features


async def run_flow(target: Target, site: Site, flow: LiveFlow) -> tuple[FlowRow, dict[str, Any] | None,
                                                                         dict[str, Any]]:
    """One flow's row, its saved definition (for the site's questions) and what the node has (features.py)."""
    async with session(target) as (meter, features):
        fr = FlowRun(target, meter, features, site, flow)
        row = await fr.all()
        return row, fr.definition, features.public()


async def ask(target: Target, site: Site, flow: LiveFlow, definition: dict[str, Any]) -> list[QuestionRow]:
    async with session(target) as (meter, features):
        return await questions(target, meter, features, site, flow, definition)
