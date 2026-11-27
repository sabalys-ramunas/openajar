"""Where the unattended rescuer meets the runner's rescue stop (docs/design/rescue.md 4 and 6).

The runner owns the waiting run: its brief, its tries, the fix and how a give up ends it. The pilot
owns one rescue. Everything the pilot needs from the runner is here, in one place, so joining the
two is a few lines in this file and nothing else:

- `register(runner, rescuer)`: the runner's hook. For a run whose rescue mode is `pilot`, the runner
  awaits `rescuer(run_id)` and reads the dict it returns (`RepairResult.public`): `outcome` is
  `fixed`, `waiting_person` or `gave_up`. On `gave_up`, the runner ends the run with its original
  error and `reason`. `notified` is true when the owner was already told, so the runner's own
  fallback (no rescuer registered) does not tell them twice.
- `RunnerPort`: the brief, the rescue mode, and the cost on the run.
- `read_fix`: what `run_rescue` answered, as accepted, waiting for a person, refused or ended.

The fix itself is the `run_rescue` tool, called through the pilot's child grant like any other tool,
so the grant, the policy and the person's approval for a publishing step apply to it unchanged.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger("openajar.pilot")

Rescuer = Callable[[str], Awaitable[dict[str, Any]]]
ENDED_CODES = frozenset({"not_found", "run_not_found", "not_waiting", "rescue_expired", "cancelled"})


@dataclass(frozen=True)
class FixResult:
    status: str                    # accepted, waiting, refused or ended
    reason: str = ""
    tries_left: int | None = None


def read_fix(got: Any) -> FixResult:
    """`run_rescue`'s answer, or the ToolFailed it raised. Nothing here is taken from page text: a
    reason is the node's own words, shown back to the model as a refusal."""
    code = getattr(got, "code", None)
    if isinstance(code, str):
        message = str(getattr(got, "message", "") or code)
        return FixResult("ended" if code in ENDED_CODES else "refused", f"{code}: {message}")
    if not isinstance(got, dict):
        return FixResult("refused", "run_rescue gave no answer")
    tries = got.get("tries_left") if isinstance(got.get("tries_left"), int) else None
    if got.get("status") in ("approval_pending", "waiting_approval"):
        return FixResult("waiting", str(got.get("summary") or got.get("message") or ""), tries)
    if got.get("accepted") is False or got.get("refused"):
        return FixResult("refused", str(got.get("reason") or got.get("message") or "refused"), tries)
    if got.get("status") in ("failed", "cancelled", "expired"):
        return FixResult("ended", str(got.get("message") or got.get("status")), tries)
    return FixResult("accepted", str(got.get("message") or ""), tries)


class RepairPort(Protocol):
    def brief(self, run_id: str) -> dict[str, Any] | None:
        """The waiting run's brief (rescue.md 4.3), scrubbed by the runner; None when it is not waiting."""

    def mode(self, run_id: str) -> str:
        """The run's resolved rescue mode: off, caller or pilot."""

    def effect(self, run_id: str) -> Any:
        """What the run was authorized for, as an Effect: the rescue's ceiling."""

    def spent(self, run_id: str, *, tokens: int, usd: float, by: dict[str, Any]) -> None:
        """Add one model turn to the run's cost, and keep `by` for the repair (rescue.md 5.2)."""

    def notify_once(self, brief: dict[str, Any], reason: str) -> bool:
        """Tell the owner about this breakage, once per flow per breakage. True when it was sent."""


class RunnerPort:
    """The runner as the rescuer sees it. Package 3 of the plan names the brief, the mode and the
    hook; the lines marked STAND-IN read the plan's names until the joined branch has its own."""

    def __init__(self, runner: Any):
        self.runner = runner

    def _run(self, run_id: str) -> Any:
        return self.runner.get(run_id)

    def _rescue(self, run_id: str) -> dict[str, Any]:
        return getattr(self._run(run_id), "rescue", None) or {}  # STAND-IN: run.rescue, rescue.md 4.1

    def brief(self, run_id: str) -> dict[str, Any] | None:
        needed = self._rescue(run_id).get("needed")  # STAND-IN: run.rescue["needed"], rescue.md 4.1
        return dict(needed) if isinstance(needed, dict) else None

    def mode(self, run_id: str) -> str:
        return str(self._rescue(run_id).get("mode") or "off")  # STAND-IN: the resolved mode, rescue.md 4.2

    def effect(self, run_id: str) -> Any:
        from openajar.core.models import Effect

        run = self._run(run_id)
        fv = self.runner.store.get_flow(run.flow_id or "", run.flow_version)
        return fv.effect if fv is not None else Effect.READ

    def spent(self, run_id: str, *, tokens: int, usd: float, by: dict[str, Any]) -> None:
        run = self._run(run_id)
        cost = dict(run.cost or {})
        cost["tokens"] = int(cost.get("tokens") or 0) + tokens
        cost["usd"] = round(float(cost.get("usd") or 0.0) + usd, 6)
        run.cost = cost
        rescue = getattr(run, "rescue", None)
        if isinstance(rescue, dict):
            rescue["by"] = by  # STAND-IN: where package 4 reads who rescued, rescue.md 5.2
        self.runner.store.save_run(run)

    def notify_once(self, brief: dict[str, Any], reason: str) -> bool:
        from openajar.runner.rescue.notice import notify_once

        return notify_once(self.runner.store, getattr(self.runner, "_notify", None), brief, reason)


def register(runner: Any, rescuer: Rescuer) -> bool:
    """Hand the runner its rescuer for runs in `pilot` mode. False when this runner has no such hook
    yet, and then rescue mode `pilot` falls back as the plan says: a notification to the owner."""
    hook = getattr(runner, "register_rescuer", None)  # STAND-IN: the hook's name, rescue.md 4.2
    if hook is None:
        log.info("this runner has no rescue hook, so pilot rescues fall back to a notification")
        return False
    hook(rescuer)
    return True
