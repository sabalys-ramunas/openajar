"""STAND-IN until rescue/2-runtime merges: a step's `alternates` at run time (docs/design/rescue.md 3.1),
so a run rescued with `relocate` (keep_old: the new locator becomes an alternate) goes on before the real
resolution lands in the executor. Delete this module and its one call in FlowExecutor.execute at that merge.

It wraps the driver: when `find` gets a step's primary locator (rendered) and the page has no match, each
alternate of that step is tried in order, with no wait of its own. Never on ambiguous_locator.
"""

from __future__ import annotations

from typing import Any

from openajar.core.driver import ElementNotFound
from openajar.core.template import TemplateError
from openajar.runner.execution import ExecState
from openajar.runner.steps import iter_steps


class AlternatesStandIn:
    def __init__(self, driver: Any, state: ExecState):
        self._driver, self._state = driver, state

    def __getattr__(self, name: str) -> Any:
        return getattr(self._driver, name)

    async def find(self, locator: Any, *, timeout_ms: int = 0) -> Any:
        try:
            return await self._driver.find(locator, timeout_ms=timeout_ms)
        except ElementNotFound:
            for alt in self._alternates_of(locator):
                try:
                    return await self._driver.find(alt, timeout_ms=0)
                except ElementNotFound:
                    continue
            raise

    def _alternates_of(self, locator: Any) -> list[Any]:
        out: list[Any] = []
        for _, step in iter_steps(self._state.flow.steps):
            alts = getattr(step, "alternates", None)
            if not alts:
                continue
            try:
                if step.locator.render(self._state.scope) == locator:
                    out += [a.render(self._state.scope) for a in alts]
            except TemplateError:
                continue
        return out


def with_alternates(driver: Any, state: ExecState) -> Any:
    """The driver, wrapped when the flow has a step with alternates (else as it is)."""
    if any(getattr(step, "alternates", None) for _, step in iter_steps(state.flow.steps)):
        return AlternatesStandIn(driver, state)
    return driver
