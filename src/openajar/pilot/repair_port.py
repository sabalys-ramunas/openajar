"""Where the unattended rescuer meets the runner's rescue stop (docs/design/rescue.md 4 and 6).

The runner owns the waiting run: its brief, its tries, the fix and how a run ends. The pilot owns one
rescue. Everything the pilot needs from the runner is here, in one place, so joining the two is a few
lines in this file and nothing else:

- `register(runner, rescuer)`: the runner's hook. The rescue stop calls `runner.rescue_hooks.pilot(run,
  brief)` in the background when a run in mode `pilot` starts waiting, and reads no return value.
- `RunnerPort`: the brief, the rescue mode, the run's effect, the cost on the run, the give up, and
  the one notification per breakage.
- `read_fix`: what `run_rescue` answered, as accepted, waiting for a person, refused or ended.

The fix itself is the `run_rescue` tool, called through the pilot's child grant like any other tool,
so the grant, the policy and the person's approval for a publishing step apply to it unchanged.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger("openajar.pilot")

Rescuer = Callable[[Any, dict[str, Any] | None], Any]  # (run, brief) -> awaitable
ENDED_CODES = frozenset({"not_found", "run_not_found", "cancelled"})
ENDED_WORDS = ("not waiting for a fix", "waited too long", "pinned is gone")
PARKED_WORDS = "waits for a person's yes"  # a fix sent before is already with a person


@dataclass(frozen=True)
class FixResult:
    status: str                    # accepted, waiting, refused or ended
    reason: str = ""
    tries_left: int | None = None


def read_fix(got: Any) -> FixResult:
    """`run_rescue`'s answer (a run as run_status shows it), or the ToolFailed it raised. A reason is
    the node's own words, shown back to the model as a refusal."""
    code = getattr(got, "code", None)
    if isinstance(code, str):
        message = str(getattr(got, "message", "") or code)
        if PARKED_WORDS in message:
            return FixResult("waiting", message)
        ended = code in ENDED_CODES or (code == "invalid" and any(w in message for w in ENDED_WORDS))
        return FixResult("ended" if ended else "refused", f"{code}: {message}")
    if not isinstance(got, dict):
        return FixResult("refused", "run_rescue gave no answer")
    tries = got.get("tries_left") if isinstance(got.get("tries_left"), int) else None
    if got.get("refused") or got.get("accepted") is False:
        return FixResult("refused", str(got.get("refused") if isinstance(got.get("refused"), str)
                                        else got.get("reason") or "refused"), tries)
    if got.get("status") in ("approval_pending", "waiting_approval"):
        return FixResult("waiting", str(got.get("message") or got.get("summary") or ""), tries)
    return FixResult("accepted", str(got.get("message") or ""), tries)


class RepairPort(Protocol):
    def brief(self, run: Any) -> dict[str, Any] | None:
        """The waiting run's brief (rescue.md 4.3), scrubbed by the runner; None when it is not waiting."""

    def mode(self, run: Any) -> str:
        """The run's resolved rescue mode: off, caller or pilot."""

    def effect(self, run: Any) -> Any:
        """What the run was authorized for, as an Effect: the rescue's ceiling."""

    def spent(self, run_id: str, *, tokens: int, usd: float, by: dict[str, Any]) -> None:
        """Add one model turn to the run's cost, and keep `by` for the repair (rescue.md 5.2)."""

    async def give_up(self, run_id: str, reason: str) -> bool:
        """End the waiting run with its original error and `reason`. False when it was not waiting."""

    def notify_once(self, brief: dict[str, Any], reason: str, *, ended: bool) -> bool:
        """Tell the owner about this breakage, once per flow per breakage. True when it was sent."""


class RunnerPort:
    """The runner as the rescuer sees it, by the names of the rescue stop (runner/rescue/waiting.py):
    rescue_brief, run.rescue, rescue_lock and end_rescue."""

    def __init__(self, runner: Any):
        self.runner = runner

    def brief(self, run: Any) -> dict[str, Any] | None:
        return self.runner.rescue_brief(run) or None

    def mode(self, run: Any) -> str:
        return str((run.rescue or {}).get("mode") or "off")

    def effect(self, run: Any) -> Any:
        from openajar.core.models import Effect

        fv = self.runner.store.get_flow(run.flow_id or "", run.flow_version)
        return fv.effect if fv is not None else Effect.READ

    def spent(self, run_id: str, *, tokens: int, usd: float, by: dict[str, Any]) -> None:
        """No await between the read and the save, so nothing else on the loop writes the run between;
        and the save is refused if its status moved (an expiry), rather than bringing it back."""
        run = self.runner.get(run_id)
        cost = dict(run.cost or {})
        cost["tokens"] = int(cost.get("tokens") or 0) + tokens
        cost["usd"] = round(float(cost.get("usd") or 0.0) + usd, 6)
        run.cost = cost
        if isinstance(run.rescue, dict):
            run.rescue = {**run.rescue, "by": by}  # for on_rescued_run_end's `by` (rescue/waiting.py)
        from openajar.core.models import RunStatus

        self.runner.store.save_run(run, expect={RunStatus(run.status)})

    async def give_up(self, run_id: str, reason: str) -> bool:
        """As run_rescue give_up does it (runner/rescue/tools.py), under the run's rescue lock."""
        from openajar.core.models import RunStatus

        async with self.runner.rescue_lock(run_id):
            run = self.runner.get(run_id)
            if run.status != RunStatus.WAITING_RESCUE:
                return False
            self.runner.end_rescue(run, "gave_up", reason=reason)
            if not self.runner.store.save_run(run, expect={RunStatus.WAITING_RESCUE}):
                return False
            self.runner._emit(run)
        return True

    def notify_once(self, brief: dict[str, Any], reason: str, *, ended: bool) -> bool:
        from openajar.runner.rescue.notice import notify_once

        return notify_once(self.runner.store, getattr(self.runner, "_notify", None), brief, reason, ended=ended)


def register(runner: Any, rescuer: Rescuer) -> bool:
    """Hand the runner its rescuer for runs in `pilot` mode. False when this runner has no rescue stop,
    and then nothing waits for a rescue to call it."""
    hooks = getattr(runner, "rescue_hooks", None)
    if hooks is None:
        log.info("this runner has no rescue stop, so the pilot's rescuer is not registered")
        return False
    hooks.pilot = rescuer
    rehand = getattr(runner, "rehand_waiting", None)
    if callable(rehand):  # a run that waited for the pilot across a restart is handed over now (once)
        rehand()
    return True
