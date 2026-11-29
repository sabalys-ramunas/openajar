"""A pilot rescue across a node restart (review R9), and the rescuer's child grants on every way out (R8)."""

from __future__ import annotations

import asyncio
from typing import Any

from rescue_support import harness, owner_flow, read_flow
from test_pilot_repair_stop import TOPIC, quiet_hook, waiting

from openajar.pilot.repair_port import register
from openajar.runner.fakes import FakeNotifier


async def _waiting_then_restart(tmp_path: Any) -> tuple[Any, Any]:
    h = harness(tmp_path, mode="pilot")
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, _ = await waiting(h, fv, TOPIC)
    return harness(tmp_path, site=h.site, clock=h.clock, mode="pilot"), run


async def test_with_no_pilot_after_a_restart_the_owner_hears_once_and_the_pilot_gets_it_when_it_registers(tmp_path):
    h2, run = await _waiting_then_restart(tmp_path)
    notifier = FakeNotifier()
    h2.runtime.register("notifier", notifier)
    h2.runner.recover()
    h2.runner.recover()
    await asyncio.sleep(0)  # the notification is sent in the background
    assert len(notifier.sent) == 1 and notifier.sent[0]["data"]["run_id"] == run.id
    called: list[str] = []
    register(h2.runner, lambda r, brief: called.append(r.id))
    h2.runner.recover()  # a second restart in the same process hands nothing twice
    assert called == [run.id]
