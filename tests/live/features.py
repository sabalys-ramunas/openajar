"""Which of the rescue plan's features the node under test has, read from the node itself.

The live suite runs at every point while the plan is being built: a stage whose feature is missing
skips with "not built yet" and the tool or field it waited for, instead of failing. Tools are read
from tools_more (every toolset the grant reaches, with each tool's arguments); the executor's own
features are read from the run results it gives back (a step result that says which locator matched).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from live.meter import Meter
from live.report import NOT_BUILT

# The tools each stage needs (docs/design/rescue.md sections 4.4, 5.3 and 10).
NEEDS: dict[str, tuple[str, ...]] = {
    "rescue": ("run_rescue",),
    "repair": ("flow_repairs",),
    "accept": ("flow_repair_accept",),
    "find": ("browser_find",),
    "inspect": ("browser_find", "browser_inspect"),
    "probe": ("flow_probe",),
}


@dataclass
class Features:
    tools: dict[str, dict[str, Any]] = field(default_factory=dict)  # name -> input schema

    def has(self, *names: str) -> bool:
        return all(n in self.tools for n in names)

    def missing(self, stage: str) -> str | None:
        """None when the stage can run, else the skip reason."""
        gone = [n for n in NEEDS[stage] if n not in self.tools]
        return f"{NOT_BUILT}: no {', '.join(gone)}" if gone else None

    def takes(self, tool: str, arg: str) -> bool:
        schema = self.tools.get(tool) or {}
        return arg in (schema.get("properties") or {})

    def public(self) -> dict[str, Any]:
        return {stage: self.missing(stage) is None for stage in NEEDS} | {
            "flow_run_rescue_arg": self.takes("flow_run", "rescue")}


def executor_reports_matched(run: dict[str, Any] | None) -> bool:
    """Package 2 records, per locator step, which locator matched (`matched`: 0 the primary, n an
    alternate). A run result without it comes from an executor that does not try alternates yet."""
    for step in (run or {}).get("steps") or []:
        if isinstance(step, dict) and "matched" in step:
            return True
    return False


async def load(meter: Meter) -> Features:
    """Every toolset the grant reaches, loaded into this session, with each tool's arguments."""
    overview = await meter.call("tools_more", {}, role="setup")
    names = [row.get("toolset") for row in (overview.get("toolsets") or []) if isinstance(row, dict)]
    out = Features()
    for name in names:
        if not name:
            continue
        detail = await meter.call("tools_more", {"toolset": name}, role="setup")
        for tool in detail.get("tools") or []:
            if isinstance(tool, dict) and tool.get("name"):
                out.tools[tool["name"]] = tool.get("input_schema") or {}
    return out
