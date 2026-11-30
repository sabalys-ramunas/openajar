"""What each pilot mode may do, as data (design 5.2). The grant's pins and ceiling hold it to this.

Two modes exist. `goal` is `browser_task`: a cheap decider drives one lane toward one goal.
`repair` is the unattended rescuer (docs/design/rescue.md 6): a scheduled flow run waits at a broken
step, and a small model loop reads the rescue brief, looks at the page with text tools only and
answers with one fix through `run_rescue`. `resolve` and `login_assist` are other briefs, not built.

A mode is a ceiling and a tool list, never a plan: the mode is fixed before any page is read, so
page text can change which allowed call happens, never what kind of call it is.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from openajar.core.models import Effect


@dataclass(frozen=True)
class Mode:
    name: str
    tools: frozenset[str]
    ceiling: Effect

    def narrowed(self, effect: Effect) -> Mode:
        """The same mode, at most `effect`: a rescue never reaches above what its run was authorized for."""
        mine, theirs = self.ceiling.rank, effect.rank
        if theirs is None or mine is None or theirs >= mine:
            return self
        return replace(self, ceiling=effect)


# `commit` is the ceiling and never a free pass. Below it the egress guard would refuse a publish
# outright, so it could never become the approval the design asks for. At it, the commit gate holds
# the publish, and whether a person approves it is the node's policy (ROUTING.md, "After untrusted
# content"). No effect rule says `pay` or `irreversible`, so the ceiling alone keeps neither out of
# reach. What does: a lane the gate does not read is refused (PilotService.check_lane), and on a lane
# it reads, a request no rule names always asks a person (openajar.pilot.grant).
GOAL = Mode(name="goal", ceiling=Effect.COMMIT, tools=frozenset({
    "browser_claim", "browser_release", "browser_snapshot", "browser_act", "browser_scroll", "browser_wait",
    "browser_upload", "browser_files", "vault_fill"}))

# What the repair model may ask for: words, never pictures. No screenshot tool, no typing (a fix never
# changes a typed value), no navigation, no vault. `run_rescue` is the fix, and code sends it.
REPAIR_LOOKS = frozenset({"browser_snapshot", "browser_find", "browser_inspect", "browser_wait", "browser_act"})

# The run's own ceiling at most (Mode.narrowed with the run's authorized effect), and the egress guard
# and the commit gate decide what a press may send exactly as for `goal`. Claim and release are the
# code's, not the model's: the lane is held while the rescuer looks, and handed back before the fix,
# because the run takes the lane again to go on.
REPAIR = Mode(name="repair", ceiling=Effect.COMMIT, tools=REPAIR_LOOKS | {"run_rescue", "browser_claim",
                                                                         "browser_release"})

# The rescuer acts under two child grants (pilot/rescuer.py). Its looking tools under REPAIR_LOOK: a click it
# makes while it looks at the page, outside the flow, is held at draft, so the egress guard refuses a publish
# outright and no approval card is opened that the owner would see and nobody could use (the grant is revoked
# when the rescue ends). Only the fix, `run_rescue`, goes under the run's principal's own ceiling (REPAIR_FIX),
# where nobody is asked (docs/design/rescue.md 13, D6): the node holds the fix's element to its checks, and the
# pilot names an element on a step that may publish only by the brief's candidate index (pilot/repair.py).
REPAIR_LOOK = Mode(name="repair_look", ceiling=Effect.DRAFT, tools=REPAIR.tools - {"run_rescue"})
REPAIR_FIX = Mode(name="repair_fix", ceiling=Effect.COMMIT, tools=frozenset({"run_rescue"}))
