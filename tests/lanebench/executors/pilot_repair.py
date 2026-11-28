"""The pilot's repair mode on the bench: openajar.pilot.repair's own loop on a repair task.

A repair task holds a step's stale locator and the element it should find (tasks.Repair). This
builds the rescue brief a waiting run would carry (rescue.md 4.3) from it, with the candidates the
node's stop offers (node.locate.candidates on the page's snapshot, as rescue.brief ranks them: the
pilot names an element only by a candidate's index, on every step, A6), and runs the product's
Repairer with:

- the model: `LANEBENCH_RESCUE_CMD`, the repair prompt on stdin and the reply on stdout (as the
  goal executor's rescue), for example `claude -p --model haiku --tools ""`;
- the tools: the node's handlers under the task's stand-in grant, only the repair mode's looks;
- `run_rescue`: a stand-in that takes a relocate and keeps its locator as the task's patch (a
  candidate's index becomes its ref, and a ref a structural locator on the lane's page, as the node
  does). The harness's patch gate then
  checks it on the page as served and on every parity case.

Scored: the gates, plus turns, tokens and dollars in `metrics`, and how the loop ended.
"""

from __future__ import annotations

import asyncio
import json
import shlex
import time
from collections.abc import Sequence
from typing import Any

from lanebench.executors import ExecResult, RunContext
from lanebench.executors.mcp_agent import agent_specs, bench_wrap
from lanebench.tasks import Task
from openajar.core.errors import OpenajarError
from openajar.pilot.deciders import BLOCKED, UNAVAILABLE, DeciderFailed, Text, holds_secret
from openajar.pilot.hands import ToolFailed
from openajar.pilot.modes import REPAIR_LOOKS
from openajar.pilot.repair import Outcome, Repairer, RepairLimits

TIMEOUT_S = 120.0


class CommandRepair:
    """A repair model as a command: the prompt on stdin, its reply on stdout."""

    def __init__(self, command: str):
        self.argv = shlex.split(command)
        self.name = self.argv[0]

    async def complete(self, prompt: str, *, must_not_send: Sequence[str], max_usd: float) -> Text:
        if holds_secret(prompt, must_not_send):
            raise DeciderFailed(BLOCKED, "the prompt held a secret, so it was not sent")
        t0 = time.monotonic()
        proc = await asyncio.create_subprocess_exec(*self.argv, stdin=asyncio.subprocess.PIPE,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(prompt.encode()), TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            raise DeciderFailed(UNAVAILABLE, f"{self.name} took too long") from None
        if proc.returncode != 0:
            raise DeciderFailed(UNAVAILABLE, f"{self.name} exited with {proc.returncode}")
        return Text(out.decode(errors="replace"), latency_ms=round((time.monotonic() - t0) * 1000), model=self.name)


def brief_for(task: Task, outline: str = "") -> dict[str, Any]:
    """The brief, its candidates ranked on `outline` (the page's snapshot) as the node's stop ranks them."""
    from openajar.core.locator import Locator
    from openajar.node.locate import candidates

    assert task.repair is not None
    found = [c.as_dict() for c in candidates(Locator.model_validate(task.repair.stale), outline, action="click",
                                             publishing=True)] if outline else []
    return {"flow": f"lanebench.{task.id}", "step": {"path": "0", "type": "click", "label": task.goal,
                                                     "may_publish": False,
                                                     "locator_text": json.dumps(task.repair.stale)},
            "error": {"code": "element_not_found", "found": "0 matches"}, "url": task.repair.page,
            "candidates": [{"ref": c["ref"], "text": c["text"], "why": c["why"]} for c in found],
            "asks_person": False, "tries_left": 3, "untrusted": ["candidates[].text"]}


class RepairTools:
    """The repair mode's looks under the task's grant, and run_rescue as the bench's stand-in."""

    def __init__(self, task: Task, ctx: RunContext):
        wrap = bench_wrap(task, ctx)
        self.ctx = ctx
        self.calls = {s.name: wrap(s, ctx.runtime) for s in agent_specs(ctx.runtime) if s.name in REPAIR_LOOKS}
        self.patch: dict[str, Any] | None = None
        self.candidates: list[dict[str, Any]] = []  # the brief's, so a candidate's index finds its ref

    async def look(self) -> None:
        return None

    async def call(self, name: str, /, **arguments: Any) -> Any:
        if name == "run_rescue":
            return await self.rescue(**arguments)
        if name in ("browser_claim", "browser_release"):
            return {"ok": True}  # the harness holds the lane for the whole task
        fn = self.calls.get(name)
        if fn is None:
            raise ToolFailed("denied", f"{name} is not served on this bench")
        try:
            return await fn(**arguments)
        except OpenajarError as e:
            raise ToolFailed(e.code, e.message) from None

    async def rescue(self, *, id: str, kind: str, ref: str | None = None, locator: dict[str, Any] | None = None,
                     candidate: int | None = None, **_: Any) -> dict[str, Any]:
        if kind != "relocate":
            return {"accepted": False, "reason": "this task's step takes a relocate"}
        if candidate is not None:
            if not 0 <= candidate < len(self.candidates):
                return {"accepted": False, "reason": "candidate is the index of one of the brief's candidates"}
            ref = str(self.candidates[candidate]["ref"])
        if locator is None and ref:
            from openajar.node.flow_recorder import structural_locator_for

            async with self.ctx.page() as page:
                found = await structural_locator_for(page, ref)
            locator = found.model_dump(mode="json", exclude_none=True)
        if not isinstance(locator, dict):
            return {"accepted": False, "reason": "relocate needs a ref or a locator"}
        self.patch = locator
        return {"accepted": True, "message": "kept as the task's patch"}


async def run_repair(task: Task, ctx: RunContext, model: CommandRepair | Any, tools: Any = None) -> ExecResult:
    tools = tools or RepairTools(task, ctx)
    try:  # the page the stop would read, for the brief's candidates
        outline = await tools.call("browser_snapshot", on=ctx.lane_id)
    except Exception:  # noqa: BLE001 - a page that cannot be read gives a brief with no candidates
        outline = ""
    brief = brief_for(task, outline if isinstance(outline, str) else "")
    tools.candidates = brief["candidates"]
    result = await Repairer(tools, model, limits=RepairLimits()).run(f"lanebench-{task.id}", ctx.lane_id, brief)
    metrics = {"outcome": result.outcome.value, "turns": result.turns, "tokens": result.tokens,
               "usd": round(result.usd, 6), "fixes": result.fixes, "stopped_by": result.reason}
    done = result.outcome is Outcome.FIXED and tools.patch is not None
    return ExecResult(status="done" if done else "gave_up", patch=tools.patch, reason=None if done else result.reason,
                      metrics=metrics)
