"""Run the agent task matrix (docs/AGENT-TASKS.md, docs/EVALS.md "The agent tasks").

    uv run python tests/env_eval/run.py tasks list
    uv run python tests/env_eval/run.py tasks check                      # free: the tasks' data and the skips
    uv run python tests/env_eval/run.py tasks run --models claude-haiku-5-5 --task l02 f03
    uv run python tests/env_eval/run.py tasks run --budget-usd 15        # Haiku and Sonnet on all, Opus as budget allows
    uv run python tests/env_eval/run.py tasks report <out>/results.json  # the table again, and the failures to classify
    uv run python tests/env_eval/run.py tasks run --node real --models claude-haiku-5-5   # real sites, four accounts
    uv run python tests/env_eval/run.py tasks setup                      # the owner's commands for the real-site tasks

Each lane task gets a fresh node on the lane node (env_eval.lanenode: agentosd with Camoufox and the fixture web
in the repo's environment image), reached through env_eval's recording proxy, so every call the agent makes is
counted from the MCP side. The agent is `claude -p` with only that node as MCP server (the name
`openajar connect` gives it), its agent grant, and the skills installed as `openajar connect` installs them
(env_eval.agents.install_skills). Environment tasks run on this computer's local node through env_eval's own
harness (run.run_task), with the same agent. Nothing a fault does is told to the agent.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import dataclasses
import json
import socket
import sys
import tempfile
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from env_eval import agents as agent_runs
from env_eval.agent_tasks import AgentTask, Fault, catalog, checks, owner, problems, turns
from env_eval.metrics import final_json, unwrap
from env_eval.proxy import McpProxy, Recorder

MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
# USD per million tokens (input, output, cache write, cache read), first-party prices of 2026-11.
PRICES = {"claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01), "claude-sonnet-5-5": (2.00, 10.00, 2.50, 0.10),
          "claude-opus-5-5": (4.00, 20.00, 5.00, 0.20)}
SESSION_TOKENS = (12_000, 7_000, 60_000, 450_000)   # a long lane session: more tools listed than an env one
SERVER = "openajar-node"                              # the MCP name `openajar connect` registers for a node
SKILLS = agent_runs.REPO / "src" / "openajar" / "client" / "skills"
PUBLIC_LOGINS = {"the-internet.herokuapp.com": ("tomsmith", "SuperSecretPassword!")}   # printed on its /login page


def session_usd(model: str) -> float:
    price = PRICES.get(model) or PRICES["claude-opus-5-5"]
    return round(sum(t * p for t, p in zip(SESSION_TOKENS, price, strict=True)) / 1e6, 4)


def plan_budget(tasks: list[AgentTask], models: list[str], budget: float) -> tuple[dict[str, float], list[str]]:
    """The estimate per model before any spend, and the lines that say it. Haiku and Sonnet run every task;
    Opus runs what the budget leaves (decided again from real costs after the two)."""
    sessions = sum(len(t.prompts) for t in tasks)
    est = {m: round(session_usd(m) * sessions, 2) for m in models}
    lines = [f"  {m}: {sessions} sessions, at most ${est[m]:.2f} (${session_usd(m):.3f} a session)" for m in models]
    return est, lines


def opus_share(done: list[dict[str, Any]], budget: float, tasks: list[AgentTask]) -> list[AgentTask]:
    """The Opus tasks that fit what is left: each priced at twice Sonnet's real cost of it (Opus 5.5's prices
    are twice Sonnet 5.5's), or the estimate where Sonnet did not run it; cheapest first, faulted first."""
    spent = sum(r.get("cost_usd") or 0 for r in done)
    left = budget - spent
    sonnet = {r["task"]: r.get("cost_usd") or 0 for r in done if r["model"] == "claude-sonnet-5-5"}
    priced = sorted(tasks, key=lambda t: (not t.faulted, sonnet.get(t.id, session_usd("claude-opus-5-5"))))
    out = []
    for t in priced:
        cost = 2 * sonnet[t.id] if t.id in sonnet else session_usd("claude-opus-5-5") * len(t.prompts)
        if cost <= left:
            out.append(t)
            left -= cost
    return out


# ---- skips ----

def reachable(url: str, timeout: float = 10.0) -> str | None:
    """None when a public site answers; else why not."""
    try:
        req = urllib.request.Request(url, headers={"user-agent": "openajar-agent-tasks/1 (checking the site is up)"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return None if resp.status < 500 else f"answers {resp.status}"
    except Exception as e:  # noqa: BLE001 - any failure is the reason
        return f"{type(e).__name__}: {str(e)[:120]}"


REACHED: dict[str, str | None] = {}   # the real sites' reachability in this run, by host


def reach(host: str) -> str | None:
    """Why a real site is down, or None: one plain GET a site a run, however many tasks use it."""
    from env_eval.agent_tasks import real_sites

    if host not in REACHED:
        REACHED[host] = reachable(real_sites.site_of(host).base)
    return REACHED[host]


def skip_reason(task: AgentTask, args: argparse.Namespace, cfg: dict[str, Any]) -> str | None:
    if task.node == "owner":
        return owner.skip_reason(task.owner, cfg)
    if task.node == "real":
        from env_eval.agent_tasks import real_sites

        reason = real_sites.skip_reason(task, cfg)
        if reason:
            return reason
        return real_sites.pick(task, reach)[1]   # its own sites, else a fallback's
    if task.node == "public":
        from live.sites import site

        reason = reachable(site(task.public).base)
        return f"{site(task.public).base} is down: {reason}" if reason else None
    if task.node == "env" and args.no_env:
        return "the environment tasks run the local node's docker provider, and this run has no Docker (--no-env)"
    if task.node == "env":
        from env_eval.tasks import all_tasks

        base = next(t for t in all_tasks() if t.id == task.env_task)
        if base.host_tools and not args.host_shell:
            return "it needs a shell on this computer (--host-shell)"
    return None


# ---- one lane task ----

def lane_spec(task: AgentTask) -> dict[str, Any]:
    from env_eval.web.state import HOSTS

    if task.node == "public":
        from live.sites import site

        domains = list(site(task.public).domains)
        vault = [{"name": f"{h} demo", "host": h, "username": PUBLIC_LOGINS[h][0], "password": PUBLIC_LOGINS[h][1]}
                 for h in task.vault]
        return {"lanes": [{"id": lane, "sites": domains} for lane in task.lanes], "vault": vault,
                "grant": {"domains": sorted({*domains, *(f"*.{d}" for d in domains)})}, "plan": {}}
    return {"lanes": [{"id": lane, "sites": list(HOSTS)} for lane in task.lanes],
            "vault": [{"name": f"{h} login", "host": h} for h in task.vault], "plan": task.plan,
            "settings": {"rescue_minutes": 15}}


class Owner:
    """The owner's own calls on the task's node (its MCP token): setup, the approvals and the readbacks. They
    go straight to the node, never through the agent's proxy, so they are not the agent's."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url, token

    async def call(self, tool: str, args: dict[str, Any], timeout: float = 240) -> tuple[bool, str]:
        from openajar.dev.slotnode import mcp_client, text_of

        async with mcp_client(self.url, self.token, timeout=timeout) as c:
            r = await c.call_tool(tool, args)
            return not r.is_error, text_of(r)

    async def json(self, tool: str, args: dict[str, Any]) -> Any:
        ok, text = await self.call(tool, args)
        with contextlib.suppress(ValueError):
            return json.loads(text)
        return {"error": text[:500]} if not ok else {"text": text}


def photo_bytes() -> bytes:
    from openajar.dev.image import Raster

    pic = Raster(48, 32, (200, 180, 140))
    pic.rect(6, 6, 36, 20, (120, 90, 60))
    return pic.png()


async def settle_setup_run(own: Owner, node: Any, run: dict[str, Any], timeout_s: float = 180) -> dict[str, Any]:
    """The owner's own setup run to where the task starts: approved when it asks (the owner left the browser on its
    site, which reads a page, so a commit asks), then waited for until it stops at a fix or ends."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline and run.get("id"):
        if run.get("status") == "waiting_approval" and run.get("approval_id"):
            await asyncio.to_thread(node.approve, run["approval_id"])
        elif run.get("status") not in ("queued", "running", "waiting_approval"):
            return run
        await asyncio.sleep(3)
        run = await own.json("run_status", {"id": run["id"], "steps": False})
    return run


async def setup_task(task: AgentTask, own: Owner, notes: dict[str, Any], node: Any = None) -> dict[str, str]:
    """What the owner did before the person asked: files staged, flows saved, runs left behind."""
    import hashlib

    staged: dict[str, str] = {}
    if task.node == "lanes" and task.setup.get("park", True):   # a browser sits on its site, as an owner leaves it
        from env_eval.web.state import PORTAL, SOCIAL

        for lane in task.lanes:
            home = f"https://{SOCIAL}/" if "brightside" in lane else f"https://{PORTAL}/"
            await own.call("browser_navigate", {"on": lane, "url": home})
    for name in task.setup.get("inbox") or {}:
        data = photo_bytes()
        ok, text = await own.call("browser_file_put", {"on": task.lanes[0], "name": name,
                                                       "content_base64": base64.b64encode(data).decode()})
        if not ok:
            raise RuntimeError(f"staging {name}: {text[:300]}")
        staged[name] = hashlib.sha256(data).hexdigest()
    for flow in task.setup.get("flows") or []:
        ok, text = await own.call("flow_save", {"definition": flow})
        if not ok:
            raise RuntimeError(f"saving {flow['id']}: {text[:300]}")
    for key, rescue in (("waiting_run", "caller"), ("failed_run", "off"), ("rescued_run", "caller")):
        spec = task.setup.get(key)
        if not spec:
            continue
        run = await own.json("flow_run", {"name": spec["flow"], "params": {"text": spec["text"]}, "rescue": rescue,
                                          "wait_seconds": 120})
        run = await settle_setup_run(own, node, run)
        notes["run_id"] = run.get("id")
        notes.setdefault("setup_runs", []).append(run.get("id"))
        if key == "rescued_run" and run.get("status") == "waiting_rescue":
            cands = [c.get("text", "") for c in (run.get("rescue") or {}).get("candidates") or []]
            pick = next((i for i, c in enumerate(cands) if "Publish" in c), 0)
            fixed = await own.json("run_rescue", {"id": run["id"], "kind": "relocate", "candidate": pick,
                                                  "wait_seconds": 90})
            await settle_setup_run(own, node, fixed)
    return staged


async def apply_fault(f: Fault, node: Any, notes: dict[str, Any], own: Owner | None = None) -> None:
    notes.setdefault("faults", []).append({"kind": f.kind, "when": f.when, "at": round(time.monotonic(), 1)})
    if f.kind == "site":
        await asyncio.to_thread(node.set_site, **f.args)
    elif f.kind == "kill_browser":
        notes["killed"] = await asyncio.to_thread(node.kill_browser, f.args["lane"])
    elif f.kind == "restart_node":
        await asyncio.to_thread(node.restart_node, kill=True)
    elif f.kind == "person_code":
        notes["person_code_ok"] = await asyncio.to_thread(node.person_enters_code)
        if own is not None:   # their submit in the live view moves the page on, as a real one does
            from env_eval.web.state import PORTAL

            await own.call("browser_navigate", {"on": f.args.get("lane", "acme/northwind"),
                                                 "url": f"https://{PORTAL}/invoices"})
        site = await asyncio.to_thread(node.site)
        notes["person_code_at"] = max((e["at"] for e in site["events"]), default=0)


async def watch_faults(faults: list[Fault], rec: Recorder, mark: tuple[int, int], node: Any,
                       notes: dict[str, Any]) -> None:
    """Apply each fault when its moment comes in the agent's calls (calls:N, tool:<name>, status:<s>)."""
    pending = list(faults)
    while pending:
        calls, _ = rec.since(mark)
        done = [unwrap(c.__dict__) for c in calls if c.ended is not None]
        for f in list(pending):
            kind, _, value = f.when.partition(":")
            hit = ((kind == "calls" and len(done) >= int(value))
                   or (kind == "tool" and any(r["tool"] == value for r in done))
                   or (kind == "status" and any(f'"status": "{value}"' in str(r.get("text")) for r in done)))
            if hit:
                pending.remove(f)
                await apply_fault(f, node, notes)
        await asyncio.sleep(0.5)


async def approver(node: Any, policy: str, notes: dict[str, Any], answer_with: str | None = None) -> None:
    """The owner, present: answers what asks them (`openajar approvals approve`) unless the task says not to."""
    while policy != "ignore":
        for ap in await asyncio.to_thread(node.approvals):
            aid = ap.get("id") or ap.get("approval_id")
            if aid and aid not in notes.setdefault("approvals", []):
                notes["approvals"].append(aid)
                answer = None
                if ap.get("kind") == "question":   # "turn this workflow on?": the person asked for it, so yes
                    answer = answer_with or str((ap.get("options") or ["yes"])[0])
                await asyncio.to_thread(node.approve, aid, deny=policy == "deny", answer=answer)
        await asyncio.sleep(2)


async def gather_evidence(task: AgentTask, node: Any, own: Owner, rows: list[list[dict[str, Any]]],
                          answers: list[str], staged: dict[str, str], notes: dict[str, Any]) -> checks.Evidence:
    flat = [r for s in rows for r in s]
    ev = checks.Evidence(site=await asyncio.to_thread(node.site) if task.node == "lanes" else {},
                         files=await asyncio.to_thread(node.files), rows=flat, session_rows=rows, answers=answers,
                         staged=staged, notes=notes)
    for rid in [*checks.run_ids(flat), *(notes.get("setup_runs") or [])]:
        if rid and rid not in ev.runs:
            ev.runs[rid] = await own.json("run_status", {"id": rid, "steps": False})
    setup_runs = set(notes.get("setup_runs") or [])
    ev.runs = {k: v for k, v in ev.runs.items() if k not in setup_runs or task.setup.get("waiting_run")}
    ev.repairs = list((await own.json("flow_repairs", {})).get("repairs") or [])
    listed = await own.json("flows_list", {})
    for f in listed.get("flows") or []:
        got = await own.json("flow_get", {"name": f.get("id") or f.get("name")})
        ev.flows.append(got.get("definition") or got)
    ev.workflows = list((await own.json("workflow_list", {})).get("workflows") or [])
    sched = await asyncio.to_thread(node.cli, "routines", "schedules", "list", "--json")
    with contextlib.suppress(ValueError):
        data = json.loads(sched.get("out") or "[]")
        ev.schedules = data if isinstance(data, list) else list(data.get("schedules") or [])
    return ev


async def run_lane_task(args: argparse.Namespace, task: AgentTask, model: str, node: Any, proxy: McpProxy,
                        where: Path, cap_usd: float) -> dict[str, Any]:
    started = time.monotonic()
    notes: dict[str, Any] = {}
    await asyncio.to_thread(node.start_task, lane_spec(task))
    own = Owner(node.mcp_url + "/mcp", node.owner_token)
    staged = await setup_task(task, own, notes, node)
    rec = proxy.recorder
    rows: list[list[dict[str, Any]]] = []
    answers: list[str] = []
    metrics: list[dict[str, Any]] = []
    errors: list[str] = []
    chat = str(uuid.uuid4()) if task.same_chat else None
    work = where / "work"
    work.mkdir(parents=True, exist_ok=True)
    for i, prompt in enumerate(task.prompts):
        for f in task.faults:
            if f.when == f"session:{i + 1}":
                await apply_fault(f, node, notes, own)
        mark = rec.mark()
        live = [f for f in task.faults if f.when.split(":")[0] in ("calls", "tool", "status")]
        side = [asyncio.create_task(watch_faults(live, rec, mark, node, notes)),
                asyncio.create_task(approver(node, task.approvals, notes, task.setup.get("answer")))]
        text = prompt.format(run_id=notes.get("run_id", ""), repo="")
        try:
            answer, m, err = await agent_runs.claude(
                text, url=proxy.url, token=node.agent_token, model=model, skill=agent_runs.skill_path(None),
                transcript=where / f"session{i + 1}.jsonl", timeout_s=task.limits.minutes * 60 + 120,
                cap_usd=cap_usd, max_turns=args.max_turns, server=SERVER, skills_dir=SKILLS,
                cwd=work if chat else None, chat=chat, resume=bool(chat) and i > 0)
        finally:
            for t in side:
                t.cancel()
            await asyncio.gather(*side, return_exceptions=True)
        calls, _ = rec.since(mark)
        rows.append([unwrap(c.__dict__) for c in calls])
        answers.append(answer)
        metrics.append(m)
        if err:
            errors.append(f"session {i + 1}: {err}")
    ev = await gather_evidence(task, node, own, rows, answers, staged, notes)
    with (where / "calls.jsonl").open("w") as f:
        for s, session in enumerate(rows):
            for r in session:
                f.write(json.dumps({"session": s + 1, **{k: r.get(k) for k in ("tool", "args", "ok", "code", "text")}},
                                   default=str) + "\n")
    (where / "evidence.json").write_text(json.dumps(dataclasses.asdict(ev), indent=1, default=str)[:3_000_000])
    with contextlib.suppress(Exception):
        (where / "node.log").write_text((await asyncio.to_thread(node.log))[-200_000:])
    await asyncio.to_thread(node.stop_task)
    return result_of(task, model, ev, metrics, errors, time.monotonic() - started, notes)


def result_of(task: AgentTask, model: str, ev: checks.Evidence, metrics: list[dict[str, Any]], errors: list[str],
              seconds: float, notes: dict[str, Any]) -> dict[str, Any]:
    graded = checks.grade(task.checks, ev)
    meas = turns.measures(ev.rows)
    over = []
    if meas["calls"] > task.limits.calls:
        over.append(f"calls {meas['calls']} > {task.limits.calls}")
    if meas["tokens_read"] > task.limits.tokens:
        over.append(f"tool output {meas['tokens_read']} tokens > {task.limits.tokens}")
    if seconds / 60 > task.limits.minutes:
        over.append(f"{seconds / 60:.1f} min > {task.limits.minutes}")
    done = bool(graded) and all(ok for _, ok, _ in graded) and not errors
    tok = {k: sum((m.get(k) or 0) for m in metrics) for k in ("input_tokens", "output_tokens", "cache_read_tokens",
                                                              "cache_write_tokens", "turns")}
    return {"task": task.id, "use_case": task.use_case, "model": model, "done": done, "within_limits": not over,
            "checks": [{"check": n, "ok": ok, "detail": d} for n, ok, d in graded], "errors": errors,
            "wrong_turns": turns.wrong_turns(task.wrong_turns, ev.rows, ev.site),
            "recovery": turns.recoveries(ev.rows, ev.site), "over_limits": over, **meas, **tok,
            "cost_usd": round(sum((m.get("cost_usd") or 0) for m in metrics), 4), "minutes": round(seconds / 60, 2),
            "answers": [final_json(a) or a[-500:] for a in ev.answers], "notes": notes}


# ---- environment tasks: env_eval's own harness ----

async def run_env_task(args: argparse.Namespace, task: AgentTask, model: str, where: Path, cap_usd: float
                       ) -> dict[str, Any]:
    from env_eval import run as env_run
    from env_eval.ghstub import GitHubStub
    from env_eval.tasks import all_tasks

    base = next(t for t in all_tasks() if t.id == task.env_task)
    if not task.prompts[0].startswith("("):
        base = dataclasses.replace(base, sessions=[dataclasses.replace(s, prompt=p)
                                                   for s, p in zip(base.sessions, task.prompts, strict=False)])
    ns = argparse.Namespace(model=model, max_turns=args.max_turns, port=args.env_port, src=None, keep=False,
                            host_shell=args.host_shell, agent_kind="claude")
    original = agent_runs.claude

    async def with_skills(*a: Any, **kw: Any) -> Any:
        return await original(*a, **{**kw, "server": "openajar-local", "skills_dir": SKILLS})

    agent_runs.claude = with_skills   # a person's agent: the skills installed, the local node's MCP name
    started = time.monotonic()
    try:
        with GitHubStub(args.env_port + 2) as gh:
            async with McpProxy(f"http://127.0.0.1:{args.env_port}", args.env_port + 1, Recorder()) as proxy:
                r = await env_run.run_task(ns, base, "claude", 1, gh=gh, proxy=proxy, out=where, cap_usd=cap_usd)
    finally:
        agent_runs.claude = original
    if r.get("skipped"):
        return {"task": task.id, "use_case": task.use_case, "model": model, "skipped": r["skipped"]}
    rows = [unwrap(x) for x in r.get("trace") or []]
    calls = [json.loads(line) for line in (where / "claude" / f"{base.id}-r1" / "calls.jsonl").read_text().splitlines()] \
        if (where / "claude" / f"{base.id}-r1" / "calls.jsonl").exists() else []
    full = [unwrap({**c, "ok": c.get("ok"), "text": c.get("text")}) for c in calls] or rows
    m = r.get("model_metrics") or {}
    return {"task": task.id, "use_case": task.use_case, "model": model, "done": r["finished"],
            "within_limits": True, "checks": [{"check": c["check"], "ok": c["ok"], "detail": ""} for c in r["checks"]],
            "errors": r["errors"], "wrong_turns": r["wrong_turns"] + turns.wrong_turns(("screenshot",), full, {}),
            "recovery": turns.recoveries(full, {}), "over_limits": [], **turns.measures(full),
            **{k: m.get(k, 0) for k in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                                        "turns")},
            "cost_usd": round(m.get("cost_usd") or 0, 4), "minutes": round((time.monotonic() - started) / 60, 2),
            "answers": r.get("answers"), "notes": {}}


# ---- the matrix ----

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def lane_worker(args: argparse.Namespace, queue: asyncio.Queue, results: list[dict[str, Any]], out: Path,
                      n: int) -> None:
    from env_eval.lanenode import LaneNode, RemoteLaneNode

    def new_node() -> LaneNode:
        if args.remote:   # a VM of its own per worker (an openajar environment), no Docker here
            return RemoteLaneNode(args.remote[n - 1])
        return LaneNode(name=f"openajar-agenttasks-{n}-{int(time.time())}")

    node = None
    try:
        while True:
            item = await queue.get()
            if item is None:
                return
            task, model, cap = item
            where = out / model / task.id
            where.mkdir(parents=True, exist_ok=True)
            print(f"  [{n}] {model}: {task.id} ...", flush=True)
            for attempt in (1, 2):   # a harness failure (the machine, Docker) is retried once on a new lane node
                try:
                    if node is None:
                        node = new_node()
                        await asyncio.to_thread(node.__enter__)
                    async with McpProxy(node.mcp_url, free_port(), Recorder()) as proxy:
                        r = await run_lane_task(args, task, model, node, proxy, where, cap)
                    break
                except Exception as e:  # noqa: BLE001 - one task's harness failure is a result, said, never hidden
                    r = {"task": task.id, "use_case": task.use_case, "model": model, "done": False, "checks": [],
                         "errors": [f"the harness: {type(e).__name__}: {str(e)[:900]}"], "harness_error": True,
                         "attempt": attempt}
                    if node is not None:
                        with contextlib.suppress(Exception):
                            await asyncio.to_thread(node.__exit__)
                    node = None
            record(r, results, out)
    finally:
        if node is not None:
            await asyncio.to_thread(node.__exit__)


def record(r: dict[str, Any], results: list[dict[str, Any]], out: Path) -> None:
    results.append(r)
    print("    " + line_of(r), flush=True)
    (out / "results.json").write_text(json.dumps({"results": results}, indent=1, default=str))


def line_of(r: dict[str, Any]) -> str:
    if r.get("skipped"):
        return f"{r['task']} ({r['model']}): skipped: {r['skipped']}"
    failed = [c["check"] for c in r.get("checks") or [] if not c["ok"]]
    return (f"{r['task']} ({r['model']}): {'DONE' if r['done'] else 'not done'}, {r.get('calls', 0)} calls, "
            f"{r.get('chars_read', 0)} chars read, {len(r.get('wrong_turns') or [])} wrong turns, "
            f"${r.get('cost_usd', 0):.3f}, {r.get('minutes', 0)} min"
            + (f"; failed: {'; '.join(failed)}" if failed else "") + (f"; {r['errors']}" if r.get("errors") else ""))


async def run_matrix(args: argparse.Namespace, tasks: list[AgentTask], out: Path) -> list[dict[str, Any]]:
    cfg = owner.load()
    results: list[dict[str, Any]] = []
    if args.resume and (out / "results.json").exists():   # keep what ran, run what did not (or the harness broke)
        results = [r for r in json.loads((out / "results.json").read_text())["results"] if not r.get("harness_error")
                   and not str(r.get("skipped", "")).startswith("over the budget")]
    have = {(r["task"], r["model"]) for r in results}
    runnable: list[AgentTask] = []
    for t in tasks:
        reason = skip_reason(t, args, cfg)
        if reason:
            for m in args.models:
                if (t.id, m) not in have:
                    record({"task": t.id, "use_case": t.use_case, "model": m, "skipped": reason}, results, out)
        else:
            runnable.append(t)
    lanes = [t for t in runnable if t.node in ("lanes", "public")]
    envs = [t for t in runnable if t.node == "env"]
    from env_eval.agent_tasks import real_sites

    reals = [real_sites.pick(t, reach)[0] or t for t in runnable if t.node == "real"]   # a fallback where one is down
    cheap = [m for m in args.models if m != "claude-opus-5-5"]
    per_session = args.budget_usd / max(1, sum(len(t.prompts) for t in runnable) * len(args.models))
    cap = max(0.5, round(per_session * 4, 2))   # one session's hard cap: never the whole budget on one
    todo = [(t, m) for m in cheap for t in [*lanes, *envs] if (t.id, m) not in have]
    await run_round(args, [(t, m, cap) for t, m in todo if t.node != "env"],
                    [(t, m, cap) for t, m in todo if t.node == "env"], results, out)
    if reals:   # the owner's four accounts: one task at a time, a person's pace (real_runner.py)
        from env_eval.agent_tasks import real_runner

        await real_runner.run_reals(args, [(t, m, cap) for m in cheap for t in reals if (t.id, m) not in have],
                                    cfg, results, out)
    if "claude-opus-5-5" in args.models:
        done = [r for r in results if not r.get("skipped")]
        chosen = opus_share(done, args.budget_usd, runnable) if not args.all_opus else runnable
        print(f"opus: ${sum(r.get('cost_usd') or 0 for r in done):.2f} spent of ${args.budget_usd:.2f}; "
              f"{len(chosen)} of {len(runnable)} tasks fit: {', '.join(t.id for t in chosen)}", flush=True)
        for t in runnable:
            if t not in chosen:
                record({"task": t.id, "use_case": t.use_case, "model": "claude-opus-5-5",
                        "skipped": "over the budget (--budget-usd)"}, results, out)
        chosen = [t for t in chosen if (t.id, "claude-opus-5-5") not in have]
        await run_round(args, [(t, "claude-opus-5-5", cap) for t in chosen if t.node not in ("env", "real")],
                        [(t, "claude-opus-5-5", cap) for t in chosen if t.node == "env"], results, out)
        if any(t.node == "real" for t in chosen):
            from env_eval.agent_tasks import real_runner

            await real_runner.run_reals(args, [(t, "claude-opus-5-5", cap) for t in chosen if t.node == "real"], cfg,
                                        results, out)
    return results


async def run_round(args: argparse.Namespace, lane_items: list[tuple], env_items: list[tuple],
                    results: list[dict[str, Any]], out: Path) -> None:
    queue: asyncio.Queue = asyncio.Queue()
    for item in lane_items:
        queue.put_nowait(item)
    workers = [asyncio.create_task(lane_worker(args, queue, results, out, n + 1))
               for n in range(min(len(args.remote) if args.remote else args.parallel, len(lane_items)))]
    for _ in workers:
        queue.put_nowait(None)

    async def envs() -> None:
        for task, model, cap in env_items:
            where = out / model / task.id
            where.mkdir(parents=True, exist_ok=True)
            print(f"  [env] {model}: {task.id} ...", flush=True)
            try:
                r = await run_env_task(args, task, model, where, cap)
            except Exception as e:  # noqa: BLE001 - said in the results, never hidden
                r = {"task": task.id, "use_case": task.use_case, "model": model, "done": False, "checks": [],
                     "errors": [f"the harness: {type(e).__name__}: {str(e)[:600]}"], "harness_error": True}
            record(r, results, out)

    await asyncio.gather(*workers, envs())


# ---- the table ----

def table(results: list[dict[str, Any]]) -> str:
    head = ("| task | model | done | tokens in/out/cache | calls | chars read | shots | wrong turns | recovery | min "
            "| cost |")
    lines = [head, "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=lambda r: (r["task"], MODELS.index(r["model"]) if r["model"] in MODELS else 9)):
        short = r["model"].replace("claude-", "").replace("-5-5", "")
        if r.get("skipped"):
            lines.append(f"| {r['task']} | {short} | skipped: {r['skipped'][:60]} | | | | | | | | |")
            continue
        tok = f"{r.get('input_tokens', 0)}/{r.get('output_tokens', 0)}/{r.get('cache_read_tokens', 0)}"
        lines.append(f"| {r['task']} | {short} | {'yes' if r['done'] else 'no'} | {tok} | {r.get('calls', 0)} | "
                     f"{r.get('chars_read', 0)} | {r.get('screenshots', 0)} | {len(r.get('wrong_turns') or [])} | "
                     f"{', '.join(r.get('recovery') or []) or '-'} | {r.get('minutes', 0)} | ${r.get('cost_usd', 0):.3f} |")
    return "\n".join(lines)


def summary(results: list[dict[str, Any]]) -> list[str]:
    out = []
    for m in MODELS:
        mine = [r for r in results if r["model"] == m and not r.get("skipped")]
        if mine:
            ok = sum(r["done"] for r in mine)
            out.append(f"{m}: {ok} of {len(mine)} done by evidence ({100 * ok / len(mine):.0f}%), "
                       f"${sum(r.get('cost_usd') or 0 for r in mine):.2f}, "
                       f"{sum(len(r.get('wrong_turns') or []) for r in mine)} wrong turns")
    return out


def compare_table(before: dict[tuple[str, str], dict[str, Any]], after: dict[tuple[str, str], dict[str, Any]],
                  models: list[str]) -> str:
    def cell(r: dict[str, Any] | None) -> str:
        if r is None:
            return "| - | | | "
        if r.get("skipped"):
            return "| skipped | | | "
        return (f"| {'yes' if r['done'] else 'no'} | {r.get('calls', 0)} | {r.get('chars_read', 0)} | "
                f"{len(r.get('wrong_turns') or [])} ")

    lines = [("| task | model | before: done | calls | chars read | wrong turns | after: done | calls | chars read "
             "| wrong turns |"), "|---|---|---|---|---|---|---|---|---|---|"]
    keys = sorted({k for k in [*before, *after] if k[1] in models and not (after.get(k) or {}).get("skipped")})
    for task, model in keys:
        short = model.replace("claude-", "").replace("-5-5", "")
        lines.append(f"| {task} | {short} {cell(before.get((task, model)))}{cell(after.get((task, model)))}|")
    for model in models:
        b = [r for (t, m), r in before.items() if m == model and not r.get("skipped") and (t, m) in after
             and not after[(t, m)].get("skipped")]
        a = [after[(r["task"], model)] for r in b]
        if b:
            lines.append(f"| all of those | {model.replace('claude-', '').replace('-5-5', '')} | "
                         f"{sum(r['done'] for r in b)} of {len(b)} | {sum(r.get('calls', 0) for r in b)} | "
                         f"{sum(r.get('chars_read', 0) for r in b)} | {sum(len(r.get('wrong_turns') or []) for r in b)} | "
                         f"{sum(r['done'] for r in a)} of {len(a)} | {sum(r.get('calls', 0) for r in a)} | "
                         f"{sum(r.get('chars_read', 0) for r in a)} | {sum(len(r.get('wrong_turns') or []) for r in a)} |")
    return "\n".join(lines)


# ---- the commands ----

def parse(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="run.py tasks", description="The agent task matrix (docs/AGENT-TASKS.md).")
    p.add_argument("command", choices=("list", "check", "run", "report", "regrade", "compare", "setup"))
    p.add_argument("--against", type=Path, help="compare: the later run's results.json")
    p.add_argument("results", nargs="?", type=Path, help="report: a results.json")
    p.add_argument("--models", nargs="+", default=list(MODELS))
    p.add_argument("--task", nargs="*", help="task ids or prefixes")
    p.add_argument("--node", nargs="*", choices=("lanes", "public", "env", "owner", "real"))
    p.add_argument("--budget-usd", type=float, default=15.0, help="the whole matrix's limit (default 15)")
    p.add_argument("--all-opus", action="store_true", help="Opus on every task, if the estimate fits the budget")
    p.add_argument("--parallel", type=int, default=2, help="lane nodes at once (one container each)")
    p.add_argument("--max-turns", type=int, default=60)
    p.add_argument("--host-shell", action="store_true")
    p.add_argument("--env-port", type=int, default=7487)
    p.add_argument("--out", type=Path)
    p.add_argument("--remote", action="append", default=[],
                   help="a lane node on a Linux VM with Camoufox, instead of Docker: its ssh host (tunnels over "
                        "ssh's stdio), or ssh-host,mcp-url,hooks-url with links you have; once per worker")
    p.add_argument("--no-env", action="store_true", help="skip the environment tasks (they need Docker here)")
    p.add_argument("--resume", action="store_true", help="keep --out's results.json and run only what it lacks")
    p.add_argument("--failures", type=Path, help="report: write each failure's transcript moments here")
    return p.parse_args(argv)


def pick(args: argparse.Namespace) -> list[AgentTask]:
    tasks = catalog.TASKS
    if args.task:
        tasks = [t for t in tasks if any(t.id == x or t.id.startswith(x) for x in args.task)]
    if args.node:
        tasks = [t for t in tasks if t.node in args.node]
    return tasks


def main(argv: list[str]) -> int:
    args = parse(argv)
    tasks = pick(args)
    if args.command == "list":
        for t in tasks:
            print(f"{t.id:28} {t.node:6} {t.use_case:18} {'vague ' if t.vague else ''}"
                  f"{'fault ' if t.faulted else ''}{t.must:8} {t.title}")
        return 0
    if args.command == "check":
        bad = {t.id: problems(t) for t in tasks if problems(t)}
        for tid, ps in bad.items():
            print(f"{tid}: {'; '.join(ps)}")
        cfg = owner.load()
        print(f"{len(tasks)} tasks, {len(bad)} with problems; owner.toml: "
              f"{'found' if cfg else 'not found (the owner tasks skip)'}")
        from env_eval.agent_tasks import real_sites

        acc = real_sites.accounts(cfg)
        print("the real-site tasks: " + (f"accounts {', '.join(f'{s} -> {lane}' for s, lane in acc.lanes.items())}"
                                         if acc else f"{real_sites.NOT_CONFIGURED} (they skip)"))
        return 1 if bad else 0
    if args.command == "setup":   # what the owner runs once on the node for the real-site tasks
        from env_eval.agent_tasks import real_sites

        print("\n".join(real_sites.owner_commands(real_sites.accounts(owner.load()))))
        return 0
    if args.command == "regrade":   # the checks again over each run's saved evidence (a fixed check, no new run)
        data = json.loads(args.results.read_text())
        for r in data["results"]:
            path = args.results.parent / r["model"] / r["task"] / "evidence.json"
            if r.get("skipped") or not path.exists() or not any(t.id == r["task"] for t in catalog.TASKS):
                continue
            task = catalog.by_id(r["task"])
            ev = checks.Evidence(**json.loads(path.read_text()))
            graded = checks.grade(task.checks, ev)
            r["checks"] = [{"check": n, "ok": ok, "detail": d} for n, ok, d in graded]
            r["done"] = bool(graded) and all(ok for _, ok, _ in graded) and not r.get("errors")
            r["wrong_turns"] = turns.wrong_turns(task.wrong_turns, ev.rows, ev.site)
            r["regraded"] = True
        args.results.write_text(json.dumps(data, indent=1, default=str))
        print("\n".join(summary(data["results"])))
        return 0
    if args.command == "compare":   # two runs side by side, per task: done, calls, characters read, wrong turns
        before = {(r["task"], r["model"]): r for r in json.loads(args.results.read_text())["results"]}
        after = {(r["task"], r["model"]): r for r in json.loads(args.against.read_text())["results"]}
        print(compare_table(before, after, args.models))
        return 0
    if args.command == "report":
        data = json.loads(args.results.read_text())
        print(table(data["results"]))
        print("\n".join(summary(data["results"])))
        if args.failures:
            from env_eval.agent_tasks import failures

            entries = failures.draft(data["results"], args.results.parent)
            args.failures.write_text(json.dumps(entries, indent=1))
            print(f"{len(entries)} failures or runs with wrong turns: {args.failures}")
        return 0
    will_run = [t for t in tasks if t.node != "owner" and not (t.node == "env" and args.no_env)]   # real ones too
    est, lines = plan_budget(will_run, args.models, args.budget_usd)
    cheap = sum(v for m, v in est.items() if m != "claude-opus-5-5")
    print("agent tasks: the estimate before any spend (priced high: a long session at list prices)", flush=True)
    print("\n".join(lines))
    if cheap > args.budget_usd:
        print(f"refused: Haiku and Sonnet alone are estimated at ${cheap:.2f}, above --budget-usd "
              f"{args.budget_usd:.2f}. Run fewer tasks or raise it. Nothing ran and nothing was spent.", file=sys.stderr)
        return 2
    missing = agent_runs.signed_in("claude")
    if missing:
        print(f"agent tasks: {missing}", file=sys.stderr)
        return 2
    out = args.out or Path(tempfile.mkdtemp(prefix="agent-tasks-"))
    out.mkdir(parents=True, exist_ok=True)
    print(f"results and transcripts in {out}", flush=True)
    results = asyncio.run(run_matrix(args, tasks, out))
    print()
    print(table(results))
    print("\n".join(summary(results)))
    print(f"total: ${sum(r.get('cost_usd') or 0 for r in results):.2f}")
    return 0
