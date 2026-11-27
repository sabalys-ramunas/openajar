"""The numbers (docs/design/rescue.md 5.4): per flow and per node, from the store.

    runs                   every run of the flow
    runs_no_model          runs no rescuer answered (a reused repair needs no model)
    alternates_matched     steps that found their element with an alternate (result.matched > 0)
    interruptions_handled  interruptions a run got past (the journal's '<path>.int<k>.0' rows)
    rescues                runs a caller or the pilot rescued
    rescues_proven         of those, runs that ended succeeded_verified
    repairs_waiting        repairs still open: proven or unproven, not accepted, merged or rejected
    rescue_cost_usd        what the pilot's model spent on rescues

`flows_list` shows the short form per flow and for the node (`short`), `openajar flows stats` and
flow_stats the full one.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from openajar.runner.rescue.repair_store import RepairStore

KEYS = ("runs", "runs_no_model", "alternates_matched", "interruptions_handled", "rescues", "rescues_proven",
        "repairs_waiting", "rescue_cost_usd")


def flow_numbers(store: RepairStore, flow: str | None = None) -> dict[str, dict[str, Any]]:
    """flow id -> its numbers, for one flow or every flow with a run or a repair."""
    runs = store.run_counts(flow)
    steps = store.step_counts(flow)
    repairs: dict[str, Counter[str]] = {}
    cost: Counter[str] = Counter()
    for doc in store.list(flow=flow, limit=100_000):
        c = repairs.setdefault(doc["flow"], Counter())
        c["rescues"] += int(doc.get("rescues", 0))
        c["rescues_proven"] += sum(1 for r in doc.get("runs", []) if r.get("outcome") == "succeeded_verified"
                                   and r.get("by") != "reuse")
        c["repairs_waiting"] += 1 if doc["state"] in ("proven", "unproven") else 0
        cost[doc["flow"]] += float(doc.get("cost_usd", 0.0))
    out: dict[str, dict[str, Any]] = {}
    for fid in sorted(set(runs) | set(repairs)):
        rescued = repairs.get(fid, Counter())
        total = runs.get(fid, 0)
        out[fid] = {
            "runs": total,
            "runs_no_model": max(total - rescued["rescues"], 0),
            "alternates_matched": steps.get(fid, Counter())["alternates"],
            "interruptions_handled": steps.get(fid, Counter())["interruptions"],
            "rescues": rescued["rescues"],
            "rescues_proven": rescued["rescues_proven"],
            "repairs_waiting": rescued["repairs_waiting"],
            "rescue_cost_usd": round(cost[fid], 4),
        }
    return out


def node_numbers(per_flow: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The node's line: every flow's numbers added up, and how many flows."""
    total: dict[str, Any] = {k: 0 for k in KEYS}
    for numbers in per_flow.values():
        for k in KEYS:
            total[k] += numbers.get(k, 0)
    total["rescue_cost_usd"] = round(total["rescue_cost_usd"], 4)
    return {"flows": len(per_flow), **total}


def short(numbers: dict[str, Any] | None) -> dict[str, Any] | None:
    """What flows_list shows: runs, the share with no model, rescues and repairs waiting."""
    if not numbers or not (numbers.get("runs") or numbers.get("repairs_waiting")):
        return None
    runs = numbers.get("runs", 0)
    out: dict[str, Any] = {"runs": runs, "no_model": f"{round(100 * numbers['runs_no_model'] / runs)}%" if runs else None,
                           "rescues": numbers.get("rescues", 0), "repairs_waiting": numbers.get("repairs_waiting", 0)}
    return {k: v for k, v in out.items() if v is not None}


def line(numbers: dict[str, Any]) -> str:
    """The node's numbers in one sentence: '40 flows, 1200 runs, 97% with no model, 11 rescues ...'."""
    runs = numbers.get("runs", 0)
    share = f", {round(100 * numbers['runs_no_model'] / runs)}% with no model" if runs else ""
    cost = numbers.get("rescue_cost_usd", 0.0)
    each = f" at {round(100 * cost / numbers['rescues'], 1)} cents each" if cost and numbers.get("rescues") else ""
    return (f"{numbers.get('flows', 0)} flows, {runs} runs{share}, {numbers.get('rescues', 0)} rescues{each} "
            f"({numbers.get('rescues_proven', 0)} proven), {numbers.get('repairs_waiting', 0)} repairs waiting, "
            f"{numbers.get('alternates_matched', 0)} alternates matched, "
            f"{numbers.get('interruptions_handled', 0)} interruptions handled")
