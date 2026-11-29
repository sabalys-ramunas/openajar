"""Alternates at run time (docs/design/rescue.md 3.1): how a step with more than one locator finds its
element. A step with no alternates finds it exactly as before, with one `find` that waits the step's
`timeout_ms`.

A step with alternates (`steps.locators_of`: the primary, then up to 4 more, every one rendered and
checked as the primary is, so a hidden param in one is scrubbed like any other):

- find (wait_for visible, every input step with a locator, scroll_to): the step's timeout is spent once,
  on the whole set. Each round asks for the primary with no wait; only when it finds nothing
  (element_not_found) each alternate in order, also with no wait; the first that resolves to exactly
  one element is used. Then a pause of the executor's poll and the next round, until the deadline. A
  primary that matches several elements (ambiguous_locator) never falls to an alternate: it is a real
  problem with the locator, so after the same grace a lane's driver gives a page in transition
  (AMBIGUOUS_GRACE_S) the step fails with it. When nothing resolves, the step fails with the
  primary's own error, and `tried` names the alternates.
- read (wait_for any, a readback step): one read of each locator in order, no wait; the first with a
  match is read (else the primary), so a count or a text reads the element that is there;
- gone (wait_for gone): the element is gone when no locator of the set matches.

The step's journaled result holds `matched`: 0 for the primary, n for alternate n. Only a step with
alternates has it, so a flow with none journals what it always did. An input step's inline readback
with no locator of its own reads the element that matched.
"""

from __future__ import annotations

from typing import Any

from openajar.core.locator import Locator
from openajar.runner.execution import ExecState, StepFailure, guarded
from openajar.runner.steps import locators_of

AMBIGUOUS_GRACE_S = 1.0  # as the lane's driver (node.flow_driver): an ambiguity can be a transition
NOT_THERE = frozenset({"element_not_found", "ambiguous_locator"})  # an alternate that is not the one


def tried_note(f: StepFailure, key: str, value: Any, words: str) -> None:
    """Add what the step tried to its failure: `tried[key]`, and the same in words in the message."""
    f.tried = {**(f.tried or {}), key: value}
    f.message = f"{f.message}; {words}"


class AlternatesMixin:
    """Finding a step's element through its alternates, for FlowExecutor (openajar.runner.executor)."""

    clock: Any
    poll_s: float

    def _locs(self, step: Any, state: ExecState) -> list[Locator]:
        """The step's locators, rendered and checked: [primary] for a step with no alternates."""
        return [self._loc(loc, state) for loc in locators_of(step)]

    async def _find(self, locs: list[Locator], timeout_ms: int, state: ExecState) -> tuple[Any, int]:
        """(element, matched): the element the first resolving locator found, and its index."""
        d = state.driver
        if len(locs) == 1:
            return await guarded(d.find(locs[0], timeout_ms=timeout_ms), "find", locs[0]), 0
        deadline = self.clock.monotonic() + timeout_ms / 1000
        ambiguous_since: float | None = None
        while True:
            primary: StepFailure | None = None
            try:
                return await guarded(d.find(locs[0], timeout_ms=0), "find", locs[0]), 0
            except StepFailure as f:
                if f.code not in NOT_THERE and not (f.transient and f.code == "driver_error"):
                    raise  # a page that hangs, a person holding the lane: not a matter of which locator
                primary = f  # a browser hiccup this round is waited through, as one find would
            now = self.clock.monotonic()
            if primary.code == "ambiguous_locator":
                ambiguous_since = now if ambiguous_since is None else ambiguous_since
                if now - ambiguous_since >= AMBIGUOUS_GRACE_S or now >= deadline:
                    raise primary
            else:
                ambiguous_since = None
                for n, loc in enumerate(locs[1:], start=1):
                    try:
                        return await guarded(d.find(loc, timeout_ms=0), "find", loc), n
                    except StepFailure as f:
                        if f.code not in NOT_THERE:
                            raise
                if now >= deadline:
                    texts = [loc.describe() for loc in locs[1:]]
                    tried_note(primary, "alternates", texts,
                               f"also tried {len(texts)} alternate{'s' * (len(texts) > 1)}: {'; '.join(texts)}")
                    raise primary
            await self.clock.sleep(self.poll_s)

    async def _present(self, locs: list[Locator], state: ExecState) -> int:
        """The first locator of the set with a match on the page now (0 when none has one)."""
        for n, loc in enumerate(locs):
            st = await guarded(state.driver.read_state(loc), "find", loc)
            if st.found or st.count:
                return n
        return 0

    async def _wait_all_gone(self, locs: list[Locator], timeout_ms: int, state: ExecState) -> None:
        """wait_for gone with alternates: until no locator of the set matches."""
        deadline = self.clock.monotonic() + timeout_ms / 1000
        while True:
            for loc in locs:
                st = await guarded(state.driver.read_state(loc), "find", loc)
                if st.count:
                    break
            else:
                return
            if self.clock.monotonic() >= deadline:
                raise StepFailure("timeout", f"{loc.describe()} did not go away", acted=False, transient=True,
                                  locator=loc, expected="no match", found=f"{st.count} matches")
            await self.clock.sleep(self.poll_s)
