"""Running a real-site task (real_sites.py) on the owner's node: the four account browsers owner.toml's
[accounts] maps acct1 to acct4 to, each behind its own static residential proxy (the node's own, never this file's).

    uv run python tests/env_eval/run.py tasks run --node real --models claude-haiku-5-5 --budget-usd 5
    uv run python tests/env_eval/run.py tasks run --task w0 w4 --models claude-haiku-5-5

One task at a time, PACE_S apart, so each site sees a person's pace. For each task:

1. The owner's setup, with the node's owner token (never the agent's): the flows the task says the owner saved,
   bound to a slot's lane or to the accounts' pattern (each saved again as a new version, so a drift a past run
   repaired is there again), the files staged in an account's inbox, and the page left as the task starts.
2. The agent's sessions (`claude -p` with only that node as MCP server, through env_eval's recording proxy, the
   agent grant from owner.toml's [node] token_env), while the owner answers what asks them through the node's own
   CLI (`[accounts] cli`, `openajar approvals ...`).
3. The evidence: every run and fan-out the agent's results named (run_status), the repairs and flows that are new
   since the setup, each slot's files (browser_files), and the fresh fetches the live checks need, made now with
   the owner's browser_navigate on the same account's browser (real_checks.fetch_plan), a site's pace between them.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import json
import os
import subprocess
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from env_eval import agents as agent_runs
from env_eval.agent_tasks import AgentTask, checks, real_checks, real_sites
from env_eval.metrics import unwrap
from env_eval.proxy import McpProxy, Recorder

PACE_S = 20.0                     # between two real tasks
TEXT_FILES = {"text": b"Acme test upload from openajar's agent tasks. Nothing personal in here.\n"}


class CliOwner:
    """The owner at the node's own CLI, for what asks them (approvals): `[accounts] cli` is the command, `openajar`
    on the node's machine or `ssh <host> openajar` from another."""

    def __init__(self, cli: tuple[str, ...], lanes: tuple[str, ...] = ()) -> None:
        self.cli = list(cli)
        self.lanes = lanes   # only what waits on these accounts: the owner's node may hold other approvals

    def run(self, *args: str) -> dict[str, Any]:
        try:
            done = subprocess.run([*self.cli, *args], capture_output=True, text=True, timeout=60, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            return {"rc": -1, "out": "", "err": f"{type(e).__name__}: {e}"}
        return {"rc": done.returncode, "out": done.stdout[-20000:], "err": done.stderr[-2000:]}

    def approvals(self) -> list[dict[str, Any]]:
        out = self.run("approvals", "list", "--json")
        with contextlib.suppress(ValueError):
            data = json.loads(out.get("out") or "[]")
            items = data if isinstance(data, list) else list(data.get("approvals") or [])
            return [a for a in items if not self.lanes or any(lane in json.dumps(a) for lane in self.lanes)]
        return []

    def approve(self, approval_id: str, *, deny: bool = False, answer: str | None = None) -> bool:
        args = ["approvals", "deny" if deny else "approve", approval_id]
        if answer and not deny:
            args += ["--answer", answer]
        return self.run(*args).get("rc") == 0


def hand_back_holds(cli: CliOwner, lanes: list[str]) -> list[str]:
    """Each task starts as the owner leaves the accounts: a hold an earlier task's site put on one (a 403 that
    held it for a person, w55) is handed back first (`openajar lane handback`), so it is not the next task's
    outcome. Returns the lanes it handed back; one agents already had is left as it is."""
    done = []
    for lane in lanes:
        out = cli.run("lane", "handback", lane)
        if out["rc"] == 0 and "already have control" not in out["out"]:
            done.append(lane)
    return done


def used_slots(rows: list[dict[str, Any]], acc: real_sites.Accounts) -> dict[str, str]:
    """host -> the slot whose browser the agent used most on it (a vague task picks its own account)."""
    by_lane = {lane: slot for slot, lane in acc.lanes.items()}
    seen: dict[str, Counter[str]] = {}
    for r in rows:
        args = r.get("args") or {}
        on, url = args.get("on"), args.get("url")
        if on in by_lane and isinstance(url, str):
            seen.setdefault(urlsplit(url if "//" in url else f"https://{url}").hostname or "", Counter())[by_lane[on]] += 1
    return {host: c.most_common(1)[0][0] for host, c in seen.items() if c}


def stamped(flow: dict[str, Any], at: str) -> dict[str, Any]:
    """The owner's flow saved as a new version on every setup (its content hash differs), so a repair an earlier
    run made is not what this run starts from."""
    out = json.loads(json.dumps(flow))
    out["description"] = f"{out.get('description', '').rstrip('.')}. Saved for the agent tasks at {at}."
    return out


async def listing(own: Any) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """The node's flows (id -> version) and repairs now, to tell what a task made."""
    flows = {}
    for f in (await own.json("flows_list", {})).get("flows") or []:
        fid = f.get("id") or f.get("name")
        if fid:
            flows[str(fid)] = str(f.get("version") or f.get("latest") or "")
    repairs = [r for r in (await own.json("flow_repairs", {})).get("repairs") or [] if isinstance(r, dict)]
    return flows, repairs


async def setup(task: AgentTask, own: Any, acc: real_sites.Accounts, notes: dict[str, Any]) -> dict[str, str]:
    """What the owner did before the person asked. Returns the staged inbox files' sha256 by name."""
    import hashlib

    from env_eval.outline import ref

    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    for flow in task.setup.get("flows") or []:
        ok, text = await own.call("flow_save", {"definition": stamped(real_sites.fill(flow, acc), at)})
        if not ok:
            raise RuntimeError(f"saving {flow['id']}: {text[:400]}")
        notes.setdefault("setup_flows", []).append(flow["id"])
    for step in task.setup.get("prime") or []:   # the page left as the task starts (an ad turned back on)
        lane = acc.lanes[step["slot"]]
        ok, text = await own.call("browser_navigate", {"on": lane, "url": step["url"], "snapshot": "full"})
        if ok and step.get("unless", "\0") not in text and step.get("click"):
            role, name = step["click"]
            with contextlib.suppress(LookupError):
                await own.call("browser_act", {"on": lane, "ref": ref(text, name, role=role), "action": "click"})
    staged: dict[str, str] = {}
    for slot, files in (task.setup.get("inbox") or {}).items():
        for name, kind in files.items():
            data = TEXT_FILES.get(kind, TEXT_FILES["text"])
            ok, text = await own.call("browser_file_put", {"on": acc.lanes[slot], "name": name,
                                                           "content_base64": base64.b64encode(data).decode()})
            if not ok:
                raise RuntimeError(f"staging {name} on {slot}: {text[:300]}")
            staged[name] = hashlib.sha256(data).hexdigest()
    flows, repairs = await listing(own)
    notes["flows_before"] = flows
    notes["repairs_before"] = {str(r.get("id")): str(r.get("state")) for r in repairs}
    return staged


async def fresh_fetches(task: AgentTask, own: Any, acc: real_sites.Accounts, ev: checks.Evidence) -> None:
    """The pages the live checks compare with, fetched now through the same account, at each site's pace."""
    plan = real_checks.fetch_plan(task.checks, ev.answer(), used_slots(ev.rows, acc))
    last = {host: time.monotonic() for host in ev.notes.get("agent_hosts") or []}   # the agent was just there
    for item in plan:
        host = urlsplit(item["url"]).hostname or ""
        delay = real_sites.site_of(host).delay_s if host in real_sites.HOSTS else 3.0
        if host in last and delay - (time.monotonic() - last[host]) > 0:
            await asyncio.sleep(delay - (time.monotonic() - last[host]))
        lane = acc.lanes.get(item["slot"]) or next(iter(acc.lanes.values()))
        ok, text = await own.call("browser_navigate", {"on": lane, "url": item["url"], "snapshot": "full"})
        last[host] = time.monotonic()
        ev.fresh[item["key"]] = {"text": text, "ok": ok, "url": item["url"], "lane": lane, "slot": item["slot"],
                                 "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}


async def evidence(task: AgentTask, own: Any, acc: real_sites.Accounts, rows: list[list[dict[str, Any]]],
                   answers: list[str], staged: dict[str, str], notes: dict[str, Any]) -> checks.Evidence:
    flat = [r for s in rows for r in s]
    ev = checks.Evidence(rows=flat, session_rows=rows, answers=answers, staged=staged, notes=notes,
                         accounts=dict(acc.lanes), langs=dict(acc.langs))
    for fid in real_checks.fanout_ids(flat):
        ev.fanouts[fid] = await own.json("run_status", {"id": fid})
        for kid in real_checks.children(ev.fanouts[fid]):
            if kid.get("id") and str(kid["id"]) not in ev.runs:
                ev.runs[str(kid["id"])] = await own.json("run_status", {"id": kid["id"]})
    for rid in checks.run_ids(flat):
        if rid not in ev.runs:
            ev.runs[rid] = await own.json("run_status", {"id": rid})
    flows_now, repairs_now = await listing(own)
    before_f, before_r = notes.get("flows_before") or {}, notes.get("repairs_before") or {}
    ev.repairs = [r for r in repairs_now if before_r.get(str(r.get("id"))) != str(r.get("state"))]   # new or moved on
    for fid, version in flows_now.items():
        if fid in before_f and before_f[fid] == version and fid not in (notes.get("setup_flows") or []):
            continue
        got = await own.json("flow_get", {"name": fid})
        ev.flows.append(got.get("definition") or got)
    for slot in task.lanes:
        listed = await own.json("browser_files", {"on": acc.lanes[slot]})
        for box in ("outbox", "inbox"):
            ev.files += [{**f, "box": box, "on": acc.lanes[slot]} for f in listed.get(box) or [] if isinstance(f, dict)]
    notes["agent_hosts"] = sorted({urlsplit(str((r.get("args") or {}).get("url"))).hostname or "" for r in flat
                                   if (r.get("args") or {}).get("url")})
    await fresh_fetches(task, own, acc, ev)
    return ev


async def run_real_task(args: Any, task: AgentTask, model: str, cfg: dict[str, Any], where: Path,
                        cap_usd: float) -> dict[str, Any]:
    from env_eval.agent_tasks import runner

    acc = real_sites.accounts(cfg)
    assert acc is not None, "skip_reason lets no real task run without [accounts]"
    node = cfg["node"]
    url = str(node["url"]).rstrip("/")
    base = url.removesuffix("/mcp")
    agent_token = os.environ[node.get("token_env", "OPENAJAR_OWNER_AGENT_TOKEN")]
    own = runner.Owner(url if url.endswith("/mcp") else url + "/mcp", os.environ[acc.owner_token_env])
    started = time.monotonic()
    notes: dict[str, Any] = {"accounts": dict(acc.lanes)}
    handed = hand_back_holds(CliOwner(acc.cli), sorted({acc.lanes[s] for s in task.lanes}))
    if handed:
        notes["handed_back"] = handed
    staged = await setup(task, own, acc, notes)
    rows: list[list[dict[str, Any]]] = []
    answers: list[str] = []
    metrics: list[dict[str, Any]] = []
    errors: list[str] = []
    chat = str(uuid.uuid4()) if task.same_chat else None
    work = where / "work"
    work.mkdir(parents=True, exist_ok=True)
    cli = CliOwner(acc.cli, tuple(acc.lanes[s] for s in task.lanes))
    async with McpProxy(base, runner.free_port(), Recorder()) as proxy:
        rec = proxy.recorder
        for i, prompt in enumerate(task.prompts):
            mark = rec.mark()
            side = asyncio.create_task(runner.approver(cli, task.approvals, notes, task.setup.get("answer")))
            try:
                answer, m, err = await agent_runs.claude(
                    real_sites.fill(prompt, acc), url=proxy.url, token=agent_token, model=model,
                    skill=agent_runs.skill_path(None), transcript=where / f"session{i + 1}.jsonl",
                    timeout_s=task.limits.minutes * 60 + 120, cap_usd=cap_usd, max_turns=args.max_turns,
                    server=runner.SERVER, skills_dir=runner.SKILLS, cwd=work if chat else None, chat=chat,
                    resume=bool(chat) and i > 0)
            finally:
                side.cancel()
                await asyncio.gather(side, return_exceptions=True)
            calls, _ = rec.since(mark)
            rows.append([unwrap(c.__dict__) for c in calls])
            answers.append(answer)
            metrics.append(m)
            if err:
                errors.append(f"session {i + 1}: {err}")
    ev = await evidence(task, own, acc, rows, answers, staged, notes)
    with (where / "calls.jsonl").open("w") as f:
        for s, session in enumerate(rows):
            for r in session:
                f.write(json.dumps({"session": s + 1, **{k: r.get(k) for k in ("tool", "args", "ok", "code", "text")}},
                                   default=str) + "\n")
    (where / "evidence.json").write_text(json.dumps(dataclasses.asdict(ev), indent=1, default=str)[:4_000_000])
    return runner.result_of(task, model, ev, metrics, errors, time.monotonic() - started, notes)


async def run_reals(args: Any, items: list[tuple[AgentTask, str, float]], cfg: dict[str, Any],
                    results: list[dict[str, Any]], out: Path) -> None:
    """The real tasks one after another, PACE_S apart: one set of accounts, a person's pace on each site."""
    from env_eval.agent_tasks import runner

    for n, (task, model, cap) in enumerate(items):
        if n:
            await asyncio.sleep(PACE_S)
        where = out / model / task.id
        where.mkdir(parents=True, exist_ok=True)
        print(f"  [real] {model}: {task.id} ...", flush=True)
        try:
            r = await run_real_task(args, task, model, cfg, where, cap)
        except Exception as e:  # noqa: BLE001 - one task's harness failure is a result, said, never hidden
            r = {"task": task.id, "use_case": task.use_case, "model": model, "done": False, "checks": [],
                 "errors": [f"the harness: {type(e).__name__}: {str(e)[:900]}"], "harness_error": True}
        runner.record(r, results, out)
