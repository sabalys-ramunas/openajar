"""The universal playbook benchmark (tests/universal/README.md): an agent makes each job into a flow, the flow runs
with no model, the data it returns is judged against the site's truth, then again on a new day and after drift.

    scripts/universal-bench.sh up                                   # on the cloud computer: node, site, lanes
    PYTHONPATH=src:tests uv run python -m universal.run estimate --way new
    PYTHONPATH=src:tests uv run python -m universal.run make --way new --cap 2.5 [--tasks u01 u02]
    PYTHONPATH=src:tests uv run python -m universal.run drift --way new
    PYTHONPATH=src:tests uv run python -m universal.run report

`--way` names the code under test (`baseline`: today's tools, `new`: this branch): the rows say which. The agent
is `claude -p` with Haiku over MCP with the openajar-lanes skill, as the intent study runs one, with a budget per
session. The harness itself calls the node over MCP with the same agent grant to run the saved flow (flow_run,
no model) and reads the checker for the truth and the site's log. Results go to .node-home/universal/results.jsonl,
one line per row.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx

from universal import tasks as T

BY_ID_DRIFT = {t.id: T.BY_ID[t.drift_of] for t in T.DRIFT if t.drift_of}

REPO = Path(__file__).resolve().parents[2]
HOME = REPO / ".node-home" / "universal"
INFO = Path(os.environ.get("BENCH_INFO", HOME / "info.json"))
RESULTS = Path(os.environ.get("BENCH_RESULTS", HOME / "results.jsonl"))
# The lanes skill the agent reads: BENCH_SKILL names the code under test's own (`--way baseline`: the skill agents had
# then, `git show <baseline>:src/openajar/client/skills/openajar-lanes/SKILL.md`).
SKILL = Path(os.environ.get("BENCH_SKILL") or REPO / "src" / "openajar" / "client" / "skills" / "openajar-lanes" / "SKILL.md")
MODEL = "claude-haiku-5-5"
ESTIMATE_USD = 0.12  # a make session's estimate, before it runs (Haiku; the intent study's agent took $0.007-0.02)
FOOTER = ('\n\nWhen you are done, end with one line of JSON: {"status": "done" or "blocked", "flow": "<the flow id you '
          'saved>", "summary": "<one sentence>"}.')
RUN_WAIT_S = 120.0
# A run still going: one that waits for the owner goes on once node_main's owner approves (every 2 s, as a person
# would), so it is judged by what it returns then, not as an empty run.
UNFINISHED = ("queued", "running", "waiting_approval", "waiting_rescue")


def load_info() -> dict[str, Any]:
    return json.loads(INFO.read_text())


def record(row: dict[str, Any]) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a") as f:
        f.write(json.dumps(row, default=str) + "\n")


def rows() -> list[dict[str, Any]]:
    if not RESULTS.exists():
        return []
    return [json.loads(line) for line in RESULTS.read_text().splitlines() if line.strip()]


def spent() -> float:
    return sum(float(r.get("usd") or 0) for r in rows() if not r.get("rejudged"))  # a row judged again cost nothing


class Node:
    """The node over MCP with the agent grant, and the checker."""

    def __init__(self, client: Any, info: dict[str, Any]):
        self.client, self.info = client, info
        self.http = httpx.AsyncClient(base_url=f"http://127.0.0.1:{info['checker_port']}",
                                      headers={"Authorization": f"Bearer {info['checker_token']}"}, timeout=30)

    async def call(self, tool: str, **args: Any) -> Any:
        from openajar.dev.slotnode import text_of

        res = await self.client.call_tool("tools_call", {"name": tool, "arguments": args})
        text = text_of(res)
        with contextlib.suppress(ValueError):
            return json.loads(text)
        return {"error": text} if getattr(res, "isError", False) else {"text": text}

    async def plan(self, variant: str = "base", day: int = 0) -> None:
        (await self.http.post("/plan", json={"variant": variant, "day": day})).raise_for_status()

    async def truth(self, task: T.UniversalTask) -> list[dict[str, Any]]:
        what = task.truth["what"]
        if task.node == "public":
            return await public_truth(what)
        params = {k: v for k, v in task.truth.items() if k != "what"}
        r = await self.http.get(f"/truth/{what}", params=params)
        r.raise_for_status()
        return r.json()["records"]

    async def events(self) -> list[dict[str, Any]]:
        r = await self.http.get("/state")
        r.raise_for_status()
        return r.json()["events"]

    def url(self, task: T.UniversalTask) -> str:
        return task.start if task.start.startswith("http") else self.info["site"] + task.start


@contextlib.asynccontextmanager
async def node_session():
    from openajar.dev.slotnode import mcp_client

    info = load_info()
    async with mcp_client(f"http://127.0.0.1:{info['mcp_port']}/mcp", info["agent_token"]) as client:
        node = Node(client, info)
        try:
            yield node
        finally:
            await node.http.aclose()


# ---------------------------------------------------------------- the agent


def lane_of(task: T.UniversalTask) -> str:
    """The task's browser; a rehearsal on the dev node names its own (BENCH_LANE) for the fixture's tasks."""
    lane = os.environ.get("BENCH_LANE")
    source = BY_ID_DRIFT.get(task.id, task)
    if task.node != "fixture" or not lane:
        return source.lanes[0]
    return f"{lane}/{source.id[:3]}" if "/" not in lane else lane


def prompt_of(task: T.UniversalTask, info: dict[str, Any]) -> str:
    text = task.prompts[0].replace(T.SITE, info["site"])
    return (f"Use the openajar browser {lane_of(task)} (a browser on this node, already open) for this: {text}" + FOOTER)


def session_metrics(text: str) -> dict[str, Any]:
    """From claude's stream-json: tool calls, the tokens of every tool result read (characters / 4, the measure the
    env_eval suites share), the tools called, the cost and the final JSON line."""
    from env_eval.metrics import claude_metrics

    calls: list[str] = []
    read = 0
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            e = json.loads(line)
            for c in ((e.get("message") or {}).get("content") or []) if isinstance(e, dict) else []:
                if not isinstance(c, dict):
                    continue
                if c.get("type") == "tool_use":
                    name = str(c.get("name") or "")
                    args = c.get("input") or {}
                    calls.append(str(args.get("name")) if name.endswith("tools_call") and args.get("name") else
                                 name.split("__")[-1])
                elif c.get("type") == "tool_result":
                    body = c.get("content")
                    read += len(json.dumps(body)) if not isinstance(body, str) else len(body)
    m = claude_metrics(text)
    final = str(m.get("answer_text") or "")
    tail: dict[str, Any] = {}
    for line in reversed(final.strip().splitlines()):
        with contextlib.suppress(ValueError):
            tail = json.loads(line.strip().strip("`"))
            break
    return {"calls": len(calls), "tools": calls, "tokens_read": read // 4, "usd": float(m.get("cost_usd") or 0),
            "turns": m.get("turns"), "claimed": tail, "answer": final[-600:]}


async def run_agent(node: Node, task: T.UniversalTask, *, cap_usd: float, transcript: Path) -> dict[str, Any]:
    from intent.run import until_result

    await node.plan()
    await node.call("browser_navigate", on=lane_of(task), url=node.url(task))
    with tempfile.TemporaryDirectory(prefix="universal-agent-") as work:
        cfg = Path(work) / "mcp.json"
        cfg.write_text(json.dumps({"mcpServers": {"openajar": {
            "type": "http", "url": f"http://127.0.0.1:{node.info['mcp_port']}/mcp",
            "headers": {"Authorization": f"Bearer {node.info['agent_token']}"}}}}))
        argv = ["claude", "-p", prompt_of(task, node.info), "--model", MODEL, "--mcp-config", str(cfg),
                "--strict-mcp-config", "--tools", "", "--allowedTools", "mcp__openajar",
                "--append-system-prompt-file", str(SKILL), "--setting-sources", "project", "--disable-slash-commands",
                "--permission-mode", "dontAsk", "--no-session-persistence", "--max-turns", "60",
                "--output-format", "stream-json", "--verbose", "--max-budget-usd", f"{cap_usd:.2f}"]
        t0 = time.monotonic()
        try:
            lines = await until_result(argv, cwd=work, timeout=task.limits.minutes * 60,
                                       done=lambda e: e.get("type") == "result")
        except TimeoutError:
            lines = []
    text = "\n".join(lines)
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(text)
    return {**session_metrics(text), "seconds": round(time.monotonic() - t0, 1)}


# ---------------------------------------------------------------- the flow, with no model


async def flows_on(node: Node, lane: str) -> dict[str, str]:
    out = await node.call("flows_list", lane=lane)
    found: dict[str, str] = {}
    for f in out.get("flows") or []:
        if isinstance(f, dict) and f.get("id"):
            found[f["id"]] = str(f.get("version") or "")
    return found


def run_params(definition: dict[str, Any]) -> dict[str, Any]:
    """What the flow ran with when it was made: each param's default, else its example."""
    out: dict[str, Any] = {}
    for name, prop in ((definition.get("params") or {}).get("properties") or {}).items():
        if not isinstance(prop, dict):
            continue
        value = prop.get("default", (prop.get("examples") or [None])[0])
        if value is not None:
            out[name] = value
    return out


async def run_flow(node: Node, flow: str, version: str | None, *, rescue: str | None = None) -> dict[str, Any]:
    got = await node.call("flow_get", name=flow, **({"version": version} if version else {}))
    params = run_params(got.get("definition") or {})
    args: dict[str, Any] = {"name": flow, "params": params, "wait_seconds": 110}
    if version:
        args["version"] = version
    if rescue:
        args["rescue"] = rescue
    t0 = time.monotonic()
    out = await node.call("flow_run", **args)
    deadline = time.monotonic() + RUN_WAIT_S
    asked, was = 0, None  # the times the run waited for the owner (node_main's owner approves each, as a person would)
    while out.get("status") in UNFINISHED and time.monotonic() < deadline:
        if out.get("status") == "waiting_rescue":  # nobody rescues in the harness: the run would wait its 15 minutes
            await node.call("run_cancel", id=out["id"])
        asked += out.get("status") == "waiting_approval" != was
        was = out.get("status")
        await asyncio.sleep(2)
        out = await node.call("run_status", id=out["id"], steps=False)
    return {"run": out.get("id"), "status": out.get("status"), "error": (out.get("error") or {}).get("code"),
            "message": str((out.get("error") or {}).get("message") or "")[:300], "output": out.get("output"),
            "seconds": round(time.monotonic() - t0, 1), "rescue": out.get("rescue"), "params": params,
            "owner_asked": asked}


async def judge(node: Node, task: T.UniversalTask, ran: dict[str, Any], since: int) -> dict[str, Any]:
    check = task.checks[0]
    if check["kind"] == "downloads":
        want = {r["number"] for r in await node.truth(task)}
        got = {e.get("invoice") for e in (await node.events())[since:] if e.get("kind") == "download"}
        return {"passed": want <= got and bool(want), "matched": len(want & got), "expected": len(want),
                "extra": sorted(got - want)[:5]}
    expected = await node.truth(task)
    got = T.records_of(ran.get("output"))
    if task.node == "public" and task.truth["what"] == "hn":
        return hn_compare(expected, got)
    return T.compare(expected, got, check.get("fields"))


# ---------------------------------------------------------------- the public sites' truth (one read each)


async def public_truth(what: str) -> list[dict[str, Any]]:
    async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "openajar-bench"}, follow_redirects=True) as http:
        if what == "books":
            base = "https://books.toscrape.com/catalogue/category/books/travel_2/index.html"
            page = (await http.get(base)).text
            links = re.findall(r'<h3><a href="([^"]+)" title="[^"]+">', page)[:4]
            out = []
            for href in links:
                await asyncio.sleep(1.0)
                p = (await http.get(httpx.URL(base).join(href))).text
                title = re.search(r"<h1>(.*?)</h1>", p, re.DOTALL)
                price = re.search(r'<p class="price_color">(.*?)</p>', p)
                desc = re.search(r'id="product_description".*?<p>(.*?)</p>', p, re.DOTALL)
                first = re.split(r"(?<=[.!?])\s", (desc.group(1) if desc else "").strip(), maxsplit=1)[0]
                out.append({"title": _unescape(title.group(1)) if title else "", "price": _unescape(price.group(1))
                            if price else "", "text": _unescape(first)})
            return out
        if what == "quotes":
            out = []
            for url in ("https://quotes.toscrape.com/tag/love/", "https://quotes.toscrape.com/tag/love/page/2/"):
                p = (await http.get(url)).text
                for text, author in re.findall(r'<span class="text" itemprop="text">(.*?)</span>.*?'
                                               r'<small class="author" itemprop="author">(.*?)</small>', p, re.DOTALL):
                    out.append({"text": _unescape(text), "author": _unescape(author)})
                await asyncio.sleep(1.0)
            return out
        if what == "hn":
            await asyncio.sleep(30)  # Hacker News asks 30 seconds between requests
            p = (await http.get("https://news.ycombinator.com/newest")).text
            return [{"title": _unescape(t)} for t in re.findall(r'<span class="titleline"><a [^>]*>(.*?)</a>', p)]
    raise KeyError(what)


def _unescape(text: str) -> str:
    import html

    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def hn_compare(expected: list[dict[str, Any]], got: list[dict[str, Any]]) -> dict[str, Any]:
    """The newest list moves while a run reads it: 10 records, 8 of them among the page read right after."""
    titles = {T.norm(e["title"]) for e in expected}
    hits = sum(1 for g in got[:10] if T.norm(T._value_for(g, "title")) in titles)
    return {"passed": len(got) >= 10 and hits >= 8, "matched": hits, "expected": 10}


# ---------------------------------------------------------------- the commands


async def make(args: argparse.Namespace) -> None:
    wanted = [t for t in T.TASKS if t.kind == "make" and (not args.tasks or any(t.id.startswith(x) for x in args.tasks))]
    if args.public is False:
        wanted = [t for t in wanted if t.node != "public"]
    est = len(wanted) * ESTIMATE_USD
    print(f"plan: {len(wanted)} make session(s), estimate ${est:.2f}, spent so far ${spent():.2f}, cap ${args.cap:.2f}")
    async with node_session() as node:
        for task in wanted:
            if spent() + task.limits.usd > args.cap:
                print(f"stop: the cap ${args.cap:.2f} would be passed")
                break
            before = await flows_on(node, lane_of(task))
            out = HOME / "transcripts" / f"{args.way}-{task.id}.jsonl"
            agent = await run_agent(node, task, cap_usd=task.limits.usd, transcript=out)
            after = await flows_on(node, lane_of(task))
            claimed = str((agent.get("claimed") or {}).get("flow") or "")
            new = [f for f in after if f not in before or after[f] != before.get(f)]
            flow = claimed if claimed in after else (new[-1] if new else None)
            row: dict[str, Any] = {"way": args.way, "task": task.id, "kind": "make", **agent, "flow": flow,
                                   "version": after.get(flow) if flow else None}
            if flow:
                row.update(await no_model(node, task, flow, row["version"]))
            record(row)
            print(json.dumps({k: row.get(k) for k in ("way", "task", "calls", "tokens_read", "usd", "flow")},
                             default=str), "data:", (row.get("data") or {}).get("passed"),
                  "next:", (row.get("next_day") or {}).get("passed"))


async def no_model(node: Node, task: T.UniversalTask, flow: str, version: str | None) -> dict[str, Any]:
    """The saved flow run with no model and judged, today and (for a `next_day` task) on the next day."""
    out: dict[str, Any] = {}
    fixture = task.node == "fixture"  # a public row leaves Daybreak's plan alone (a drift may be running on it)
    if fixture:
        await node.plan()
    since = len(await node.events()) if fixture else 0
    ran = await run_flow(node, flow, version)
    out["no_model"] = {k: v for k, v in ran.items() if k != "output"}
    out["data"] = await judge(node, task, ran, since)
    if task.next_day:
        await node.plan(day=1)
        since = len(await node.events())
        ran = await run_flow(node, flow, version)
        out["next_day"] = {**await judge(node, task, ran, since), "status": ran["status"], "error": ran["error"],
                           "owner_asked": ran["owner_asked"]}
    return out


async def rejudge(args: argparse.Namespace) -> None:
    """A make row's saved flow run and judged again with no model (no agent, no spend): for a row the harness
    judged wrongly. The new row keeps the session's measures and says it was judged again."""
    made = {r["task"]: r for r in rows() if r.get("way") == args.way and r.get("kind") == "make" and r.get("flow")}
    async with node_session() as node:
        for task_id, base in made.items():
            if args.tasks and not any(task_id.startswith(x) for x in args.tasks):
                continue
            row = {k: v for k, v in base.items() if k not in ("no_model", "data", "next_day")}
            row.update(await no_model(node, T.BY_ID[task_id], base["flow"], base.get("version")), rejudged=True)
            record(row)
            print(task_id, "data:", row["data"].get("passed"), (row.get("next_day") or {}).get("passed"),
                  row["no_model"].get("status"), "owner asked:", row["no_model"].get("owner_asked"))


async def drift(args: argparse.Namespace) -> None:
    made = {r["task"]: r for r in rows() if r.get("way") == args.way and r.get("kind") == "make" and r.get("flow")}
    async with node_session() as node:
        for task in [t for t in T.DRIFT if not args.tasks or any(t.id.startswith(x) for x in args.tasks)]:
            base = made.get(task.drift_of or "")
            if base is None:
                record({"way": args.way, "task": task.id, "kind": "drift", "skipped": "its make row saved no flow"})
                continue
            source = T.BY_ID[task.drift_of or ""]
            row: dict[str, Any] = {"way": args.way, "task": task.id, "kind": "drift", "flow": base["flow"],
                                   "variant": task.variant}
            for label, rescue in (("without", "off"), ("with", None)):
                await node.plan(task.variant)
                since = len(await node.events())
                ran = await run_flow(node, base["flow"], base["version"], rescue=rescue)
                row[label] = {**await judge(node, source, ran, since), "status": ran["status"], "error": ran["error"],
                              "message": ran["message"], "seconds": ran["seconds"], "rescue": ran.get("rescue"),
                              "owner_asked": ran["owner_asked"]}
            repairs = await node.call("flow_repairs", flow=base["flow"])
            row["repairs"] = [{k: r.get(k) for k in ("id", "state", "changes", "failure")}
                              for r in (repairs.get("repairs") or [])][:5]
            record(row)
            print(task.id, "without:", row["without"]["passed"], row["without"]["status"],
                  "with:", row["with"]["passed"], row["with"]["status"])


def report(_: argparse.Namespace) -> None:
    by: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows():
        by[(r["way"], r["task"])] = r
    print("| way | task | data | next day | calls | tokens read | $ | flow runs, no model |")
    print("|---|---|---|---|---|---|---|---|")
    for (way, task), r in sorted(by.items()):
        if r.get("kind") != "make":
            continue
        nm = (r.get("no_model") or {}).get("status") or "no flow"
        print(f"| {way} | {task} | {_ok(r.get('data'))} | {_ok(r.get('next_day'))} | {r.get('calls')} | "
              f"{r.get('tokens_read')} | {float(r.get('usd') or 0):.3f} | {nm} |")
    print("\n| way | drift | without learning | with learning | repairs |")
    print("|---|---|---|---|---|")
    for (way, task), r in sorted(by.items()):
        if r.get("kind") != "drift":
            continue
        if r.get("skipped"):
            print(f"| {way} | {task} | skipped: {r['skipped']} | | |")
            continue
        print(f"| {way} | {task} | {_ok(r.get('without'))} {(r.get('without') or {}).get('error') or ''} | "
              f"{_ok(r.get('with'))} {(r.get('with') or {}).get('error') or ''} | {len(r.get('repairs') or [])} |")
    print(f"\nspent: ${spent():.3f}")


def _ok(part: dict[str, Any] | None) -> str:
    if not part:
        return "-"
    return f"{'yes' if part.get('passed') else 'no'} ({part.get('matched')}/{part.get('expected')})"


def main() -> None:
    ap = argparse.ArgumentParser(prog="universal.run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("estimate", "make", "drift", "rejudge"):
        p = sub.add_parser(name)
        p.add_argument("--way", required=True, choices=("baseline", "new"))
        p.add_argument("--tasks", nargs="*")
        p.add_argument("--cap", type=float, default=2.5)
        p.add_argument("--no-public", dest="public", action="store_false")
    sub.add_parser("report")
    args = ap.parse_args()
    if args.cmd == "estimate":
        n = len([t for t in T.TASKS if t.kind == "make" and (args.public or t.node != "public")])
        print(f"{n} make sessions at about ${ESTIMATE_USD:.2f} each: ${n * ESTIMATE_USD:.2f}; drift rows use no model")
        return
    if args.cmd == "report":
        report(args)
        return
    asyncio.run({"make": make, "drift": drift, "rejudge": rejudge}[args.cmd](args))
    sys.exit(0)


if __name__ == "__main__":
    main()
