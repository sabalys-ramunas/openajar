"""Round 2 of the intent study (docs/design/intent.md, "Round 2"): the two fixes measured on Harbor.

F1: a click that sends a form lets it leave before the next step, so the study's `marketing` flow, run exactly
as it was recorded (the reload after Save included), saves. F2: the recording agent's words (flow_record_stop's
`purpose` and `steps`) reach the rescue brief as `intent` when the node's rescue_intent is on.

    PYTHONPATH=src:tests uv run python -m intent.round2 estimate
    PYTHONPATH=src:tests uv run python -m intent.round2 as-recorded --runs 2   # base, renamed, popup, vary
    PYTHONPATH=src:tests uv run python -m intent.round2 record                 # Haiku records, and stops it itself
    PYTHONPATH=src:tests uv run python -m intent.round2 ab --label intent-off --runs 6   # node: rescue_intent off
    PYTHONPATH=src:tests uv run python -m intent.round2 ab --label intent-on --runs 6    # node: rescue_intent on
    PYTHONPATH=src:tests uv run python -m intent.round2 table

The node runs where the browser is (`scripts/intent-study.sh up --here` on a cloud computer, reached through an
ssh tunnel); `claude -p` runs here. Rows go to the study's results file, judged from Harbor's own state.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from intent import run as R
from intent import tasks as T

REPO = Path(__file__).resolve().parents[2]
FIRST = REPO / "tests" / "intent" / "results" / "2026-11-28-first.jsonl"
RECORDED = R.HOME / "round2-record.json"
NAME = "study.harbor.marketing-r2"
AS_RECORDED = "study.harbor.marketing-asrec"
VARIANTS = ("base", "renamed", "popup", "vary")
USD = {"record": 0.03, "rescue_run": 0.012}  # a few times what the first pass spent per row (intent.md)


def task() -> T.Task:
    return next(t for t in T.TASKS if t.id == "marketing")


def study_definition() -> dict[str, Any]:
    """The flow the study's recording saved, unchanged: the reload after Save is in it."""
    for line in FIRST.read_text().splitlines():
        row = json.loads(line)
        if row["way"] == "record" and row["task"] == "marketing":
            return {**row["definition"], "id": AS_RECORDED}
    raise SystemExit("the study's marketing recording is not in " + str(FIRST))


async def flow_once(node: R.Node, t: T.Task, variant: str, name: str) -> dict[str, Any]:
    """intent.run.run_flow, also keeping what each brief's intent said."""
    from openajar.pilot.modes import REPAIR_LOOKS
    from openajar.pilot.repair import Repairer, RepairLimits

    t0 = time.monotonic()
    before = len(R.owner_log())
    await node.start(t, variant)
    res = await node.call("flow_run", {"name": name, "wait_seconds": 30, "rescue": "caller", "trail": False})
    if res.error or not isinstance(res.data, dict):
        return {"claimed": f"flow_run refused: {res.text[:200]}", "usd": 0.0, "seconds": time.monotonic() - t0}
    run = await R.follow(node, res.data)
    model = R.RepairModel("haiku")
    outcomes: list[str] = []
    intents: list[Any] = []
    while run.get("status") == "waiting_rescue" and len(outcomes) < 4:
        brief = run.get("rescue") or {}
        intents.append(brief.get("intent"))
        tools = R.McpTools(node, frozenset(REPAIR_LOOKS | {"run_rescue", "browser_claim", "browser_release"}))
        out = await Repairer(tools, model, limits=RepairLimits()).run(run["id"], t.lane, brief)
        outcomes.append(f"{(brief.get('step') or {}).get('path')}:{out.outcome.value}:{(out.reason or '')[:90]}")
        cur = await node.call("run_status", {"id": run["id"]})
        run = await R.follow(node, cur.data if isinstance(cur.data, dict) else run)
    if run.get("status") == "waiting_rescue":
        await node.call("run_cancel", {"id": run["id"]})
    return {"claimed": R.run_summary(run), "usd": model.usd, "seconds": time.monotonic() - t0,
            "rescues": len(outcomes), "rescue_outcomes": outcomes, "intents": intents, "run_id": run.get("id"),
            "approvals": len(R.owner_log()) - before}


async def as_recorded(args: argparse.Namespace) -> None:
    t = task()
    async with R.node_session() as node:
        saved = await node.call("flow_save", {"definition": study_definition()})
        if saved.error:
            raise SystemExit(f"refused: {saved.text[:300]}")
        for variant in VARIANTS:
            for _ in range(args.runs):
                out = await flow_once(node, t, variant, AS_RECORDED)
                await R.judged(node, "as-recorded", t, "haiku" if out.get("rescues") else None, variant, out)


def record_prompt(t: T.Task, *, ask_words: bool = False) -> str:
    words = (" Give it `purpose` (what the flow is for, one sentence) and `steps` (one short phrase per "
             "browser_navigate and browser_act you made, in order)." if ask_words else "")
    return (f"Use the openajar browser {t.lane} (an account browser on this node, already on the start page) for "
            f"this: {t.instruction} A flow recording is on in that browser: when you are done, stop it with "
            f'flow_record_stop (on="{t.lane}", name="{NAME}", effect="commit").' + words + R.FOOTER)


async def record(args: argparse.Namespace) -> None:
    """Haiku does the task with the recorder on and stops the recording itself, as the skill tells it to."""
    t = task()
    async with R.node_session() as node:
        await node.start(t, "base")
        started = await node.call("flow_record_start", {"on": t.lane})
        if started.error:
            raise SystemExit(started.text[:300])
        real_prompt, real_start = R.agent_prompt, node.start

        async def keep(_task: T.Task, _variant: str) -> R.Called:
            return R.Called("", False, None)

        R.agent_prompt, node.start = (lambda tk: record_prompt(tk, ask_words=args.ask_words)), keep  # type: ignore[assignment,method-assign]
        try:
            done = await R.run_agent(node, t, "haiku", "base", cap_usd=0.6,
                                     transcript=R.HOME / "transcripts" / "round2-record.jsonl")
        finally:
            R.agent_prompt, node.start = real_prompt, real_start  # type: ignore[method-assign]
        got = await node.call("flow_get", {"name": NAME})
        definition = (got.data or {}).get("definition") if isinstance(got.data, dict) else None
        stopped_by = "agent"
        if not isinstance(definition, dict):  # the agent did not stop it: the harness does, with no words
            stopped_by = "harness"
            stop = await node.call("flow_record_stop", {"on": t.lane, "name": NAME, "effect": "commit"})
            definition = (stop.data or {}).get("definition") if isinstance(stop.data, dict) else None
        state = await node.state()
        ok, why = t.check(state, "")
        RECORDED.write_text(json.dumps(definition, indent=1))
        R.record({"t": time.time(), "way": "record-r2" + ("-asked" if args.ask_words else ""), "model": "haiku", "task": t.id, "variant": "base", "ok": ok,
                  "why": why, "usd": round(float(done.get("usd") or 0), 6), "seconds": round(done["seconds"], 1),
                  "stopped_by": stopped_by, "definition": definition, "claimed": done.get("claimed"),
                  "tool_calls": done.get("tool_calls"), "approvals": done.get("approvals")})
        print(json.dumps({"description": (definition or {}).get("description"),
                          "steps": [(s.get("type"), s.get("label")) for s in (definition or {}).get("steps") or []]},
                         indent=1))


async def ab(args: argparse.Namespace) -> None:
    """The new recording (its words as the agent gave them), authored as the study authored one, then run on
    the base page with no model and on the renamed page with Haiku's rescue."""
    t = task()
    definition = json.loads(RECORDED.read_text()) if args.flow == "new" else study_with_words()
    steps = definition.get("steps") or []
    if not steps or steps[0].get("type") != "navigate":
        definition["steps"] = [{"type": "navigate", "url": R.load_info()["site"] + t.start}, *steps]
    definition["steps"] = [*definition["steps"], *t.readbacks]
    good = R.authored(definition, t)
    good["id"] = f"{NAME}-authored" if args.flow == "new" else f"{AS_RECORDED}-words-authored"
    async with R.node_session() as node:
        saved = await node.call("flow_save", {"definition": good})
        if saved.error:
            raise SystemExit(f"refused: {saved.text[:300]}")
        if args.base:
            out = await flow_once(node, t, "base", good["id"])
            await R.judged(node, f"{args.label}-base", t, None, "base", out)
        for i in range(args.runs):
            if R.spent() + USD["rescue_run"] > args.cap:
                print(f"stopping at the cap (${R.spent():.3f} spent)")
                return
            # a flow id of its own each run: a repair an earlier run left is never reused, so each run is a rescue
            n = len(R.RESULTS.read_text().splitlines()) if R.RESULTS.exists() else i  # short: a long one reads as a token
            fresh = {**good, "id": f"{good['id']}-{args.label.removeprefix('intent-')}{n}"}
            saved = await node.call("flow_save", {"definition": fresh})
            if saved.error:
                raise SystemExit(f"refused: {saved.text[:300]}")
            out = await flow_once(node, t, "renamed", fresh["id"])
            await R.judged(node, f"{args.label}-{args.flow}-fresh", t, "haiku", "renamed", out)


def study_with_words() -> dict[str, Any]:
    """The study's recording (its first click is the Notifications link the renamed page calls Email preferences),
    with the words Haiku gave its own recording of the same task (`record --ask-words`) on the steps that do the
    same job: its purpose, and its phrase for opening the settings on the link's click."""
    words = json.loads(RECORDED.read_text())
    by_type = [(st["type"], st.get("label")) for st in words["steps"]]
    opened = next(label for kind, label in by_type if kind == "navigate")
    clicks = [label for kind, label in by_type if kind == "click"]
    d = study_definition()
    d["description"] = words["description"]
    acts = [st for st in d["steps"] if st["type"] == "click"]
    for st, label in zip(acts, [opened, *clicks], strict=True):
        st["label"] = label
    return d


def table() -> None:
    rows = [json.loads(line) for line in R.RESULTS.read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r["way"].startswith(("as-recorded", "record-r2", "intent-"))]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[(r["way"], r["variant"])].append(r)
    print(f"| {'way':<16} | {'pages':<8} | runs | done | rescues | $ total | what happened (first run) |")
    print("|---|---|---|---|---|---|---|")
    for (way, variant), rs in groups.items():
        first = rs[0]
        said = "; ".join(first.get("rescue_outcomes") or []) or first.get("claimed") or ""
        print(f"| {way:<16} | {variant:<8} | {len(rs):>4} | {sum(r['ok'] for r in rs):>4} | "
              f"{sum(r.get('rescues') or 0 for r in rs):>7} | {sum(r['usd'] for r in rs):.4f} | {said[:110]} |")
    print(f"spent in these rows: ${sum(r['usd'] for r in rows):.4f}")


def main() -> None:
    ap = argparse.ArgumentParser(prog="intent.round2")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("as-recorded")
    a.add_argument("--runs", type=int, default=2)
    r = sub.add_parser("record")
    r.add_argument("--ask-words", action="store_true", help="the prompt asks for purpose and steps outright")
    b = sub.add_parser("ab")
    b.add_argument("--label", required=True, choices=["intent-off", "intent-on"])
    b.add_argument("--runs", type=int, default=6)
    b.add_argument("--base", action="store_true")
    b.add_argument("--flow", choices=["new", "study"], default="new",
                   help="new: the round 2 recording; study: the study's recording with Haiku's words")
    b.add_argument("--cap", type=float, default=4.0)
    e = sub.add_parser("estimate")
    e.add_argument("--runs", type=int, default=6)
    sub.add_parser("table")
    args = ap.parse_args()
    if args.cmd == "estimate":
        rescue_rows = 2 * len(VARIANTS) + 2 * args.runs
        print(f"estimate: ${USD['record'] + rescue_rows * USD['rescue_run']:.2f} "
              f"(1 recording, {rescue_rows} flow runs that may need Haiku's rescue)")
    elif args.cmd == "table":
        table()
    else:
        asyncio.run({"as-recorded": as_recorded, "record": record, "ab": ab}[args.cmd](args))


if __name__ == "__main__":
    sys.exit(main())
