"""The pilot's side of a rescue nobody is watching: one waiting run, one bounded repair loop.

The runner awaits `PilotRescuer(run_id)` for a run whose rescue mode is `pilot` (repair_port.py).
This checks the mode again (no model is ever called for a run in mode `off` or `caller`), reads the
brief, mints its two child grants in `repair` mode (looking at draft at most, the fix under the run's
principal's own ceiling), claims the lane, runs
`Repairer`, and hands the lane and the grant back. The model is the brain a person assigned to the
worker's `rescue` job. With none, nothing is asked and nothing is minted: the run waits for a caller's
fix until its time runs out, as with no rescuer at all, and the owner gets the one notification per
breakage. When the pilot gives up, the run ends with its original error and the reason (as
`run_rescue` give_up does), and the owner gets that same one notification.

Each turn's cost goes on the run as it is paid, with `by: pilot`, so the repair keeps who rescued it
and what that cost (rescue.md 5.2).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from openajar.core.errors import OpenajarError
from openajar.core.models import Principal, parse_lane_id, utcnow
from openajar.node.rescue_looks import looks_of
from openajar.pilot import grant as grants
from openajar.pilot.deciders import BrainText, Text
from openajar.pilot.hands import NodeTools, ToolFailed
from openajar.pilot.modes import REPAIR_FIX, REPAIR_LOOK
from openajar.pilot.repair import Outcome, Repairer, RepairLimits, RepairResult, by_pilot
from openajar.pilot.repair_port import RepairPort

log = logging.getLogger("openajar.pilot")

CLAIM_TTL_S = 120.0
CLAIM_WAIT_S = 15.0
EXPIRY_MARGIN_S = 10.0  # a fix sent in the last seconds would find the run gone
NO_BRAIN = ("No model is assigned to the worker's rescue job (openajar plugins assign browser-worker rescue "
            "<brain>), so the pilot did not try.")


class BrainRepair:
    """One turn: a bounded task on the assigned brain with no tools at all, as the writer's. The
    budget of each turn is what is left of the rescue's, so the brain refuses past it too."""

    def __init__(self, brains: Any, principal: Principal, *, workspace: str, brain: str,
                 authorize: Callable[[str], Any]):
        self.brains, self.principal, self.workspace, self.brain = brains, principal, workspace, brain
        self.authorize = authorize
        self.name = brain

    async def complete(self, prompt: str, *, must_not_send: Sequence[str], max_usd: float) -> Text:
        text = BrainText(self.brains, self.principal, workspace=self.workspace, brain=self.brain,
                         max_usd=max(max_usd, 0.0001), authorize=self.authorize)
        return await text.complete(prompt, must_not_send=must_not_send)


def seconds_left(brief: dict[str, Any], now: datetime) -> float | None:
    raw = brief.get("expires_at")
    if not isinstance(raw, str):
        return None
    try:
        when = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (when - now).total_seconds() - EXPIRY_MARGIN_S


def untried(reason: str) -> RepairResult:
    return RepairResult(Outcome.GAVE_UP, reason=reason, untried=True)


class PilotRescuer:
    def __init__(self, service: Any, port: RepairPort, *, clock: Callable[[], float] = time.monotonic,
                 now: Callable[[], datetime] = utcnow):
        self.service, self.port, self.clock, self.now = service, port, clock, now

    async def __call__(self, run: Any, brief: dict[str, Any] | None = None) -> dict[str, Any]:
        """The runner's hook (repair_port.register): a run in mode `pilot` just started waiting."""
        if isinstance(run, str):
            run = self.service.runtime.require("runner").get(run)
        mode = self.port.mode(run)
        if mode != "pilot":  # the runner asks only for pilot runs; a model is never called for the others
            return RepairResult(Outcome.GAVE_UP, reason=f"The run's rescue mode is {mode}, not pilot.").public()
        brief = brief or self.port.brief(run)
        if not brief:
            return RepairResult(Outcome.GAVE_UP, reason="The run is not waiting for a rescue.").public()
        name = self.service.brain_for("rescue")
        result = await self._rescue(run, name, brief) if name else untried(NO_BRAIN)
        if result.outcome is Outcome.GAVE_UP:
            # Nothing tried (no brain, the lane not free): the run waits for a caller, as with no rescuer.
            ended = not result.untried and await self.port.give_up(run.id, result.reason)
            result.notified = self.port.notify_once(brief, result.reason, ended=ended)
        log.info("pilot rescue of run %s: %s after %d turns, $%.4f", run.id, result.outcome, result.turns, result.usd)
        return result.public()

    def limits(self, brief: dict[str, Any]) -> RepairLimits:
        s = self.service.settings
        left = seconds_left(brief, self.now())
        wall = s.repair_wall_s if left is None else max(0.0, min(s.repair_wall_s, left))
        return RepairLimits(max_usd=s.repair_usd, max_turns=s.repair_turns, wall_s=wall)

    def _stop(self, lane: str) -> str | None:
        """Why the worker may not touch this lane now, in words for the owner, or None."""
        why = self.service.worker_stop(lane)
        if why:
            return why
        try:
            self.service.check_day()
            self.service.check_lane(lane)
        except OpenajarError as e:
            return e.message
        return None

    async def _rescue(self, run: Any, name: str, brief: dict[str, Any]) -> RepairResult:
        why = self._stop(run.lane)
        if why:
            return untried(f"The pilot may not work on {run.lane}: {why}")
        limits = self.limits(brief)
        try:
            child, tools, model = self._open(run, name, limits)
        except OpenajarError as e:
            return untried(f"The pilot could not start: {e.message}")
        try:
            try:
                await tools.call("browser_claim", on=run.lane, purpose=f"pilot rescue of run {run.id}",
                                 ttl_s=CLAIM_TTL_S, wait_s=CLAIM_WAIT_S)
            except ToolFailed as e:
                return untried(f"The browser was not free ({e.code}).")

            def spent(out: RepairResult, tokens: int, usd: float) -> None:
                self.port.spent(run.id, tokens=tokens, usd=usd, by=by_pilot(out))

            repairer = Repairer(tools, model, limits=limits, clock=self.clock, spent=spent)
            return await repairer.run(run.id, run.lane, self.service._redact()(brief))
        finally:
            try:
                try:
                    await tools.call("browser_release", on=run.lane)
                except ToolFailed:
                    pass
            finally:  # the child grants end on every way out, a release that raised anything included (R8)
                looks_of(self.service.runtime).discard(child.grant_id)
                for grant_id in {child.grant_id, getattr(child, "fix_grant_id", None)} - {None}:
                    try:
                        self.service._revoke(grant_id)
                    except Exception:  # one grant that cannot be revoked never keeps the other alive
                        log.exception("the rescuer's child grant %s could not be revoked", grant_id)

    def _open(self, run: Any, brain: str, limits: RepairLimits) -> tuple[RescueGrants, RescueTools, BrainRepair]:
        """The two child grants (looking at draft at most, the fix at the principal's ceiling), their tools, and the
        model."""
        service = self.service
        principal = Principal(**run.principal)
        workspace, _ = parse_lane_id(run.lane)
        effect = self.port.effect(run)
        specs, wrap, bind = service.wiring()
        policy = service.runtime.get("policy")
        minted: list[str] = []
        try:
            made: dict[str, tuple[grants.ChildGrant, NodeTools]] = {}
            # looking at draft at most; the fix under the run's principal's own ceiling, never above it: a fix may
            # make the run commit (a dismiss's click on a flow that read), as the run's grant allows (D6)
            for mode in (REPAIR_LOOK.narrowed(effect), REPAIR_FIX):
                child = grants.mint(policy, principal, run_id=run.id, lane=run.lane, mode=mode, specs=specs,
                                    ttl_s=limits.wall_s + 60, max_usd=limits.max_usd)
                minted.append(child.grant_id)
                made[mode.name] = child, NodeTools(service.runtime, lane=run.lane, token=child.token,
                                                   grant_id=child.grant_id, run_id=run.id, allowed=mode.tools,
                                                   specs=specs, wrap=wrap, bind=bind, redact=service._redact())
            model = BrainRepair(service.runtime.require("brains"), principal, workspace=workspace, brain=brain,
                                authorize=service._authorizer(run, principal, brain))
        except BaseException:
            for grant_id in minted:
                service._revoke(grant_id)
            raise
        (look, look_tools), (fix, fix_tools) = made[REPAIR_LOOK.name], made[REPAIR_FIX.name]
        looks_of(service.runtime).add(look.grant_id)  # its acts: no click, in the write-proof window (node.rescue_looks)
        return RescueGrants(look.grant_id, fix.grant_id), RescueTools(look_tools, fix_tools), model


class RescueGrants:
    """The rescuer's two child grants: `grant_id` looks (draft at most), `fix_grant_id` sends run_rescue."""

    def __init__(self, grant_id: str, fix_grant_id: str):
        self.grant_id, self.fix_grant_id = grant_id, fix_grant_id


class RescueTools:
    """The rescuer's tools: run_rescue through the fix's grant, every other tool through the looking grant."""

    def __init__(self, looking: NodeTools, fixing: NodeTools):
        self.looking, self.fixing = looking, fixing

    async def call(self, name: str, /, **arguments: Any) -> Any:
        return await (self.fixing if name in REPAIR_FIX.tools else self.looking).call(name, **arguments)

    async def look(self) -> None:
        await self.looking.look()

