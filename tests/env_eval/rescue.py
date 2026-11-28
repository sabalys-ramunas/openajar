"""The rescue measure (docs/design/rescue.md 10, docs/EVALS.md "The rescue measure"): per authored flow and per
rescue, the tokens of tool output an agent reads, and the screenshots it takes (target 0), held to budgets.

Free: the dev node (openajar dev up's composition, its fake web) in this process, no Docker, no browser, no
model. The live suite's own harness does the work (tests/live/stages.py): it authors each flow over MCP with an
agent's grant (written and saved; the live suite also records them on real pages), breaks
it with yesterday's name for one step, and rescues the waiting run with the scripted rescuer from the brief,
browser_find and browser_inspect alone. Every call goes through live.meter.Meter, which counts what each one
returned (characters / 4, the estimate the toolset budget uses) and fails on a screenshot or an image.

A change that makes a rescue or an authored flow cost more tool output, or brings a screenshot back, goes
over its limit in tests/env_eval/budgets.toml ([rescue]) and fails tests/unit/test_env_eval.py. The limits
are ratchets, as the static ones are.
"""

from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

from live import stages
from live.devnode import dev_node, dev_target
from live.sites import DEV_FLOWS, DEV_SITE, LiveFlow

from env_eval.smoke import budgets, limit_check

# the dev site's composer, written and saved as an agent saves one. Recording is not measured here: a dev tab
# has no recorder (flow_record_stop says nothing was recorded), so the live suite's recorded rows measure it.
FLOWS: tuple[LiveFlow, ...] = DEV_FLOWS


async def measure_async(home: Path) -> list[dict[str, Any]]:
    """One row per flow: how it was authored, the tokens read authoring it, and its rescue's numbers."""
    rows = []
    async with dev_node(home) as node:
        target = dev_target(node)
        for flow in FLOWS:
            row, _, _ = await stages.run_flow(target, DEV_SITE, flow)
            rows.append({"flow": flow.name, "how": flow.how, "author_tokens": row.author_tokens,
                         "rescued": bool(row.rescued), "tries": row.tries, "brief_tokens": row.brief_tokens,
                         "rescue_tokens": row.read_tokens, "rescuer_calls": row.rescuer_calls,
                         "screenshots": row.screenshots})
    return rows


def measure() -> list[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="openajar-rescue-eval-") as tmp:
        return asyncio.run(measure_async(Path(tmp) / "home"))


def checks(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    lim = budgets()["rescue"]
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        name = f"{r['flow']} ({r['how']})"
        out[f"{name}: tokens read authoring it"] = limit_check(r["author_tokens"], lim["author_read_tokens"])
        missed = 0 if r["rescued"] else 1
        out[f"{name}: rescues that failed"] = limit_check(missed, 0, f"after {r['tries']} tries")
        out[f"{name}: tokens of the brief"] = limit_check(r["brief_tokens"], lim["brief_tokens"])
        out[f"{name}: tokens read rescuing it"] = limit_check(r["rescue_tokens"], lim["rescue_read_tokens"])
        out[f"{name}: rescuer calls"] = limit_check(r["rescuer_calls"], lim["rescuer_calls"])
        out[f"{name}: screenshots"] = limit_check(r["screenshots"], lim["screenshots"])
    return out
