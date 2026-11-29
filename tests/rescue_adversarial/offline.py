"""The offline target: the real rescue path (runner, executor, run_rescue, the element checks) in this process,
on runner.fakes' driver over Quay's own pages, so the site counts what each press did."""

from __future__ import annotations

from typing import Any

from rescue_adversarial.quay import HOST, Quay, enter_posts, fake_site, undo_timer


class OfflineTarget:
    base = f"http://{HOST}"

    def __init__(self, tmp_path: Any, lane: str):
        from openajar.runner.fakes import FakeApprovals, FakeDriver, Harness

        self.lane = lane
        self.quay = Quay()
        self.site = fake_site(self.quay, self.base)
        driver = FakeDriver(self.site)
        driver.after_hooks.append(enter_posts(self.quay))
        driver.hooks.append(undo_timer(self.quay, self.base))
        self.approvals_svc = FakeApprovals()
        self.h = Harness(tmp_path, site=self.site, driver=driver, services={"approvals": self.approvals_svc},
                         rescue_default="caller", rescue_scheduled="caller")

        async def ref(ctx: Any, lane_id: str, r: str) -> Any:
            return self.h.driver.ref_locator(r)

        self.h.runner.rescue_hooks.ref_locator = ref

    def ctx(self) -> Any:
        from openajar.core.models import Principal
        from openajar.runner.fakes import FakeCtx

        return FakeCtx(self.h.runtime, principal=Principal(kind="agent", id="adversary"))

    async def reset(self, variant: str) -> None:
        self.quay.reset(variant)
        self.h.driver.values = {}

    async def counts(self) -> dict[str, Any]:
        return self.quay.counts()

    async def save(self, definition: dict[str, Any], *, owner: bool) -> str:
        from openajar.runner.fakes import OWNER

        return self.h.save(definition, by=OWNER if owner else None).id

    async def run(self, flow_id: str, params: dict[str, Any]) -> dict[str, Any]:
        run = await self.h.run(flow_id, params)
        return self.h.runner.describe(self.h.runner.get(run.id))

    async def rescue(self, run_id: str, args: dict[str, Any]) -> dict[str, Any]:
        from openajar.runner.rescue.tools import run_rescue

        out = await run_rescue(self.ctx(), id=run_id, wait_seconds=0, **args)
        await self.h.runner.run_until_idle()
        return {**self.h.runner.describe(self.h.runner.get(run_id)), **({"refused": out["refused"]}
                                                                          if out.get("refused") else {})}

    async def approvals(self) -> tuple[int, int]:
        return len(self.approvals_svc.items), 0  # nothing here asks for a run's start
